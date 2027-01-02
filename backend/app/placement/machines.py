"""配り先になる機械の姿（この機械と、登録したノード）。形は docs/distributed-work.md の 1 節。

ノードの様子は、相手の `GET /lend/work/machine` と許可（`/lend/borrowers/me`）から。30 秒の覚えを持ち、寝ている機械は起こさずに、
最後に見た os・cores・tools・許可（data/placement-machines.json）で出す。相手から来た値は、形と大きさを確かめてから使う。
"""
from __future__ import annotations

import asyncio
import platform
import threading
import time
from typing import Any

from app.addons import registry, remote
from app.addons.remote import ALIVE_S, Link, RemoteError
from app.config import data_dir
from app.models_mgmt import node_wake, node_words, nodes
from app.placement import store, wake
from app.platforms import host
from app.security import keystore
from app.work import container, slots

FRESH_S = 30.0
ASK_S = 8.0
LENDS_S = 600.0                          # 許可を頼める機械か（_lends）を、確かめ直す間
_KEPT = ("os", "arch", "cores", "memory_total_gb", "tools", "allows", "reasons", "wake_s", "llm_only")       # 寝ている間も使う値
LLM_ONLY = "LLM だけ使えます（この機械には AONEXIS がありません）"
_LIVE = ("load", "memory_free_gb", "slots")

_lock = threading.Lock()
_held: dict[str, tuple[float, dict[str, Any]]] = {}
_asking: dict[str, asyncio.Lock] = {}
_lends_at: dict[tuple[str, object], float] = {}                               # 機械 → 頼めるかを最後に確かめた時刻


def own(*, share: float = 1.0) -> dict:
    """この機械の姿。貸す側の答え（/lend/work/machine）も、司令塔が自分を数えるときも、これを使う。

    share は、仕事に使ってよい cores の割合（司令塔は、画面の応答のために半分まで）。箱を 1 回起こして道具を調べるので、event loop の上では to_thread で呼ぶ。"""
    tools, reason = container.examine()
    free, total = slots.memory()
    return {"os": host.node_kind, "arch": platform.machine(), "cores": slots.cores(), "load": round(slots.load(), 2),
            "memory_free_gb": round(free, 1), "memory_total_gb": round(total, 1), "slots": slots.count(share=share), "tools": tools,
            "ready": not reason, "reason": reason}


async def here() -> dict[str, Any]:
    share, addons = await asyncio.gather(asyncio.to_thread(store.local_share), asyncio.to_thread(registry.installed_ids))
    mine = await asyncio.to_thread(own, share=share)
    ready, reason = mine.pop("ready", True), str(mine.pop("reason", "") or "")
    return {**mine, "id": nodes.LOCAL_ID, "name": await asyncio.to_thread(nodes.self_name), "here": True, "awake": True, "wakeable": False, "wake_s": 0,
            "hand": True, "permission": "approved", "share": share, "allows": {"work": True, "teams": True, "addons": sorted(addons)},
            "reason": "", "reasons": {} if ready else {"work": reason or "箱を作れません"}}


# ---- ノード ----

def _path():
    return data_dir() / "placement-machines.json"


def _seen(node: dict) -> dict[str, Any]:
    """最後に見た値。同じ id で登録し直した別の機械の物は使わない。"""
    row = keystore.read_json(_path()).get(node["id"])
    return row if isinstance(row, dict) and row.get("node_created_at") == node.get("created_at") else {}


def _keep(node: dict, values: dict[str, Any]) -> None:
    with _lock:
        raw = keystore.read_json(_path())
        row = {**_seen(node), **values, "node_created_at": node.get("created_at")}
        if raw.get(node["id"]) != row:
            known = {one["id"] for one in nodes.list_nodes()}
            keystore.write_json(_path(), {**{key: held for key, held in raw.items() if key in known}, node["id"]: row})


def woke(node: dict) -> None:
    """起きるまでにかかった秒を覚える（次に、起こして使うかを決めるため）。"""
    last = node_wake.last_result(node["id"])
    if last.get("ok") and last.get("waited_s"):
        _keep(node, {"wake_s": float(last["waited_s"])})


