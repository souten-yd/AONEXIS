"""FAA・DoD（配布区分 A）の公開規格の取り込みと、日本語の要約・適用範囲（doc-schema-20261202 の規格の meta）。

- 取得は web_collector/public_standards.py（関所・robots・10 秒間隔）。ここは取得物を **統合ナレッジの入口（standards.register）**
  へ渡すだけ。判定は standards_license（instrument=us_gov_public・publisher=faa/dod・DoD は配布区分 A のみ）。
  抽出・再構成は既存の ingest_pdf（docextract・docview）をそのまま使う。別の保存の道は作らない。
- 輸出管理（ITAR/EAR）・CUI・配布区分 B〜F の印が PDF の最初のページにあれば登録しない（取得はしたが捨てる）。
- 要約・適用範囲はローカルのモデルだけ（クラウドへ送らない）。`complete` を渡せば差し替えられる（評価・試験用）。
"""
from __future__ import annotations

from app.knowledge.source_snapshot import plumber_input

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path

from app.config import data_dir
from app.knowledge import documents, standards, store, source_snapshot, intake, ingest, access_gate

logger = logging.getLogger("control_deck.knowledge.public_standards")

EXPORT_MARK = re.compile(
    r"EXPORT[- ]CONTROL|\bITAR\b|International Traffic in Arms|Export Administration Regulations|\bCONTROLLED UNCLASSIFIED\b|\bCUI\b|"
    r"DISTRIBUTION\s+STATEMENT\s+[B-F]\b|DISTRIBUTION\s+(?:STATEMENT\s+)?[B-F]\s*:", re.I)
SUMMARY_SYSTEM = ("あなたは規格・技術文書の要約者です。与えられた文書の冒頭と見出しだけを根拠に、日本語で JSON だけを返します。"
                  "文書に無いことは書きません。用語: Advisory Circular は「アドバイザリー・サーキュラー（AC）」、FAA Order は「FAA 命令」、"
                  "MIL-STD は「米国防総省の軍用規格」、MIL-HDBK は「軍用ハンドブック」と訳し、固有名詞・番号・略語は原文のまま残します。")


def pdf_front_text(path: Path, pages: int = 3) -> str:
    """最初の数ページの文字（輸出管理の印の確認・要約の材料）。"""
    import pdfplumber

    out = []
    with pdfplumber.open(plumber_input(path)) as pdf:
        for page in pdf.pages[:pages]:
            out.append(page.extract_text() or "")
    return "\n".join(out)


def export_marked(path: Path) -> str:
    """輸出管理・CUI・配布区分 B〜F の印があればその語（無ければ空）。最初の 3 ページだけを見る。"""
    m = EXPORT_MARK.search(pdf_front_text(path, 3))
    return m.group(0) if m else ""


def schema_meta(doc, *, source_url: str = "") -> dict:
    """doc-schema の規格の meta（要約より前の、取得元の書誌だけで決まる部分）。"""
    return {"category": "standard", "source": doc.source, "source_url": source_url or doc.source_url,
            "publisher": doc.publisher, "doc_number": doc.designation, "title": doc.title, "revision": doc.revision,
            "issue_date": doc.issue_date, "status": doc.status, "distribution": doc.distribution or "public",
            "official_description": (doc.description or "")[:2000], "pdf_url": doc.pdf_url,
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}


