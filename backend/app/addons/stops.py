"""やめたことを、貸す側へ必ず伝えるための控え（約束は docs/addon-lending.md の「実行」）。

取り消しを伝えるためだけには、眠っている機械を起こさず、起こしてよいかも聞かない（眠っている間は、仕事も止まっている）。そのまま忘れると、相手は次に起きた時に続きを動かす。
だから、先に控えへ書いてから伝え、伝わったら消す。届かなかった控えは、相手が次に答えた時（nodes.probe の健康確認）に伝える。

- 控えは data/addon-borrow.json の stops（本体を起動し直しても残る）。残すのは種類・印（key）・相手の id だけで、頼んだ中身は書かない。
- 上限は LIMIT 行と KEEP_S。機械の登録か許可を消したら捨てる。登録し直した別の機械へは送らない。
- 始めた返事を受け取る前にやめた仕事は、相手の id が分からない。同じ印と、決して始められない中身で頼んで聞く。相手が知っていれば前に始めた物が返り、知らなければ断るだけで、新しくは始まらない。
  やめた時に途中だった頼みが遅れて届くことがあるので、知らないと言われても、間を空けてもう 1 回だけ聞く。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Iterable
from typing import Any
from weakref import WeakValueDictionary

from app.addons import remote
from app.addons.remote import Link, RemoteError, opaque

logger = logging.getLogger("control_deck.addons.remote")

RUN, WORK, COPY = "run", "work", "copy"          # 借りた Add-on の実行 / コマンドと試験 / 機械の間の写し（key は預かりの名前）
KEEP_S = 30 * 86400.0
LIMIT = 200
AGAIN_S = 15.0                 # 相手が知らない印を、もう 1 回聞くまでの間
NOWHERE = "aonexis-nothing"    # 貸していない Add-on・無い作業場所の名前
# 断られたのではなく、届かなかった・いまは受けられない失敗。次に相手が答えた時に、もう一度伝える
LATER = frozenset({"lender_lost", "lender_unreachable", "lender_busy", "lender_address", "lender_certificate", "lender_key"})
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

def _rows(node: dict) -> list[dict[str, Any]]:
    """この機械へ、まだ伝えていない物（古い順）。小さなファイルを 1 つ読むだけなので、待ちを挟まずに読める。"""
    now = time.time()
    return [row for row in remote.load().get("stops", []) if row.get("machine") == node["id"] and row.get("node_created_at") == node.get("created_at")
            and now - row.get("at", 0) < KEEP_S]


def _keep(node: dict, what: str, asked: list[tuple[str, str]]) -> None:
    now = time.time()
    new = {f"{what}:{key}": {"id": f"{what}:{key}", "machine": node["id"], "node_created_at": node.get("created_at"), "what": what, "key": key, "run": run, "at": now}
           for key, run in asked}

    def change(raw: dict[str, Any]) -> int:
        rows = [row for row in raw.get("stops", []) if row.get("id") not in new and now - row.get("at", 0) < KEEP_S] + list(new.values())
        raw["stops"] = rows[-LIMIT:]
        return len(rows) - LIMIT

    if (over := remote.update(change)) > 0:
        logger.warning("取り消しの控えが多すぎるので、古い %d 件を捨てました", over)


def _drop(ident: str) -> None:
    remote.update(lambda raw: raw.update(stops=[row for row in raw.get("stops", []) if row.get("id") != ident]))


def _missed(ident: str) -> None:
    def change(raw: dict[str, Any]) -> None:
        for row in raw.get("stops", []):
            if row.get("id") == ident:
                row["missed"] = time.time()
    remote.update(change)


def abandon(machine: str) -> None:
    """機械の登録か許可を消した。"""
    if any(row.get("machine") == machine for row in remote.load().get("stops", [])):
        remote.update(lambda raw: raw.update(stops=[row for row in raw.get("stops", []) if row.get("machine") != machine]))


# ---- 伝える ----

async def stop(node: dict, what: str, asked: Iterable[tuple[str, str]]) -> None:
    """頼んだ物（印, 相手の id。分からなければ空）をやめたと伝える。届かなくても投げない。呼ぶ側は、少しだけ待って先へ進んでよい。"""
    await asyncio.to_thread(_keep, node, what, list(asked))
    await _deliver(node)


def came(node: dict) -> None:
    """相手が答えた。伝えていない取り消しがあれば、裏で伝える。"""
    line = _lines.get(node["id"])
    if _rows(node) and not (line and line.lock.locked()):
        task = asyncio.create_task(_deliver(node))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)


async def forget(node: dict, what: str, key: str) -> None:
    """同じ印の物を、もう一度始める。前にやめた控えが後から届いて、新しい方を止めないようにする。"""
    ident = f"{what}:{key}"
    if any(row["id"] == ident for row in _rows(node)):
        await asyncio.to_thread(_drop, ident)
    line = _lines.get(node["id"])
    if line and line.telling and line.telling[0] == ident:
        line.telling[1].cancel()
        await asyncio.wait({line.telling[1]})


async def _deliver(node: dict) -> None:
    came_at, line = time.monotonic(), _lines.setdefault(node["id"], _Line())
    async with line.lock:
        if line.lost > came_at:
            return                                     # 順番を待つ間に、届かないと分かった。次に相手が答えた時に伝える
        tried: set[str] = set()
        while row := next((row for row in _rows(node) if row["id"] not in tried and time.time() - row.get("missed", 0) >= AGAIN_S), None):
            tried.add(row["id"])
            line.telling = row["id"], asyncio.create_task(_tell(node, row))
            try:
                await asyncio.wait({line.telling[1]})
            finally:
                task, line.telling = line.telling[1], None
                task.cancel()                          # 終わっていれば、何も起きない
            if task.cancelled():
                continue
            if (exc := task.exception()) is None:
                await asyncio.to_thread(_drop, row["id"])
            elif not isinstance(exc, RemoteError):
                logger.error("取り消しを伝えられません node=%s", node["id"], exc_info=exc)
            elif exc.transient or exc.code in LATER:
                logger.info("取り消しがまだ届きません。次に相手が答えた時に伝えます node=%s code=%s", node["id"], exc.code)
                if exc.code != "lender_busy":          # ゲーム中でも、id の分かっている取り消しは通る
                    line.lost = time.monotonic()
                    return
            elif row["what"] in _ASK and not row["run"] and not row.get("missed"):
                await asyncio.to_thread(_missed, row["id"])
            else:
                logger.info("取り消す物は、相手にもうありません node=%s code=%s", node["id"], exc.code)
                await asyncio.to_thread(_drop, row["id"])


async def _tell(node: dict, row: dict[str, Any]) -> None:
    if row["what"] == COPY:
        from app.addons.desk_copy import DeskLink

        async with DeskLink(node) as link:
            await link.patiently("DELETE", "/desk/tree", params={"name": row["key"]}, through_busy=True, wakes=False)
        return
    path, name, nothing = _ASK[row["what"]]
    async with Link(node) as link:
        run = row["run"] or opaque((await link.patiently("POST", path, json={**nothing, "key": row["key"]}, wakes=False)).get(name))
        await link.patiently("POST", f"{path}/{run}/cancel", through_busy=True, wakes=False)
        if row["what"] == WORK:
            with contextlib.suppress(RemoteError):     # 結果は要らない。すぐ片付けて、眠ってよい
                await link.call("POST", f"{path}/{run}/received")
