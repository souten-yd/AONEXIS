"""貸す側 1 台へ仕事を頼む口（/lend/work…。約束は docs/distributed-work.md の「貸す側の口」）。

起こす・許可・通信は addons/remote.Link、送る・受け取るは addons/remote_run の部品を使う。作業場所は 1 回だけ送り、動いている仕事は 1 本の要求で待つ。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from app.addons import remote, remote_run
from app.addons.remote import Link, RemoteError, opaque
from app.commander import team_bundle
from app.work.source import Source
from app.work.units import Inside, Prepare, Result, Unit

logger = logging.getLogger(__name__)

WAIT_S = remote.WATCH_S
TAIL_MAX = 8 * 1024
FILES_MAX = 10_000
FILES_TOTAL_MAX = 1024 ** 3 + 256 * 1024 ** 2        # collect の上限に、記録と差分の分を足した大きさ
CANCEL_WAIT_S = 3.0
RUNNING = frozenset({"preparing", "running"})
ENDED = frozenset({"passed", "failed", "error", "canceled"})
Say = Callable[..., None]

_inside = TypeAdapter(Inside).validate_python
_ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_background: set[asyncio.Task] = set()


class Full(Exception):
    """相手の枠が埋まっている。頼んだ仕事は始まっていない。"""

    def __init__(self, retry_after: float) -> None:
        super().__init__()
        self.retry_after = retry_after


def plain(text: object, limit: int = TAIL_MAX) -> str:
    """相手から来た文字を、そのまま画面と端末へ出せる形にする（色の指定・制御文字を除き、終わりの limit 文字だけ）。"""
    return _CONTROL.sub("", _ANSI.sub("", str(text or "").replace("\r\n", "\n").replace("\r", "\n")))[-limit:]


class Borrowed:
    """借りている機械 1 台。`async with` の間だけ使う。"""

    def __init__(self, node: dict, run_id: str, source: Source, *, local_only: bool, say: Say) -> None:
        self.link, self.source, self.run_id, self.local_only, self.say = Link(node), source, run_id, local_only, say
        self.tree = ""
        self._asked: dict[str, dict[str, Any]] = {}              # 答えを受け取り終えていない頼み: key → 頼んだ中身と run の id
        self._waiting: dict[str, tuple[asyncio.Future, Callable[[str], None]]] = {}
        self._follower: asyncio.Task | None = None

    async def __aenter__(self) -> "Borrowed":
        await self.link.__aenter__()
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._follower is not None:
            self._follower.cancel()
        self._fail(RemoteError("lender_lost", f"{self.link.name} で動かすのをやめました"))
        # 途中でやめた・切れた。こちらが待っていない仕事を、相手で走らせ続けない
        await self.stop(list(self._asked))
        await self.link.__aexit__(*exc)

    async def send(self) -> None:
        """作業場所を用意する。相手が前に受けた中身があれば、足りない分だけを送る。"""
        body = {"key": self.source.key, "project": {"id": self.source.id, "name": self.source.path.name[:200]}, "base": self.source.commit, "have": ""}
        self.say("作業場所を用意しています")
        answer = await self.link.patiently("POST", "/work/trees", json=body, say=self.say)
        self.tree, have = opaque(answer.get("tree")), str(answer.get("have") or "")
        if answer.get("ready") is True:
            return
        for wanted in dict.fromkeys((have, "")):
            used, bundle = await self.source.bundle(wanted)
            upload = await self._upload(bundle.path, bundle.size, bundle.sha256)
            try:
                await self.link.patiently("POST", f"/work/trees/{self.tree}/bundle", json={"upload_id": upload}, say=self.say)
                return
            except RemoteError as exc:
                if not used or exc.status >= 500:        # 前に受けた物が消えていたら、初めから全部を送り直す
                    raise
        raise RemoteError("upload_failed", f"{self.link.name} へ作業場所を渡せませんでした")

    async def _upload(self, path: Path, size: int, digest: str) -> str:
        fd = await asyncio.to_thread(os.open, path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            return await remote_run.upload(self.link, fd, "work.bundle", size, digest, lambda _said, done=None, total=None: self.say("作業場所を送っています", done, total))
        finally:
            await asyncio.to_thread(os.close, fd)

    async def run(self, unit: Unit, prepare: Sequence[Prepare], attempt: int, folder: Path, on_state: Callable[[str], None]) -> Result:
        """仕事を 1 つ頼み、終わるまで待って、できた物を folder に受け取る。"""
        key = f"{self.run_id}:{unit.id}:{attempt}"
        body = {"key": key, "tree": self.tree, "unit": unit.model_dump(mode="json"), "prepare": [one.model_dump(mode="json") for one in prepare],
                "local_only": self.local_only}
        asked = self._asked[key] = {"body": body, "run": ""}
        try:
            view = self._checked(await self.link.patiently("POST", "/work/runs", json=body, say=self.say))
        except RemoteError as exc:
            if exc.code != "lender_lost":
                self._asked.pop(key, None)         # 断られた。始まっていない
            if exc.code == "work_full":
                raise Full(float(exc.data.get("retry_after") or 5)) from exc
            raise
        asked["run"] = view["run"]
        if key not in self._asked:                 # 始めた返事を待つ間に、この機械を外した（stop が取り消しを伝えている）。待っても終わりは届かない
            raise RemoteError("lender_lost", f"{self.link.name} で動かすのをやめました")
        if view["state"] in RUNNING:
            view = await self._ended(view["run"], on_state)
        result = await self._receive(view, unit, folder)
        self._asked.pop(key, None)                 # 受け取る間に外したときは、もう無い
        return result

    # ---- 待つ ----

    def _checked(self, view: dict[str, Any]) -> dict[str, Any]:
        opaque(view.get("run"))
        if view.get("state") not in RUNNING | ENDED:
            raise RemoteError("lender_invalid_response", f"{self.link.name} の答えの形が違います")
        return view

    async def _ended(self, run: str, on_state: Callable[[str], None]) -> dict[str, Any]:
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._waiting[run] = (future, on_state)
        if self._follower is None or self._follower.done():
            self._follower = asyncio.create_task(self._follow())
        try:
            return await future
        finally:
            self._waiting.pop(run, None)

    async def _follow(self) -> None:
        """頼んだ仕事が全部終わるまで、変わった物をまとめて受け取る。"""
        after = ""
        try:
            while self._waiting:
                asked = list(self._waiting)        # 答えを待つ間に頼んだ物は、次の回で
                answer = await self.link.patiently("GET", "/work/runs", params={"after": after, "wait": WAIT_S}, timeout=remote.WATCH_TIMEOUT, through_busy=True, say=self.say)
                self.say("")                       # 通じている（切れていた間の文を消す）
                after = str(answer.get("revision") if answer.get("revision") is not None else "")
                views = {str(view.get("run")): self._checked(view) for view in answer.get("runs") or [] if isinstance(view, dict)}
                for run in asked:
                    if run in self._waiting and run not in views:           # 一覧から消えた（終わって、片付きかけている）物は、1 つずつ聞く
                        views[run] = self._checked(await self.link.patiently("GET", f"/work/runs/{run}", through_busy=True, say=self.say))
                for run, (future, on_state) in list(self._waiting.items()):
                    if run not in views or future.done():
                        continue
                    if views[run]["state"] in ENDED:
                        future.set_result(views[run])
                    else:
                        on_state(views[run]["state"])
        except Exception as exc:  # noqa: BLE001 - 待っている仕事の全部へ、同じ理由を返す
            self._fail(exc)

    def _fail(self, exc: Exception) -> None:
        for future, _on_state in self._waiting.values():
            if not future.done():
                future.set_exception(exc)

    # ---- 受け取る ----

    async def _receive(self, view: dict[str, Any], unit: Unit, folder: Path) -> Result:
        error = view["error"] if isinstance(view.get("error"), dict) else {}
        code, exit_code, seconds = str(error.get("code") or ""), view.get("exit_code"), view.get("seconds")
        result = Result(state=view["state"], exit_code=exit_code if isinstance(exit_code, int) else None, seconds=max(0.0, float(seconds or 0)),
                        tail=plain(view.get("tail")), code=code if remote.CODE.fullmatch(code) else "", message=plain(error.get("message"), 500))
        try:
            result.files = await self._files(view, folder)
        except (RemoteError, OSError) as exc:
            if unit.collect or unit.changes or getattr(exc, "code", "") == "lender_lost":
                raise exc if isinstance(exc, RemoteError) else RemoteError("receive_failed", f"できた物を置けません: {exc}", 409) from exc
            result.message = result.message or f"記録を受け取れませんでした: {exc}"
        else:
            with contextlib.suppress(RemoteError):         # 知らせが届かなければ、相手が期限で片付ける
                await self.link.call("POST", f"/work/runs/{view['run']}/received")
        return result

    async def _files(self, view: dict[str, Any], folder: Path) -> list[str]:
        items = [item for item in view.get("files") or [] if isinstance(item, dict)]
        try:
            files = [(opaque(item.get("id")), _inside(str(item.get("name"))), int(item["size"]), str(item["sha256"])) for item in items]
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            raise RemoteError("lender_invalid_response", f"{self.link.name} の答えの形が違います") from exc
        if len(files) > FILES_MAX or sum(max(0, size) for _id, _name, size, _digest in files) > FILES_TOTAL_MAX or any(size < 0 for _id, _name, size, _digest in files):
            raise RemoteError("response_too_large", f"{self.link.name} が返した物が大きすぎます", 409)
        for file_id, name, size, digest in files:
            path = folder / name
            await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True, mode=0o700)
            await remote_run.download(self.link, f"/work/runs/{view['run']}/files/{file_id}", path, size)
            if await asyncio.to_thread(team_bundle.sha256, path) != digest:
                await asyncio.to_thread(path.unlink)
                raise RemoteError("checksum_mismatch", "受け取った中身が壊れていました（SHA-256 が違います）")
        return [name for _id, name, _size, _digest in files]

    # ---- 止める ----

    async def stop(self, keys: Sequence[str]) -> None:
        """頼んだ仕事を、相手でも止める。長くは待たない（通じなければ、裏で伝え続ける）。"""
        waiting = [item for key in keys if (item := self._asked.pop(key, None)) is not None]
        if waiting:
            task = asyncio.ensure_future(_cancel(self.link.node, waiting))
            _background.add(task)
            task.add_done_callback(_background.discard)
            await asyncio.wait({task}, timeout=CANCEL_WAIT_S)


async def _cancel(node: dict, asked: list[dict[str, Any]]) -> None:
    try:
        async with Link(node) as link:
            for item in asked:                     # 始めた返事を受け取る前にやめたときは、同じ key で聞き直して id を知る
                run = item["run"] or opaque((await link.patiently("POST", "/work/runs", json=item["body"])).get("run"))
                await link.patiently("POST", f"/work/runs/{run}/cancel", through_busy=True)
                with contextlib.suppress(RemoteError):     # 結果は要らない。すぐ片付けて、眠ってよい
                    await link.call("POST", f"/work/runs/{run}/received")
    except RemoteError as exc:
        logger.warning("仕事の取り消しを伝えられません node=%s code=%s", node["id"], exc.code)