async def register_doc(doc, *, job=None, summarize: bool = True, complete=None) -> dict:
    """取得した 1 件を登録する。戻り値に ref・判定・要約の結果・時間。登録しなかった理由は skipped。"""
    t0 = time.monotonic()
    scope = None
    if job is not None:
        await asyncio.to_thread(intake._asset_actor, job, standards.COLLECTION, "standard")
        await asyncio.to_thread(standards.ensure_collection)
        scope = await asyncio.to_thread(intake.capture_processing_scope, standards.COLLECTION, job=job)
    # The downloaded bytes are already the original. Never expose them as a
    # shared pathname between the export-mark check and the actual ingestion.
    path = source_snapshot.capture(source_snapshot.SourceSnapshot("public-standard.pdf", doc.pdf), file_kind=".pdf")
    if scope is not None:
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    mark = await asyncio.to_thread(export_marked, path)
    if mark:
        return {"designation": doc.designation, "skipped": f"輸出管理・配布区分の印があるため登録しません（{mark}）"}
    if scope is not None:
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    pages = await asyncio.to_thread(_page_count, path)      # ページ数では拒まない（pdf_ingest が塊ごとに全部読む・#871）
    receipts = []
    result = await standards.register(
        designation=doc.designation, title=doc.title, edition=doc.revision, status=doc.status,
        instrument="us_gov_public", pdf_path=path, distribution=doc.distribution, job=job, processing_scope=scope, receipt_sink=receipts.append if job is not None else None,
        extra_meta=schema_meta(doc), describe_figures=True,        # 公開規格は図の説明も（手元の VLM・2026-12-02 利用者「公開規格は VLM 有効にして」）
        note=f"{doc.publisher} の公開文書（{doc.source_url}）")
    ref = result["doc_ref"]
    t_ingest = time.monotonic() - t0
    out = {"designation": doc.designation, "ref": ref, "license": result["license"], "pages": pages,
           "fulltext_stored": result["fulltext_stored"], "ingest_s": round(t_ingest, 1)}
    out["unchanged"] = bool(result.get("unchanged"))
    if summarize and result["fulltext_stored"] and result["license"].get("ai_use") == "allowed":
        t1 = time.monotonic()
        if job is not None and result.get("unchanged") and not receipts:
            out["summary_skipped"] = "unchanged_without_new_receipt"
            return out
        try:
            if job is None and out["unchanged"]:
                existing = await asyncio.to_thread(_legacy_summary_state, ref, path.sha256)
                if existing:
                    out["summary_skipped"] = existing
                    return out
            if job is not None:
                if len(receipts) != 1:
                    raise store.KnowledgeError("今回保存した文書の識別子がありません")
                out["summary"] = await summarize_document(ref, complete=complete, job=job, receipt=receipts[0])
                if receipts[0].missing_only:
                    out["summary_repaired"] = True
            else:
                out["summary"] = await summarize_document(ref, complete=complete, job=job)
            # Only finite outcome flags travel to the source/watch result.
            # The legacy retry is ordinary successful completion, not a
            # job-bound summary receipt repair.
            if job is None and out["summary"].get("summary"):
                out["summary_completed"] = True
                if out["unchanged"]:
                    out["summary_retried"] = True
        except Exception as exc:  # noqa: BLE001 - 要約は補助。失敗しても登録は成功
            logger.warning("要約に失敗しました（%s）: %s", doc.designation, exc)
            out["summary_error"] = f"{type(exc).__name__}: {exc}"[:200]
        out["summary_s"] = round(time.monotonic() - t1, 1)
    return out


def _page_count(path: Path) -> int:
    import pdfplumber

    with pdfplumber.open(plumber_input(path)) as pdf:
        return len(pdf.pages)


# ---- 要約・適用範囲 ----

def summary_prompt(doc: dict, text: str, headings: list[str]) -> str:
    head = "\n".join(f"- {h}" for h in headings[:60])
    return (f"文書: {doc['meta'].get('doc_number', '')} {doc['meta'].get('title', '')}（{doc['meta'].get('publisher', '')}）\n"
            f"公式の説明（英語）: {doc['meta'].get('official_description', '') or '（なし）'}\n\n"
            f"見出し:\n{head or '（取れませんでした）'}\n\n冒頭の本文:\n{text}\n\n"
            "次の JSON だけを返してください（前後に文章を付けない）。\n"
            '{"summary": "日本語 3〜6 文。何の文書か・誰が何のために使うか・主な内容",\n'
            ' "scope": "日本語 1〜3 文。適用範囲（対象・条件・適用外）。本文に書かれていなければ空文字",\n'
            ' "title_ja": "題名の日本語訳（短く）"}')


def parse_summary(answer: str) -> dict:
    """モデルの返事から JSON を取り出す（思考の文章や ``` が付いても読む）。足りない項目は空。"""
    text = re.sub(r"<think>.*?</think>", "", answer or "", flags=re.S)
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError("JSON が返っていません")
    data = json.loads(m.group(0))
    out = {k: str(data.get(k, "") or "").strip() for k in ("summary", "scope", "title_ja")}
    if not out["summary"]:
        raise ValueError("要約が空です")
    return out


