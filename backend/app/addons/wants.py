"""Add-on の「重い計算をする別の機械を起こしてほしい」を受ける（約束は docs/design-addon-platform-v2.md 9.6）。

Add-on は `GET /health` の応答に見出し `X-Control-Deck-Wants: compute <語>` を付けるだけ。health.py が hear() へ渡し、
推論ノードの見張り（node_ops.idle_tick。健康確認のたび）が tick() で起こす。常駐の仕事は足さない。
- 信じるのは、この機械で動く・有効な・`compute.wake` を許された Add-on の印だけ。控えの間は何もしない。
- 起こす機械は、仕事の配り方の「頼まれたコマンド」（placement の run）で選ぶ。ゲームをする機械と、「寝ていたら自動で起こす」が切の機械は選ばない。
  起こし方は node_wake のまま。起こす前に 1 回確かめ、応答した機械には何も送らない。
- するのは起こすだけ。眠らせないのは、起きてから 20 分の下限（power/policy.py）と、相手の機械が言う使用中（node_ops.in_use）に任せる。
- 上限: 印（Add-on と語の組）1 つにつき、起こせてから EVERY_S に 1 回。起こせなかった回はここに数えず、node_wake の控えに任せる。
  語を替え続けても、起こせなくても、Add-on 1 つで 1 日 PER_DAY 回まで。その機械を自動で眠らせてよい回数を使い切っていたら起こさない。
- 起こした時刻と知らせた理由は nodes.json の settings（KEPT）に残し、再起動しても数え続ける。起こせたかは機械の覚え（power_log・wake_failed_at）で見る。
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
PER_DAY = 4                    # 1 つの印が出続けたときの回数（24 時間 ÷ EVERY_S）と同じ
HEARD_S = 300.0                # 健康確認が一時失敗しても、印が出ているとみなす長さ（health.py の確認の間隔は最長 120 秒）
RETRY_S = 300.0                # 次に機械を見るまで（見るたびに機械へ問い合わせるため）
NOWHERE_S = 1800.0             # 使える機械が無いのがこれだけ続いたら知らせる（使用中・再起動は、待てば終わる）
REFRESH_S = 3600.0             # 印が出ている間、覚えを新しくしておく間隔
_FORM = re.compile(r"compute ([A-Za-z0-9][A-Za-z0-9._:/-]{0,39})")
GAMES = "ゲームをする機械なので、Add-on の頼みでは起こしません"
UNSURE = "ゲームをする機械かを、まだ確かめていません（その機械の AONEXIS を更新して 1 度つなぐか、「頼まれたコマンド」の機械に選んでください）"
AUTO_OFF = "自動で起こす設定が切です（設定 → モデル → 別の機械 の「寝ていたら自動で起こす」）"


class Mark(NamedTuple):
    addon: str
    word: str
    name: str                  # Add-on の表示名
    heard: float               # 最後に聞いた時刻（monotonic）


_marks: dict[str, Mark] = {}
_retry: dict[str, float] = {}                      # Add-on → 次に機械を見る時刻。印を出し入れしても残す（出すたびに問い合わせないため）
_nowhere: dict[str, tuple[float, float]] = {}      # Add-on → 使える機械が無いのを（見始めた・最後に見た）時刻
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


def _on(mark: Mark) -> bool:
    return _tick_clock() - mark.heard < HEARD_S


# ---- 覚え: Add-on ごとの {addon, starts: [{at, word, node}], told: [知らせた理由], at: 最後に印を見た頃}
def _rows() -> list[dict[str, Any]]:
    """1 日のうちに印を見た Add-on の行。古い行は無い物とする（次に書くとき捨てる）。"""
    rows = nodes.raw_setting(KEPT).get("rows")
    return [row for row in rows if isinstance(row, dict) and since(row.get("at"), _clock()) < policy.DAY_S] if isinstance(rows, list) else []


def _row(addon_id: str) -> dict[str, Any]:
    return next((row for row in _rows() if row.get("addon") == addon_id), {})


def _change(addon_id: str, **values: Any) -> None:
    with _lock:
        others = [row for row in _rows() if row.get("addon") != addon_id]
        nodes.put_raw_setting(KEPT, {"rows": [*others, {**_row(addon_id), "addon": addon_id, **values, "at": round(_clock(), 1)}]})


def _starts(row: dict[str, Any]) -> list[dict[str, Any]]:
    """直近 1 日に起こそうとした回。"""
    return [one for one in row.get("starts") or [] if isinstance(one, dict) and since(one.get("at"), _clock()) < policy.DAY_S]


def _woke(start: dict[str, Any]) -> bool:
    """その回で機械が起きたか。起こせなかった・途中で AONEXIS を止めて分からない回は False。"""
    node, at = nodes.get(str(start.get("node") or "")) or {}, float(start["at"])
    up = min((float(row["at"]) for row in node.get("power_log") or [] if row.get("what") != "sleep" and float(row["at"]) >= at), default=math.inf)
    return up < math.inf and not at <= float(node.get("wake_failed_at") or 0) < up


def _found(addon_id: str) -> None:
    """使える機械があった。次に無くなったときは、また知らせる。"""
    _nowhere.pop(addon_id, None)
    if "nowhere" in (told := _row(addon_id).get("told") or []):
        _change(addon_id, told=[code for code in told if code != "nowhere"])


def spend(who: str, node: dict) -> bool:
    """人が名指ししていない起こし方の 1 回を、1 日の回数に数える（Add-on の印と同じ記録・同じ上限 PER_DAY と、眠らせた回数の上限）。
    上限なら数えずに False。who は記録の名前（Add-on の id と重ならない物。重い仕事の裏起こしは "llm"）。"""
    starts = _starts(_row(who))
    if len(starts) >= PER_DAY or policy.auto_sleeps(node.get("power_log"), _clock()) >= policy.DAILY_LIMIT:
        return False
    _change(who, starts=[*starts, {"at": round(_clock(), 1), "word": "", "node": node["id"]}])
    return True


# ---- 起こす（node_ops.idle_tick から）
async def tick() -> None:
    if not _marks:
        return
    from app.standby import role

    if not await asyncio.to_thread(role.is_active):
        return
    for mark in list(_marks.values()):
        try:
            if _on(mark):
                await _answer(mark)
        except Exception:  # noqa: BLE001 - 1 つの印の失敗で、ほかの印と機械の見張りを止めない
            logger.exception("Add-on の頼みに答えられませんでした（%s）", mark.addon)


async def _answer(mark: Mark) -> None:
    from app.models_mgmt import node_wake

    if _tick_clock() < _retry.get(mark.addon, 0.0):
        return
    _retry[mark.addon] = _tick_clock() + RETRY_S
    row = await asyncio.to_thread(_row, mark.addon)
    if row and since(row["at"], _clock()) >= REFRESH_S:
        await asyncio.to_thread(_change, mark.addon)
    starts = _starts(row)
    recent = [one for one in starts if one.get("word") == mark.word and since(one["at"], _clock()) < EVERY_S]
    if await asyncio.to_thread(lambda: any(map(_woke, recent))):
        await asyncio.to_thread(_found, mark.addon)
        return
    node, awake, why = await _choose()
    if node is None:
        now = _tick_clock()
        first, last = _nowhere.get(mark.addon, (now, now))
        first = first if now - last <= 2 * RETRY_S else now            # 間が空いたら、続いていたとは言えない
        _nowhere[mark.addon] = first, now
        if now - first >= NOWHERE_S:
            await asyncio.to_thread(_tell, mark, "nowhere", why)
        return
    _nowhere.pop(mark.addon, None)
    if node_wake.is_waking(node["id"]):
        return
    if not awake:                                              # 健康確認の後に起きたかもしれない。起きている機械へ合図を送らない
        probed = await nodes.probe(node)
        awake = bool(probed.get("ok") or probed.get("busy"))
    if awake:
        await asyncio.to_thread(_found, mark.addon)
        return
    if await asyncio.to_thread(node_wake.backing_off, node["id"]):      # さっき起こせなかった。知らせは node_wake がもう出している
        return
    if len(starts) >= PER_DAY:
        await asyncio.to_thread(_tell, mark, "day", f"この 24 時間に {PER_DAY} 回起こそうとしたので（起こせなかった回も数えます）、しばらく起こしません")
        return
    if policy.auto_sleeps(node.get("power_log"), _clock()) >= policy.DAILY_LIMIT:
        await asyncio.to_thread(_tell, mark, "sleeps", f"{node['name']} は、この 24 時間に {policy.DAILY_LIMIT} 回眠らせたので起こしません（機械を傷めないため）", node)
        return
    start = {"at": round(_clock(), 1), "word": mark.word, "node": node["id"]}
    await asyncio.to_thread(_change, mark.addon, starts=[*starts, start])      # 起こす前に残す（途中で落ちても、1 日の回数に数える）
    _audit_log.warning("audit action=addon.wants addon=%s word=%s node=%s result=wake", mark.addon, mark.word, node["id"])
    node_wake.start(node)                                      # 待たない（起きるまで数分。見張りを止めない）。失敗の知らせも node_wake が出す


async def _choose() -> tuple[dict | None, bool, str]:
    """(機械, 起きているか, 使える機械が無い理由)。配り方の「頼まれたコマンド」の設定で、この機械を除いて選ぶ。"""
    from app.placement import choose, machines, store

    setting = await asyncio.to_thread(store.get, "run")
    setting = setting.model_copy(update={"machines": [one for one in setting.machines if one != nodes.LOCAL_ID]})
    known = {node["id"]: node for node in await asyncio.to_thread(nodes.list_nodes)
             if node.get("enabled", True) and not node.get("provider") and not nodes.on_this_machine(node)}
    rows = []
    for row in await asyncio.gather(*(machines.one(node) for node in known.values())):
        games = nodes.games(known[row["id"]])
        apart = GAMES if games else UNSURE if games is None and setting.mode == "auto" else ""
        if not apart and row["wakeable"] and not row["awake"] and not nodes.normalize_power(None, known[row["id"]].get("power"))["auto_wake"]:
            apart = AUTO_OFF                                   # 人がいない時間にも動くので、機械ごとの「寝ていたら自動で起こす」に従う
        # 起きている機械の空きメモリは見ない（計算を始めてよいかは、始める側が決める）
        rows.append({**row, "memory_free_gb": row.get("memory_total_gb"), **({"reason": apart} if apart else {})})
    found = choose.choose(rows, [choose.Task()], setting, kind="run")
    if not found.machines:
        return None, False, f"{found.why}。機械は、設定の「仕事の配り方」の「頼まれたコマンド」で選びます"
    return known[found.machines[0]], next(row["awake"] for row in rows if row["id"] == found.machines[0]), ""


def _tell(mark: Mark, code: str, why: str, node: dict | None = None) -> None:
    """起こさない理由を、人へ知らせる。同じ Add-on の同じ理由は、覚えている間は 1 回だけ。"""
    told = _row(mark.addon).get("told") or []
    if code in told:
        return
    _change(mark.addon, told=[*told, code])
    _audit_log.warning("audit action=addon.wants addon=%s word=%s node=%s result=%s", mark.addon, mark.word, (node or {}).get("id") or "-", code)
    from app.alerts import events

    events.notify_event("addon_alert", title=f"{mark.name} が頼んだ機械を起こせません", body=why[:300], url=f"/settings?extension={mark.addon}",
                        tag=f"addon-{mark.addon}-wants-{code}", permission="settings.manage")


def reset_for_tests() -> None:
    _marks.clear()
    _retry.clear()
    _nowhere.clear()
