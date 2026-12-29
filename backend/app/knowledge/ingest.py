"""文書の取り込み（PDF・テキスト）。分割・埋め込み・原本と図の保存・図表の説明を 1 か所にまとめる。

- 一般・特許はページ（テキストは段落）単位、規格は条項単位（「4.2.1 見出し」「附属書 A」）で分割する。
- 埋め込みなどの AI 処理は入口の方針（intake.Admission.embed_allowed）に従うときだけ（ここでは区分・AI 利用を判定しない）。
  埋め込みが使えない（モデル停止など）ときは全文検索だけで続け、結果に書く。
"""
from __future__ import annotations

import asyncio
import bisect
import hashlib
import os
import io
import json
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path
from dataclasses import dataclass

from app.config import data_dir

from app.knowledge import docextract, docview, intake, pdf_ingest, pdf_tables, stages, store, source_snapshot
from app.knowledge.reader import classify as reader_classify, core as reader_core, giveup as reader_giveup, exclusive as reader_exclusive, graph as reader_graph, profiles as reader_profiles, tiers as reader_tiers

logger = logging.getLogger("control_deck.knowledge.ingest")

@dataclass(frozen=True)
class SummarySource:
    """Internal derivation witness: exact body and layout from this ingestion."""
    asset: store.AssetIncarnation
    body_sha: str
    layout_sha: str | None
    missing_only: bool = False


CLAUSE_HEAD = re.compile(
    r"^[ \t]*((?:\d{1,2}(?:\.\d{1,2}){0,4})|(?:附属書|Annex)\s*[A-ZＡ-Ｚ](?:\.\d{1,2})*)[ \t　]+(\S[^\n]{0,70})$", re.M)
MAX_CLAUSE_CHARS = 2400
PAGE_MARK = re.compile(r"〔p\.(\d+)〕\n")


def clause_chunks(text: str) -> list[store.NewChunk]:
    """規格の本文を条項見出しで分ける。長い条項は段落で分け、同じ条項番号を持たせる。"""
    marks = [(m.start(), int(m.group(1))) for m in PAGE_MARK.finditer(text)]
    starts = [m[0] for m in marks]

    def page_at(offset: int) -> int | None:
        i = bisect.bisect_right(starts, offset) - 1
        return marks[i][1] if i >= 0 else None

    heads = [m for m in CLAUSE_HEAD.finditer(text) if not re.fullmatch(r"(19|20)\d{2}", m.group(1))]
    pieces: list[tuple[int, str, str, str]] = []
    if not heads:
        return paragraph_chunks(text)
    if heads[0].start() > 0 and text[: heads[0].start()].strip():
        pieces.append((0, "", "前付け", text[: heads[0].start()]))
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        pieces.append((m.start(), m.group(1).replace("Annex", "附属書"), m.group(2).strip(), text[m.start():end]))
    out = []
    for offset, clause, heading, body in pieces:
        body = PAGE_MARK.sub("", body).strip()
        if not body:
            continue
        locator = {"clause": clause, "heading": heading, "page": page_at(offset)}
        parts = [body] if len(body) <= MAX_CLAUSE_CHARS else _split_paragraphs(body, MAX_CLAUSE_CHARS)
        out += [store.NewChunk(text=p if j == 0 else f"{clause} {heading}（続き）\n{p}", locator=dict(locator))
                for j, p in enumerate(parts)]
    return out


def _split_paragraphs(text: str, size: int) -> list[str]:
    out, buf = [], ""
    for para in re.split(r"\n\s*\n", text):
        if len(buf) + len(para) > size and buf:
            out.append(buf.strip())
            buf = ""
        while len(para) > size:
            out.append(para[:size])
            para = para[size - 200:]
        buf += para + "\n\n"
    if buf.strip():
        out.append(buf.strip())
    return out


def paragraph_chunks(text: str, size: int = 1200) -> list[store.NewChunk]:
    """ページの印（〔p.N〕）があればページを locator に持たせて段落で分ける。"""
    out = []
    segments = PAGE_MARK.split(text)
    if len(segments) == 1:
        return [store.NewChunk(text=p) for p in _split_paragraphs(text, size) if p.strip()]
    # split の結果: [前, page, 本文, page, 本文, ...]
    for i in range(1, len(segments), 2):
        page = int(segments[i])
        for part in _split_paragraphs(segments[i + 1], size):
            if part.strip():
                out.append(store.NewChunk(text=part, locator={"page": page}))
    return out


def _split_params(clauses: bool) -> dict:
    return {"max_chars": MAX_CLAUSE_CHARS} if clauses else {"size": 1200}


