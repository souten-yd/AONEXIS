"""止まった仕事の対処（やり直す・取り下げる）の入口。

AI アシスタントの道具（`nexarch_team_task`）と、会話のカード・画面の API（`/teams/{id}/tasks/{task}/redo|drop`）が
同じ関数を呼ぶ（1 機能 1 経路）。状態の判断（やり直せるか・チームリーダーの仕事か）はここと leader_mcp が持つ。
"""
from __future__ import annotations

from app.commander import leader_mcp, team_dispatch


def redo_task(team_id: str, task_id: int, note: str) -> dict:
    """note（指摘・指示）つきでもう一度やらせる。統合済み・取り下げ済みの仕事はやり直せない（409）。"""
    note = str(note or "").strip()
    if not note:
        raise leader_mcp.ToolError("note（指摘・指示）を渡してください")
    task = leader_mcp._find(leader_mcp._read(team_id), task_id)  # noqa: SLF001 - チームリーダーの仕事だけ
    if task.get("status") in ("done", "dropped"):
        raise leader_mcp.ToolError(f"#{task_id} はやり直せません（状態: {task.get('status')}）", 409)
    out = leader_mcp._redo(team_id, task_id, note)  # noqa: SLF001
    team_dispatch.kick(team_id)
    return out


def drop_task(team_id: str, task_id: int, reason: str = "") -> dict:
    """取り下げる（画面の警告と段の数から外れる）。走っている仕事などは leader_mcp 側が 409 で断る。"""
    leader_mcp._find(leader_mcp._read(team_id), task_id)  # noqa: SLF001
    return leader_mcp.tool_drop_task(team_id, {"run_ids": [task_id], "reason": reason or ""})
