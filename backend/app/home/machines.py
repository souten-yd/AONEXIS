"""ホームの「機械」の区画: この機械と登録した機械の、役・様子・GPU・載っているモデル・いまの仕事（docs/design-home-three-machines.md 4）。

健康確認（nodes.health_loop）と監視が覚えた値を読むだけ。相手へは聞きに行かず、寝ている機械も起こさない。宛先・IP・MAC は入れない。
答えていない機械の GPU・モデル・仕事は、前に見た値が残っていても出さない（今の事ではない）。
"""
from __future__ import annotations

import time
from typing import Any

from app.elapsed import since
from app.models_mgmt import nodes
from app.platforms import host

STEP = 5                       # 毎秒変わる値の丸め（応答の ETag を毎回変えない）
MEMORY_STEP_MB = 256
SEEN_STEP_S = 60
LATE_ASLEEP_S = 24 * 3600      # 控えが寝ている間は写せない。1 日を過ぎたら遅れとみなす
# node_status.in_use は「眠らせない理由」なので、仕事ではない物も入る。いつもある物・確かめられなかった印は、ホームに出さない
STANDING = ("常駐の Add-on", "控えを持つ表", "司令塔の代わり", "OS が眠りを", "眠りを止めて", "もうすぐ予約", "使用中かを確かめ")
UNKNOWN = ("確認できない", "確かめられない")
# 人が使っている・開いたまま・受け取り待ち。見せるが、「働いている」とは数えない
QUIET = ("SSH で", "この機械の画面", "ほかの機械の画面", "遠隔の画面", "OpenCode のセッション", "受け取り待ち", "待っている質問", "上限が戻るのを")


def rounded(value: Any, step: int = STEP) -> int | None:
    return round(value / step) * step if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def current(reasons: list[str]) -> list[str]:
    """眠らせない理由のうち、いまの仕事と、使っている人。"""
    return [one.partition("（画面をロックすれば")[0] for one in reasons if not one.startswith(STANDING) and not one.endswith(UNKNOWN)]


def _works(uses: list[str]) -> bool:
    return any(not one.startswith(QUIET) for one in uses)


def _ours(uses: list[str], slots_busy: Any) -> bool:
    """AONEXIS の仕事で動いているか（使用中の並列・AONEXIS が知っている仕事）。AONEXIS の外の CPU・GPU の仕事だけなら偽。
    ホームが取り直す間隔を縮める理由に使う（外の仕事は AONEXIS の画面を変えないので、縮めない）。"""
    from app.models_mgmt import node_status

    return bool(slots_busy) or _works([one for one in uses if not node_status.is_outside(one)])


