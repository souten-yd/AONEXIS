"""機械の間の写しの、相手の側（/llm/v1/lend/desk の tree と look。約束は docs/one-desk.md、tar の形は files/tree.py）。鍵・許可・版の見かたは desk.py と同じ。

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
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import Field
from starlette.types import Receive, Scope, Send

from app.addons import desk, lending
from app.addons.lending import LendError, Session
from app.addons.lending_router import Borrower, LendRoute, Strict, _gateway_key, _read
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
SENT = "aonexis-copy-"                 # 写しの預かりの名前の頭。続きは印（32 字）と .tar
WAIT_S = 10.0                          # 広げ終わるのを、1 回の頼みで待つ長さ
_UPLOAD = re.compile(r"[0-9a-f]{32}")

jobs.limit_active(KIND, 2)


def _need(session: Session, permission: str = "files.view") -> None:
    desk.need_desk(session)
    if permission not in session.permissions:
        raise LendError(403, "lend_not_allowed", "許可した管理者に、ファイルを使う権限がありません")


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


class Flow(StreamingResponse):
    """tar の、block からの流れ。流している間はこの機械を眠らせず、許可が取り消されたら切る（相手は続きを頼み直し、理由はその答えで伝わる）。"""

    def __init__(self, session: Session, pack: tree.Pack, block: int) -> None:
        left = pack.size - block * BLOCK
        super().__init__(_blocks(session, pack, block), media_type="application/octet-stream", headers={
            "Content-Length": str(left - DIGEST * (-left // BLOCK)), "ETag": f'"{pack.tag}-{pack.size}"', "Cache-Control": "private, no-store"})
        self._borrower, self._pack = session.id, pack

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            with desk._using(self._borrower) as use:  # noqa: SLF001
                if not await asyncio.to_thread(desk._still_allowed, self._borrower):  # noqa: SLF001
                    use.scope.cancel()
                await super().__call__(scope, receive, send)
        finally:
            self._pack.close()
        if use.scope.cancelled_caught:
            raise desk.cut_short(scope, "許可が取り消されたので、写しを止めました")


async def send(session: Session, path: str, block: int, tag: str, skip_rebuilt: bool) -> Flow:
    """tag は、はじめの答えの ETag の前半（skip_rebuilt が違うと変わる）。途中で元が変わっていたら、続きは渡さない。"""
    _need(session)
    with _said():
        pack = await asyncio.to_thread(tree.Pack, path, skip_rebuilt=skip_rebuilt)
    if tag and tag != pack.tag or pack.size <= block * BLOCK:
        raise LendError(409, "tree_changed", "写している間に、元の中身が変わりました。書き込みが終わってから、もう一度写してください")
    if block == 0:
        await asyncio.to_thread(desk._log, session, "desk.tree.read", path=path, files=pack.card["files"], bytes=pack.bytes)  # noqa: SLF001
    return Flow(session, pack, block)


async def _blocks(session: Session, pack: tree.Pack, block: int) -> AsyncIterator[bytes]:
    def piece(at: int) -> bytes:
        data = pack.read(BLOCK, at)
        return data + hashlib.sha256(data).digest()

    try:
        for at in range(block * BLOCK, pack.size, BLOCK):
            yield await asyncio.to_thread(piece, at)
    except tree.TreeError as exc:                        # 元が変わった
        logger.warning("写しを途中で止めました borrower=%s: %s", session.id, exc)


# ---- 受け取る ----

class _Arrived:
    """届いた tar を読む。止める合図と、許可の取り消しで読めなくなる。"""

    def __init__(self, path: Path, borrower_id: str, say: Callable[[int, int], None]) -> None:
        self._file, self._size, self._borrower, self._say = path.open("rb"), path.stat().st_size, borrower_id, say
        self._halt, self._told = threading.Event(), 0.0

    def read(self, size: int) -> bytes:
        if self._halt.is_set() or not desk._still_allowed(self._borrower):  # noqa: SLF001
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
            desk._log(session, "desk.tree.write", path=made["path"], files=made["files"], bytes=made["bytes"])  # noqa: SLF001
            return made

        return await save._disk(put, stop=stream.stop, undo=lambda made: tree.clear(Path(made["path"])))  # noqa: SLF001

    return run


async def receive(session: Session, upload_id: str, path: str) -> dict[str, Any]:
    """届いた tar を path のフォルダへ置く。終わるまで少し待ち、まだなら進み具合を返す（同じ頼みで聞き直してもらう）。"""
    _need(session, "files.edit")
    with _said():
        folder = await asyncio.to_thread(tree.destination, path)
    job = jobs.create(KIND, f"{session.name} から写しています: {folder.name}", _runner(session, upload_id, folder),
                      owner_user_id=session.owner_user_id, idempotency_key=f"{session.id}:{upload_id}")
    until = time.monotonic() + WAIT_S
    with desk._using(session.id, stoppable=False):       # 許可が取り消されたら、読む側（_Arrived）が止まる  # noqa: SLF001
        while job.status in ("queued", "running") and time.monotonic() < until:
            await asyncio.sleep(0.05)
    return {"state": job.status, "completed": job.progress.get("completed"), "total": job.progress.get("total"),
            "error": re.sub(r"^\w+: ", "", job.error), "result": job.result}


async def drop(session: Session, name: str) -> None:
    """送るのをやめた。その写しの預かりを捨て、広げている途中なら止める。片づけなので、許可が切れた後も受ける。"""
    keys = {f"{session.id}:{upload_id}" for upload_id in await asyncio.to_thread(lending.drop_uploads, session.id, name)}
    for job in jobs.list_jobs(KIND, jobs.MAX_JOBS):
        if job.idempotency_key in keys:
            jobs.cancel(job.id)


async def _forget(borrower_id: str) -> None:
    """許可が無くなった。写しの預かりを捨てる（送っている途中なら、次の 1 つで断られる）。広げている途中の物は、_Arrived が止まる。"""
    await asyncio.to_thread(lending.drop_uploads, borrower_id, SENT)


lending.on_revoke(_forget, "desk")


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
    _need(session)
    with _said(), desk._using(session.id, stoppable=False):  # noqa: SLF001
        return await asyncio.to_thread(tree.find, path, text) if text else await asyncio.to_thread(tree.look, path, offset, limit)


# ---------------------------------------------------------------- 口
router = APIRouter(prefix="/llm/v1/lend/desk", tags=["one-desk"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])
FilePath = Annotated[str, Query(min_length=1, max_length=4096)]


def _same_version(request: Request, session: Borrower) -> Session:
    desk.need_desk(session)
    desk._need_same_version(request)  # noqa: SLF001
    return session


Asker = Annotated[Session, Depends(_same_version)]


class TreeBody(Strict):
    upload_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    path: str = Field(min_length=1, max_length=4096)


@router.get("/tree")
async def read_tree(session: Asker, path: FilePath, block: Annotated[int, Query(ge=0, le=10**9)] = 0,
                    tag: Annotated[str, Query(max_length=64)] = "", skip_rebuilt: bool = False) -> StreamingResponse:
    return await send(session, path, block, tag, skip_rebuilt)


@router.post("/tree")
async def put_tree(request: Request, session: Asker) -> dict[str, Any]:
    body = TreeBody.model_validate_json(await _read(request, 16 * 1024))
    return await receive(session, body.upload_id, body.path)


@router.delete("/tree")
async def drop_tree(session: Borrower, name: Annotated[str, Query(pattern=rf"^{SENT}[0-9a-f]{{32}}\.tar$")]) -> dict[str, Any]:
    await drop(session, name)
    return {"dropped": True}


@router.get("/look")
async def look_at(session: Asker, path: Annotated[str, Query(max_length=4096)] = "", text: Annotated[str, Query(max_length=200)] = "",
                  offset: Annotated[int, Query(ge=0, le=10**15)] = 0, limit: Annotated[int, Query(ge=100, le=100_000)] = 20_000) -> dict[str, Any]:
    """エージェントの道具 machine_files が読む。path が空なら置き場、text があれば探す。"""
    if text and not path:
        raise LendError(422, "invalid_request", "探すフォルダを選んでください")
    return await look(session, path, text, offset, limit)
