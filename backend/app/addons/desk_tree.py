"""機械の間の写しの、相手の側（/llm/v1/lend/desk の tree と look。約束は docs/one-desk.md、tar の形は files/tree.py）。

- 渡す: tar を BLOCK ごとに区切り、それぞれの後ろに SHA-256（32 バイト）を付けて流す。切れたら、続きの区切りから頼み直してもらう。
- 受け取る: 今ある預かり（lending の uploads）で届いた tar を、Job の中で広げて置く。同じ預かりの頼みは、何度来ても 1 回だけ動く。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import re
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

from app.addons import lending
from app.addons.lending import LendError, Session
from app.files import service as files
from app.files import tree
from app.jobs import service as jobs
from app.jsonfile import write_json
from app.security import keystore
from app.web_collector import save

logger = logging.getLogger("control_deck.addon_lending")

BLOCK = 4 * 1024 * 1024
DIGEST = hashlib.sha256().digest_size
KIND = "files.machine_receive"
WAIT_S = 10.0                          # 広げ終わるのを、1 回の頼みで待つ長さ
_UPLOAD = re.compile(r"[0-9a-f]{32}")

jobs.limit_active(KIND, 2)


def need(session: Session, permission: str = "files.view") -> None:
    if not session.desk or permission not in session.permissions:
        raise LendError(403, "lend_not_allowed", "貸す側の画面で、ファイルを使わせる許可がされていません")


def _still_allowed(borrower_id: str) -> bool:
    return any(row["id"] == borrower_id and row["state"] == "approved" and row["desk"] for row in lending._borrowers())  # noqa: SLF001


@contextlib.contextmanager
def _said() -> Iterator[None]:
    """置き場の断りを、約束の失敗の形にする。"""
    try:
        yield
    except FileNotFoundError as exc:
        raise LendError(404, "path_not_found", str(exc)) from exc
    except (files.FileAccessError, NotADirectoryError) as exc:
        raise LendError(403, "path_refused", str(exc)) from exc
    except OSError as exc:
        raise LendError(409, "path_unreadable", f"読めません: {exc.strerror}") from exc


async def send(session: Session, path: str, block: int, tag: str) -> tuple[dict[str, str], AsyncIterator[bytes]]:
    """答えの見出しと中身。tag は、はじめの答えの ETag の前半。途中で元が変わっていたら、続きは渡さない。"""
    need(session)
    with _said():
        pack = await asyncio.to_thread(tree.Pack, path)
    left = pack.size - block * BLOCK
    if tag and tag != pack.tag or left <= 0:
        raise LendError(409, "tree_changed", "写している間に、元の中身が変わりました。書き込みが終わってから、もう一度写してください")
    if block == 0:
        await asyncio.to_thread(lending._audit, "desk.tree.read", borrower=session.id, name=session.name, path=path,  # noqa: SLF001
                                files=pack.card["files"], bytes=pack.bytes)
    return {"Content-Length": str(left - DIGEST * (-left // BLOCK)), "ETag": f'"{pack.tag}-{pack.size}"',
            "Cache-Control": "private, no-store"}, _blocks(session, pack, block)


async def _blocks(session: Session, pack: tree.Pack, block: int) -> AsyncIterator[bytes]:
    """途中で許可が無くなった・元が変わったら、そこで切る。相手は続きを頼み直し、理由はその答えで伝わる。"""
    def piece(at: int) -> bytes:
        if not _still_allowed(session.id):
            raise tree.TreeError("許可が取り消されました")
        data = pack.read(BLOCK, at)
        return data + hashlib.sha256(data).digest()

    try:
        for at in range(block * BLOCK, pack.size, BLOCK):
            yield await asyncio.to_thread(piece, at)
    except tree.TreeError as exc:
        logger.warning("写しを途中で止めました borrower=%s: %s", session.id, exc)
    finally:
        pack.close()


# ---- 受け取る ----

class _Arrived:
    """届いた tar を読む。止める合図と、許可の取り消しで読めなくなる。"""

    def __init__(self, path: Path, borrower_id: str, say: Callable[[int, int], None]) -> None:
        self._file, self._size, self._borrower, self._say = path.open("rb"), path.stat().st_size, borrower_id, say
        self._halt, self._told = threading.Event(), 0.0

    def read(self, size: int) -> bytes:
        if self._halt.is_set() or not _still_allowed(self._borrower):
            raise tree.TreeError("止めました" if self._halt.is_set() else "許可が取り消されました")
        if time.monotonic() - self._told > 0.5:
            self._told = time.monotonic()
            self._say(self._file.tell(), self._size)
        return self._file.read(size)

    def stop(self) -> None:
        self._halt.set()

    def close(self) -> None:
        self._file.close()


def _notes() -> Path:
    """途中で落ちたときに片付けるための、広げている場所の控え。"""
    return lending._folder("desk")  # noqa: SLF001


def _runner(session: Session, upload_id: str, folder: Path) -> Callable[[jobs.Job], Any]:
    async def run(job: jobs.Job) -> dict[str, Any]:
        ready = await asyncio.to_thread(lending.ready_uploads, session.id, {"tree": upload_id})
        data, name = ready["tree"]
        loop = asyncio.get_running_loop()
        stream = _Arrived(data, session.id, lambda done, total: loop.call_soon_threadsafe(job.set_progress, "広げています", done, total))
        note = _notes() / f"{upload_id}.json"

        def put() -> dict[str, Any]:
            write_json(note, {"folder": str(folder)}, indent=None)
            try:
                made = tree.receive(stream, folder, upload_id)
            finally:
                stream.close()
                note.unlink(missing_ok=True)
            lending.drop_uploads(session.id, name)
            lending._audit("desk.tree.write", borrower=session.id, name=session.name, path=made["path"], files=made["files"], bytes=made["bytes"])  # noqa: SLF001
            return made

        return await save._disk(put, stop=stream.stop, undo=lambda made: tree.clear(Path(made["path"])))  # noqa: SLF001

    return run


async def receive(session: Session, upload_id: str, path: str) -> dict[str, Any]:
    """届いた tar を path のフォルダへ置く。終わるまで少し待ち、まだなら進み具合を返す（同じ頼みで聞き直してもらう）。"""
    need(session, "files.edit")
    with _said():
        folder = await asyncio.to_thread(tree.destination, path)
    job = jobs.create(KIND, f"{session.name} から写しています: {folder.name}", _runner(session, upload_id, folder),
                      owner_user_id=session.owner_user_id, idempotency_key=f"{session.id}:{upload_id}")
    until = time.monotonic() + WAIT_S
    while job.status in ("queued", "running") and time.monotonic() < until:
        await asyncio.sleep(0.05)
    return {"state": job.status, "completed": job.progress.get("completed"), "total": job.progress.get("total"),
            "error": re.sub(r"^\w+: ", "", job.error), "result": job.result}


async def drop(session: Session, name: str) -> None:
    """送るのをやめた。預かりを捨て、広げている途中なら止める。"""
    need(session, "files.edit")
    keys = {f"{session.id}:{upload_id}" for upload_id in await asyncio.to_thread(lending.drop_uploads, session.id, name)}
    for job in jobs.list_jobs(KIND, jobs.MAX_JOBS):
        if job.idempotency_key in keys:
            jobs.cancel(job.id)


def _sweep() -> None:
    """落ちて残った、広げかけの物を消す。"""
    going = {str(job.idempotency_key).partition(":")[2] for job in jobs.list_jobs(KIND, jobs.MAX_JOBS) if job.status in ("queued", "running")}
    for note in _notes().glob("*.json"):
        if note.stem not in going and _UPLOAD.fullmatch(note.stem):
            tree.clear(tree.box_in(Path(keystore.read_json(note).get("folder") or "/nowhere"), note.stem))
            note.unlink(missing_ok=True)


lending.on_sweep(_sweep)


async def look(session: Session, path: str, text: str, offset: int, limit: int) -> dict[str, Any]:
    """一覧・ファイルの文字・探した結果。"""
    need(session)
    with _said():
        return await asyncio.to_thread(tree.find, path, text) if text else await asyncio.to_thread(tree.look, path, offset, limit)