def _gpu(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    out = {"name": str(raw["name"])[:80] if raw.get("name") else None, "busy": rounded(raw.get("busy_percent")),
           "vram_used_mb": rounded(raw.get("vram_used_mb"), MEMORY_STEP_MB), "vram_total_mb": raw["vram_total_mb"] if isinstance(raw.get("vram_total_mb"), int) else None,
           "temp": rounded(raw.get("temperature_c"))}
    return out if any(value is not None for value in out.values()) else None


def _models(rows: Any, speeds: dict[str, float] | None = None) -> list[dict[str, Any]]:
    return [{"id": str(row["id"]), "kind": str(row.get("kind") or "chat"), "runtime": str(row.get("runtime") or "") or None, "tps": rounded((speeds or {}).get(str(row["id"])), 1)}
            for row in rows or [] if isinstance(row, dict) and row.get("id") and row.get("loaded")]


def _speeds() -> dict[str, float]:
    """この機械のモデルが、直前の 1 件を書いた速さ。ほかの機械の速さは、だれも覚えていない。"""
    from app.models_mgmt import live_stats, local_llm

    rows = [(str(row["alias"]), live_stats.last_speed(int(row["port"]), str(row["alias"]))) for row in local_llm.list_instances() if row.get("alias") and row.get("port")]
    return {alias: speed for alias, speed in rows if speed}


def _since(node: dict[str, Any], state: str) -> int | None:
    """いまの様子になった時刻。働いている・空いている機械は、起きた時刻。見ていなければ None。"""
    from app.models_mgmt import node_wake

    kept, log = nodes.state(node["id"]), node.get("power_log") or []
    if state == "waking":
        at = node_wake.waking_since(node["id"])
    elif state == "off" and not node.get("enabled", True) or state == "unreachable" and nodes.refused(node):
        at = None
    else:
        last = log[-1] if log and isinstance(log[-1], dict) else {}          # 電源の記録は、この AONEXIS が再起動しても残る
        known = last.get("at") if last.get("what") == "sleep" and state == "asleep" or last.get("what") in ("wake", "up") and state in ("ready", "working") else None
        at = state == "gaming" and kept.busy_since or kept.turned_at or known
    return int(at) if at else None


def name_here() -> str:
    """利用者が付けた名前。無ければ製品名。"""
    name = nodes.self_name()
    return (host.product_name() or name) if name == nodes.DEFAULT_SELF_NAME else name


def _here(uses: list[str], *, standby: bool) -> dict[str, Any]:
    from app.models_mgmt import node_status
    from app.monitoring.collector import collector

    models = node_status.models_section()
    slots = node_status.slots_section(models)
    latest = collector.latest or {}
    memory, mine = latest.get("memory") or {}, current(uses)
    return {"id": nodes.LOCAL_ID, "name": name_here(), "here": True, "role": role_of(None, standby=standby), "kind": host.node_kind,
            "state": "working" if slots["in_use"] or _works(mine) else "ready", "since": None, "reason": "", "can_wake": False, "hold": None, "rest": "", "ours": _ours(mine, slots["in_use"]),
            "gpu": _gpu(node_status.gpu_section()), "cpu": rounded((latest.get("cpu") or {}).get("percent")),
            "memory": {"used_mb": rounded(memory["used"] / node_status.MB, MEMORY_STEP_MB), "total_mb": int(memory["total"] // node_status.MB)} if memory.get("total") else None,
            "models": _models(models, _speeds()), "slots": {"total": slots["total"], "busy": slots["in_use"]}, "uses": mine, "game": None, "seen_at": None}


def _state(node: dict[str, Any], view: dict[str, Any], uses: list[str]) -> tuple[str, str]:
    """(様子, 理由の 1 文)。"""
    from app.addons.remote import BUSY_SAID, PLAYING
    from app.placement import wake

    status, why = view["status"], str(view["busy_reason"] or "")
    if status == "disabled":
        return "off", "使わない設定です"
    if status == "up":
        return ("working" if view["slots_busy"] or _works(uses) else "ready"), ""
    if status == "waking":
        return "waking", "起こしています"
    if status == "asleep":
        return "asleep", wake.note(node)
    if status == "busy":
        if why in PLAYING:
            return "gaming", f"{BUSY_SAID[why]}です"
        if why == "manual":
            return "off", "その機械で「使わない」にしてあります"
        if why in ("power", "server_down"):
            return "unreachable", f"{BUSY_SAID[why]}です" if why == "power" else "AONEXIS が動いていません"
        return "working", BUSY_SAID.get(why, "使用中です")
    if status == "unknown":
        return "unreachable", "まだ確かめていません"
    return "unreachable", "頼みに失敗を返しました。少し待ってから、もう一度使います" if nodes.refused(node) else "つながりません。電源が切れているか、離れています"


def _loading(view: dict[str, Any]) -> bool:
    """相手がモデルを読み込み中か（AONEXIS の仕事。終わるとすぐ様子が変わるので、取り直しを速める）。"""
    return view["status"] == "busy" and str(view["busy_reason"] or "") == "loading"


def _hold(view: dict[str, Any]) -> str | None:
    """起こしても意味が無い訳（電源の操作中 = power、機械は起きているが AONEXIS が動いていない = server_down）。無ければ None。"""
    why = str(view["busy_reason"] or "")
    return why if view["status"] == "busy" and why in ("power", "server_down") else None


def _there(node: dict[str, Any], *, standby: bool) -> dict[str, Any]:
    from app.placement.machines import theirs

    view, kept = nodes.view(node), nodes.state(node["id"])
    told = current(kept.in_use)
    state, reason = _state(node, view, told)
    up = view["status"] == "up"
    loaded = view["model_info"] if isinstance(view["model_info"], list) else [{"id": one} for one in view["loaded"] or []]
    return {"id": node["id"], "name": node["name"], "here": False, "role": role_of(node, standby=standby),
            "kind": "mac" if node["kind"] == "mac" else "linux", "state": state, "since": _since(node, state), "reason": reason, "can_wake": nodes.can_wake(view["power"]),
            "hold": _hold(view), "rest": view["rest"], "ours": up and _ours(told, view["slots_busy"]) or _loading(view),
            "gpu": _gpu(view["gpu"]) if up else None, **_system(kept.system if up else None),
            "models": _models([{"loaded": nodes.has_loaded(node, str(row.get("id") or "")), **row} for row in loaded if isinstance(row, dict)]) if up else [],
            "slots": {"total": view["slots_total"], "busy": view["slots_busy"] if up else 0},
            "uses": [theirs(node, one) for one in told] if up else [], "game": kept.game if state == "gaming" else None,
            "seen_at": rounded(view["seen_at"], SEEN_STEP_S) if view["seen_at"] else None}


def _system(said: dict[str, Any] | None) -> dict[str, Any]:
    """相手の AONEXIS が言った CPU とメモリ。古い版の AONEXIS と、代理だけの機械は言わないので null。"""
    said = said or {}
    used, total = said.get("memory_used_mb"), said.get("memory_total_mb")
    return {"cpu": rounded(said.get("cpu_percent")), "memory": {"used_mb": rounded(used, MEMORY_STEP_MB), "total_mb": int(total)} if total and used is not None else None}


def role_of(node: dict[str, Any] | None, *, standby: bool) -> str:
    """機械の役（None はこの機械）。"""
    return "standby" if standby else "command" if node is None else "gaming" if nodes.games(node) else "node"


def roles() -> dict[str, str]:
    """機械の id → 役（ホームと AI の早見表で同じ絵と色を使うため）。"""
    from app.standby import role

    held = role.load()
    mirror = _mirror(held)
    return {nodes.LOCAL_ID: role_of(None, standby=held["role"] == "standby"), **{node["id"]: role_of(node, standby=node["id"] == mirror) for node in others()}}


def brief(node: dict[str, Any]) -> dict[str, Any]:
    """機械 1 台の様子だけ（AI の早見表の場所の札が、ホームと同じ言葉を使うため）。"""
    view = nodes.view(node)
    state, reason = _state(node, view, current(nodes.state(node["id"]).in_use))
    return {"state": state, "reason": reason, "can_wake": nodes.can_wake(view["power"]), **nodes.mood(view)}


def others() -> list[dict[str, Any]]:
    """登録した、ほかの機械を、控え → ふつう → ゲームの順で（この機械の中の実行環境と、クラウドの GPU は機械に数えない）。"""
    from app.standby import role

    mirror = _mirror(role.load())
    rows = [node for node in nodes.list_nodes() if not node.get("provider") and not nodes.on_this_machine(node)]
    return sorted(rows, key=lambda node: 0 if node["id"] == mirror else 2 if nodes.games(node) else 1)


def _mirror(held: dict[str, Any]) -> str:
    """控えの機械の id（無ければ空）。"""
    peer = held["peer"] or {}
    return str(peer.get("node") or "") if peer.get("state") == "approved" else ""


def _standby(rows: list[dict[str, Any]], held: dict[str, Any]) -> dict[str, Any] | None:
    """控えとの向きと、最後に写した時刻。写しは覚えている記録だけで見る（相手へは聞かない）。"""
    from app.standby import role

    peer = held["peer"] or {}
    if held["role"] == "standby":
        active = next((row["id"] for row in rows if row["name"] == peer.get("name")), "")       # 控えの側は、相手の名前だけを知っている
        here, there, at = active, nodes.LOCAL_ID, held["shared_until"]
    elif peer.get("state") == "approved":
        here, there, at = nodes.LOCAL_ID, str(peer.get("node") or ""), (held["last_copy"] or {}).get("at")
    else:
        return None
    asleep = any(row["id"] == there and row["state"] in ("asleep", "waking", "unreachable", "gaming") for row in rows)
    every = role.settings()["interval_min"] * 60
    limit = LATE_ASLEEP_S if asleep or not every else 2 * every
    return {"active": here, "standby": there, "copied_at": rounded(at, SEEN_STEP_S) if at else None,
            "state": "none" if not at else "late" if since(at, time.time()) > limit else "ok"}


def collect(uses: list[str]) -> dict[str, Any]:
    """uses はこの機械の node_status.in_use（重いので、呼ぶ側が長めに使い回す）。"""
    from app.standby import role

    held = role.load()
    mirror = _mirror(held)
    rows = [_here(uses, standby=held["role"] == "standby"), *(_there(node, standby=node["id"] == mirror) for node in others())]
    return {"items": rows, "standby": _standby(rows, held)}