def _number(value: object, most: float) -> float | None:
    return min(float(value), most) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def _clean(body: dict[str, Any]) -> dict[str, Any]:
    """相手の答えから、決まった形の値だけを取り出す。"""
    tools, held = body.get("tools"), body.get("slots") if isinstance(body.get("slots"), dict) else {}
    return {"os": body["os"] if body.get("os") in nodes.KINDS else "", "arch": str(body.get("arch") or "")[:32],
            "cores": _number(body.get("cores"), 4096), "load": _number(body.get("load"), 1e6),
            "memory_free_gb": _number(body.get("memory_free_gb"), 1e6), "memory_total_gb": _number(body.get("memory_total_gb"), 1e6),
            "slots": {key: int(_number(held.get(key), 4096) or 0) for key in ("total", "busy")},
            "tools": {str(key)[:32]: str(value)[:64] for key, value in list(tools.items())[:64]} if isinstance(tools, dict) else {}}


def theirs(node: dict, reason: object) -> str:
    """相手の機械が言った理由。相手の言う「この機械」は相手の事なので、名前に替える。"""
    return str(reason).replace("この機械", node["name"]).rstrip(" :：")[:300]


async def _ask(node: dict) -> dict[str, Any]:
    """起きている機械に、許可と姿を聞く。通じなければ transient の RemoteError。"""
    async with Link(node) as link:
        me = await link.call("GET", "/borrowers/me")
        row = await asyncio.to_thread(remote.note, node, me)
        if me.get("state") != "approved":
            raise RemoteError("lend_pending", remote.lacking(row), 409)
        allows = {"work": me.get("work") is True, "teams": me.get("teams") is True, "addons": [str(one)[:100] for one in me.get("addons") or []][:100]}
        reasons = {} if "work" in me else {"work": "AONEXIS が古いため、コマンドを任せられません。更新してください"}
        body: dict[str, Any] = {}
        if allows["work"]:
            try:
                body = await link.call("GET", "/work/machine")
            except RemoteError as exc:
                if exc.transient:
                    raise
                reasons["work"] = theirs(node, exc)
            else:
                if body.get("ready") is not True:
                    reasons["work"] = theirs(node, body.get("reason") or "箱を作れません")
    return {**(_clean(body) if body else {}), "allows": allows, "reasons": reasons}


async def _lends(node: dict) -> bool | None:
    """許可を頼める機械か。AONEXIS が無く LLM だけを貸す機械（ノードの代理など）は、貸し借りの口（/lend/*）が無い。
    頼んでも必ず断られるので、頼むボタンを出す前に、何も変えない頼みで 1 回確かめる。分からなければ None。"""
    try:
        async with asyncio.timeout(ASK_S), Link(node, asking=True) as link:
            await link.call("GET", "/borrowers/me")
    except RemoteError as exc:
        return None if exc.transient or exc.code == "lender_busy" else exc.code != "lend_unsupported"
    except Exception:  # noqa: BLE001 - 時間切れ・宛先が許されていない。分からないままにする
        return None
    return True


def llm_only(node: dict) -> bool:
    """最後に確かめたとき、LLM だけを貸す機械だったか（許可を頼んだことの無い機械について）。"""
    return _seen(node).get("llm_only") is True and not remote.permission(node).get("state")


async def _look(node: dict) -> tuple[bool, str, dict[str, Any]]:
    """(起きているか, 使えない理由, 聞けた値)。寝ている機械は起こさない。許可が無いときの理由は、いつも許可の記録から出す（_node）。"""
    status = nodes.view(node)["status"]
    permission = await asyncio.to_thread(remote.permission, node)
    if permission.get("state") != "approved":        # 待っている許可は、remote.refresh_waiting が聞く
        lends = None
        if status == "up" and not permission.get("state") and time.monotonic() - _lends_at.get((node["id"], node.get("created_at")), float("-inf")) >= LENDS_S:
            if (lends := await _lends(node)) is not None:       # 頼んでいない機械へ、読むたびには聞かない
                _lends_at[(node["id"], node.get("created_at"))] = time.monotonic()
        return status not in ("asleep", "down"), "", {} if lends is None else {"llm_only": not lends}
    if status == "busy":
        return True, str(remote.busy_error(node["name"], nodes.state(node["id"]).busy_reason)), {}
    if status not in ("up", "unknown", "cooldown"):
        return False, "", {}
    try:
        async with asyncio.timeout(ASK_S):
            if status == "unknown" and not await nodes.machine_alive(node, ALIVE_S):       # 健康確認がまだ（CLI など）。寝ている機械をつなぐ時間切れまで待たない
                return False, "", {}
            return True, "", await _ask(node)
    except TimeoutError:
        return False, "", {}
    except RemoteError as exc:
        return (False, "", {}) if exc.transient else (True, str(exc), {})
    except Exception as exc:  # noqa: BLE001 - 宛先が許されていない（egress）・住所の形。1 台の誤りで、ほかの機械まで出せなくしない
        return False, f"つなげません（{str(exc)[:200]}）", {}


