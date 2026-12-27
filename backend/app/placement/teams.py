"""Nexarch のチームの配り方と、ほかの機械へチームを任せる側（commander/team_machines.py・docs/remote-teams.md）をつなぐ所。

最初に選んでおく機械の正本は Nexarch の設定（team_machine。空なら決めていない）。placement.json には、そこに書けない分
（この機械に決める・2 番目からの機械・起こすか）だけを残し、食い違えば Nexarch の設定に合わせる。
"""
from __future__ import annotations

from typing import Any

from app.models_mgmt.nodes import LOCAL_ID
from app.placement import store
from app.placement.store import Setting


async def with_reasons(rows: list[dict[str, Any]], *, local_only: bool = False) -> list[dict[str, Any]]:
    """チームを動かせない機械に、理由を付ける（リーダーになれる CLI が無いなど。local_only は、守る会話のチームの理由）。"""
    from app.commander import team_machines

    found = await team_machines.overview()
    key = "closed_reason" if local_only else "reason"
    reasons = {LOCAL_ID: found["here"][key], **{row["id"]: row[key] for row in found["machines"]}}
    return [{**row, "reasons": {**(row.get("reasons") or {}), "teams": reasons.get(row["id"], "")}} for row in rows]


def setting() -> Setting:
    from app.commander import settings as commander_settings

    held, chosen = store.get("team"), commander_settings.team_machine()
    first = held.machines[0] if held.mode == "fixed" else ""
    if first == (chosen or LOCAL_ID) or not first and not chosen:
        return held
    return Setting(mode="fixed", machines=[chosen], wake=held.wake) if chosen else Setting(wake=held.wake)


def change(value: Setting) -> None:
    """決めた機械を、依頼書の札で最初に選んでおく機械にもする。任せられない機械なら TeamError。"""
    from app.commander import team_machines

    first = value.machines[0] if value.mode == "fixed" else LOCAL_ID
    team_machines.set_default("" if first == LOCAL_ID else first)
    store.put("team", value)
