"""やめたことを、貸す側へ必ず伝えるための控え（約束は docs/addon-lending.md の「取り消し」）。

取り消しを伝えるためだけには、眠っている機械を起こさず、起こしてよいかも聞かない（眠っている間は、仕事も止まっている）。そのまま忘れると、相手は次に起きた時に続きを動かす。
だから、先に控えへ書いてから伝え、伝わったら消す。届かなかった控えは、相手が次に答えた時（nodes.probe の健康確認）に伝える。

- 控えは data/addon-borrow.json の stops（本体を起動し直しても残る）。残すのは種類・印（key）・相手の id だけで、頼んだ中身は書かない。書けない時（ディスクの一杯など）は、その場で 1 回だけ直接伝える。
- 捨てるのは、伝わった時と、相手が「もう無い・許していない」と答えた時（GONE）だけ。ほかの失敗は、知らない物も含めて残す。断り続ける相手へは、だんだん間を空けて聞く。
- 上限は LIMIT 行と KEEP_S。機械の登録か許可を消したら捨てる。登録し直した別の機械へは送らない。
- 始めた返事を受け取る前にやめた仕事は、相手の id が分からない。同じ印と、決して始められない中身で頼んで聞く。相手が知っていれば前に始めた物が返り、知らなければ断るだけで、新しくは始まらない。
  やめた時に途中だった頼みが遅れて届くことがあるので、知らないと言われても、間を空けてもう 1 回だけ聞く。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable, Coroutine, Iterable, Sequence
from typing import Any
from weakref import WeakValueDictionary

from app.addons import remote
from app.addons.remote import Link, RemoteError, opaque

logger = logging.getLogger("control_deck.addons.remote")

RUN, WORK, COPY, TEAM = "run", "work", "copy", "team"      # 借りた Add-on の実行 / コマンドと試験 / 機械の間の写し（key は預かりの名前） / Nexarch のチーム（key は手元のチーム）
KINDS = frozenset({RUN, WORK, COPY, TEAM})
KEEP_S = 30 * 86400.0
LIMIT = 200
AGAIN_S, AGAIN_MAX_S = 15.0, 3600.0                         # 断られた後に、もう一度聞くまでの間（倍に延ばす）
NOWHERE = "aonexis-nothing"    # 貸していない Add-on・無い作業場所の名前
# 相手に、止める物がもう無い（許しを取り消した相手は、自分で止めている）。控えを捨ててよいのは、この断りだけ
GONE = frozenset({"run_not_found", "team_not_found", "tree_not_found", "addon_not_lent", "lend_not_approved", "lend_not_allowed", "lend_not_requested"})
# 種類 → (道, 答えの中の id, 聞くだけの中身)
_ASK: dict[str, tuple[str, str, dict[str, Any]]] = {
    RUN: ("/runs", "run_id", {"addon": NOWHERE, "kind": "agent_tools", "contribution": NOWHERE, "payload": {}}),
    WORK: ("/work/runs", "run", {"tree": NOWHERE, "unit": {"id": NOWHERE, "name": NOWHERE, "command": "true"}}),
}


class _Line:
    """機械 1 台へ伝える順番。同じ機械へは 1 つずつ。"""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.lost = 0.0                                # 最後に、届かないと分かった時刻
        self.telling: tuple[str, asyncio.Task] | None = None


_lines: WeakValueDictionary[str, _Line] = WeakValueDictionary()
_tasks: set[asyncio.Task] = set()


# ---- 控え ----

def _whole(row: object) -> bool:
    """読める形の行か。壊れた行（手で直した・別の版が書いた）は、無い物とする。"""
    return (isinstance(row, dict) and row.get("what") in KINDS and all(isinstance(row.get(key), str) for key in ("id", "machine", "key", "run", "call"))
            and all(isinstance(row.get(key, 0), (int, float)) for key in ("at", "next_at", "tries")))


def _all(raw: dict[str, Any]) -> list[dict[str, Any]]:
    """期限の切れていない行（古い順）。"""
    rows, now = raw.get("stops"), time.time()
    return [row for row in rows if _whole(row) and now - row.get("at", 0) < KEEP_S] if isinstance(rows, list) else []


def _rows(node: dict) -> list[dict[str, Any]]:
    """この機械へ、まだ伝えていない物。小さなファイルを 1 つ読むだけなので、待ちを挟まずに読める。"""
    return [row for row in _all(remote.load()) if row["machine"] == node["id"] and row.get("node_created_at") == node.get("created_at")]


def _row(node: dict, what: str, key: str, run: str) -> dict[str, Any]:
    return {"id": f"{what}:{key}", "machine": node["id"], "node_created_at": node.get("created_at"), "what": what, "key": key, "run": run,
            "call": uuid.uuid4().hex, "at": time.time()}         # call は、同じ停止を相手に 2 度行わせない印（チームの操作だけが使う）


def _change(change: Callable[[dict[str, Any]], Any]) -> bool:
    """控えを書き換える。書けなければ False（投げない）。"""
    try:
        remote.update(change)
    except OSError as exc:
        logger.error("取り消しの控えを書けません reason=%s", exc)
        return False
    return True


def _keep(new: list[dict[str, Any]]) -> bool:
    def change(raw: dict[str, Any]) -> None:
        ids = {row["id"] for row in new}
        rows = [row for row in _all(raw) if row["id"] not in ids] + new
        if len(rows) > LIMIT:
            logger.warning("取り消しの控えが多すぎるので、古い %d 件を捨てました", len(rows) - LIMIT)
        raw["stops"] = rows[-LIMIT:]
    return _change(change)


def _drop(ident: str) -> None:
    _change(lambda raw: raw.update(stops=[row for row in _all(raw) if row["id"] != ident]))


def _later(ident: str, **marks: Any) -> None:
    """断られた。間を空けて、もう一度伝える。"""
    def change(raw: dict[str, Any]) -> None:
        raw["stops"] = _all(raw)
        for row in raw["stops"]:
            if row["id"] == ident:
                tries = row.get("tries", 0)
                row.update(tries=tries + 1, next_at=time.time() + min(AGAIN_S * 2 ** min(tries, 10), AGAIN_MAX_S), **marks)
    _change(change)


def abandon(machine: str) -> None:
    """機械の登録か許可を消した。"""
    if any(row["machine"] == machine for row in _all(remote.load())):
        _change(lambda raw: raw.update(stops=[row for row in _all(raw) if row["machine"] != machine]))


def waiting(node: dict, what: str, key: str) -> bool:
    """まだ伝わっていない取り消しか。"""
    return any(row["id"] == f"{what}:{key}" for row in _rows(node))


# ---- 伝える ----

async def stop(node: dict, what: str, asked: Iterable[tuple[str, str]]) -> bool:
    """頼んだ物（印, 相手の id。分からなければ空）をやめたと伝える。届かなくても投げない。呼ぶ側は、少しだけ待って先へ進んでよい。答えは、伝わったか、控えに残せたか。"""
    rows = [_row(node, what, key, run) for key, run in asked]
    kept = await asyncio.to_thread(_keep, rows)
    settled = await _deliver(node, () if kept else rows)
    return kept or settled >= {row["id"] for row in rows}


def spawn(work: Coroutine[Any, Any, Any]) -> asyncio.Task:
    task = asyncio.create_task(work)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


def came(node: dict) -> None:
    """相手が答えた。伝えていない取り消しがあれば、裏で伝える。"""
    line = _lines.get(node["id"])
    if _rows(node) and not (line and line.lock.locked()):
        spawn(_deliver(node))


async def forget(node: dict, what: str, key: str) -> bool:
    """同じ印の物を、もう一度始める。前にやめた控えが後から届いて、新しい方を止めないようにする。まだ伝わっていない控えがあったか。"""
    ident = f"{what}:{key}"
    if held := waiting(node, what, key):
        await asyncio.to_thread(_drop, ident)
    line = _lines.get(node["id"])
    if line and line.telling and line.telling[0] == ident:
        line.telling[1].cancel()
        await asyncio.wait({line.telling[1]})
    return held


async def again(node: dict, what: str, key: str, run: str) -> None:
    """forget で捨てた控えを戻す（もう一度始められなかった）。"""
    await asyncio.to_thread(_keep, [_row(node, what, key, run)])


async def _deliver(node: dict, unsaved: Sequence[dict[str, Any]] = ()) -> set[str]:
    """控えの分を、1 つずつ伝える。unsaved は、控えに書けなかった分（ここで 1 回だけ伝える）。答えは、伝わった（か、相手にもう無かった）控えの id。"""
    settled: set[str] = set()
    came_at, line = time.monotonic(), _lines.setdefault(node["id"], _Line())
    async with line.lock:
        if line.lost > came_at:
            return settled                             # 順番を待つ間に、届かないと分かった。次に相手が答えた時に伝える
        tried: set[str] = set()
        while row := next((row for row in [*unsaved, *_rows(node)] if row["id"] not in tried and row.get("next_at", 0) <= time.time()), None):
            tried.add(row["id"])
            line.telling = row["id"], asyncio.create_task(_tell(node, row))
            try:
                await asyncio.wait({line.telling[1]})
            finally:
                task, line.telling = line.telling[1], None
                task.cancel()                          # 終わっていれば、何も起きない
            if task.cancelled():
                continue
            exc = task.exception()
            code = exc.code if isinstance(exc, RemoteError) else ""
            if exc is None:
                settled.add(row["id"])
                await asyncio.to_thread(_drop, row["id"])
            elif isinstance(exc, RemoteError) and (exc.transient or code == "lender_lost"):
                logger.info("取り消しがまだ届きません。次に相手が答えた時に伝えます node=%s", node["id"])
                line.lost = time.monotonic()
                return settled
            elif code == "lender_busy":                # ゲーム中など。終われば受けるので、間は延ばさない（id の分かっている取り消しは、ゲーム中でも通る）
                logger.info("相手が使用中なので、取り消しを後で伝えます node=%s", node["id"])
            elif code not in GONE:
                logger.warning("取り消しを伝えられません。後でもう一度伝えます node=%s code=%s", node["id"], code or exc.__class__.__name__, exc_info=None if code else exc)
                await asyncio.to_thread(_later, row["id"])
            elif row["what"] in _ASK and not row["run"] and not row.get("missed"):
                await asyncio.to_thread(_later, row["id"], missed=True)
            else:
                logger.info("取り消す物は、相手にもうありません node=%s code=%s", node["id"], code)
                settled.add(row["id"])
                await asyncio.to_thread(_drop, row["id"])
    return settled


async def _tell(node: dict, row: dict[str, Any]) -> None:
    if row["what"] == COPY:
        from app.addons.desk_copy import DeskLink

        async with DeskLink(node) as link:
            link.wakes = False
            await link.patiently("DELETE", "/desk/tree", params={"name": row["key"]}, through_busy=True)
        return
    async with Link(node) as link:
        link.wakes = False
        if row["what"] == TEAM:
            await link.patiently("POST", f"/teams/{opaque(row['run'])}/tool", through_busy=True,
                                 json={"name": "control_deck.nexarch_team_control", "arguments": {"action": "stop"}, "key": row["call"]})
            return
        path, name, nothing = _ASK[row["what"]]
        run = opaque(row["run"] or (await link.patiently("POST", path, json={**nothing, "key": row["key"]})).get(name))
        await link.patiently("POST", f"{path}/{run}/cancel", through_busy=True)
        if row["what"] == WORK:
            with contextlib.suppress(RemoteError):     # 結果は要らない。すぐ片付けて、眠ってよい
                await link.call("POST", f"{path}/{run}/received")