async def _embed(chunks: list[store.NewChunk], collection: str) -> tuple[str, bool]:
    from app.workflows import rag

    cfg = await asyncio.to_thread(rag.get_config, collection)
    try:
        vectors = await rag._embed_batched([c.text for c in chunks], cfg, "")
    except store.KnowledgeError:
        raise
    except Exception as exc:  # noqa: BLE001 - 埋め込みが止まっていても全文検索で使える
        logger.warning("埋め込みを使えないため全文検索だけで登録します: %s", exc)
        return cfg["embed_model"], False
    for chunk, vec in zip(chunks, vectors):
        chunk.vector = vec
    return cfg["embed_model"], True


# 取り込み Job の段（画面と Job の progress が使う。文字→配置→表→グラフ→索引）
PROGRESS_STAGES = ("text", "layout", "tables", "graphs", "index")


def _progress(job, message: str, done: int, total: int, *, stage: str | None = None,
              page: int | None = None, pages: int | None = None) -> None:
    """stage は PROGRESS_STAGES のどれか。page/pages は読み・取り出しが済んだページ数と全体。"""
    if job is None:
        return
    detail: dict = {}
    if stage:
        detail.update(stage=stage, stage_index=PROGRESS_STAGES.index(stage) + 1, stage_count=len(PROGRESS_STAGES))
    if page is not None and pages:
        detail.update(page=page, pages=pages)
    job.set_progress(message, done, total, **detail)


