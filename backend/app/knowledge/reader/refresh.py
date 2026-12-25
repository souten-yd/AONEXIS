"""既存の文書の読み直し Job（table_refine の一般化。2026-12-02）。段（core.STAGE_VERSIONS）の版が古い文書だけを、原本から読み直す。
- 段を指定できる（既定は表とグラフ）。版が今と同じで VLM も使えた文書は飛ばす（冪等）。force で全部やり直す。
- 読み直しは PDF の取り込み直し（rebuild._reingest・入口 intake を通る）。扱い（VLM に渡すか）は入口の方針と pdf_tables.vlm_permitted が決める。
  渡せない文書（守る資料・購入した規格・local_only）も、include_local=True なら VLM を使わない方法（較正つきの数値化・文字の座標の表）で読み直す。
- サーバーの中（Job）でだけ動かす（GPU の割り当てが通る）。1 件ずつ・並列 1。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from app.knowledge import documents, pdf_tables, store
from app.knowledge.reader import blocks, core, tiers

logger = logging.getLogger("control_deck.knowledge.reader.refresh")
DEFAULT_STAGES = ("tables", "graphs")
# 画面から選べる段（PDF の読み直しが作り直す段。記録は ingest が付ける）。text・layout・chunks は機械だけ、tables・graphs は VLM を使いうる
ALL_STAGES = ("text", "layout", "chunks", "tables", "graphs")
VLM_STAGES = ("tables", "graphs")
STAGE_LABELS = {"text": "文字の読み取り", "layout": "配置", "chunks": "断片の分け方", "tables": "表", "graphs": "グラフ"}
VLM_SECONDS_PER_TABLE = 6.0     # 表 1 件の VLM の読みの目安（秒）。同時 N 本（tiers.vlm_concurrency）で割る。実測で更新する値


def _rows(shard: str) -> tuple[list[dict], list[int]]:
    """(段の記録がある PDF の行, それ以外の文書の番号)。読み直しの対象は PDF だけなので、PDF でない文書（ニュースの 20 万件など）の
    meta は Python へ持ってこない（2026-12-26。全部読んで解釈していて、画面を開くたびに数秒サーバーを占めた）。"""
    if not store.shard_path(shard).exists():
        return [], []
    conn = store.connect(shard)
    try:
        live = "FROM documents d JOIN collections c ON c.id=d.collection_id WHERE c.kind<>'trash'"
        rows = [dict(r) for r in conn.execute(
            f"SELECT d.id, d.ai_use, d.sensitivity, d.meta, c.name AS collection {live} "
            "AND CASE WHEN json_valid(d.meta) THEN json_type(d.meta, '$.pdf.layout') END IS NOT NULL ORDER BY d.id")]
        have = {r["id"] for r in rows}
        rest = [r[0] for r in conn.execute(f"SELECT d.id {live} ORDER BY d.id") if r[0] not in have]
    finally:
        conn.close()
    return rows, rest


def stale_for(meta: dict, stages: tuple[str, ...], permitted: bool, quality: str | None = None) -> list[str]:
    """読み直しが要る段。quality: 取り込み品質の段を上げて読み直すとき（文書の meta.reader.quality が今より低ければ表・グラフが古い扱い。
    下げる指定は読み直さない）。記録（meta.reader）が無い古い文書は、表は vlm_tables.rules から・他は未記録として古い扱い。"""
    layout = (meta.get("pdf") or {}).get("layout") or {}
    vt = layout.get("vlm_tables") or {}
    out = core.stale_stages(meta, stages)
    if "reader" not in meta and "tables" in stages and vt.get("rules") == pdf_tables.RULES_VERSION and not vt.get("unavailable") and "tables" in out:
        out.remove("tables")
    doc_tier = tiers.resolve(((meta.get("reader") or {}).get("quality")) or tiers.DEFAULT_NAME)       # 速い（画像モデルを使わない段）で読んだ文書は VLM が無いことを古いとしない
    if "tables" in stages and "tables" not in out:
        if (vt and vt.get("rules") != pdf_tables.RULES_VERSION) or vt.get("unavailable") or (permitted and vt.get("vlm") is False and doc_tier.vlm_scope != "none"):
            out.append("tables")          # VLM が使えなかった・読み取りのときは渡せなかった文書は済みにしない
    if quality and tiers.rank_of(((meta.get("reader") or {}).get("quality"))) < tiers.rank_of(quality):
        for st in ("tables", "graphs"):
            if st in stages and st not in out:
                out.append(st)            # 段を上げて読み直す
    return out


def classify(row: dict, shard: str, *, stages: tuple[str, ...] = DEFAULT_STAGES, force: bool = False, include_local: bool = True,
             quality: str | None = None) -> str:
    """not_pdf / blocked（VLM へ渡せず include_local でもない）/ done / todo。"""
    meta = json.loads(row["meta"] or "{}")
    if "pdf" not in meta or not (meta["pdf"] or {}).get("layout"):
        return "not_pdf"
    doc = {"shard": shard, "ai_use": row["ai_use"], "sensitivity": row["sensitivity"], "collection": row["collection"], "meta": meta}
    permitted = pdf_tables.vlm_permitted_doc(doc)
    if not permitted and not include_local:
        return "blocked"
    if not force and not stale_for(meta, stages, permitted, quality):
        return "done"
    return "todo"


def _all_rows() -> dict[str, tuple[list[dict], list[int]]]:
    return {shard: _rows(shard) for shard in store.SHARDS}


def targets(stages: tuple[str, ...] = DEFAULT_STAGES, force: bool = False, include_local: bool = True,
            quality: str | None = None, loaded: dict | None = None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"todo": [], "done": [], "blocked": [], "not_pdf": []}
    for shard, (rows, rest) in (loaded or _all_rows()).items():
        out["not_pdf"] += [f"{shard}:{i}" for i in rest]
        for row in rows:
            out[classify(row, shard, stages=stages, force=force, include_local=include_local, quality=quality)].append(f"{shard}:{row['id']}")
    return out


def plan(stages: tuple[str, ...] = DEFAULT_STAGES, force: bool = False, include_local: bool = True, quality: str | None = None,
         refs: list[str] | None = None) -> dict:
    """書かずに件数だけ。by_stage は段ごとの「古い文書の数」（PDF の文書だけ・refs があればその文書だけ）と、表・グラフの VLM の目安。"""
    loaded = _all_rows()                 # 件数と段ごとの数を、1 回の読みから作る
    out = {k: len(v) for k, v in targets(stages, force, include_local, quality, loaded).items()} | {"stages": list(stages), "versions": {s: core.STAGE_VERSIONS[s] for s in stages}}
    out["by_stage"] = stage_counts(include_local, refs, loaded)
    return out


def stage_counts(include_local: bool = True, refs: list[str] | None = None, loaded: dict | None = None) -> dict:
    """段ごとの {label, version, stale（古い文書の数）, docs（その段が古い文書の参照・refs 指定のときだけ）, vlm, vlm_tables（VLM で読み直す表の件数の見込み）, eta_seconds（目安）}。"""
    want = set(refs or [])
    counts = {st: {"label": STAGE_LABELS[st], "version": core.STAGE_VERSIONS[st], "stale": 0, "vlm": st in VLM_STAGES, "tables": 0, "pages": 0} for st in ALL_STAGES}
    docs: dict[str, list[str]] = {st: [] for st in ALL_STAGES}
    for shard, (rows, _) in (loaded or _all_rows()).items():
        for row in rows:
            ref = f"{shard}:{row['id']}"
            if want and ref not in want:
                continue
            if classify(row, shard, stages=ALL_STAGES, force=True, include_local=include_local) in ("not_pdf", "blocked"):
                continue
            meta = json.loads(row["meta"] or "{}")
            doc = {"shard": shard, "ai_use": row["ai_use"], "sensitivity": row["sensitivity"], "collection": row["collection"], "meta": meta}
            permitted = pdf_tables.vlm_permitted_doc(doc)
            tables = int(((meta.get("pdf") or {}).get("layout") or {}).get("tables") or 0)
            for st in ALL_STAGES:
                if st in stale_for(meta, (st,), permitted):
                    counts[st]["stale"] += 1
                    docs[st].append(ref)
                    if st in VLM_STAGES and permitted:
                        counts[st]["tables"] += tables if st == "tables" else 0
                        counts[st]["pages"] += int((meta.get("pdf") or {}).get("page_count") or 0)
    workers = max(1, tiers.vlm_concurrency())
    for st in VLM_STAGES:
        counts[st]["eta_seconds"] = int(round(counts[st]["tables"] * VLM_SECONDS_PER_TABLE / workers)) if st == "tables" else None
    if want:
        for st in ALL_STAGES:
            counts[st]["docs"] = docs[st]
    return counts


def _has_original(ref: str) -> bool:
    doc = documents.get_document(ref)
    return any(a["role"] == "original" and a.get("mime") == "application/pdf" for a in doc["assets"])


class _Prefixed:
    """取り込みの進み（段・ページ）をそのまま Job へ出しつつ、文書の何冊目かを頭に付ける。ほかの属性は Job のまま。"""

    def __init__(self, job, prefix: str) -> None:
        self._job, self._prefix = job, prefix

    def set_progress(self, status: str, completed=None, total=None, **detail) -> None:
        self._job.set_progress(f"{self._prefix}{status}", completed, total, **detail)

    def __getattr__(self, name):
        return getattr(self._job, name)


async def run_job(job, refs: list[str] | None = None, force: bool = False, stages: tuple[str, ...] | list[str] | None = None,
                  include_local: bool = True, quality: str | None = None) -> dict:
    """読み直しの Job 本体。refs 省略で対象の全部。指定された文書も入口の方針を必ず通る。"""
    from app.knowledge import rebuild

    stages = tuple(stages or DEFAULT_STAGES)
    bad = [s for s in stages if s not in core.STAGE_VERSIONS]
    if bad:
        raise ValueError(f"不明な段: {bad}")
    started = time.monotonic()
    # 表・グラフ（VLM を使いうる段）を選んでいないときは VLM を使わない（速い＝機械だけ）。選んだときだけ指定の品質（既定は標準）で VLM を使う
    run_quality = quality if any(s in VLM_STAGES for s in stages) else "fast"
    found = await asyncio.to_thread(targets, stages, force, include_local, quality)
    wanted = found["todo"] if not refs else list(refs)
    counts = {"done": 0, "skipped": 0, "blocked": 0, "no_original": 0, "failed": 0, "vlm_unavailable": 0, "not_applied": 0, "edits_restored": 0, "edits_unmatched": 0}
    errors: list[dict] = []
    moved: dict[str, str] = {}           # 読み直しで文書の参照が変わったもの（画面が新しい方を開き直す）
    total = len(wanted)
    for i, ref in enumerate(wanted):
        if getattr(job, "status", "") == "canceled":
            break
        job.set_progress(f"読み直しています（{i + 1}/{total}・{ref}）", i, total)
        if ref in found["blocked"] or (refs and ref not in found["todo"] and ref not in found["done"]):
            counts["blocked"] += 1          # 渡せない（include_local でない）・PDF でない
            continue
        if refs and ref in found["done"] and not force:
            counts["skipped"] += 1
            continue
        try:
            if not await asyncio.to_thread(_has_original, ref):
                counts["no_original"] += 1
                continue
            saved = await asyncio.to_thread(blocks.collect_edits, ref)     # 手の直し（採った版・印・履歴）を退避して、読み直し後へ引き継ぐ
            new_ref = await rebuild._reingest(ref, True, force=True, quality=run_quality, job=_Prefixed(job, f"（{i + 1}/{total}）"))     # VLM を渡せるかは入口の方針が決める
            if new_ref != ref:
                moved[ref] = new_ref
            kept = await blocks.restore_edits(new_ref, saved)
            counts["edits_restored"] += kept["restored"]
            counts["edits_unmatched"] += len(kept["unmatched"])
            doc = await asyncio.to_thread(documents.get_document, new_ref)
            vlm = ((doc["meta"].get("pdf") or {}).get("layout") or {}).get("vlm_tables") or {}
            if not vlm:
                counts["not_applied"] += 1
            else:
                counts["vlm_unavailable" if vlm.get("unavailable") else "done"] += 1
        except Exception as exc:  # noqa: BLE001 - 1 件の失敗で全体を止めない（次回は冪等に続きから）
            logger.warning("読み直しに失敗: %s: %s", ref, exc)
            counts["failed"] += 1
            errors.append({"ref": ref, "error": str(exc)[:200]})
    job.set_progress("完了", total, total)
    return {**counts, "total": total, "stages": list(stages), "versions": {s: core.STAGE_VERSIONS[s] for s in stages},
            "quality": tiers.resolve(run_quality).name, "seconds": round(time.monotonic() - started, 1), "errors": errors[:20], "moved": moved}
