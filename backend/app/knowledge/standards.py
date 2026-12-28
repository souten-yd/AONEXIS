"""規格の登録・一覧（docs/research-patent-standards-rag.md §2.4、docs/standards-license-policy.md）。

- 規格は data_dir/knowledge/standards.sqlite3 のコレクション「standards」に入れる。
- 規格を知識の DB へ書く道はここだけ（利用者の入力から license_input を作って intake に渡す。判定は intake の中だけ）。
  保存が許されなければ番号・題名・版だけ（条項番号で探せるように、題名のメタデータの断片だけ）を持つ。
- 本文は条項見出しで分割する（ingest.clause_chunks）。番号での完全一致を最優先にする（documents.find_by_identifier）。
- 同じ規格番号の新しい版を登録したら、古い版を「旧版」にする（現行の要求として使わない）。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.knowledge import biblio, documents, ingest, intake, store, source_snapshot

COLLECTION = "standards"
STATUSES = ("current", "superseded", "withdrawn", "unknown")


def ensure_collection() -> store.CollectionRef:
    ref = store.find_collection(COLLECTION)
    if ref is None:
        from app.workflows import rag

        ref = intake.create_collection(COLLECTION, policy_kind="standard", shard="standards", kind="standard",
                                       config=dict(rag.DEFAULT_CONFIG), description="規格（番号・版・条項）")
    return ref


def _license_input(designation: str, instrument: str, *, permission_ref: str = "", reviewer: str = "",
                   reviewed_on: str = "", storage: str | None = None, ai_use: str | None = None,
                   distribution: str = "") -> intake.LicenseInput:
    return intake.LicenseInput(designation=designation, instrument=instrument, permission_ref=permission_ref,
                               reviewer=reviewer, reviewed_on=reviewed_on, storage=storage, ai_use=ai_use,
                               distribution=distribution)


def decide(designation: str, instrument: str, **kwargs):
    """登録前の試算（保存しない）。判定そのものは intake の中。"""
    return intake.evaluate_license(_license_input(designation, instrument, **kwargs))


def _own(designation: str, edition: str) -> list[biblio.Identifier]:
    found = [i for i in biblio.extract(designation) if i.scheme == "standard"]
    if not found:
        raise store.KnowledgeError("規格番号を読み取れません（例: JIS C 61000-4-2:2012、IEC 61000-4-2）")
    head = found[0]
    return [biblio.Identifier("standard", head.value, edition or head.edition, designation)]


async def register(*, designation: str, title: str, edition: str = "", status: str = "current", instrument: str,
                   text: str = "", pdf_path: str | source_snapshot.SourceSnapshot = "", permission_ref: str = "", reviewer: str = "",
                   reviewed_on: str = "", granted_storage: str | None = None, granted_ai_use: str | None = None,
                   note: str = "", job=None, distribution: str = "", extra_meta: dict | None = None,
                   describe_figures: bool = True, processing_scope=None, receipt_sink=None) -> dict:
    if status not in STATUSES:
        raise store.KnowledgeError("不正な状態です")
    own = _own(designation, edition)
    await asyncio.to_thread(ensure_collection)
    scope = processing_scope or (await asyncio.to_thread(intake.capture_processing_scope, COLLECTION, job=job) if pdf_path else None)
    if scope is not None and scope.collection != COLLECTION:
        raise store.KnowledgeError("取り込み先の資料集が変わりました")
    if pdf_path:
        pdf_path = await asyncio.to_thread(source_snapshot.capture, pdf_path, file_kind=".pdf")
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
        if instrument == "us_gov_public":
            from app.knowledge import public_standards
            if await asyncio.to_thread(public_standards.export_marked, pdf_path):
                raise store.KnowledgeError("輸出管理・配布区分の印があるため登録しません")
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    admit_pdf = (lambda *a: intake.admit_for_assets(*a, job=job)) if pdf_path else intake.admit
    admission = await asyncio.to_thread(admit_pdf, COLLECTION, _license_input(
        designation, instrument, permission_ref=permission_ref, reviewer=reviewer, reviewed_on=reviewed_on,
        storage=granted_storage, ai_use=granted_ai_use, distribution=distribution))
    if pdf_path:
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
        await asyncio.to_thread(intake.verify_asset_stage, admission, job=job)
    store_fulltext = admission.store_fulltext
    meta = {"standard": {"designation": designation, "title": title, "edition": own[0].edition, "status": status,
                         "note": note[:2000]}, **(extra_meta or {})}
    ext_id = f"std:{own[0].value}:{own[0].edition or '-'}"
    label = f"{designation} {title}".strip()
    if pdf_path and store_fulltext:
        result = await ingest.ingest_pdf(COLLECTION, pdf_path, title=label, clauses=True, admission=admission,
                                         meta=meta, ext_id=ext_id, identifiers=own, job=job,
                                         describe_figures=describe_figures, processing_scope=scope, receipt_sink=receipt_sink)
    else:
        result = await ingest.ingest_text(COLLECTION, text, title=label, source=designation, clauses=True,
                                          admission=admission, metadata_only=not text.strip(), meta=meta,
                                          ext_id=ext_id, identifiers=own)
    if status == "current":
        await asyncio.to_thread(_supersede_older, own[0], result["doc_id"])
    return {"doc_ref": f"standards:{result['doc_id']}", "license": admission.decision,
            "fulltext_stored": store_fulltext and bool(text.strip() or pdf_path),
            **({"unchanged": bool(result.get("unchanged"))} if receipt_sink is not None else {})}


def _supersede_older(ident: biblio.Identifier, keep_doc: int) -> None:
    """同じ規格番号で版が違う「現行」を旧版にする。"""
    conn = store.connect("standards")
    try:
        rows = conn.execute("SELECT DISTINCT d.id, d.meta FROM identifiers i JOIN documents d ON d.id=i.doc_id "
                            "WHERE i.own=1 AND i.scheme='standard' AND i.value=? AND d.id<>?", (ident.value, keep_doc)).fetchall()
        for row in rows:
            meta = json.loads(row["meta"] or "{}")
            std = meta.get("standard", {})
            if std.get("status") == "current" and std.get("edition") != ident.edition:
                std["status"] = "superseded"
                meta["standard"] = std
                conn.execute("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), row["id"]))
        conn.commit()
    finally:
        conn.close()


def list_standards() -> list[dict]:
    if store.find_collection(COLLECTION) is None:
        return []
    out = []
    for doc in store.list_documents(COLLECTION):
        full = documents.get_document(f"standards:{doc['id']}")
        std = full["meta"].get("standard", {})
        lic = full["meta"].get("license", {})
        out.append({"ref": full["ref"], "designation": std.get("designation", full["title"]), "title": std.get("title", ""),
                    "edition": std.get("edition", ""), "status": std.get("status", "unknown"),
                    "storage": lic.get("storage", "metadata_only"), "ai_use": full["ai_use"],
                    "needs_review": lic.get("needs_review", True), "reasons": lic.get("reasons", []),
                    "chunks": full["chunk_count"], "pdf": full["meta"].get("pdf", {})})
    return out


def drop_superseded(ranked: list[dict]) -> list[dict]:
    """検索結果から規格の旧版を除く（規格の検索は串刺し検索 GET /search（drop_superseded）だけ。旧版を現行の要求として出さない）。"""
    out = []
    for doc in ranked:
        if doc["ref"].startswith(f"{COLLECTION}:"):
            meta = documents.get_document(doc["ref"])["meta"]
            if meta.get("standard", {}).get("status") == "superseded":
                continue
        out.append(doc)
    return out


def remove(ref: str) -> None:
    shard, doc_id = documents.parse_ref(ref)
    if shard != "standards":
        raise store.KnowledgeError("規格ではありません")
    store.delete_document(COLLECTION, doc_id)