async def ingest_pdf(collection: str, path: Path, *, title: str = "", sensitivity: str | None = None,
                     ai_use: str | None = None, clauses: bool = False, describe_figures: bool = True,
                     license_input=None, admission: intake.Admission | None = None, meta: dict | None = None,
                     kind: str = "document", allow_public: bool = False,
                     ext_id: str | None = None, identifiers: list | None = None, job=None, force: bool = False,
                     layout: bool = True, vlm_tables: bool | None = None, profile: str | None = None,
                     quality: str | None = None, source: str = "", url: str = "", expected_source_sha: str = "", legacy_url_identities: tuple[str, ...] = (), rebuild_source=None, processing_scope=None, receipt_sink=None) -> dict:
    """quality: 取り込み品質の段（fast・standard・high・max。reader/tiers.py）。None なら設定の既定。source・url: 原本を取った所（出典）。"""
    tier = reader_tiers.resolve(quality)
    vlm_counter = pdf_ingest.start_vlm_counter()
    # 書き込みの判定は入口（intake）だけ。本文の保存・AI 利用はその結果に従う
    if processing_scope is not None:
        await asyncio.to_thread(intake.verify_processing_scope, processing_scope, job=job)
    admission = admission or await asyncio.to_thread(
        lambda: intake.admit_for_assets(collection, license_input, kind=kind, sensitivity=sensitivity, ai_use=ai_use,
                             allow_public=allow_public, job=job))
    if admission.collection != collection:
        raise store.KnowledgeError("取り込み先の資料集が変わりました")
    def stage_check():
        if processing_scope is not None:
            intake.verify_processing_scope(processing_scope, job=job)
        intake.verify_asset_stage(admission, job=job)
        if rebuild_source is not None:
            store.verify_rebuild_source(collection, rebuild_source)
    await asyncio.to_thread(stage_check)
    store_fulltext = admission.store_fulltext
    _progress(job, "PDF を読んでいます", 0, 5, stage="text")
    path = await asyncio.to_thread(source_snapshot.capture, path, expected_sha=expected_source_sha, file_kind=".pdf")
    data = path.data
    sha = path.sha256
    ckpt_parent = data_dir() / "tmp" / "pdf-ingest"
    ckpt_parent.mkdir(parents=True, exist_ok=True)
    # Legacy hash-only checkpoints may predate immutable capture or mix actors.
    # Keep new temporary chunks invocation-local; cleanup even on interruption.
    with tempfile.TemporaryDirectory(prefix=sha[:24] + "-", dir=ckpt_parent) as temporary:
        ckpt = Path(temporary)
        stage_meta: dict = {}
        t_text = time.monotonic()
        extracted = await pdf_ingest.extract(
            path, checkpoint_dir=ckpt if store_fulltext else None, images=store_fulltext, stage_check=stage_check,
            on_chunk=lambda done, total: _progress(job, f"PDF を読んでいます（{done}/{total} ページ）", 0, 5,
                                               stage="text", page=done, pages=total))
        await asyncio.to_thread(stage_check)
        if extracted.sha256 != sha:
            raise store.KnowledgeError("原本が取り込み時の文書と一致しません")
        for notice in extracted.notices:
            logger.warning("%s: %s", path.name, notice)
        ref = await asyncio.to_thread(store.require_collection, collection)
        prof = reader_profiles.profile_for(ref.kind, clauses=clauses, explicit=profile)
        reader_core.record(stage_meta, reader_core.StageRecord("text", reader_core.STAGE_VERSIONS["text"], seconds=time.monotonic() - t_text,
                                                               warnings=list(extracted.notices),
                                                               detail={"pages": extracted.page_count, "ocr_pages": sum(1 for p in extracted.pages if p.method == "ocr")}), prof.name)
        figures: list[tuple[int, bytes]] = []
        described: dict[int, str] = {}
        if store_fulltext:
            _progress(job, "図・表のページを画像にしています", 1, 5, stage="layout")
            for page in extracted.figure_pages:
                await asyncio.to_thread(stage_check)
                png = await pdf_ingest.render_page(path, page)
                if png:
                    figures.append((page, png))
            if describe_figures and admission.embed_allowed and tier.vlm_scope != "none":
                for i, (page, png) in enumerate(figures):
                    await asyncio.to_thread(stage_check)
                    _progress(job, f"図表を読み取っています（{i + 1}/{len(figures)}）", 2, 5, stage="graphs")
                    with pdf_ingest.processing_guard(stage_check):
                        text = await pdf_ingest.describe_page(png, job)
                    if text:
                        described[page] = text
        layout_result, figure_shas = None, {}
        if vlm_tables is None:
            vlm_tables = os.environ.get("CONTROL_DECK_PDF_VLM_TABLES", "1") != "0"
        use_vlm = bool(vlm_tables and tier.vlm_scope != "none" and pdf_tables.vlm_permitted(admission, meta))
        if store_fulltext and layout:
            _progress(job, "文章・表・図の位置を取り出しています", 2, 5, stage="layout", page=0, pages=extracted.page_count)
            t_layout = time.monotonic()
            await asyncio.to_thread(stage_check)
            with pdf_ingest.processing_guard(stage_check):
                layout_result, figure_shas = await _extract_layout(path, ref.shard, extracted, ckpt, use_vlm, job, tier=tier, store_fulltext=store_fulltext, stage_check=stage_check)
            await asyncio.to_thread(stage_check)
            _record_layout(stage_meta, layout_result, time.monotonic() - t_layout)
            stage_meta.setdefault("reader", {"stages": {}})["quality"] = tier.name
            stage_meta["reader"]["vlm_calls"] = vlm_counter["n"]
        body = extracted.text if store_fulltext else ""
        fields: dict = {}
        if store_fulltext and body and prof.fields is not None:
            t_prof = time.monotonic()
            await asyncio.to_thread(stage_check)
            fields = await prof.fields(path, body, extracted)
            reader_core.record(stage_meta, reader_core.StageRecord("profile", reader_core.STAGE_VERSIONS["profile"], seconds=time.monotonic() - t_prof), prof.name)
        if not title and fields.get("title"):
            title = fields["title"]
        if not title and body:
            # 公報なら「番号 発明の名称」を題名にする（ファイル名より分かりやすい）
            from app.knowledge import biblio

            head = biblio.head_identifiers(body)
            name = biblio.invention_title(body)
            title = " ".join(x for x in ((head[0].raw if head else ""), name) if x)
        if store_fulltext:
            chunks = reader_profiles.chunks(prof, body, toc=fields.get("toc"), page_count=extracted.page_count)
            reader_core.record(stage_meta, reader_core.StageRecord("chunks", reader_core.STAGE_VERSIONS["chunks"], detail={"n": len(chunks), "chunker": prof.chunker}), prof.name)
            for page, text in described.items():
                chunks.append(store.NewChunk(text=f"（p.{page} の図表の説明・モデルの推論で未確認）\n{text}",
                                             locator={"page": page, "kind": "figure", "basis": "model_inference"}))
            if layout_result is not None:
                # 表（行列を Markdown で）と図の説明（グラフの軸の文字つき）も検索に出す。locator に表・図の id と座標
                chunks += [store.NewChunk(text=x["text"], locator=x["locator"]) for x in docextract.search_passages(layout_result.layout)]
        else:
            chunks = [store.NewChunk(text=title or path.name, locator={"kind": "metadata"})]
        meta = dict(meta or {})
        if fields:
            meta.update(fields.get("meta") or {})
            name = fields.get("title_add") or ""
            if name and name not in title:
                title = f"{title} {name}".strip()
        meta.update({"reader": stage_meta.get("reader")} if stage_meta.get("reader") else {})
        model, embedded = "", False
        if admission.embed_allowed:
            await asyncio.to_thread(stage_check)
            _progress(job, "埋め込みを作っています", 3, 5, stage="index")
            with pdf_ingest.processing_guard(stage_check):
                model, embedded = await _embed(chunks, collection)
        _progress(job, "保存しています", 4, 5, stage="index")
        info = {"page_count": extracted.page_count, "ocr_pages": [p.number for p in extracted.pages if p.method == "ocr"],
                "figure_pages": [p for p, _ in figures], "figures_described": sorted(described),
                "embedded": embedded, "source_sha256": extracted.sha256, "fulltext_stored": store_fulltext,
                "layout": layout_result.stats if layout_result is not None else None,
                "chunks": extracted.chunks, "notices": extracted.notices}
        result, receipt = await asyncio.to_thread(
            intake.write_for_assets, admission, chunks, job=job, source=source or path.name, url=url, title=title or path.stem,
            ext_id=ext_id or f"pdf:{extracted.sha256}", sha256=extracted.sha256, body=body or None,
            meta={**meta, "pdf": info}, model=model, identifiers=identifiers, force=force, legacy_url_identities=legacy_url_identities, _rebuild_source=rebuild_source,
            stages=stages.describe("pdf", prof.chunker, **_split_params(clauses)),
            _unchanged_summary_receipt=bool(receipt_sink is not None and processing_scope is not None and job is not None
                                            and job.kind == "patents.fetch" and collection == "standards"))
        if result.get("unchanged"):
            if store_fulltext and receipt_sink is not None and receipt is not None:
                from app.knowledge import documents
                material = documents._body_text((body or "",), (
                    {"text": c.text, "parent": c.parent, "locator": c.locator or {}} for c in chunks))
                layout_bytes = (json.dumps(docview.compact(layout_result.layout), ensure_ascii=False,
                                           separators=(",", ":")).encode() if layout_result is not None else None)
                receipt_sink(SummarySource(receipt, hashlib.sha256(material.encode()).hexdigest(),
                                           hashlib.sha256(layout_bytes).hexdigest() if layout_bytes is not None else None,
                                           missing_only=True))
            if store_fulltext:
                shutil.rmtree(ckpt, ignore_errors=True)
            _progress(job, "同じ PDF が登録済みです", 5, 5)
            return {**result, "pdf": info}
        layout_sha = None
        if store_fulltext:
            receipt = _require_asset_source(receipt, sha)
            await asyncio.to_thread(_save_assets, receipt, data, extracted, figures, described)
            if layout_result is not None:
                saved_layout = await asyncio.to_thread(docview.save_layout, receipt.shard, receipt.doc_id, layout_result, figure_shas,
                                                       receipt=receipt)
                layout_sha = saved_layout["layout_sha"]
        if store_fulltext:
            shutil.rmtree(ckpt, ignore_errors=True)
        if store_fulltext and receipt_sink is not None:
            from app.knowledge import documents
            material = documents._body_text((body or "",), (
                {"text": c.text, "parent": c.parent, "locator": c.locator or {}} for c in chunks))
            receipt_sink(SummarySource(receipt, hashlib.sha256(material.encode()).hexdigest(), layout_sha))
            # Internal handoff only; never serialize receipts in API output.
        _progress(job, "完了", 5, 5)
        return {**result, "pdf": info}