async def _node(node: dict, fresh: bool) -> dict[str, Any]:
    async with _asking.setdefault(node["id"], asyncio.Lock()):
        at, held = _held.get(node["id"], (0.0, {}))
        permission = await asyncio.to_thread(remote.permission, node)
        granted = (permission.get("state"), permission.get("allows"))                 # 許可が変わったら、覚えを使わずに聞き直す
        if fresh or not held or time.monotonic() - at > FRESH_S or held["created_at"] != node.get("created_at") or held["granted"] != granted:
            awake, reason, values = await _look(node)
            permission = await asyncio.to_thread(remote.permission, node)
            if values:
                await asyncio.to_thread(_keep, node, {key: values[key] for key in _KEPT if key in values})
            held = {"created_at": node.get("created_at"), "awake": awake, "reason": reason, "live": {key: values.get(key) for key in _LIVE},
                    "kept": await asyncio.to_thread(_seen, node), "granted": (permission.get("state"), permission.get("allows"))}
            _held[node["id"]] = (time.monotonic(), held)
    kept, reason = held["kept"], remote.lacking(permission) or held["reason"]
    bare = kept.get("llm_only") is True and not permission.get("state")
    if bare:
        reason = LLM_ONLY
    if not reason and not kept.get("allows"):
        reason = "まだ様子を見たことがありません（起きている間に、この画面を 1 度開いてください）"
    power = nodes.normalize_power(None, node.get("power"))
    rest = "" if held["awake"] else node_words.rest(node, nodes.state(node["id"]).answered_at)
    return {"id": node["id"], "name": node["name"], "here": False, "os": kept.get("os") or node.get("kind") or "", "arch": kept.get("arch") or "",
            "awake": held["awake"], "wakeable": nodes.can_wake(power), "wake_s": kept.get("wake_s") or node.get("wake_seconds"),
            "facts": (await asyncio.to_thread(wake.facts, node))._asdict(), "wake_note": "" if held["awake"] else await asyncio.to_thread(wake.then, node),
            "rest": rest, "rest_text": node_words.REST.get(rest, ""), "seen_at": max(nodes.state(node["id"]).answered_at, float(node.get("seen_at") or 0)) or None,
            "cores": kept.get("cores"), "memory_total_gb": kept.get("memory_total_gb"), **held["live"], "tools": kept.get("tools") or {},
            "allows": kept.get("allows") or {"work": False, "teams": False, "addons": []}, "hand": nodes.is_hand(node),
            "permission": "llm_only" if bare else remote.standing(permission), "reason": reason, "reasons": kept.get("reasons") or {}}


async def listing(*, fresh: bool = False) -> list[dict[str, Any]]:
    """この機械（先頭）と、登録してある機械。fresh は、覚えを使わずに聞き直す。"""
    rows = [node for node in await asyncio.to_thread(nodes.list_nodes) if not node.get("provider") and node.get("enabled", True)]
    await remote.refresh_waiting()
    return list(await asyncio.gather(here(), *(_node(node, fresh) for node in rows)))


async def one(node: dict) -> dict[str, Any]:
    """起こした後など、1 台だけを聞き直す。"""
    return await _node(node, True)


def reset_for_tests() -> None:
    _held.clear()
    _asking.clear()
    _lends_at.clear()