async def _complete_local(prompt: str, job=None) -> tuple[str, str]:
    """ローカル専用のモデル（ゲートウェイ経由）。クラウドへは送らない。並列 1（呼び出しは順番に）。"""
    from app.addon_runtime.ai import _complete_with_host_admission
    from app.models_mgmt.runtime_provider import RuntimeChatRequest
    from app.patents import service as patents_service

    target = await patents_service.resolve_local_target()
    request = RuntimeChatRequest(
        base_url=target.base_url, model=target.model, temperature=0.2, max_tokens=2048, thinking=False,
        disable_thinking=True, timeout_seconds=900, local_only=True,
        messages=[{"role": "system", "content": SUMMARY_SYSTEM}, {"role": "user", "content": prompt}])
    answer, _ = await _complete_with_host_admission(target, request, patents_service._JobRequest(job))
    return answer or "", str(target.model)


async def summarize_document(ref: str, *, complete=None, job=None, front_chars: int = 9000, receipt=None) -> dict:
    """要約・適用範囲・題名の訳を作って meta に書く（summary・summary_model・summary_at・scope・title_ja）。
    complete は (prompt) → (answer, model) の async 関数（既定はローカルのモデル）。"""
    if job is not None:
        if (not isinstance(receipt, ingest.SummarySource) or receipt.asset.actor is None
                or receipt.asset.actor[0] != job.id
                or documents.parse_ref(ref) != (receipt.asset.shard, receipt.asset.doc_id)):
            raise store.KnowledgeError("今回保存した文書の識別子がありません")
        prompt = await asyncio.to_thread(_receipt_prompt, receipt, front_chars)
    else:
        doc = await asyncio.to_thread(documents.get_document, ref)
        if intake.effective_policy(doc)["ai_use"] == "prohibited":
            raise RuntimeError("この文書は利用条件により AI に入力できません")
        text = await asyncio.to_thread(documents.document_text, ref)
        headings = await asyncio.to_thread(_headings, ref)
        prompt = summary_prompt(doc, _front(text, front_chars), headings)
    answer, model = await (complete(prompt) if complete else _complete_local(prompt, job))
    parsed = parse_summary(answer)
    patch = {"summary": parsed["summary"], "summary_model": model, "summary_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
             "scope": parsed["scope"], "title_ja": parsed["title_ja"]}
    if receipt is not None:
        patch = await asyncio.to_thread(_publish_receipt_summary, receipt, prompt, front_chars, patch)
    else:
        # A bookkeeping witness for a completed legacy summary. It grants no
        # authority and is never used by the job-bound receipt path.
        await asyncio.to_thread(merge_meta, ref, {
            **patch,
            "summary_input_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
            "summary_original_sha256": doc["meta"].get("pdf", {}).get("source_sha256", ""),
            "summary_value_sha256": hashlib.sha256(parsed["summary"].encode()).hexdigest(),
        })
    return patch


def _legacy_summary_state(ref: str, source_sha: str) -> str:
    """Distinguish ordinary current completed from missing or unverified summaries.

    This is a duplicate-work decision only, not an admission receipt. Preserve
    existing summaries whose provenance is not known; never claim they match.
    Genuinely missing summaries retain the existing legacy retry behavior.
    """
    doc = documents.get_document(ref)
    meta = doc["meta"]
    summary = meta.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        return ""
    pending = "unchanged_summary_needs_review"
    if (not meta.get("summary_model") or not meta.get("summary_at")
            or meta.get("summary_original_sha256") != source_sha
            or meta.get("pdf", {}).get("source_sha256") != source_sha
            or {a["sha256"] for a in doc["assets"] if a["role"] == "original"} != {source_sha}
            or meta.get("summary_value_sha256") != hashlib.sha256(summary.encode()).hexdigest()
            or intake.effective_policy(doc)["ai_use"] != "allowed"):
        return pending
    source_snapshot.capture(store.blob_path(source_sha), expected_sha=source_sha, file_kind=".pdf")
    prompt = summary_prompt(doc, _front(documents.document_text(ref), 9000), _headings(ref))
    if meta.get("summary_input_sha256") != hashlib.sha256(prompt.encode()).hexdigest():
        return pending
    return "unchanged_summary_current"