def _chunk_json(directory: Path, name: str, payload: dict | None = None):
    file = directory / name
    if payload is None:
        try:
            return json.loads(file.read_text("utf-8")) if file.exists() else None
        except (OSError, ValueError):
            return None
    directory.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    tmp.replace(file)
    return None


async def _extract_layout(path: Path, shard: str, extracted, ckpt: Path, use_vlm: bool, job=None, *, tier=None, store_fulltext: bool = True, stage_check=None):
    """文章・表・図の構造の取り出し。塊（pdf_ingest.CHUNK_PAGES ページ）ごとに取り出し、図は塊ごとに blob へ置いて
    メモリに溜めない。塊ごとの結果は ckpt に書き、止まっても済んだ塊から再開できる。
    use_vlm: 読めない表を画像→VLM で読み直す（AI 利用が allowed の文書だけ。呼ぶ側が判定済み）。
    部品が無い・失敗したときは従来の取り込みだけで続ける（落とさない）。戻り値は (Result | None, 図 id -> blob sha256)。"""
    check = stage_check or (lambda: None)
    def put_checked(data):
        check()
        return store.put_blob(shard, data, "image/webp", role="figure")
    await asyncio.to_thread(check)
    if not docextract.available():
        logger.warning("pypdfium2・pdfplumber・Pillow が無いため、表・図の構造の取り出しを飛ばします")
        return None, {}
    tier = tier or reader_tiers.resolve(None)
    texts = {p.number: p.text for p in extracted.pages}
    ranges = pdf_ingest.chunk_ranges(extracted.page_count)
    pages: list[dict] = []
    shas: dict[str, str] = {}
    fig_bytes, tables = 0, 0
    graphs_total: dict = {}
    vlm = {"asked": 0, "tables": 0, "pages": [], "cells": 0, "unconfirmed": 0, "model": "", "skipped": 0, "unavailable": False,
           "same": 0, "figure": 0, "scan_pages": 0, "warnings": 0, "rules": pdf_tables.RULES_VERSION, "vlm": use_vlm, "grid": 0,
           "compared": 0, "confirmed": 0, "disagree": 0, "giveup": 0, "quality": tier.name, "giveup_images": {"tables": 0, "graphs": 0, "reasons": {}}, "full": {}}
    env_budget = os.environ.get("CONTROL_DECK_PDF_VLM_MAX_TABLES")
    budget = int(env_budget) if env_budget else (tier.budget if tier.name != "standard" else pdf_tables.DEFAULT_BUDGET)
    try:
        for index, (first, last) in enumerate(ranges, 1):
            await asyncio.to_thread(check)
            _progress(job, f"表・図を取り出しています（塊 {index}/{len(ranges)}・p.{first}-{last}）", 2, 5,
                      stage="layout", page=first - 1, pages=extracted.page_count)
            await asyncio.to_thread(check)
            saved = await asyncio.to_thread(_chunk_json, ckpt, f"layout-{first:06d}-{last:06d}.json")
            if saved is None:
                result = await asyncio.to_thread(docextract.extract, path, first=first, last=last,
                                                 table_base=tables, finalize=False)
                chunk_shas, chunk_bytes = {}, 0
                for fid, data in result.figures.items():
                    chunk_shas[fid] = await asyncio.to_thread(put_checked, data)
                    chunk_bytes += len(data)
                stat = {"asked": 0, "tables": 0, "pages": [], "cells": 0, "unconfirmed": 0, "model": "", "skipped": 0,
                        "unavailable": False}
                left = budget - vlm["asked"]
                # グラフ: 文字層の図の見出し＋配置の両方で探し、較正＋ベクター／画素で数値化（VLM は軸・曲線の意味だけ。予算は表と合算）
                _progress(job, f"グラフを数値化しています（p.{first}-{last}）", 2, 5, stage="graphs",
                          page=first - 1, pages=extracted.page_count)
                await asyncio.to_thread(check)
                gstat = await reader_graph.refine_graphs(path, result.layout["pages"], texts, vlm_ok=use_vlm,
                                                         budget=max(left, 0) if use_vlm else 0, job=job,
                                                         votes=tier.graph_votes)
                # 分類（前段）: グラフの枠・図の中の罫線を表と取り違えていないか。表でないと分かったものは表の方法を使わない（VLM なし）
                cstat = reader_classify.classify_tables(result.layout["pages"])
                # 表: 方法（layout・text_grid・vlm）を点数で選ぶ。VLM は渡してよい文書で、他の方法が基準に届かないときだけ（読んだ VLM の分類も残る）
                _progress(job, f"表を確かめています（p.{first}-{last}）", 2, 5, stage="tables",
                          page=first - 1, pages=extracted.page_count)
                await asyncio.to_thread(check)
                stat = await pdf_tables.refine_pages(path, result.layout["pages"], texts, budget=max(left - gstat["asked"], 0), job=job, vlm_ok=use_vlm, tier=tier,
                                                 concurrency=reader_exclusive.concurrency())
                stat["asked"] += gstat["asked"]
                if tier.full_page and use_vlm:
                    # 最高: ページ全体も VLM で読み、機械が落とした表・グラフを拾い、文字層との欠落率を出す（reader/tiers.py）
                    await asyncio.to_thread(check)
                    fstat = await reader_tiers.full_page_pass(path, result.layout["pages"], texts, budget=max(left - stat["asked"], 0), job=job)
                    stat["asked"] += fstat["asked"]
                    stat["full"] = fstat
                # 断念した図表（どの方法も届かない・VLM を使えない）は枠の画像で残す。本文を保存できない文書は画像も置かない
                await asyncio.to_thread(check)
                kept = await reader_giveup.keep_images(path, result.layout["pages"], gstat.get("giveups") or [],
                                                       put_checked, store_fulltext, stage_check=check)
                chunk_shas.update(kept["images"])
                stat["giveup_images"] = {k: kept[k] for k in ("tables", "graphs", "reasons")}
                stat["graph"] = gstat
                stat["classified"] = cstat
                saved = {"pages": result.layout["pages"], "shas": chunk_shas, "bytes": chunk_bytes,
                         "tables": result.stats["tables"], "vlm": stat}
                await asyncio.to_thread(check)
                await asyncio.to_thread(_chunk_json, ckpt, f"layout-{first:06d}-{last:06d}.json", saved)
            pages += saved["pages"]
            _progress(job, f"表・図を取り出しました（p.{last}/{extracted.page_count}）", 2, 5, stage="tables",
                      page=last, pages=extracted.page_count)
            shas.update(saved["shas"])
            fig_bytes += saved["bytes"]
            tables += saved["tables"]
            for k in ("asked", "tables", "cells", "unconfirmed", "skipped", "same", "figure", "scan_pages", "warnings", "grid",
                      "compared", "confirmed", "disagree", "giveup"):
                vlm[k] += saved["vlm"].get(k, 0)
            gi = saved["vlm"].get("giveup_images") or {}
            for k in ("tables", "graphs"):
                vlm["giveup_images"][k] += gi.get(k, 0)
            for reason, cnt in (gi.get("reasons") or {}).items():
                vlm["giveup_images"]["reasons"][reason] = vlm["giveup_images"]["reasons"].get(reason, 0) + cnt
            if saved["vlm"].get("full"):
                reader_tiers.merge_counts(vlm["full"], saved["vlm"]["full"])
            vlm["pages"] += saved["vlm"].get("pages", [])
            gs = saved["vlm"].get("graph") or {}
            for k in ("found", "graphs", "curves", "points", "unconfirmed", "seconds"):
                graphs_total[k] = graphs_total.get(k, 0) + gs.get(k, 0)
            graphs_total["model"] = gs.get("model") or graphs_total.get("model", "")
            for mname, cnt in (gs.get("methods") or {}).items():
                graphs_total.setdefault("methods", {})[mname] = graphs_total.get("methods", {}).get(mname, 0) + cnt
            vlm["model"] = saved["vlm"].get("model") or vlm["model"]
            vlm["unavailable"] = vlm["unavailable"] or saved["vlm"].get("unavailable", False)
        layout_doc = docextract.finalize_layout(pages, extracted.page_count)
    except store.KnowledgeError:
        raise
    except Exception as exc:  # noqa: BLE001 - 構造が取れなくても文章の取り込みは成功させる
        logger.warning("構造の取り出しに失敗しました（文章だけで登録します）: %s", exc)
        return None, {}
    stats = docextract._stats(layout_doc, {})
    stats["figure_bytes"] = fig_bytes
    stats["graphs"] = graphs_total
    stats["vlm_tables"] = vlm
    if use_vlm and vlm["skipped"]:
        logger.warning("VLM で読み直す表が上限（%d）を超えたため %d 件は元の抽出のままです", budget, vlm["skipped"])
    return docextract.Result(layout=layout_doc, figures={}, stats=stats), shas


