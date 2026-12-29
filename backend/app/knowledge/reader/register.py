"""論文・本の取り込みの入口（種類ごとの扱いの判定を intake へ渡す **1 か所**。判定そのものは intake の方針（admit）で、ここでは書かない）。
利用者の決まり（2026-12-02）: 全ての資料は判定シート（knowledge/policy_sheet.py・別の班）を通す。置き換えるときはこのファイルの admit_for だけを直す。
- 論文: ライセンス（CC の表記など）が分かれば公開として、分からなければ守る側（ai_use=local_only）として入口へ渡す。
- 本: 利用者が購入した本の想定。intake の種類 book の既定（機密・手元の LLM だけ）に任せる。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from app.knowledge import intake, store, source_snapshot


def admit_for(collection: str, kind: str, *, license_hint: str = "", for_assets: bool = False, job=None) -> intake.Admission:
    def admitted(**kwargs):
        if for_assets:
            return intake.admit_for_assets(collection, job=job, **kwargs)
        return intake.admit(collection, **kwargs)
    if kind == "paper":
        known = bool(license_hint)
        return admitted(kind="paper", public=known, ai_use=None if known else "local_only")
    if kind == "book":
        return admitted(kind="book")
    return admitted(kind="document")


async def ingest_file(collection: str, path: Path, *, title: str = "", describe_figures: bool = True, job=None,
                      license_hint: str | None = None, quality: str | None = None, admission=None, processing_scope=None, **origin) -> dict:
    """資料集の種類（paper・book）で入口と読み取りの profile を決めて取り込む。それ以外は従来の PDF の取り込み。
    origin: 取ってきた所（source・url）と置き換えの名前（ext_id）。端末から送ったファイルには無い。"""
    from app.knowledge import ingest
    from app.knowledge.reader import paper

    scope = processing_scope or await asyncio.to_thread(intake.capture_processing_scope, collection, job=job)
    await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    path = await asyncio.to_thread(source_snapshot.capture, path, expected_sha=origin.get("expected_source_sha", ""))
    await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
    ref = await asyncio.to_thread(store.require_collection, collection)

    async def admitted(kind, **kwargs):
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
        result = await asyncio.to_thread(admit_for, collection, kind, for_assets=True, job=job, **kwargs)
        await asyncio.to_thread(intake.verify_processing_scope, scope, job=job)
        return result
    if path.suffix.lower() == ".epub":
        if ref.kind != "book":
            raise store.KnowledgeError("EPUB は種類が「本」の資料集へ取り込んでください")
        return await _with_front(ref, await ingest.ingest_epub(collection, path, title=title, admission=await admitted("book"), job=job, expected_source_sha=origin.get("expected_source_sha", "")), job)
    if ref.kind == "paper":
        hint = await asyncio.to_thread(_license_hint, path)
        # A plain caller-supplied hint is not authority for different bytes.
        if license_hint is not None and license_hint != hint:
            hint = ""
        adm = await admitted("paper", license_hint=hint)
        return await ingest.ingest_pdf(collection, path, title=title, describe_figures=describe_figures, admission=adm, kind="paper",
                                       profile="paper", job=job, quality=quality, **origin)
    if ref.kind == "book":
        adm = await admitted("book")
        return await _with_front(ref, await ingest.ingest_pdf(collection, path, title=title, describe_figures=describe_figures, admission=adm, kind="book",
                                                              profile="book", job=job, quality=quality, **origin), job)
    admission = admission or await admitted("document")
    return await ingest.ingest_pdf(collection, path, title=title, describe_figures=describe_figures, admission=admission, job=job, quality=quality,
                                   **origin)


async def _with_front(ref, result: dict, job) -> dict:
    """本の取り込みの直後に、著者・出版社・年の足りない分を補う（規則は取り込みで済み・LLM は手元のモデルだけ。失敗しても取り込みは成功）。"""
    from app.knowledge.reader import book_front

    if result.get("doc_id") and not result.get("unchanged"):
        result["front"] = await book_front.after_ingest(ref.shard, int(result["doc_id"]), job)
    return result


def _license_hint(path: Path) -> str:
    """最初の数ページの文字から CC などの表記（手がかり）。取れなければ空＝守る側。"""
    from app.knowledge import public_standards
    from app.knowledge.reader import paper

    try:
        text = public_standards.pdf_front_text(path, 3)
    except Exception:  # noqa: BLE001
        return ""
    m = paper.CC.search(text)
    return m.group(0) if m else ""
