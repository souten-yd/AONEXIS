"""ファイル画面の「URL から保存」: 公開の URL のファイルを、開いているフォルダへ Job で保存する。

取得・名前・種類・片付けの決まりは Web 収集の共通の保存（web_collector/save.save_url）。ここは Job（進み・取り消し・画面を閉じても続く・
再起動の後は最初から取り直す）と、Files の書き込みの検査（files.resolve）へ結び付けるだけ。
題・監査・一覧に出す URL は、鍵が入ることのある query を除いた形にする（取り直しに要る元の URL は、本人しか読めない再開の記録だけに残る）。
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from app.config import get_config
from app.files import service as files
from app.jobs import service as jobs
from app.web_collector import save

KIND = "files.save_url"
MAX_BYTES = 500 * 1024 * 1024
# 終わった物を画面に出しておく秒数（閉じて戻ってきた人が、結果を見られるように）。再起動で途切れた物は、気づけるように長く出す（閉じれば消える）
KEEP_S = {"succeeded": 600, "failed": 600, "interrupted": 24 * 3600}
MAX_ACTIVE = 2        # 同時に受け取る数。相手の速さしだいで何時間も続くので、共通の Job の枠（4）を使い切って会話を待たせない
_PART = re.compile(r"\.[0-9a-f]{32}\.part")


def _allowed_place(target: Path) -> None:
    """保存する名前が決まった時に、もう一度確かめる（受け取っている間に、フォルダが別の場所へのリンクに替わることがある）。"""
    try:
        files.resolve(str(target), must_exist=False)
    except files.FileAccessError as exc:
        raise save.SaveError("保存先のフォルダが、使える場所の外へ変わりました。保存しません", "security_rejected") from exc


def _runner(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    url, directory, part = (str(params.get(key) or "") for key in ("url", "directory", "part"))
    if not url or not directory or not _PART.fullmatch(part):
        raise ValueError("URL から保存する Job の引数がありません")

    async def run(job: jobs.Job) -> dict:
        folder = await asyncio.to_thread(files.resolve, directory, write=True)
        job.set_progress("つないでいます", 0, None)
        saved = await save.save_url(
            url, folder, max_bytes=MAX_BYTES, part_name=part, approve=_allowed_place,
            progress=lambda done, total: job.set_progress("受け取っています", done, total or None))
        return {"path": str(saved.path), "name": saved.path.name, "bytes": saved.size}

    return run


def _title(params: dict[str, Any]) -> str:
    return f"URL から保存: {save.shown(str(params.get('url') or ''))}"


def _cleanup(params: dict[str, Any]) -> None:
    """止めたまま取り消したとき・再開を諦めたときに、残っているかもしれない書きかけ（電源断など）を消す。"""
    if _PART.fullmatch(part := str(params.get("part") or "")):
        (files.resolve(str(params["directory"]), write=True) / part).unlink(missing_ok=True)


jobs.register_resumable(KIND, _runner, title=_title, cleanup=_cleanup)
jobs.limit_active(KIND, MAX_ACTIVE)


def check(url: str, directory: str) -> None:
    """始める前に分かる間違いを断る（FileAccessError など Files の例外。URL の形は ValueError）。"""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("http(s) の URL を指定してください")
    if parts.username or parts.password:
        raise ValueError("ユーザー名・パスワードを含む URL は使えません（ログインが要るサイトからは保存しません）")
    if not files.resolve(directory, write=True).is_dir():
        raise NotADirectoryError(f"ディレクトリではありません: {directory}")


def start(url: str, directory: str, owner_user_id: int) -> jobs.Job:
    """Job を作る（event loop の上で呼ぶ）。"""
    params = {"url": url, "directory": directory, "part": f".{uuid.uuid4().hex}.part"}
    return jobs.create(KIND, _title(params), _runner(params), owner_user_id=owner_user_id, resume=params)


async def listing(owner_user_id: int) -> list[dict]:
    """自分の、動いている物と、最近終わった物。再起動で途切れた物は、続きの Job があればそちらだけを、無ければ途切れたことを出す。"""
    out = []
    resuming = await asyncio.to_thread(jobs.resume_record_ids) if get_config().jobs.auto_resume else set()
    for item in await jobs.list_any(KIND, 30, owner_user_id):
        status, error = item["status"], re.sub(r"^\w+: ", "", item.get("error") or "")
        kept = status in ("queued", "running") or (item.get("finished_at") or 0) > time.time() - KEEP_S.get(status, 0)
        if item.get("owner_user_id") != owner_user_id or not kept:
            continue
        if status == "interrupted":
            if item["id"] in resuming or "再開しました" in error:
                continue
            error = "中断しました。もう一度始めてください"
        progress, result = item.get("progress") or {}, item.get("result") or {}
        out.append({"id": item["id"], "source": item["title"].removeprefix("URL から保存: "), "status": status,
                    "completed": progress.get("completed") or 0, "total": progress.get("total") or 0,
                    "error": error, "name": result.get("name", ""), "path": result.get("path", "")})
    return out