_patent_biblio = reader_profiles.patent_biblio      # 古い入口（patents/analytics が使う）。中身は reader/profiles.py


def _record_layout(stage_meta: dict, layout_result, seconds: float) -> None:
    """配置・表・グラフの段の記録（版・モデル・時間・警告）を meta["reader"] に。"""
    stats = (layout_result.stats if layout_result is not None else None) or {}
    vt = stats.get("vlm_tables") or {}
    reader_core.record(stage_meta, reader_core.StageRecord("layout", reader_core.STAGE_VERSIONS["layout"], seconds=seconds,
                                                           detail={"blocks": stats.get("blocks"), "figure_kinds": stats.get("figure_kinds"), "includes": "tables+graphs"}
                                                           if layout_result is not None else {}))
    if layout_result is None:
        return
    reader_core.record(stage_meta, reader_core.StageRecord(
        "tables", reader_core.STAGE_VERSIONS["tables"], model=vt.get("model", ""), warnings=(["vlm_unavailable"] if vt.get("unavailable") else []),
        detail={k: vt.get(k) for k in ("asked", "tables", "grid", "same", "unconfirmed", "skipped", "compared", "confirmed", "disagree", "giveup", "quality", "giveup_images", "full")} if vt else {"vlm": False}))
    gs = stats.get("graphs") or {}
    reader_core.record(stage_meta, reader_core.StageRecord(
        "graphs", reader_core.STAGE_VERSIONS["graphs"], model=gs.get("model", ""), seconds=gs.get("seconds", 0.0),
        detail={k: gs.get(k) for k in ("found", "graphs", "curves", "points", "unconfirmed", "methods")}))


