"""借りている Add-on の実行と受け取り（約束は docs/addon-lending.md の「借りる側」「受け取り」）。

起こす → 資料を送る → 始める → 様子を待つ → 受け取る。頼んだ側の Job には段を出し続け、取り消しは貸す側へも伝える。
受け取りに失敗しても、できあがった仕事は失敗にしない（理由を Job に残して控えておき、次に相手が起きたとき・開いたときに取り直す）。

相手がゲーム・配信を始めて止まったら（docs/design-power-and-handover.md 4.2）: 同じ Add-on を貸してくれる別の機械があれば、そこで最初からやり直す。
無ければ、始めていた仕事は「ゲームが終わるのを待っています」として待ち、終わったら同じ機械で最初からやり直す。どちらも 1 回だけ。
待つのは、様子を出せる Job がある頼みだけ。無い頼み（ワークフロー・委任・CLI）は待たずに、理由と「ゲームが終わってから」を返す。
やり直すのは頼んだ側（ここ）だけで、貸す側は止まった仕事を自分からは再開しない。印（key）は回ごとに新しいので、同じ回が 2 度動くことは無い。
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import functools
import io
import itertools
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

import httpx

from app.addon_runtime import grants
from app.addon_runtime.auth import RuntimePrincipal
from app.addons import inbox, registry, remote
from app.addons.remote import Link, RemoteError, opaque
from app.jobs import service as jobs
from app.models_mgmt import nodes
from app.security import offline

logger = logging.getLogger("control_deck.addons.remote")

KINDS = frozenset({"agent_tools", "workflow_executors", "commands", "context_actions"})
CHUNK = 4 * 1024 * 1024
POLL_WAIT_S = remote.WATCH_S
TICK_S = 5.0
CANCEL_WAIT_S = 3.0
RETRY_EVERY_S = 300.0          # 受け取れなかった物を、相手が起きている間に取り直す最初の間隔（続けて失敗したら倍に延ばす）
RETRY_MAX_S = 6 * 3600.0
KEEP_WAITING_S = 3 * 86400     # 貸す側の渡す箱と同じ長さ
MAX_WAITING = 200
HANDOVERS = 1                  # 相手のゲームで止まった仕事を、やり直す回数
YIELD_WAIT_S = 6 * 3600.0      # ゲームが終わるのを待つ上限
YIELD_POLL_S = 15.0
CUT_SHORT = frozenset({"interrupted", "lender_lost", "lender_unreachable"})      # 相手が落ちた・切れた（ゲームで落とされたのかは、機械の様子で見分ける）
FINISHED = frozenset({"succeeded", "failed", "canceled"})
PHASES = {"waiting_resource": "GPU の順番を待っています", "starting": "準備しています", "generating": "作っています",
          "postprocess": "仕上げています", "validate": "確かめています", "package": "まとめています"}
_CONTENT_TYPE = re.compile(r"[A-Za-z0-9.+-]{1,64}/[A-Za-z0-9.+-]{1,64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_serial = itertools.count(1)
_background: set[asyncio.Task] = set()
_resuming: set[str] = set()
_receiving: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()      # 同じ貸し出しの物を、2 か所から同時に書かない


def _spawn(work: Awaitable[Any]) -> asyncio.Task:
    task = asyncio.ensure_future(work)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def _job_of(subject: str) -> str:
    return subject.rsplit(":", 1)[-1] if subject.startswith(("job:", "delegated:")) else ""


class _Watch:
    """頼んだ側の Job。自分の Job（job:<id>）には段を書き、委任（delegated:…:<id>）は取り消されたかを見るだけ。"""

    def __init__(self, subject: str, machine: str = "") -> None:
        self.machine = machine                 # 頼んだ機械の名前（Job に出す）
        self._writes = subject.startswith("job:")
        self.job_id = _job_of(subject)
        self.job = jobs.get(self.job_id) if self.job_id else None
        self.local_only = bool(self.job is not None and self.job.local_only)
        self._shown: tuple[Any, ...] = ("始めています",)

    @property
    def shows(self) -> bool:
        """待っている様子を、人が見る Job に出せるか。"""
        return self.job is not None and self._writes

    def key(self) -> str:
        """同じ頼みを 2 度始めないための印（借りる側の Job と通し番号）。"""
        return f"{self.job_id or uuid.uuid4().hex}:{next(_serial)}"

    def say(self, status: str, completed: int | None = None, total: int | None = None) -> None:
        self._shown = (status, completed, total)
        self.tick()

    def tick(self) -> None:
        """Job に「動いている」と伝える（伝えないと wait_agent_tool_job が無言とみなして切る）。取り消されていたら止める。"""
        if self.job is None:
            return
        if self.job.status not in ("queued", "running"):
            raise RemoteError("canceled", "Job が取り消されました", 409)
        if self._writes and self.job.resource_broker is None:
            self.job.set_progress(*self._shown, machine=self.machine, lost=self._shown[0] == remote.cut(self.machine))

    def log(self, message: str, code: str) -> None:
        """理由を Job に残す。書ける Job が無ければ、符号だけをサーバーのログへ（ファイルの名前や Add-on の文は書かない）。"""
        if self.job is not None and self._writes:
            self.job.log(message)
        else:
            logger.info("借りた Add-on の実行か受け取りに失敗がありました code=%s", code)


# ---- 渡す資料 ----

class _Papers:
    """渡す資料と書き出し先。頼みの始めに確かめて開き、その仕事が終わるまで持つ。

    相手のゲームが終わるのを待つと（最長 YIELD_WAIT_S）、資料の期限（1 時間。委任は 10 分・預かり物は 30 分）が先に切れ、やり直しが必ず失敗する。
    期限を延ばすのではなく、期限のうちに読んだ物を、同じ仕事の中でだけ使い直す。やり直しのたびに、期限のほかは全部確かめ直す:
    Add-on が有効で権限があること・持ち主・（預かり物なら）Job・選んだときのままのファイルであること。"""

    def __init__(self, addon_id: str, refs: list[str], *, subject: str, actor_user_id: int | None, grant_ids: tuple[str, ...] | None) -> None:
        self._addon_id, self._refs, self._subject, self._actor = addon_id, refs, subject, actor_user_id
        self._grant_ids = frozenset(grant_ids) if grant_ids is not None else None
        self._held: dict[str, dict[str, Any]] = {}
        self._open: dict[str, tuple[io.FileIO, int, str]] = {}
        self._again = False                    # やり直しか

    def check(self) -> dict[str, dict[str, Any]]:
        """入力の中の grant。確かめは、Add-on が自分で読むときと同じ（grants.load）。2 回目からは、始めに読んだ物を期限のほかだけ確かめ直す。"""
        row = registry.status(self._addon_id)
        if self._again and not row["enabled"]:
            raise RemoteError("addon_disabled", "待っている間に、この拡張機能が無効になりました", 409)
        capabilities = frozenset(row["granted_capabilities"])
        principal = RuntimePrincipal(addon_id=self._addon_id, subject=self._subject, actor_user_id=self._actor, grant_ids=self._grant_ids,
                                     expires_at=int(time.time()) + 60, granted_capabilities=capabilities, active=True)
        for ref in self._refs:
            try:
                value = self._held.get(ref)
                if value is None:
                    value = grants.load(ref, principal)
                else:
                    grants.check_holder(value, principal)
                if not (ref in self._open and value.get("staged")):        # 開いてある預かり物は、期限の掃除で名前が消えていてもよい（中身は変えられない）
                    grants.resolved_grant(value)
            except grants.GrantError as exc:
                raise RemoteError("grant_unavailable", f"渡す資料を読めません: {exc}", 403) from exc
            if ("files.pick" if value["kind"] == "read" else "files.export") not in capabilities:
                raise RemoteError("capability_not_granted", "この Add-on は、ファイルの受け渡しを宣言していません", 403)
            self._held[ref] = value
        self._again = True
        return dict(self._held)

    def open(self, ref: str) -> tuple[int, int, str]:
        """資料を開く（選んだ後に差し替えられていないこと）。(fd, 大きさ, SHA-256)。2 回目からは、開いてある物を返す。"""
        value = self._held[ref]
        if ref not in self._open:
            path = grants.resolved_grant(value)
            stream = io.FileIO(os.open(path, os.O_RDONLY | os.O_NOFOLLOW))       # 途中で取り消されて誰も閉じなくても、捨てられたときに閉じる
            info = os.fstat(stream.fileno())
            if (info.st_dev, info.st_ino) != (value["device"], value["inode"]):
                raise grants.GrantError("grant対象が選択後に変更されました")
            self._open[ref] = stream, info.st_size, grants.file_sha256(path)
        elif not value.get("staged"):
            grants.resolved_grant(value)
        stream, size, digest = self._open[ref]
        return stream.fileno(), size, digest

    def close(self) -> None:
        for stream, _size, _digest in self._open.values():
            stream.close()
        self._open.clear()


async def _guard(node: dict, payload: dict[str, Any], local_only: bool, sends_files: bool) -> None:
    """守る資料は、手元とみなす機械だけ。手元でない機械へは、外部へ出すときと同じ関所（指紋の照合）を通し、ファイルは送らない。"""
    if nodes.is_hand(node):
        return
    reason = nodes.effective_trust(node)[1]
    if local_only or sends_files:
        raise RemoteError("lender_not_hand", f"{node['name']} は手元の機械として扱われていないため、"
                          f"{'守る資料' if local_only else 'ファイル'}を渡せません（{reason}）", 403)
    from app.models_mgmt import content_guard

    try:
        offline.ensure_external_allowed("ほかの機械の Add-on")
        matched, _docs = await asyncio.to_thread(
            content_guard.inspect, {"messages": [{"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]},
            await content_guard.ensure_ready())
    except (offline.ExternalResearchBlocked, content_guard.IndexUnavailable) as exc:
        raise RemoteError("protected_content", str(exc) or content_guard.REFUSAL, 403) from exc
    if matched:
        raise RemoteError("protected_content", content_guard.REFUSAL, 403)


async def _send(link: Link, papers: _Papers, ref: str, name: str, watch: _Watch) -> str:
    """資料を 1 つ渡す。4 MiB ずつ、切れたら続きから。貸す側に同じ中身があれば送らない。"""
    try:
        fd, size, digest = await asyncio.to_thread(papers.open, ref)
    except (OSError, grants.GrantError) as exc:
        raise RemoteError("grant_unavailable", f"渡す資料を読めません: {exc}", 403) from exc
    return await upload(link, fd, name, size, digest, watch.say)


async def upload(link: Link, source: int | Callable[[int, int], bytes], name: str, size: int, digest: str, say: Callable[..., None]) -> str:
    """開いたファイル（か、長さと位置を渡すと中身を返す物）を 1 つ送り、upload の id を返す（Nexarch のチームの束も同じ道で送る。commander/remote_teams.py）。"""
    read = functools.partial(os.pread, source) if isinstance(source, int) else source
    answer = await link.patiently("POST", "/uploads", json={"name": name, "size": size, "sha256": digest}, say=say)
    upload_id, received, stuck = opaque(answer.get("upload_id")), _count(answer.get("received")), 0
    ahead = min(_count(answer.get("ahead") or 1), 8)          # 返事を待たずに送ってよい数（貸す側が決める。古い版は 1 つずつ）
    flying: collections.deque[tuple[int, asyncio.Task[int]]] = collections.deque()

    async def put(offset: int, chunk: bytes) -> int:
        try:
            answer = await link.patiently("PUT", f"/uploads/{upload_id}", params={"offset": offset}, content=chunk, say=say)
        except RemoteError as exc:
            if exc.code != "upload_offset":
                raise
            answer = exc.data                                 # 届いていたのに返事だけ失われた。貸す側の長さから続ける
        return _count(answer.get("received"))

    sent = received
    try:
        while received < size:
            say("資料を送っています", received, size)
            while sent < size and len(flying) < ahead:
                chunk = await asyncio.to_thread(read, min(CHUNK, size - sent), sent)
                if not chunk:
                    raise RemoteError("grant_unavailable", "渡す資料が、送っている間に変わりました", 409)
                flying.append((sent + len(chunk), asyncio.create_task(put(sent, chunk))))
                sent += len(chunk)
            before, (end, first) = received, flying.popleft()
            received = await first
            if received < end:                                # 途中が抜けた。先に送った分も捨て、貸す側の長さから送り直す
                await asyncio.gather(*(task for _, task in flying), return_exceptions=True)
                flying.clear()
                ahead = 1
            if not flying:
                sent = received
            stuck = 0 if received > before else stuck + 1
            if stuck > 3 or received > size:
                raise RemoteError("upload_failed", f"{link.name} へ資料を送れませんでした")
    finally:
        for _, task in flying:
            task.cancel()
        await asyncio.gather(*(task for _, task in flying), return_exceptions=True)
    return upload_id


def _count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise RemoteError("lender_invalid_response", "貸す側の答えの形が違います")


# ---- 実行 ----

class _Run:
    """貸し出し 1 回。途中でやめても貸す側へ伝えられるよう、頼んだ中身と id を持つ。"""

    def __init__(self, link: Link, watch: _Watch) -> None:
        self.link, self.watch = link, watch
        self.body: dict[str, Any] | None = None
        self.view: dict[str, Any] = {}

    async def start(self, body: dict[str, Any]) -> None:
        self.body = body
        try:
            self._take(await self.link.patiently("POST", "/runs", json=body, say=self.watch.say))
        except RemoteError as exc:
            if exc.code != "lender_lost":
                self.body = None               # 断られた。始まっていないので、取り消しも送らない
            raise

    async def follow(self) -> dict[str, Any]:
        while self.view["state"] not in FINISHED:
            self._show()
            self._take(await self.link.patiently(
                "GET", f"/runs/{self.view['run_id']}", params={"after": self.view.get("revision", 0), "wait": POLL_WAIT_S},
                timeout=remote.WATCH_TIMEOUT, through_busy=True, say=self.watch.say))
        return self.view

    def _take(self, view: dict[str, Any]) -> None:
        opaque(view.get("run_id"))
        if view.get("state") not in FINISHED | {"queued", "running"}:
            raise RemoteError("lender_invalid_response", f"{self.link.name} の答えの形が違います")
        self.view = view

    def _show(self) -> None:
        progress = self.view.get("progress") if isinstance(self.view.get("progress"), dict) else {}
        phase = str(self.view.get("phase") or progress.get("status") or "")
        said = PHASES.get(phase) or ("順番を待っています" if self.view["state"] == "queued" else "動かしています")
        done, total = (value if isinstance(value, int) else None for value in (progress.get("completed"), progress.get("total")))
        self.watch.say(f"{self.link.name}: {said}", done, total)

    async def cancel(self) -> None:
        """やめたことを貸す側へ伝える。始めた返事を受け取る前にやめたときは、同じ key で聞き直して id を知る。"""
        if self.body is None or self.view.get("state") in FINISHED:
            return
        try:
            async with Link(self.link.node) as link:
                run_id = self.view.get("run_id") or opaque((await link.patiently("POST", "/runs", json=self.body)).get("run_id"))
                await link.patiently("POST", f"/runs/{run_id}/cancel", through_busy=True)
        except RemoteError as exc:
            logger.warning("貸し出しの取り消しを伝えられません node=%s code=%s", self.link.node["id"], exc.code)


async def _ticking(work: Awaitable[Any], tick: Callable[[], None]) -> Any:
    """待っている間も TICK_S ごとに tick を呼ぶ。"""
    task = asyncio.ensure_future(work)
    try:
        while not task.done():
            tick()
            await asyncio.wait({task}, timeout=TICK_S)
        return task.result()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task


async def invoke(machine: str, kind: str, addon_id: str, contribution_id: str, payload: dict[str, Any], refs: list[str], *,
                 subject: str, actor_user_id: int | None, grant_ids: tuple[str, ...] | None, local_only: bool) -> dict[str, Any]:
    """借りている Add-on を動かし、答えを返す。相手がゲーム・配信で止まったときだけ、別の機械か、ゲームの後の同じ機械で、最初からやり直す。"""
    papers = _Papers(addon_id, refs, subject=subject, actor_user_id=actor_user_id, grant_ids=grant_ids)
    try:
        return await _until_done(machine, kind, addon_id, contribution_id, payload, papers, subject=subject, actor_user_id=actor_user_id, local_only=local_only)
    finally:
        papers.close()


async def _until_done(machine: str, kind: str, addon_id: str, contribution_id: str, payload: dict[str, Any], papers: _Papers, *,
                      subject: str, actor_user_id: int | None, local_only: bool) -> dict[str, Any]:
    tried = [machine]
    while True:
        try:
            return await _invoke(tried[-1], kind, addon_id, contribution_id, payload, papers, subject=subject, actor_user_id=actor_user_id,
                                 local_only=local_only)
        except RemoteError as exc:
            if len(tried) > HANDOVERS or not (reason := await _yielded(tried[-1], exc)):
                raise
            node = await remote.lender(tried[-1])
            watch = _Watch(subject, str(node["name"]))
            said = "ゲーム" if reason == "gaming" else "配信"
            if other := await _other_lender(addon_id, tried, local_only or watch.local_only):
                watch.log(f"{node['name']} で{said}が始まったので、{other['name']} で最初からやり直します", "handed_over")
                tried.append(other["id"])
            elif exc.data.get("started") and not watch.shows:
                # 待っている様子を出せる Job が無い（ワークフロー・コマンド・委任・CLI）。黙って何時間も待たせず、理由と、いつやり直せるかを返す
                raise RemoteError("lender_busy", f"{node['name']} で{said}が始まったので、途中で止めました。同じ拡張機能を貸してくれる機械がほかに無いので、"
                                  f"{said}が終わってから、もう一度頼んでください（終わったかは、設定の「別の機械」で分かります）", 503,
                                  data={**exc.data, "reason": reason, "retry": "after_game"}) from exc
            elif exc.data.get("started"):
                watch.log(f"{node['name']} で{said}が始まりました。終わるのを待って、最初からやり直します", "waiting_game")
                await _until_free(node, watch, said, exc)
                tried.append(tried[-1])
            else:
                raise


async def _yielded(machine: str, exc: RemoteError) -> str:
    """相手がゲーム・配信に明け渡したための失敗か（gaming・streaming。違えば空）。"""
    if exc.code == "lender_busy":
        return str(exc.data.get("reason") or "") if exc.data.get("reason") in remote.PLAYING else ""
    if exc.code not in CUT_SHORT or (node := nodes.get(machine)) is None:
        return ""
    await nodes.probe(node)
    state = nodes.state(machine)
    return state.busy_reason if state.busy and state.busy_reason in remote.PLAYING else ""


async def _other_lender(addon_id: str, tried: list[str], local_only: bool) -> dict[str, Any] | None:
    """同じ Add-on を貸してくれる、まだ試していない別の機械（仕事の配り方の候補と同じ見方。起きている機械が先）。"""
    from app.placement import choose, machines as places, pick
    from app.placement.store import Setting

    rows = await places.listing()
    refused = choose.choose(rows, [choose.Task()], Setting(), kind=f"addon:{addon_id}", local_only=local_only, by=await asyncio.to_thread(pick.asker)).refused
    able = [row for row in rows if not row["here"] and row["id"] not in tried and row["id"] not in refused and (row["awake"] or row["wakeable"])]
    return min(able, key=lambda row: not row["awake"], default=None)


async def _until_free(node: dict, watch: _Watch, said: str, why: RemoteError) -> None:
    """相手のゲーム・配信が終わるまで待つ（Job を取り消せば、すぐ止まる）。上限を過ぎたら、元の失敗で終わる。"""
    deadline = time.monotonic() + YIELD_WAIT_S
    while True:
        watch.say(f"{said}が終わるのを待っています")
        await asyncio.sleep(YIELD_POLL_S)
        await nodes.probe(node)
        state = nodes.state(node["id"])
        if state.healthy and not state.busy:
            return
        if time.monotonic() >= deadline:
            raise why


async def _invoke(machine: str, kind: str, addon_id: str, contribution_id: str, payload: dict[str, Any], papers: _Papers, *,
                  subject: str, actor_user_id: int | None, local_only: bool) -> dict[str, Any]:
    """借りている Add-on を 1 回動かし、答え（Add-on の答えのまま）を返す。papers は payload の中の grant。"""
    if kind not in KINDS:
        raise RemoteError("contribution_unavailable", "この操作は、ほかの機械の Add-on では使えません", 409)
    node = await remote.lender(machine)
    if payload.get("context", {}).get("type", "file") != "file":
        raise RemoteError("invalid_context", f"{node['name']} の Add-on には、この機械の project・workflow・job を渡せません", 422)
    watch = _Watch(subject, str(node["name"]))
    held = await asyncio.to_thread(papers.check)
    local_only = (local_only or watch.local_only or offline.in_confidential_scope()
                  or any(value.get("local_only") for value in held.values()))
    reads = {ref: value for ref, value in held.items() if value["kind"] == "read"}
    exports = {ref: value for ref, value in held.items() if value["kind"] == "export"}
    await _guard(node, payload, local_only, bool(reads))
    from app.placement import pick

    need = await pick.need_of(f"addon:{addon_id}", node, local_only=local_only)
    async with Link(node) as link:
        run = _Run(link, watch)

        async def work() -> dict[str, Any]:
            await remote.ready(link, watch.say, owner=actor_user_id, need=need)
            uploads = {ref: await _send(link, papers, ref, str(value["name"]), watch) for ref, value in reads.items()}
            await run.start({"addon": addon_id, "kind": kind, "contribution": contribution_id, "payload": payload, "key": watch.key(),
                             "uploads": uploads, "exports": list(exports), "local_only": local_only})
            view = await run.follow()
            if view["state"] != "canceled":
                await _collect(link, watch, view, addon_id=addon_id, tool=(kind, contribution_id), owner_user_id=actor_user_id, local_only=local_only, exports=exports)
            return view

        def tick() -> None:
            nodes.state(node["id"]).last_used = time.monotonic()      # 使っている間は、自動で眠らせない
            watch.tick()

        try:
            view = await _ticking(work(), tick)
        except BaseException as exc:
            # 取り消し・通信切れ・こちらの失敗のどれでも、貸す側で走り続けさせない。伝わるまでは待たせすぎない
            await asyncio.wait({_spawn(run.cancel())}, timeout=CANCEL_WAIT_S)
            if isinstance(exc, RemoteError) and run.body is not None:
                exc.data = {**exc.data, "started": True}
            raise
    if view["state"] == "succeeded" and isinstance(view.get("output"), dict):
        return view["output"]
    if view["state"] == "succeeded":
        raise RemoteError("invalid_response", "execution responseはJSON objectである必要があります")
    failure = view.get("error") if isinstance(view.get("error"), dict) else {}
    code = str(failure.get("code") or "")
    code = "canceled" if view["state"] == "canceled" else code if remote.CODE.fullmatch(code) else "upstream_error"
    if failure.get("message"):
        watch.log(f"{node['name']}: {str(failure['message'])[:200]}", code)
    said = {"canceled": f"{node['name']} の側で取り消されました", "interrupted": f"{node['name']} の AONEXIS が再起動したため中断しました"}.get(code)
    raise RemoteError(code, said or f"拡張機能の実行に失敗しました（{code}）", data={"status": view["state"], "started": True}, upstream_job_id=view.get("job_id"))


# ---- 受け取り ----

def _file_item(raw: dict[str, Any]) -> dict[str, Any]:
    """貸す側が書き出した物 1 つ。書く名前・id・大きさの形を、置く前に確かめる。"""
    name, size, digest = raw.get("name"), raw.get("size"), str(raw.get("sha256") or "")
    if (not isinstance(name, str) or Path(name).name != name or name in {"", ".", ".."} or not _SHA256.fullmatch(digest)
            or not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= grants.MAX_TRANSFER_BYTES):
        raise RemoteError("lender_invalid_response", "受け取る物の形が違います")
    kind = str(raw.get("content_type") or "")
    return {"id": opaque(raw.get("id")), "asset_id": opaque(raw.get("asset_id")), "name": name, "size": size, "sha256": digest,
            "content_type": kind if _CONTENT_TYPE.fullmatch(kind) else "application/octet-stream"}


def _names(output: object, assets: list[str]) -> dict[str, str]:
    """答えの中で、asset の id のいちばん近くに書いてある題名・ファイル名（無い物は入れない）。"""
    found: dict[str, str] = {}
    left: list[tuple[object, str]] = [(output, "")]
    while left:
        value, name = left.pop()
        if isinstance(value, dict):
            said = (value.get(key) for key in ("filename", "file_name", "title", "name", "label"))
            name = next((one.strip() for one in said if isinstance(one, str) and one.strip() and one not in assets), name)
            left += [(one, name) for one in value.values()]
        elif isinstance(value, list):
            left += [(one, name) for one in value]
        elif isinstance(value, str) and name and value in assets:
            found.setdefault(value, name[:200])
    return found


def _tool_title(addon_id: str, kind: str, contribution_id: str) -> str:
    """使った道具の題名（画面の名前）。"""
    try:
        row = registry.status(addon_id)
    except registry.AddonRegistryError:         # 動いている間に外された
        return addon_id
    label = next((item["label"] for item in (row.get("contributions") or {}).get(kind) or [] if item["id"] == contribution_id), "")
    return str((label.get("ja") or label.get("en")) if isinstance(label, dict) else label) or str(row.get("name") or addon_id)


async def _collect(link: Link, watch: _Watch, view: dict[str, Any], *, addon_id: str, tool: tuple[str, str], owner_user_id: int | None,
                   local_only: bool, exports: dict[str, dict[str, Any]]) -> None:
    """できた物を受け取る。受け取れなかった物は、理由を Job に残して控えておく。"""
    files = [item for item in view.get("files") or [] if isinstance(item, dict)]
    assets = [str(item["id"]) for item in view.get("assets") or [] if isinstance(item, dict) and item.get("id")]
    if not files and not assets:
        return
    watch.say("受け取っています", 0, len(files) + len(assets))
    # 書き出し先は、頼んだときに確かめた grant（長い仕事の間に期限が切れても、同じフォルダのままなら置く）
    entry = {"machine": link.node["id"], "node_created_at": link.node.get("created_at"), "addon": addon_id, "run": view["run_id"],
             "job_id": watch.job_id or None, "owner": owner_user_id, "local_only": local_only, "assets": assets, "at": time.time(),
             "files": [{**item, "destination": exports.get(str(item.get("export")))} for item in files]}
    if assets:                                 # 相手がファイル名を付けていない物の名前（答えの中の題名。無ければ、道具の題名と日時）
        plain = f"{await asyncio.to_thread(_tool_title, addon_id, *tool)} {time.strftime('%Y-%m-%d %H時%M分')}"
        entry["names"] = {**dict.fromkeys(assets, plain), **_names(view.get("output"), assets)}
    left = await _receive(link, entry, watch)
    if left is not None:
        await asyncio.to_thread(_remember, left)


async def _receive(link: Link, entry: dict[str, Any], watch: _Watch, why: dict[str, Exception] | None = None) -> dict[str, Any] | None:
    """entry の物を受け取り、受け取れた物だけを貸す側へ知らせる。残り（無ければ None）を返す。何度呼んでもよい。why には、受け取れない理由を asset の id で入れる。"""
    work = [("files", raw, _receive_file) for raw in entry["files"]] + [("assets", raw, _receive_asset) for raw in entry["assets"]]
    got: dict[str, list[str]] = {"files": [], "assets": []}
    left: dict[str, list[Any]] = {"files": [], "assets": []}
    gone = False
    async with _receiving.setdefault(entry["run"], asyncio.Lock()):
        for index, (group, raw, receive) in enumerate(work):
            if not gone:
                watch.say("受け取っています", index, len(work))
                try:
                    await receive(link, entry, raw)
                    got[group].append(raw["id"] if group == "files" else raw)
                    continue
                except Exception as exc:  # noqa: BLE001 - 受け取りの失敗（置き場が無い・同名・切れた・壊れていた）で、できた仕事を失敗にしない
                    name = str(raw.get("name") if group == "files" else raw)[:80]
                    watch.log(f"{link.name} から受け取れませんでした（{name}）: {exc or exc.__class__.__name__}",
                              getattr(exc, "code", "") or exc.__class__.__name__)
                    gone = isinstance(exc, httpx.HTTPError) or getattr(exc, "code", "") in ("lender_lost", "lend_not_approved", "asset_interrupted")
                    if why is not None:
                        why[str(raw.get("asset_id") if group == "files" else raw)] = exc
            left[group].append(raw)            # 相手がいなくなったら、残りで 1 つずつ待ち直さない
        if got["files"] or got["assets"]:
            try:
                await link.call("POST", f"/runs/{entry['run']}/received", json=got)
            except RemoteError as exc:
                logger.info("受け取りを知らせられません node=%s code=%s", link.node["id"], exc.code)
                if exc.transient:              # 知らせるまで貸す側は止まれない。次に通じたときに、もう一度知らせる
                    left = {"files": entry["files"], "assets": entry["assets"]}
    if not left["files"] and not left["assets"]:
        return None
    tries = entry.get("tries", 0)
    return {**entry, **left, "tries": tries + 1, "next_at": time.time() + min(RETRY_MAX_S, RETRY_EVERY_S * 2 ** min(tries, 10))}


def _part(run: str, file_id: str) -> Path:
    """受け取りの途中のファイル。取り直すときに続きから書けるよう、名前は貸し出しと物で決まる。"""
    return grants.output_part(f"borrow-{uuid.uuid5(uuid.NAMESPACE_URL, f'{run}/{file_id}').hex}")


async def _receive_file(link: Link, entry: dict[str, Any], raw: dict[str, Any]) -> None:
    """書き出した物を、頼んだ書き出し先へ置く（途中の名前 → 大きさと SHA-256 → 上書きせずに本当の名前）。"""
    item, destination = _file_item(raw), raw.get("destination")
    if not isinstance(destination, dict):
        raise RemoteError("lender_invalid_response", "頼んでいない書き出し先です")
    known = await asyncio.to_thread(grants.asset_record, item["asset_id"])
    if known is not None and (known.get("addon_id"), known.get("owner_user_id")) == (entry["addon"], destination["owner_user_id"]):
        return                                 # もう受け取っている（知らせだけが届かなかった）
    part = await asyncio.to_thread(_part, entry["run"], item["id"])
    await asyncio.to_thread(lambda: grants.ensure_vacant(grants.resolved_grant(destination), item["name"]))
    await download(link, f"{entry.get('base') or '/runs/' + entry['run']}/files/{item['id']}", part, item["size"])        # base は、貸し出しの外の箱（借りた画面の書き出し。addons/screen.py）
    if await asyncio.to_thread(grants.file_sha256, part) != item["sha256"]:
        await asyncio.to_thread(part.unlink)
        raise RemoteError("checksum_mismatch", "受け取った中身が壊れていました（SHA-256 が違います）")
    await asyncio.to_thread(grants.publish, part, destination, filename=item["name"], job_id=entry["job_id"],
                            content_type=item["content_type"], asset_id=item["asset_id"])


async def download(link: Link, path: str, part: Path, size: int) -> None:
    """part の続きから size まで読む。切れたら、最後に進んでから RECONNECT_S までつなぎ直す。"""
    fd = await asyncio.to_thread(os.open, part, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        offset, line = os.fstat(fd).st_size, remote.Reconnect(link)
        if offset > size:
            offset = 0
        while offset < size:
            try:
                async with link.fetch(path, offset) as response:
                    await link.check(response)
                    if response.status_code == 200:
                        offset = 0             # Range が効かなかった。初めから
                    elif not response.headers.get("content-range", "").startswith(f"bytes {offset}-"):
                        raise RemoteError("lender_invalid_response", "続きの位置が違います")
                    async for chunk in response.aiter_raw(1024 * 1024):          # 圧縮は開かない（Link.fetch も断る）
                        if offset + len(chunk) > size:
                            raise RemoteError("lender_invalid_response", "受け取る物が、知らされた大きさより大きいです")
                        await asyncio.to_thread(os.pwrite, fd, chunk, offset)
                        offset += len(chunk)
                        line.moved()
            except httpx.HTTPError as exc:
                await line.again(exc)
            else:
                if offset < size:
                    raise RemoteError("lender_invalid_response", "受け取った物が、知らされた大きさより小さいです")
        await asyncio.to_thread(os.ftruncate, fd, size)
        await asyncio.to_thread(os.fsync, fd)
    finally:
        await asyncio.to_thread(os.close, fd)


async def _receive_asset(link: Link, entry: dict[str, Any], asset_id: str) -> dict[str, Any]:
    """Add-on 自身の asset を受け取り箱へ写す。"""
    path = f"/assets/{entry['addon']}/{opaque(asset_id)}"
    return await inbox.receive(addon_id=entry["addon"], asset_id=asset_id, owner_user_id=entry["owner"], job_id=entry["job_id"] or "",
                               local_only=entry["local_only"], called=(entry.get("names") or {}).get(asset_id, ""), fetch=lambda offset: link.fetch(path, offset))


# ---- 受け取れなかった物 ----

def _waiting(addon_id: str = "") -> list[dict[str, Any]]:
    rows = remote.load().get("waiting", [])
    return [row for row in rows if isinstance(row, dict) and (not addon_id or row.get("addon") == addon_id)]


def _remember(entry: dict[str, Any]) -> None:
    def change(raw: dict[str, Any]) -> None:
        rows = [row for row in raw.get("waiting", []) if row.get("run") != entry["run"]]
        raw["waiting"] = [*rows, entry][-MAX_WAITING:]
    remote.update(change)


def _settle(run: str) -> None:
    remote.update(lambda raw: raw.update(waiting=[row for row in raw.get("waiting", []) if row.get("run") != run]))


def _give_up(row: dict[str, Any]) -> None:
    """貸す側の渡す箱も空になったので、控えと途中のファイルを片付ける。"""
    for item in row["files"]:
        _part(row["run"], str(item.get("id"))).unlink(missing_ok=True)
    _settle(row["run"])


def abandon(machine: str) -> None:
    """機械の登録か許可を消したので、そこから受け取れずにいた物をあきらめる。"""
    for row in _waiting():
        if row.get("machine") == machine:
            _give_up(row)


def _owed(node: dict, row: dict[str, Any]) -> bool:
    return row.get("machine") == node["id"] and row.get("node_created_at") == node.get("created_at")


def resume_waiting(node: dict) -> None:
    """相手が起きていると分かったときに、受け取れなかった物を裏で取り直す。"""
    if node["id"] not in _resuming:
        _resuming.add(node["id"])
        _spawn(_resume(node)).add_done_callback(lambda _task: _resuming.discard(node["id"]))


async def _resume(node: dict) -> None:
    now = time.time()
    due = [row for row in await asyncio.to_thread(_waiting) if _owed(node, row) and row.get("next_at", 0) <= now]
    for row in due:
        if now - row.get("at", 0) >= KEEP_WAITING_S:
            await asyncio.to_thread(_give_up, row)
            continue
        try:
            async with Link(node) as link:
                left = await _receive(link, row, _Watch(""))
        except RemoteError as exc:
            logger.info("受け取れなかった物を取り直せません node=%s code=%s", node["id"], exc.code)
            return
        await asyncio.to_thread(_remember, left) if left else await asyncio.to_thread(_settle, row["run"])


async def asset(machine: str, addon_id: str, asset_id: str, *, subject: str, actor_user_id: int | None) -> Path:
    """借りている Add-on が作った物の、この機械での場所。まだ受け取っていなければ（寝ていれば起こして）取りに行く。
    受け取れなければ RemoteError か InboxError。"""
    path = await asyncio.to_thread(kept, addon_id, asset_id, actor_user_id)
    if path is not None:
        return path
    node = await remote.lender(machine)
    row = next((row for row in await asyncio.to_thread(_waiting, addon_id) if _owed(node, row) and (
        asset_id in row["assets"] or any(item.get("asset_id") == asset_id for item in row["files"]))), None)
    if row is None:                        # 書き出した物の控えが無い・ほかの人が頼んだ物
        refused = await asyncio.to_thread(lambda: grants.asset_record(asset_id) or inbox.find(addon_id, asset_id)) is not None
    else:
        refused = actor_user_id is not None and row["owner"] != actor_user_id
    if refused:
        raise RemoteError("asset_unavailable", "asset を取り出せません", 404)
    why: dict[str, Exception] = {}
    watch = _Watch("")                     # 作った Job はもう終わっていることが多い。段は書かない
    async with Link(node) as link:
        await remote.ready(link, watch.say, owner=actor_user_id, need=f"受け取る物が、{node['name']} にしかありません")
        if row is None:
            # 控えが無い（受け取り箱から消えた）物は、守る資料から作ったか分からない。守る側で受け取る
            await _receive_asset(link, {"addon": addon_id, "owner": actor_user_id, "job_id": _job_of(subject), "local_only": True}, asset_id)
        else:
            left = await _receive(link, row, watch, why)
            await (asyncio.to_thread(_remember, left) if left else asyncio.to_thread(_settle, row["run"]))
    path = await asyncio.to_thread(kept, addon_id, asset_id, actor_user_id)
    if path is None:
        failure = why.get(asset_id)
        raise failure if isinstance(failure, RemoteError | inbox.InboxError) else RemoteError("asset_unavailable", f"{node['name']} から asset を受け取れませんでした")
    return path


def kept(addon_id: str, asset_id: str, actor_user_id: int | None = None) -> Path | None:
    """もう受け取っている物の場所（Add-on 自身の asset は受け取り箱、書き出しは addon-assets の記録）。"""
    found = inbox.find(addon_id, asset_id)
    if found is not None:
        return Path(found["path"]) if actor_user_id is None or actor_user_id in found["owner_user_ids"] else None
    record = grants.asset_record(asset_id) if asset_id.startswith("asset:") else None
    if record is None or record.get("addon_id") != addon_id or (actor_user_id is not None and record.get("owner_user_id") != actor_user_id):
        return None
    path = Path(record["path"])
    try:
        info = path.lstat()
    except OSError:
        return None
    return path if (info.st_dev, info.st_ino) == (record["device"], record["inode"]) else None


def reset_for_tests() -> None:
    _resuming.clear()
    _background.clear()
