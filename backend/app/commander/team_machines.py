"""Nexarch のチームを動かす機械の選択（約束は docs/remote-teams.md の「動かす機械」）。

ほかの機械は、利用者が登録し、相手がチームを任せる許可をした物だけ。手元の機械（nodes.is_hand）でなければ、名前を出して選べなくする
（作業場所の中身を丸ごと渡すため）。寝ている機械は起こさず、前に聞いた答え（data/ai-commander/team-machines.json）で出す。
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from app.addons import remote
from app.addons.remote import Link, RemoteError
from app.commander import settings as commander_settings, team_leader, team_roles, teams
from app.config import data_dir
from app.models_mgmt import nodes
from app.security import keystore

FRESH_S = 30.0
ASK_S = 8.0
_lock = threading.Lock()


def _path():
    return data_dir() / "ai-commander" / "team-machines.json"


def _held() -> dict[str, dict[str, Any]]:
    return {k: v for k, v in keystore.read_json(_path()).items() if isinstance(v, dict)}


def _keep(machine: str, row: dict[str, Any]) -> None:
    with _lock:
        keystore.write_json(_path(), {**_held(), machine: row})


def _permitted() -> list[dict]:
    """登録と許可がある機械（チームも任せてよいかは、聞くまで分からない）。"""
    return [node for node in nodes.list_nodes()
            if not node.get("provider") and node.get("enabled", True) and remote.permission(node).get("state") == "approved"]


async def _ask(node: dict) -> dict[str, Any] | None:
    """使えるリーダーと担い手を聞く。通じなければ None（前の答えを使う）。"""
    try:
        async with asyncio.timeout(ASK_S), Link(node) as link:
            answer = await link.call("GET", "/teams/choices")
    except (RemoteError, TimeoutError) as exc:
        if getattr(exc, "code", "") not in ("lend_not_allowed", "lend_unsupported", "lend_not_approved"):
            return None
        answer = {"allowed": False}
    row = {"allowed": answer.get("allowed", True), "ready": answer.get("ready") is True, "reason": str(answer.get("reason") or "")[:300],
           "closed_reason": str(answer.get("closed_reason") or "")[:300], "note": str(answer.get("note") or "")[:500], "at": time.time(),
           "node_created_at": node.get("created_at"),
           "choices": [c for c in answer.get("choices") or [] if isinstance(c, dict) and isinstance(c.get("endpoint"), dict)][:500]}
    await asyncio.to_thread(_keep, node["id"], row)
    return row


async def _view(node: dict, held: dict[str, Any]) -> dict[str, Any] | None:
    view = nodes.view(node)
    status = view["status"]
    row = held if held.get("node_created_at") == node.get("created_at") else {}
    asleep = status not in ("up", "unknown", "cooldown", "busy")
    at = float(row.get("at") or 0)
    changed = float(remote.permission(node).get("noted_at") or 0) > at          # 許可が変わった後は、前の答えの覚えを使わない
    if not asleep and (changed or time.time() - at > FRESH_S):
        answer = await _ask(node)
        row, asleep = answer or row, answer is None and status != "busy"
    if not row.get("allowed"):
        return None
    reason = str(row.get("reason") or "")
    if not nodes.is_hand(node):
        reason = f"手元の機械として扱われていないため、作業場所を渡せません（{nodes.effective_trust(node)[1]}）"
    elif asleep and not nodes.can_wake(nodes.normalize_power(None, node.get("power"))):
        reason = "応答しません（この機械から起こす設定はありません）"
    return {"id": node["id"], "name": node["name"], "ready": not reason, "reason": reason, "closed_reason": reason or str(row.get("closed_reason") or ""),
            "asleep": asleep, **nodes.mood(view), "busy": status == "busy"}


def _opencode_runs() -> bool:
    """この機械の会話で OpenCode が動くか。動かなければ、依頼書の下書きは会話の LLM が作る（workflows/team_draft.py）。"""
    from app.features import registry
    from app.integrations.opencode import provider

    return registry.is_enabled("opencode-v2") and not provider.box_missing()


def _here() -> dict[str, Any]:
    fresh = {"id": "t00000000", "roles": team_roles.new_team_roles(), "leader": team_roles.new_team_leader()}
    reason = team_leader.unavailable(fresh)
    return {"ready": not reason, "reason": reason, "closed_reason": team_leader.unavailable({**fresh, "local_only": True})}


async def overview() -> dict[str, Any]:
    """選べる機械と既定。recommended は最初に選んでおく機械（空ならこの機械）。waiting は、許可を頼んで待っている間（画面は、その間だけ短い間で読み直す）。"""
    waiting = await remote.refresh_waiting()
    permitted, held, here = await asyncio.gather(asyncio.to_thread(_permitted), asyncio.to_thread(_held), asyncio.to_thread(_here))
    machines = [row for row in await asyncio.gather(*(_view(node, held.get(node["id"], {})) for node in permitted)) if row]
    able = {row["id"] for row in machines if row["ready"]}
    chosen = await asyncio.to_thread(commander_settings.team_machine)
    first = next((row["id"] for row in machines if row["id"] in able), "")
    # 決めた機械が使えればそれ。この機械にリーダーになれる CLI が無ければ、動かせる機械を勧める
    recommended = chosen if chosen in able else first if not here["ready"] else ""
    return {"default": chosen, "here": here, "machines": machines, "recommended": recommended,
            "opencode": await asyncio.to_thread(_opencode_runs), "waiting": waiting}


def known(machine: str) -> dict[str, Any]:
    """任せてよい機械か。だめなら理由つきの TeamError（使えるかどうかは、始めるときに相手へ聞く）。"""
    node = next((n for n in _permitted() if n["id"] == machine), None)
    if node is None:
        raise teams.TeamError("その機械へは任せられません。「別の機械」の登録と、相手の許可を確かめてください", 409)
    if not nodes.is_hand(node):
        raise teams.TeamError(f"{node['name']} は手元の機械として扱われていないため、作業場所を渡せません（{nodes.effective_trust(node)[1]}）", 403)
    return node


def choices(machine: str) -> dict[str, Any]:
    """その機械で選べる担い手（前に聞いた答え。画面の役割の設定に並べる）。"""
    row = _held().get(machine, {})
    return {"choices": row.get("choices") or [], "note": row.get("note") or ""}


def set_default(machine: str) -> dict[str, Any]:
    if machine:
        known(machine)
    return commander_settings.set_team_machine(machine)
