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
import json
import logging
import re
import time
from pathlib import Path

from app.config import data_dir
from app.knowledge import documents, standards, store, source_snapshot, intake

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
    result = await standards.register(
        designation=doc.designation, title=doc.title, edition=doc.revision, status=doc.status,
        instrument="us_gov_public", pdf_path=path, distribution=doc.distribution, job=job, processing_scope=scope,
        extra_meta=schema_meta(doc), describe_figures=True,        # 公開規格は図の説明も（手元の VLM・2026-12-02 利用者「公開規格は VLM 有効にして」）
        note=f"{doc.publisher} の公開文書（{doc.source_url}）")
    ref = result["doc_ref"]
    t_ingest = time.monotonic() - t0
    out = {"designation": doc.designation, "ref": ref, "license": result["license"], "pages": pages,
           "fulltext_stored": result["fulltext_stored"], "ingest_s": round(t_ingest, 1)}
    if summarize and result["fulltext_stored"] and result["license"].get("ai_use") == "allowed":
        t1 = time.monotonic()
        try:
            out["summary"] = await summarize_document(ref, complete=complete, job=job)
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


async def summarize_document(ref: str, *, complete=None, job=None, front_chars: int = 9000) -> dict:
    """要約・適用範囲・題名の訳を作って meta に書く（summary・summary_model・summary_at・scope・title_ja）。
    complete は (prompt) → (answer, model) の async 関数（既定はローカルのモデル）。"""
    doc = await asyncio.to_thread(documents.get_document, ref)
    from app.knowledge import intake

    if intake.effective_policy(doc)["ai_use"] == "prohibited":
        raise RuntimeError("この文書は利用条件により AI に入力できません")
    text = await asyncio.to_thread(documents.document_text, ref)
    headings = await asyncio.to_thread(_headings, ref)
    prompt = summary_prompt(doc, _front(text, front_chars), headings)
    answer, model = await (complete(prompt) if complete else _complete_local(prompt, job))
    parsed = parse_summary(answer)
    patch = {"summary": parsed["summary"], "summary_model": model, "summary_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
             "scope": parsed["scope"], "title_ja": parsed["title_ja"]}
    await asyncio.to_thread(merge_meta, ref, patch)
    return patch


def _front(text: str, limit: int) -> str:
    text = re.sub(r"\n{3,}", "\n\n", text or "")
    return text[:limit]


def _headings(ref: str) -> list[str]:
    from app.knowledge import docview

    loaded = docview.load_layout(ref)
    if not loaded:
        return []
    layout = loaded[0]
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
