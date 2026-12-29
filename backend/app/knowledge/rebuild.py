"""ナレッジの作り直し（2026-11-21 利用者「RAG もデータの再構築が必要ではないか。今のデータは使い物になるか」）。

本番のデータを調べると次の問題があった（v0.102 で旧データを取り込んだまま）:
- 旧 RAG では AI の回答（「web回答: …」など）も原文と同じ扱いで入っていた → 推論（model_inference）に直す
- ResearchDataHub から移した公報は埋め込みが無く、書誌・ページ・図のページの画像も無い → 原本の PDF から新しい取り込みで作り直す
- 埋め込みが無い断片・別のモデルで作った断片 → いまのモデルで作り直す（次元の違うベクトルは検索に使われない）

既定は計画の表示だけ（書かない）。--apply で実行する。元の原本・旧ファイルは消さない。

  python -m app.knowledge.rebuild            # 何を直すかを表示
  python -m app.knowledge.rebuild --apply    # 直す（--no-vlm で図表の読み取りを省く）
  python -m app.knowledge.rebuild --changed-only [--apply]   # 段の版（stages.py）が変わった文書の、変わった段以降だけ

--changed-only（2026-11-30 取り込みの統廃合 段 2）: 文書ごとの段の記録（doc_stages）と今の版を比べ、読み・分割の版が古い PDF は
原本から取り込み直し、埋め込みのモデルが違うものは埋め込みだけ作り直す。方針の版が古い・原本の無い文書は manual に出す
（自動では直さない）。記録の無い古い文書は対象にしない。既定（--changed-only なし）の振る舞いは変わらない。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

import numpy as np

from app.knowledge import documents, intake, stages, store
from app.knowledge.migrate import ANSWER_TITLE


def _docs(shard: str) -> list[dict]:
    if not store.shard_path(shard).exists():
        return []
    conn = store.connect(shard)
    try:
        rows = conn.execute("SELECT d.id, d.title, d.basis, d.ai_use, d.sensitivity, d.meta, c.name AS collection, c.kind AS ckind "
                            "FROM documents d JOIN collections c ON c.id=d.collection_id").fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _stale_embeddings(conn, collection_id: int, model: str) -> set[int]:
    """今のモデルの埋め込みが欠けた断片を持つ文書。断片ごとに索引（model, chunk_id）だけを引き、ベクトルの本体は読まない。"""
    return {r[0] for r in conn.execute(
        "SELECT DISTINCT c.doc_id FROM chunks c LEFT JOIN vectors v INDEXED BY ix_vectors_model ON v.model=? AND v.chunk_id=c.id "
        "WHERE c.collection_id=? AND v.chunk_id IS NULL", (model, collection_id))}


def plan() -> dict:
    """何を直すか（書かない）。meta は、直す候補になった文書のものだけを読む（2026-12-26。前はニュースの 20 万件の meta を
    毎回解釈し、「作り直し」を開くたびに数秒サーバーを占めた）。"""
    from app.workflows import rag

    retag, reembed, reingest, describe = [], [], [], []
    for shard in store.SHARDS:
        if not store.shard_path(shard).exists():
            continue
        conn = store.connect(shard)
        try:
            def policy_open(doc_id: int) -> bool:
                r = conn.execute("SELECT d.id, d.title, d.basis, d.ai_use, d.sensitivity, d.meta, c.name AS collection, c.kind AS ckind "
                                 "FROM documents d JOIN collections c ON c.id=d.collection_id WHERE d.id=?", (doc_id,)).fetchone()
                return intake.effective_policy(dict(r))["ai_use"] != "prohibited"

            retag += [f"{shard}:{r[0]}" for r in conn.execute(
                "SELECT id, title FROM documents WHERE basis='source_fact' AND title LIKE '%回答%' ORDER BY id") if ANSWER_TITLE.match(r[1] or "")]
            for r in conn.execute("SELECT d.id, json_extract(d.meta, '$.pdf') FROM documents d "
                                  "WHERE json_valid(d.meta) AND json_type(d.meta, '$.pdf.figure_pages') IS NOT NULL ORDER BY d.id").fetchall():
                pdf = json.loads(r[1])
                if pdf.get("figure_pages") and not pdf.get("figures_described") and policy_open(r[0]):
                    describe.append(f"{shard}:{r[0]}")
            again = {r[0] for r in conn.execute(
                "SELECT DISTINCT d.id FROM document_assets a JOIN blobs b ON b.sha256=a.sha256 JOIN documents d ON d.id=a.doc_id "
                "JOIN collections c ON c.id=d.collection_id WHERE a.role='original' AND b.mime='application/pdf' "
                "AND c.kind IN ('patent', 'generic') AND (NOT json_valid(d.meta) OR json_type(d.meta, '$.pdf') IS NULL)")}
            reingest += [f"{shard}:{i}" for i in sorted(again)]
            stale: set[int] = set()
            for cid, name in conn.execute("SELECT id, name FROM collections").fetchall():
                stale |= _stale_embeddings(conn, cid, rag.get_config(name)["embed_model"])
            reembed += [f"{shard}:{i}" for i in sorted(stale - again) if policy_open(i)]
        finally:
            conn.close()
    return {"retag_ai_answers": retag, "reembed": reembed, "reingest_pdf": reingest, "describe_figures": describe}


def plan_changed() -> dict:
    """段の版が変わった文書の、変わった段以降だけの計画（stages.stale_stage）。記録の無い文書は対象外。"""
    from app.workflows import rag

    reingest, reembed, manual = [], [], []
    for shard in store.SHARDS:
        for d in _docs(shard):
            ref = f"{shard}:{d['id']}"
            d["shard"] = shard
            model = rag.get_config(d["collection"])["embed_model"]
            stage = stages.stale_stage(stages.get(shard, d["id"]), embed_model=model, policy_ver=intake.POLICY_VERSION)
            if stage is None:
                continue
            if stage == "embed":
                if intake.effective_policy(d)["ai_use"] != "prohibited":
                    reembed.append(ref)
                continue
            doc = documents.get_document(ref)
            has_pdf = any(a["role"] == "original" and a.get("mime") == "application/pdf" for a in doc["assets"])
            (reingest if has_pdf else manual).append(ref)
    return {"reingest_pdf": reingest, "reembed": reembed, "manual": manual}


def _retag(refs: list[str]) -> int:
    for ref in refs:
        shard, doc_id = documents.parse_ref(ref)
        conn = store.connect(shard)
        try:
            conn.execute("UPDATE documents SET basis='model_inference' WHERE id=?", (doc_id,))
            conn.commit()
        finally:
            conn.close()
    return len(refs)


async def _reembed(ref: str) -> int:
    from app.workflows import rag

    shard, doc_id = documents.parse_ref(ref)
    doc = await asyncio.to_thread(documents.get_document, ref)
    cfg = await asyncio.to_thread(rag.get_config, doc["collection"])
    conn = store.connect(shard)
    try:
        rows = conn.execute("SELECT id, text FROM chunks WHERE doc_id=? ORDER BY idx, id", (doc_id,)).fetchall()
    finally:
        conn.close()
    vectors = await rag._embed_batched([r["text"] for r in rows], cfg, "")
    conn = store.connect(shard)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for row, vec in zip(rows, vectors):
            arr = np.asarray(vec, dtype=np.float32)
            conn.execute("INSERT INTO vectors(chunk_id, model, dim, vec) VALUES(?,?,?,?) ON CONFLICT(chunk_id) DO UPDATE "
                         "SET model=excluded.model, dim=excluded.dim, vec=excluded.vec",
                         (row["id"], cfg["embed_model"], int(arr.shape[0]), arr.tobytes()))
        store._bump_vectors(conn)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(rows)


async def _reingest(ref: str, describe_figures: bool, force: bool = False, quality: str | None = None, job=None) -> str:
    from app.knowledge import ingest, source_snapshot, access_gate

    # The first lookup selects a collection only. Re-read the admitted
    # document and generation in the same transaction after actor validation.
    initial = await asyncio.to_thread(documents.get_document, ref)
    scope = await asyncio.to_thread(intake.capture_processing_scope, initial["collection"], job=job)
    doc, expectation = await asyncio.to_thread(documents.capture_rebuild_document, ref, scope.scope)
    originals = [a for a in doc["assets"] if a["role"] == "original"]
    if len(originals) != 1 or originals[0]["mime"] != "application/pdf":
        raise store.KnowledgeError("作り直す原本を確認できません")
    original = originals[0]
    await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    if not access_gate.decide(doc, tier="human", locked=False, purpose="store").visible:
        raise store.KnowledgeError("現在の資料の規則では原本を読み直せません")
    await asyncio.to_thread(store.verify_rebuild_source, doc["collection"], expectation)
    path = await asyncio.to_thread(source_snapshot.capture, store.blob_path(original["sha256"]), expected_sha=original["sha256"], file_kind=".pdf")
    await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    await asyncio.to_thread(store.verify_rebuild_source, doc["collection"], expectation)

    # 規格は登録のときの入手経路などから入口で判定し直す（判定は intake の中だけ）
    license_input = intake.license_from_meta(doc["meta"])
    extra = {"license_input": license_input, "clauses": True, "meta": doc["meta"]} if license_input else {}
    result = await ingest.ingest_pdf(doc["collection"], path, title="", ext_id=doc["ext_id"],
                                     sensitivity=doc["sensitivity"], ai_use=doc["ai_use"], describe_figures=describe_figures,
                                     kind="rebuild", allow_public=True,
                                     force=force, quality=quality, job=job, expected_source_sha=original["sha256"], rebuild_source=expectation, processing_scope=scope, **extra)
    new_ref = f"{documents.parse_ref(ref)[0]}:{result['doc_id']}"
    if new_ref != ref:
        await asyncio.to_thread(_repoint, ref, new_ref)
    return new_ref


def _repoint(old: str, new: str) -> None:
    """案件の先行文献・ウォッチのヒットが古い文書を指していたら、作り直した文書へ付け替える。"""
    if not store.shard_path("patents").exists():
        return
    conn = store.connect("patents")
    try:
        for table in ("patent_refs", "patent_watch_hits"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                conn.execute(f"UPDATE {table} SET doc_ref=? WHERE doc_ref=?", (new, old))
        conn.commit()
    finally:
        conn.close()


class RebuildIncomplete(RuntimeError):
    """作り直しの一部が失敗した。画面の Job を「失敗」にして気づけるようにする（結果の中に埋もれさせない）。"""


async def apply_job(job, *, describe_figures: bool = True, quality: str | None = None) -> dict:
    """画面の「作り直す」から。失敗があれば件数・最初の理由・できた分を書いて Job を失敗にする。"""
    out = await apply(describe_figures=describe_figures, job=job, quality=quality)
    if out["errors"]:
        first = out["errors"][0]
        raise RebuildIncomplete(
            f"{len(out['errors'])} 件が作り直せませんでした（最初: {first['ref']} — {first['error'][:120]}）。"
            f"できた分: AI の回答の区別 {out['retagged']} 件・埋め込み {out['reembedded']} 断片・PDF {len(out['reingested'])} 件・"
            f"図表 {len(out.get('described', []))} 件。原因を直してからもう一度「作り直す」で残りだけ進みます")
    return out


async def apply(*, describe_figures: bool = True, job=None, changed_only: bool = False, quality: str | None = None) -> dict:
    todo = await asyncio.to_thread(plan_changed if changed_only else plan)
    out = {"retagged": await asyncio.to_thread(_retag, todo.get("retag_ai_answers", [])), "reembedded": 0, "reingested": [],
           "errors": []}
    if changed_only:
        out["manual"] = todo["manual"]
    # 図表の読み取りは画像モデル（GPU）を使うので、サーバーの中（画面の「作り直し」）でだけ行う
    describe = todo.get("describe_figures", []) if describe_figures else []
    total = len(todo["reembed"]) + len(todo["reingest_pdf"]) + len(describe)
    done = 0
    for ref in todo["reingest_pdf"]:
        if job is not None:
            job.set_progress(f"PDF を作り直しています（{done + 1}/{total}）", done, total)
        try:
            out["reingested"].append(await _reingest(ref, describe_figures, force=changed_only, quality=quality, job=job))
        except Exception as exc:  # noqa: BLE001 - 1 件の失敗で全体を止めない（結果に残す）
            out["errors"].append({"ref": ref, "error": str(exc)[:200]})
        done += 1
    for ref in describe:
        if job is not None:
            job.set_progress(f"図表を読み取っています（{done + 1}/{total}）", done, total)
        try:
            out.setdefault("described", []).append(await _reingest(ref, True, force=True, job=job))
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"ref": ref, "error": str(exc)[:200]})
        done += 1
    for ref in await asyncio.to_thread(lambda: (plan_changed() if changed_only else plan())["reembed"]):
        if job is not None:
            job.set_progress(f"埋め込みを作り直しています（{done + 1}/{total}）", done, total)
        try:
            out["reembedded"] += await _reembed(ref)
        except Exception as exc:  # noqa: BLE001
            out["errors"].append({"ref": ref, "error": str(exc)[:200]})
        done += 1
    return out


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="./deck.sh knowledge-rebuild")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--changed-only", action="store_true", help="段の版が変わった文書の、変わった段以降だけ")
    parser.add_argument("--no-vlm", action="store_true", help="図表の読み取り（画像モデル）を省く")
    args = parser.parse_args(argv)
    if args.apply:
        # CLI はサーバーの外で動くので、GPU の順番待ち（broker）を通れない。画像モデルは使わない
        result = asyncio.run(apply(describe_figures=False, changed_only=args.changed_only))
        if not args.no_vlm and not args.changed_only and plan()["describe_figures"]:
            result["note"] = "図表の読み取りは画面の Knowledge →「資料」→「取り込みと設定」→「作り直し」から（GPU の順番待ちはサーバーの中にあるため）"
    else:
        todo = plan_changed() if args.changed_only else plan()
        result = {k: {"count": len(v), "examples": v[:5]} for k, v in todo.items()}
    print(json.dumps(result, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
