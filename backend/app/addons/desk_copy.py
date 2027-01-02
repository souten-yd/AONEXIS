"""機械の間の写しの、手元の側（約束は docs/one-desk.md「機械の間の写し」）。相手の側は desk_tree.py、tar の形は files/tree.py。

相手 → 手元: 相手の tar の流れを、溜めずに、入れ先の下の名前のフォルダへ広げる。切れたら、確かめた区切りから続ける。
手元 → 相手: 相手の預かりへ 4 MiB ずつ送り（切れても、手元が再起動しても続きから）、広げてもらう。
どちらも Job で動く。元は残し、同じ名前があれば番号を付ける。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import re
import threading
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import HTTPException

from app.addons import lending, remote, remote_run
from app.addons.desk_tree import BLOCK, DIGEST, SENT
from app.addons.remote import Link, RemoteError
from app.files import service as files
from app.files import tree
from app.jobs import service as jobs
from app.models_mgmt import nodes
from app.web_collector import save

KIND = "files.machine_copy"
HERE = "local"
_TAG = re.compile(r'"([0-9a-f]{32})-(\d{1,18})"')
Say = Callable[..., None]


# ---- 使える機械 ----

def usable() -> list[dict]:
    """ファイルを使う許可をもらっているノード（様子は聞かない）。"""
    return [node for node in nodes.list_nodes() if not node.get("provider") and node.get("enabled", True)
            and (row := remote.permission(node)).get("state") == "approved" and (row.get("allows") or {}).get("desk") is True]


async def reach(machine: str) -> dict:
    """いま頼めるノード。寝ていても起こさず、理由を上げる。"""
    from app.addons import at              # at.py が写しの口を持つので、ここでは使うときに読む

    node = await at._machine(machine)  # noqa: SLF001
    if error := await at._trouble(node):  # noqa: SLF001
        raise error
    return node


class DeskLink(Link):
    """相手の desk の口への通信。どの頼みにも、手元の版を添える。owner は、写しを頼んだ人（起こす前に聞く相手）。"""

    def __init__(self, node: dict, owner: int | None = None) -> None:
        super().__init__(node)
        self.owner = owner

    async def __aenter__(self) -> "DeskLink":
        from app.addons import at

        await super().__aenter__()
        self._headers |= at._version()  # noqa: SLF001
        return self


def refusal(exc: Exception) -> HTTPException:
    """写せない理由を、画面が読む形にする。"""
    if isinstance(exc, RemoteError):
        return HTTPException(exc.status, {"code": exc.code, "message": str(exc), **({"can_wake": True} if exc.data.get("can_wake") else {})})
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, {"code": "path_not_found", "message": str(exc)})
    return HTTPException(403 if isinstance(exc, files.FileAccessError) else 409, {"code": "path_refused", "message": str(exc)})


# ---- 相手 → 手元 ----

async def _pieces(link: Link, path: str, say: Say, skip_rebuilt: bool) -> AsyncIterator[bytes]:
    """相手の tar を、SHA-256 の合った区切りごとに渡す。切れたら、次の区切りから取り直す。"""
    block, tag, line = 0, "", remote.Reconnect(link)
    while True:
        try:
            async with link.fetch(f"/desk/tree?{urlencode({'path': path, 'block': block, 'tag': tag, 'skip_rebuilt': skip_rebuilt})}", 0) as response:
                await link.check(response)
                told = _TAG.fullmatch(response.headers.get("etag", ""))
                if told is None or tag and told[1] != tag:
                    raise RemoteError("lender_invalid_response", f"{link.name} の答えの形が違います")
                tag, size, held = told[1], int(told[2]), bytearray()
                async for chunk in response.aiter_raw(1024 * 1024):          # 圧縮は開かない（Link.fetch も断る）
                    held += chunk
                    while (left := size - block * BLOCK) > 0 and len(held) >= (want := min(BLOCK, left)) + DIGEST:
                        data, digest = bytes(held[:want]), held[want:want + DIGEST]
                        if (await asyncio.to_thread(hashlib.sha256, data)).digest() != digest:
                            raise RemoteError("tree_damaged", f"{link.name} から届いた中身が壊れています。もう一度写してください")
                        del held[:want + DIGEST]
                        block += 1
                        line.moved()
                        say("受け取っています", min(block * BLOCK, size), size)
                        yield data
                if block * BLOCK >= size:
                    return
                raise httpx.RemoteProtocolError("途中で切れました")
        except httpx.HTTPError as exc:
            say(remote.cut(link.name))
            await line.again(exc)


class _Pull:
    """スレッドの中から、非同期の流れを read() で引く。stop() で、待っている読みごと止まる。"""

    def __init__(self, flow: AsyncIterator[bytes]) -> None:
        self._flow, self._loop, self._left = flow, asyncio.get_running_loop(), memoryview(b"")
        self._halt, self._asked = threading.Event(), None

    def read(self, size: int) -> bytes:
        if not self._left:
            self._asked = asyncio.run_coroutine_threadsafe(self._more(), self._loop)
            if self._halt.is_set():
                self._asked.cancel()
            self._left = memoryview(self._asked.result())
        piece, self._left = self._left[:size], self._left[size:]
        return bytes(piece)

    async def _more(self) -> bytes:
        return await anext(self._flow, b"")

    def stop(self) -> None:
        self._halt.set()
        if self._asked is not None:
            self._asked.cancel()


async def _take(node: dict, path: str, put: Callable[[_Pull], dict[str, Any]], say: Say, *, owner: int | None = None,
                skip_rebuilt: bool = False, undo: Callable[[dict[str, Any]], None] | None = None) -> dict[str, Any]:
    async with DeskLink(node, owner) as link, contextlib.aclosing(_pieces(link, path, say, skip_rebuilt)) as flow:
        pull = _Pull(flow)
        return await save._disk(put, pull, stop=pull.stop, undo=undo)  # noqa: SLF001


async def take_file(machine: str, path: str, box: Path, limit: int) -> tuple[Path, str]:
    """相手のファイル 1 つを box（作ってある空のフォルダ）へ取る。答えは、置いた場所と元の名前。会話の添付が使う。"""
    node = await reach(machine)
    card = await _take(node, path, lambda pull: tree.unpack(pull, box, one_file=limit), lambda *_: None)
    return box / tree.DATA, card["name"]


# ---- 手元 → 相手 ----

def _need_hand(node: dict) -> None:
    if not nodes.is_hand(node):
        raise RemoteError("lender_not_hand", f"{node['name']} は手元の機械として扱われていないため、ファイルを送れません（{nodes.effective_trust(node)[1]}）", 403)


async def _give(node: dict, path: str, folder: str, name: str, say: Say, skip_rebuilt: bool, owner: int | None) -> dict[str, Any]:
    _need_hand(node)
    say("中身を確かめています")
    pack, halt = await asyncio.to_thread(tree.Pack, path, skip_rebuilt=skip_rebuilt), threading.Event()
    try:
        if pack.size > lending.UPLOAD_TOTAL_LIMIT:
            raise tree.TreeError(f"ほかの機械へ一度に送れるのは {lending.UPLOAD_TOTAL_LIMIT // 1024**3} GB までです。中のフォルダを分けて写してください")
        async with DeskLink(node, owner) as link:
            digest = await save._disk(pack.sha256, halt.is_set, stop=halt.set)  # noqa: SLF001
            try:
                upload_id = await remote_run.upload(link, pack.read, name, pack.size, digest, say)
            except RemoteError as exc:
                if exc.code == "upload_not_found":              # 送っている間に、預かりが捨てられた。許可が切れたのなら、その理由にする
                    await reach(node["id"])
                raise
            while True:
                answer = await link.patiently("POST", "/desk/tree", json={"upload_id": upload_id, "path": folder}, say=say, through_busy=True)
                if answer.get("state") == "succeeded" and isinstance(answer.get("result"), dict):
                    return answer["result"]
                if answer.get("state") not in ("queued", "running"):
                    raise RemoteError("copy_failed", f"{node['name']}: {str(answer.get('error') or '写せませんでした')[:300]}")
                say(f"{node['name']} で広げています", answer.get("completed"), answer.get("total"))
    except BaseException:
        if not jobs.is_shutting_down():            # 再起動なら、送った分を残して続きから
            await asyncio.wait({remote_run._spawn(_withdraw(node, name))}, timeout=remote_run.CANCEL_WAIT_S)  # noqa: SLF001
        raise
    finally:
        pack.close()


async def _withdraw(node: dict, name: str) -> None:
    """やめたことを相手へ伝え、送った分を消してもらう。伝わらなくても、相手が 3 日で消す。"""
    with contextlib.suppress(RemoteError):
        async with DeskLink(node) as link:
            await link.patiently("DELETE", "/desk/tree", params={"name": name}, through_busy=True)


# ---- Job ----

def _runner(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    token = str(params.get("token") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        raise ValueError("写しの Job の引数がありません")
    path, folder, lean = str(params["path"]), str(params["folder"]), params.get("skip_rebuilt") is True

    async def run(job: jobs.Job) -> dict[str, Any]:
        node = await remote.lender(str(params["machine"]))

        def say(text: str, done: int | None = None, total: int | None = None) -> None:
            nodes.state(node["id"]).last_used = time.monotonic()       # 写している間は、自動で眠らせない
            before = job.progress if done is None else {}
            job.set_progress(text, before.get("completed", done), before.get("total", total))

        if params["to_here"]:
            place = await asyncio.to_thread(tree.destination, folder)
            made = await _take(node, path, lambda pull: tree.receive(pull, place, token), say, owner=job.owner_user_id, skip_rebuilt=lean,
                               undo=lambda made: tree.clear(Path(made["path"])))
        else:
            made = await _give(node, path, folder, f"{SENT}{token}.tar", say, lean, job.owner_user_id)
        if made.get("skipped_count"):
            names = "、".join(f"{row['path']}（{row['why']}）" for row in made["skipped"][:20])
            job.log(f"写さなかった物が {made['skipped_count']} 個あります: {names}")
        if made.get("rebuilt"):
            job.log(f"{'・'.join(made['rebuilt'])} は入れていません。写した先で作り直せます")
        return {**made, "machine": HERE if params["to_here"] else node["id"]}

    return run


def _title(params: dict[str, Any]) -> str:
    return f"{Path(str(params.get('path') or '')).name} を{params.get('name') or 'ほかの機械'}{'から' if params.get('to_here') else 'へ'}写す"


def _cleanup(params: dict[str, Any]) -> None:
    """落ちた後に続きをやめたとき、広げかけの物を消す（手元へ写すときだけ。相手の物は、相手が消す）。"""
    if params.get("to_here") and re.fullmatch(r"[0-9a-f]{32}", token := str(params.get("token") or "")):
        tree.clear(tree.box_in(tree.destination(str(params["folder"])), token))


jobs.register_resumable(KIND, _runner, title=_title, cleanup=_cleanup)
jobs.limit_active(KIND, 2)


async def start(source: tuple[str, str], target: tuple[str, str], owner_user_id: int, *, skip_rebuilt: bool = False) -> jobs.Job:
    """(機械, 道) から (機械, 入れ先のフォルダ) への写しを始める。始める前に分かる間違いは、ここで断る。skip_rebuilt なら、作り直せる部品（node_modules など）を除く。"""
    to_here = target[0] == HERE
    if to_here == (source[0] == HERE):
        raise RemoteError("same_side", "写す元と入れ先の、どちらか片方だけをほかの機械にしてください", 422)
    if to_here:
        await asyncio.to_thread(tree.destination, target[1])
    else:
        await asyncio.to_thread(files.resolve_tree, source[1])
    node = await reach(source[0] if to_here else target[0])
    if not to_here:
        _need_hand(node)
    params = {"to_here": to_here, "machine": node["id"], "name": str(node["name"]), "path": source[1], "folder": target[1], "token": uuid.uuid4().hex,
              "skip_rebuilt": skip_rebuilt}
    return jobs.create(KIND, _title(params), _runner(params), owner_user_id=owner_user_id, resume=params)