def _light_image(png: bytes) -> tuple[bytes, str]:
    """図・ページの画像は WebP にして保存する（見た目を保ったまま小さく）。変換できなければ元のまま。"""
    if docextract.available():
        try:
            from PIL import Image

            webp = docextract.to_webp(Image.open(io.BytesIO(png)))
            if len(webp) < len(png):
                return webp, "image/webp"
        except Exception as exc:  # noqa: BLE001
            logger.debug("WebP にできませんでした: %s", exc)
    return png, "image/png"


def _require_asset_source(receipt: store.AssetIncarnation | None, source_sha: str) -> store.AssetIncarnation:
    if receipt is None or receipt.source_sha != source_sha:
        raise store.KnowledgeError("原本が取り込み時の文書と一致しません")
    return receipt


def _save_assets(receipt: store.AssetIncarnation, data: bytes, extracted, figures, described) -> None:
    shard, doc_id = receipt.shard, receipt.doc_id
    with store.asset_publication(receipt):
        pass  # Preflight before placing source/figure blobs; final CAS still required.
    assets = [(store.put_blob(shard, data, "application/pdf", role="original"), "original", 0, {})]
    for page, png in figures:
        blob, mime = _light_image(png)
        assets.append((store.put_blob(shard, blob, mime, role="page"), "page", page, {"page": page}))
    for i, image in enumerate(extracted.images):
        blob, mime = _light_image(image["png"])
        assets.append((store.put_blob(shard, blob, mime, role="figure"), "figure", i,
                       {"page": image["page"], "source": "pdf_embedded"}))
    with store.asset_publication(receipt) as conn:
        conn.executemany("INSERT INTO document_assets(doc_id, sha256, role, ord, meta) VALUES(?,?,?,?,?)",
                         [(doc_id, sha, role, ord_, json.dumps(meta)) for sha, role, ord_, meta in assets])
        conn.executemany(
            "INSERT INTO annotations(doc_id, kind, basis, review_status, content, source_revision, created) "
            "VALUES(?,?,?,?,?,?,strftime('%s','now'))",
            [(doc_id, f"figure_description:p{page}", "model_inference", "unreviewed", text, extracted.sha256)
             for page, text in described.items()])


