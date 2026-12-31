"""Add-on の「重い計算をする別の機械を起こしてほしい」を受ける（約束は docs/design-addon-platform-v2.md 9.6）。

Add-on は `GET /health` の応答に見出し `X-Control-Deck-Wants: compute <語>` を付けるだけ。health.py が hear() へ渡し、
推論ノードの見張り（node_ops.idle_tick。健康確認のたび）が tick() で起こし、holding() で眠らせずにおく。常駐の仕事は足さない。
- 信じるのは、この機械で動く・有効な・`compute.wake` を許された Add-on の印だけ。控えの間は何もしない。
- 起こす機械は、仕事の配り方の「頼まれたコマンド」（placement の run）で選ぶ。ゲームをする機械は選ばない。起こし方は node_wake のまま。
- 上限: 印（Add-on と語の組）1 つにつき EVERY_S に 1 回・続けて HOLD_S まで。語を替え続けても、Add-on 1 つで 1 日 PER_DAY 回まで。
  その機械を自動で眠らせてよい回数（power/policy.py）を使い切っていたら起こさない（起こすと、もう眠らせられないため）。
- 起こした時刻と知らせた理由は nodes.json の settings（KEPT）に残し、再起動しても数え続ける。
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import threading
import time
from typing import Any, NamedTuple

from app.elapsed import since
from app.models_mgmt import nodes
from app.power import policy

logger = logging.getLogger("control_deck.addons.wants")
_audit_log = logging.getLogger("control_deck.audit")

HEADER = "X-Control-Deck-Wants"
CAPABILITY = "compute.wake"
KEPT = "compute_wants"
EVERY_S = 6 * 3600.0
HOLD_S = 2 * 3600.0
PER_DAY = 4                    # 1 つの印が出続けたときの回数（24 時間 ÷ EVERY_S）と同じ
HEARD_S = 300.0                # 健康確認が一時失敗しても、印が出ているとみなす長さ（health.py の確認の間隔は最長 120 秒）
RETRY_S = 300.0                # 使える機械が無かったとき、もう一度見るまで
_FORM = re.compile(r"compute ([A-Za-z0-9][A-Za-z0-9._:/-]{0,39})")
GAMES = "ゲームをする機械なので、Add-on の頼みでは起こしません"
UNSURE = "ゲームをする機械かを、まだ確かめていません（その機械の AONEXIS を更新して 1 度つなぐか、「頼まれたコマンド」の機械に選んでください）"


class Mark(NamedTuple):
    addon: str
    word: str
    name: str                  # Add-on の表示名
    heard: float               # 最後に聞いた時刻（monotonic）


_marks: dict[str, Mark] = {}
_retry: dict[str, float] = {}
_lock = threading.Lock()


def _clock() -> float:
    """記録に書く時刻（試験が差し替える）。"""
    return time.time()


def _tick_clock() -> float:
    """このプロセスの中だけの経過（試験が差し替える）。"""
    return time.monotonic()


# ---- 印を聞く（health.py から）
def hear(current: dict[str, Any], value: str) -> None:
    """健康確認の応答の見出しを覚える。印が無い・許していない・形が違うなら、前の印を消す。"""
    found = _FORM.fullmatch(value.strip()) if current["enabled"] and CAPABILITY in current["granted_capabilities"] else None
    if found:
        _marks[current["id"]] = Mark(current["id"], found[1], str(current["name"]), _tick_clock())
    else:
        forget(current["id"])


def forget(addon_id: str) -> None:
    _marks.pop(addon_id, None)
    _retry.pop(addon_id, None)


def _on(addon_id: str, word: str) -> Mark | None:
    mark = _marks.get(addon_id)
    return mark if mark and mark.word == word and _tick_clock() - mark.heard < HEARD_S else None


# ---- 覚え: 印ごとの {addon, word, node, starts: [時刻], told: [知らせた理由], at: 最後に書いた時刻}
def _rows() -> list[dict[str, Any]]:
    rows = nodes.raw_setting(KEPT).get("rows")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def _row(mark: Mark) -> dict[str, Any]:
    return next((row for row in _rows() if (row.get("addon"), row.get("word")) == (mark.addon, mark.word)), {})


def _change(mark: Mark, **values: Any) -> None:
    """印の行を直す。印が消えて 1 日たった行は捨てる。"""
    with _lock:
        now, held = _clock(), _row(mark)
        others = [row for row in _rows() if row != held and (_on(row.get("addon", ""), row.get("word", "")) or since(row.get("at"), now) < policy.DAY_S)]
        nodes.put_raw_setting(KEPT, {"rows": [*others, {**held, "addon": mark.addon, "word": mark.word, **values, "at": round(now, 1)}]})


def _starts(row: dict[str, Any]) -> list[float]:
    """直近 1 日に起こした（起きていたので、眠らせずに置き始めた）時刻。"""
    return [at for at in row.get("starts") or [] if since(at, _clock()) < policy.DAY_S]


def _age(row: dict[str, Any]) -> float:
    return min((since(at, _clock()) for at in _starts(row)), default=math.inf)


def holding(node_id: str) -> list[str]:
    """この機械を眠らせない理由（印が出ていて、始めてから HOLD_S まで。node_ops._idle_one が読む）。"""
    if not _marks:
        return []
    from app.standby import role

    held = [(mark.name, HOLD_S - _age(row)) for row in _rows()
            if row.get("node") == node_id and _age(row) < HOLD_S and (mark := _on(row.get("addon", ""), row.get("word", "")))]
    return [f"{name} が計算に使うと言っている（あと {math.ceil(left / 60)} 分まで）" for name, left in held] if held and role.is_active() else []


# ---- 起こす（node_ops.idle_tick から）
async def tick() -> None:
    if not _marks:
        return
    from app.standby import role

    if not await asyncio.to_thread(role.is_active):
        return
    for mark in list(_marks.values()):
        try:
            if _on(mark.addon, mark.word):
                await _answer(mark)
        except Exception:  # noqa: BLE001 - 1 つの印の失敗で、ほかの印と機械の見張りを止めない
            logger.exception("Add-on の頼みに答えられませんでした（%s）", mark.addon)


async def _answer(mark: Mark) -> None:
    from app.models_mgmt import node_wake

    row = await asyncio.to_thread(_row, mark)
    age = _age(row)
    if age < HOLD_S:
        return
    if age < EVERY_S:
        node = await asyncio.to_thread(nodes.get, str(row.get("node") or ""))
        if not (node and node.get("wake_fails")):              # 起こせなかったことは、node_wake がもう知らせている
            await asyncio.to_thread(_tell, mark, "limit", f"1 回 {HOLD_S / 3600:.0f} 時間までの上限に達したので、ふつうに眠れるようにしました。"
                                                          f"まだ要るなら、始めてから {EVERY_S / 3600:.0f} 時間たつとまた起こします", node)
        return
    if _tick_clock() < _retry.get(mark.addon, 0.0):
        return
    _retry[mark.addon] = _tick_clock() + RETRY_S
    if await asyncio.to_thread(lambda: sum(len(_starts(one)) for one in _rows() if one.get("addon") == mark.addon)) >= PER_DAY:
        await asyncio.to_thread(_tell, mark, "day", f"この 24 時間に {PER_DAY} 回起こしたので、しばらく起こしません")
        return
    node, awake, why = await _choose()
    if node is None:
        await asyncio.to_thread(_tell, mark, "nowhere", why)
        return
    if not awake:
        if policy.auto_sleeps(node.get("power_log"), _clock()) >= policy.DAILY_LIMIT:
            await asyncio.to_thread(_tell, mark, "sleeps", f"{node['name']} は、この 24 時間に {policy.DAILY_LIMIT} 回眠らせたので起こしません（機械を傷めないため）", node)
            return
        if await asyncio.to_thread(node_wake.backing_off, node["id"]):      # さっき起こせなかった。知らせは node_wake がもう出している
            return
    await asyncio.to_thread(_change, mark, node=node["id"], starts=[*_starts(row), round(_clock(), 1)])      # 起こす前に残す（起こす途中で落ちても、続けて起こさない）
    _retry.pop(mark.addon, None)
    _audit_log.warning("audit action=addon.wants addon=%s word=%s node=%s result=%s", mark.addon, mark.word, node["id"], "awake" if awake else "wake")
    if not awake:
        node_wake.start(node)                                  # 待たない（起きるまで数分。見張りを止めない）。失敗の知らせも node_wake が出す


async def _choose() -> tuple[dict | None, bool, str]:
    """(機械, 起きているか, 使える機械が無い理由)。配り方の「頼まれたコマンド」の設定で、この機械を除いて選ぶ。"""
    from app.placement import choose, machines, store

    setting = await asyncio.to_thread(store.get, "run")
    setting = setting.model_copy(update={"machines": [one for one in setting.machines if one != nodes.LOCAL_ID]})
    known = {node["id"]: node for node in await asyncio.to_thread(nodes.list_nodes)
             if node.get("enabled", True) and not node.get("provider") and not nodes.on_this_machine(node)}
    rows = []
    for row in await asyncio.gather(*(machines.one(node) for node in known.values())):
        games = known[row["id"]].get("games")
        apart = GAMES if games else UNSURE if games is None and setting.mode == "auto" else ""
        # 起きている機械の空きメモリは見ない（計算を始めてよいかは、始める側が決める）
        rows.append({**row, "memory_free_gb": row.get("memory_total_gb"), **({"reason": apart} if apart else {})})
    found = choose.choose(rows, [choose.Task()], setting, kind="run")
    if not found.machines:
        return None, False, f"{found.why}。機械は、設定の「仕事の配り方」の「頼まれたコマンド」で選びます"
    return known[found.machines[0]], next(row["awake"] for row in rows if row["id"] == found.machines[0]), ""


def _tell(mark: Mark, code: str, why: str, node: dict | None = None) -> None:
    """起こさない理由を、人（通知・出来事）と掲示板へ知らせる。同じ Add-on の同じ理由は、覚えている間は 1 回だけ。"""
    if any(code in (row.get("told") or []) for row in _rows() if row.get("addon") == mark.addon):
        return
    _change(mark, told=[*(_row(mark).get("told") or []), code])
    _audit_log.warning("audit action=addon.wants addon=%s word=%s node=%s result=%s", mark.addon, mark.word, (node or {}).get("id") or "-", code)
    from app.alerts import events
    from app.models_mgmt import node_board

    events.notify_event("addon_alert", title=f"{mark.name} が頼んだ機械を" + ("、起こし続けるのをやめました" if code == "limit" else "起こせません"), body=why[:300],
                        url=f"/settings?extension={mark.addon}", tag=f"addon-{mark.addon}-wants-{code}", permission="settings.manage")
    if node:
        node_board.emit(node, "wake_limited", {"reason": code})


def reset_for_tests() -> None:
    _marks.clear()
    _retry.clear()
