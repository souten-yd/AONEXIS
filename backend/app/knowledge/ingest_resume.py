"""本・PDF・規格の取り込み Job を、サーバーの再起動のあと続きから作り直す（Job 基盤 jobs.register_resumable に載せるだけ）。

背景（2026-12-04）: 端末から送った本の PDF（約 45MB）の取り込みが、本体の自動更新の再起動で中断され、
そのまま消えた。取り込みの finally が端末から送ったファイル（upload_id）を捨てていたため、再開しようにも原本が無かった。

決まり:
- 再開の仕組みは Job 基盤の 1 つだけ（register_resumable・resume_after_startup）。ここは「引数から runner を作る」だけを持つ。
- 端末から送ったファイルは、再開できる間は消さない。消すのは取り込みが終わったとき（成功・失敗・取り消し）だけ。
  停止（利用者の停止）とサーバーの停止は、途中として残す。取り消し（停止中の取り消しを含む）は cleanup が消す。
- 再開は「同じ runner を最初から走らせる」。PDF は ingest_pdf が原本のハッシュで塊ごとの途中結果（data/tmp/pdf-ingest/<sha>）を持つので、
  済んだ塊（文字の読み取り・配置の抽出）は読み直さず、続きから進む。EPUB・規格のテキストなど途中結果が無い段は最初からやり直す。
- 引数に入れるのは JSON の平らな値だけ。秘密・本文は入れない（規格の本文 text があるものは再開の対象にしない）。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.jobs import service as jobs

KIND_PDF = "knowledge.pdf"
KIND_STANDARD = "knowledge.standard"
Runner = Callable[[jobs.Job], Awaitable[Any]]


def _keep_upload(job: jobs.Job) -> bool:
    """止まり方が「あとで続きから」なら True（利用者の停止・サーバーの停止）。取り消し・失敗・成功は False。"""
    return bool(getattr(job, "resumable", False) and (getattr(job, "pause_requested", False) or jobs.is_shutting_down()))


def _source_path(params: dict[str, Any], kinds: tuple[str, ...], key_path: str, key_upload: str) -> Path:
    from app.knowledge import upload

    upload_id = str(params.get(key_upload) or "")
    if upload_id:
        return upload.resolve(upload_id, int(params.get("user_id") or 0), kinds=kinds)
    path = str(params.get(key_path) or "")
    if not path:
        raise ValueError("取り込むファイルの記録がありません")
    if not Path(path).is_file():
        raise ValueError("取り込むファイルが見つかりません")
    return Path(path)


def pdf_params(*, collection: str, path: Path, upload_id: str, user_id: int, title: str, describe_figures: bool,
               quality: str | None, exclusive: bool, url: str = "") -> dict[str, Any]:
    return {"collection": collection, "path": "" if upload_id else str(path), "upload_id": upload_id, "user_id": int(user_id),
            "name": path.name, "title": title, "describe_figures": bool(describe_figures), "quality": quality,
            "exclusive": bool(exclusive), **({"url": url} if url else {})}


def pdf_runner(params: dict[str, Any]) -> Runner:
    """本・PDF（collections/{name}/pdf-jobs と books/pdf-jobs）の取り込み。最初の実行も再開も同じ runner。"""
    from app.knowledge import upload

    collection = str(params.get("collection") or "")
    if not collection:
        raise ValueError("取り込み先の資料集の記録がありません")
    path = _source_path(params, ("pdf", "epub"), "path", "upload_id")
    upload_id = str(params.get("upload_id") or "")
    title = str(params.get("title") or "")
    describe_figures = bool(params.get("describe_figures", True))
    quality = params.get("quality") if isinstance(params.get("quality"), str) else None
    exclusive_flag = bool(params.get("exclusive"))
    url = str(params.get("url") or "")          # URL から取った物だけ（出典に残し、同じ URL は置き換える）
    origin = {"source": url, "url": url, "ext_id": f"web:{url}"} if url else {}

    async def run(job: jobs.Job) -> dict:
        from app.knowledge.reader import exclusive, register

        try:
            # 資料集の種類（論文・本）で入口の方針と読み取りの profile が決まる（reader/register.py）。それ以外は従来の PDF の取り込み
            async with exclusive.hold(exclusive_flag):
                return await register.ingest_file(collection, path, title=title, describe_figures=describe_figures, job=job, quality=quality, **origin)
        finally:
            if upload_id and not _keep_upload(job):
                await asyncio.to_thread(upload.discard, upload_id)   # 原本は取り込みが blob へ残す。一時の写しは終わったときだけ消す

    return run


def pdf_title(params: dict[str, Any]) -> str:
    return f"PDF の取り込み: {params.get('name') or ''}"[:120]


def standard_runner(params: dict[str, Any]) -> Runner:
    """規格の登録（PDF を渡したもの）。途中結果は PDF の塊だけなので、再開は PDF の続きから（登録の手前は最初から）。"""
    from app.knowledge import standards, upload

    path = _source_path(params, ("pdf",), "pdf_path", "pdf_upload_id")
    upload_id = str(params.get("pdf_upload_id") or "")
    fields = {key: params.get(key) for key in ("designation", "title", "edition", "status", "instrument", "permission_ref",
                                               "reviewer", "reviewed_on", "granted_storage", "granted_ai_use", "note")}
    for key in ("designation", "title", "edition", "status", "instrument", "permission_ref", "reviewer", "reviewed_on", "note"):
        fields[key] = str(fields.get(key) or "")

    async def run(job: jobs.Job) -> dict:
        try:
            return await standards.register(text="", pdf_path=str(path), job=job, **fields)
        finally:
            if upload_id and not _keep_upload(job):
                await asyncio.to_thread(upload.discard, upload_id)

    return run


def standard_title(params: dict[str, Any]) -> str:
    return f"規格の登録: {params.get('designation') or ''}"[:120]


def standard_params(body, *, path: Path, user_id: int) -> dict[str, Any]:
    keys = ("designation", "title", "edition", "status", "instrument", "permission_ref", "reviewer", "reviewed_on",
            "granted_storage", "granted_ai_use", "note")
    return {**{key: getattr(body, key) for key in keys}, "pdf_path": "" if body.pdf_upload_id else str(path),
            "pdf_upload_id": body.pdf_upload_id, "user_id": int(user_id)}


def _discard_cleanup(key: str) -> Callable[[dict[str, Any]], None]:
    def cleanup(params: dict[str, Any]) -> None:
        from app.knowledge import upload

        upload.discard(str(params.get(key) or ""))

    return cleanup


def referenced_upload_ids() -> set[str]:
    """再開の記録がまだ使う upload_id（掃除が消さないために。同期）。"""
    ids = {str(r.get("upload_id") or "") for r in jobs.resume_records(KIND_PDF)}
    ids |= {str(r.get("pdf_upload_id") or "") for r in jobs.resume_records(KIND_STANDARD)}
    ids.discard("")
    return ids


KIND_URL = "rag.ingest_url"       # 公開の URL からの取り込み（workflows/knowledge_router）。遅い相手に Job の枠を占められないように数を絞る
jobs.limit_active(KIND_URL, 2)
jobs.register_resumable(KIND_PDF, pdf_runner, title=pdf_title, cleanup=_discard_cleanup("upload_id"))
jobs.register_resumable(KIND_STANDARD, standard_runner, title=standard_title, cleanup=_discard_cleanup("pdf_upload_id"))