_CLASS_LINE = re.compile(r"^\s*([A-HＡ-Ｈ][0-9０-９]{2}[A-ZＡ-Ｚ](?:\s*[0-9０-９]{1,4}\s*/\s*[0-9０-９]{1,6})?|[0-9A-ZＡ-Ｚ][0-9A-Za-z./@-]{1,20})\s*[\t ]\s*(\S.*)$")


async def ingest_classification(collection: str, text: str, *, source: str = "") -> dict:
    """分類コード表（1 行 1 コード「コード<TAB>説明」）を取り込む。行ごとに断片にし、コードで探せるようにする。
    辞書は利用者が各サイトの利用条件に従って手で入手したもの（自動取得しない）。"""
    chunks = []
    for line in text.splitlines():
        m = _CLASS_LINE.match(line)
        if not m:
            continue
        code = re.sub(r"\s+", " ", m.group(1)).strip()
        chunks.append(store.NewChunk(text=f"{code}\t{m.group(2).strip()}", locator={"code": code}))
    if not chunks:
        raise store.KnowledgeError("分類コード表の行がありません（1 行 1 コード「コード<TAB>説明」）")
    admission = await asyncio.to_thread(intake.admit, collection)
    model = (await _embed(chunks, collection))[0] if admission.embed_allowed else ""
    return await asyncio.to_thread(intake.write, admission, chunks, source=source or "分類コード表",
                                   title=source or "分類コード表", body=text, model=model, identifiers=[])


async def ingest_text(collection: str, text: str, *, title: str = "", source: str = "", url: str = "",
                      clauses: bool = False, sensitivity: str | None = None, ai_use: str | None = None,
                      license_input=None, admission: intake.Admission | None = None, meta: dict | None = None,
                      kind: str = "document", allow_public: bool = False,
                      ext_id: str | None = None, identifiers: list | None = None, sha256: str = "", metadata_only: bool = False) -> dict:
    # 書き込みの判定は入口（intake）だけ。本文の保存・AI 利用・埋め込みはその結果に従う
    admission = admission or await asyncio.to_thread(
        lambda: intake.admit(collection, license_input, kind=kind, sensitivity=sensitivity, ai_use=ai_use,
                             allow_public=allow_public))
    store_fulltext = admission.store_fulltext and not metadata_only
    if store_fulltext:
        chunks = clause_chunks(text) if clauses else paragraph_chunks(text)
    else:
        chunks = [store.NewChunk(text=title or source, locator={"kind": "metadata"})]
    model = ""
    if admission.embed_allowed and store_fulltext:
        model, _ = await _embed(chunks, collection)
    return await asyncio.to_thread(
        intake.write, admission, chunks, source=source or title, title=title, url=url, ext_id=ext_id,
        sha256=sha256, body=text if store_fulltext else None, meta=meta, model=model, identifiers=identifiers,
        stages=stages.describe("text", "clause" if clauses else "paragraph", **_split_params(clauses)))