def _summary_material(conn, source, front_chars):
    receipt = source.asset
    ref = f"{receipt.shard}:{receipt.doc_id}"
    doc = documents.get_document(ref, _conn=conn)
    if (intake.effective_policy(doc)["ai_use"] != "allowed"
            or not access_gate.allowed(doc, "local")):
        raise store.KnowledgeError("現在の資料の規則では要約を作れません")
    if source.missing_only:
        if doc["meta"].get("summary"):
            raise store.KnowledgeError("要約は既に登録されています")
        # The restored/admitted snapshot must match the actual stored original;
        # matching a database digest or a legacy row alone is not sufficient.
        source_snapshot.capture(store.blob_path(receipt.source_sha), expected_sha=receipt.source_sha, file_kind=".pdf")
    row = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (receipt.doc_id,)).fetchone()
    text = documents._body_text(row, () if row is not None and row[0].strip() else documents._chunks_in(conn, receipt.doc_id))
    if hashlib.sha256(text.encode()).hexdigest() != source.body_sha:
        raise store.KnowledgeError("文書の本文が取り込み時と一致しません")
    rows = conn.execute(
        "SELECT role, sha256 FROM document_assets WHERE doc_id=? AND role IN ('original','layout') ORDER BY role",
        (receipt.doc_id,)).fetchall()
    expected = ([("layout", source.layout_sha)] if source.layout_sha is not None else []) + [("original", receipt.source_sha)]
    if [tuple(row) for row in rows] != expected:
        raise store.KnowledgeError("文書の原本・配置が取り込み時と一致しません")
    headings = []
    if source.layout_sha is not None:
        # Read the exact content-addressed bytes, never a second document-id lookup.
        from app.knowledge import docview
        raw = store.blob_path(source.layout_sha).read_bytes()
        if hashlib.sha256(raw).hexdigest() != source.layout_sha:
            raise store.KnowledgeError("配置ファイルが取り込み時と一致しません")
        headings = _layout_headings(docview.expand(json.loads(raw)))
    return summary_prompt(doc, _front(text, front_chars), headings), doc["meta"]


def _receipt_prompt(receipt, front_chars):
    # A short read using the same admission/identity transaction, released before inference.
    with store.asset_publication(receipt.asset) as conn:
        prompt, _ = _summary_material(conn, receipt, front_chars)
        return prompt


def _publish_receipt_summary(receipt, expected_prompt, front_chars, patch):
    # A changed body/layout or incarnation cannot receive an old summary.
    # The receipt check and meta update share the write transaction.
    with store.asset_publication(receipt.asset) as conn:
        current_prompt, meta = _summary_material(conn, receipt, front_chars)
        if current_prompt != expected_prompt:
            raise store.KnowledgeError("文書の要約の材料が変わりました")
        if receipt.missing_only:
            # A retry fills the missing summary, not independently retained
            # translation/scope fields. Return the values actually committed.
            patch = {**patch, **{key: meta[key] for key in ("scope", "title_ja") if meta.get(key)}}
        meta.update(patch)
        conn.execute("UPDATE documents SET meta=? WHERE id=?",
                     (json.dumps(meta, ensure_ascii=False), receipt.asset.doc_id))
        return patch


def _front(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text or "")
    return text[:limit]


def _headings(ref: str) -> list[str]:
    from app.knowledge import docview

    loaded = docview.load_layout(ref)
    if not loaded:
        return []
    return _layout_headings(loaded[0])


def _layout_headings(layout: dict) -> list[str]:
    out = []
    for page in layout.get("pages", []):
        for block in page.get("blocks", []):
            if block.get("t") == "heading" and block.get("text"):
                out.append(str(block["text"])[:100])
    return out


def merge_meta(ref: str, patch: dict) -> None:
    """文書の meta に項目を足す（既存の項目は残す）。"""
    shard, doc_id = documents.parse_ref(ref)
    conn = store.connect(shard)
    try:
        row = conn.execute("SELECT meta FROM documents WHERE id=?", (doc_id,)).fetchone()
        meta = json.loads((row["meta"] if row else "") or "{}")
        meta.update(patch)
        conn.execute("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), doc_id))
        conn.commit()
    finally:
        conn.close()