async def ingest_epub(collection: str, path: Path, *, title: str = "", admission: intake.Admission | None = None,
                      meta: dict | None = None, job=None, force: bool = False, expected_source_sha: str = "") -> dict:
    """EPUB を取り込む（標準ライブラリの zipfile＋HTML の文字抜き。reader/book.py）。章（spine の文書）ごとに断片を分け、章の題を locator に持つ。
    扱いは入口の方針（admission。既定は reader/register.py が本として渡す）に従う。図・表の VLM はなし（文字だけ）。"""
    from app.knowledge.reader import book

    admission = admission or await asyncio.to_thread(lambda: intake.admit_for_assets(collection, kind="book", job=job))
    if admission.collection != collection:
        raise store.KnowledgeError("取り込み先の資料集が変わりました")
    stage_check = lambda: intake.verify_asset_stage(admission, job=job)
    await asyncio.to_thread(stage_check)
    _progress(job, "EPUB を読んでいます", 0, 3)
    path = await asyncio.to_thread(source_snapshot.capture, path, expected_sha=expected_source_sha, file_kind=".epub")
    data = path.data
    sha = path.sha256
    t0 = time.monotonic()
    parsed = await asyncio.to_thread(book.read_epub, io.BytesIO(data))
    await asyncio.to_thread(stage_check)
    md = parsed["metadata"]
    store_fulltext = admission.store_fulltext
    chunks: list[store.NewChunk] = []
    body_parts: list[str] = []
    if store_fulltext:
        for i, ch in enumerate(parsed["chapters"], 1):
            body_parts.append(f"{ch['title']}\n{ch['text']}")
            for part in _split_paragraphs(ch["text"], 1200):
                if part.strip():
                    chunks.append(store.NewChunk(text=part, locator={"chapter": ch["title"], "chapter_no": i, "href": ch["href"]}))
    else:
        chunks = [store.NewChunk(text=title or md["title"] or path.name, locator={"kind": "metadata"})]
    if not chunks:
        raise store.KnowledgeError("EPUB から文字を取り出せませんでした")
    stage_meta: dict = {}
    reader_core.record(stage_meta, reader_core.StageRecord("text", reader_core.STAGE_VERSIONS["text"], seconds=time.monotonic() - t0,
                                                           detail={"chapters": len(parsed["chapters"])}), "book")
    fields = {"category": "book", "title": md["title"], "authors": md["authors"], "publisher": md["publisher"], "year": md["year"],
              "isbn": md["isbn"], "toc": [{"title": c["title"], "href": c["href"], "level": 1} for c in parsed["chapters"]], "_from": {"all": "epub_metadata"}}
    model, embedded = "", False
    if admission.embed_allowed:
        await asyncio.to_thread(stage_check)
        _progress(job, "埋め込みを作っています", 1, 3)
        with pdf_ingest.processing_guard(stage_check):
            model, embedded = await _embed(chunks, collection)
    _progress(job, "保存しています", 2, 3)
    result, receipt = await asyncio.to_thread(
        intake.write_for_assets, admission, chunks, job=job, source=path.name, title=title or md["title"] or path.stem, ext_id=f"epub:{sha}", sha256=sha,
        body="\n\n".join(body_parts) if store_fulltext else None, meta={**(meta or {}), "book": fields, "reader": stage_meta["reader"],
                                                                      "epub": {"chapters": len(parsed["chapters"]), "embedded": embedded}},
        model=model, force=force, stages=stages.describe("epub", "chapter", size=1200))
    if store_fulltext and not result.get("unchanged"):
        receipt = _require_asset_source(receipt, sha)

        def save() -> None:
            with store.asset_publication(receipt):
                pass
            blob = store.put_blob(receipt.shard, data, "application/epub+zip", role="original")
            with store.asset_publication(receipt) as conn:
                conn.execute("INSERT INTO document_assets(doc_id, sha256, role, ord, meta) VALUES(?,?,?,?,?)",
                             (receipt.doc_id, blob, "original", 0, "{}"))

        await asyncio.to_thread(save)
    _progress(job, "完了", 3, 3)
    return {**result, "epub": {"chapters": len(parsed["chapters"]), "title": md["title"]}}
