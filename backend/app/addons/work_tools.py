"""会話と担い手の道具 `control_deck.work_run`・`control_deck.work_status`: コマンドを、この機械やほかの機械で動かす（中身は work/uses.py）。

動くのは箱の中・作業場所の写しだけで、元のファイルは変わらない。出す・断る・監査に残す決まりは Project Lab の実行の道具（lab_run_start）と同じ。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.models import User
from app.project_lab import service as project_lab
from app.work import uses
from app.work.run import WorkError

RUN_TOOL = "control_deck.work_run"
STATUS_TOOL = "control_deck.work_status"
TOOLS = (RUN_TOOL, STATUS_TOOL)
PERMISSION = "project_lab.run"

_PROJECT = {"project_id": {"type": "string", "minLength": 1, "maxLength": 128, "description": "プロジェクトの id。省くと今のプロジェクト"}}
_JOB = {"job_id": {"type": "string", "minLength": 1, "maxLength": 32, "description": "work_run が返した job_id"}}


def definitions(permissions: set[str], *, worker: bool) -> list[dict[str, Any]]:
    if PERMISSION not in permissions:
        return []
    return [
        {"name": RUN_TOOL,
         "description": "コマンド（試験・ビルド・調べ物）を、この機械やほかの機械（推論 PC など）で動かす。たくさんの試験を分けて並べるときや、手元を重くしたくないときに使う。"
                        "未コミットの変更も含めた作業場所の写しで、外への通信なしに動く。元のファイルは変わらない。"
                        "例: {\"commands\": [\"python -m pytest -q tests/test_a.py\", \"python -m pytest -q tests/test_b.py\"], \"spread\": \"many\"}。プロジェクトに .controldeck/work.json があれば {\"jobs\": [\"backend\"]} のように、決まりの名前でも頼める",
         "inputSchema": {"type": "object", "additionalProperties": False, "required": [],
                         "properties": {**uses.ARGUMENTS, "wait_s": uses.WAIT, **({} if worker else _PROJECT)}}},
        {"name": STATUS_TOOL, "description": "work_run の今（動いている機械・終わった数）か結果。例: {\"job_id\": \"ab12cd34ef56\", \"wait_s\": 300}",
         "inputSchema": {"type": "object", "additionalProperties": False, "required": ["job_id"], "properties": {**_JOB, "wait_s": uses.WAIT}}},
    ]


def _place(arguments: dict[str, Any], claims: dict[str, Any], scope: dict[str, Any] | None) -> tuple[Path, bool, str]:
    """(作業場所, 守る資料のチームか, 監査に残す名前)。チームの担い手は、自分の仕事の作業場所だけ。"""
    if scope:
        from app.commander import teams, workdir

        try:
            team = teams._find_team(teams._load(), scope["team"])  # noqa: SLF001
            task = teams._find_task(team, scope["task"])  # noqa: SLF001
            folder = workdir.resolve_dir(str(task.get("cwd") or team.get("workdir") or ""))
        except (teams.TeamError, OSError, ValueError) as exc:
            raise HTTPException(status_code=409, detail="この仕事の作業場所を使えません") from exc
        return folder, bool(team.get("local_only")), f"{scope['team']}#{scope['task']}"
    project_id = arguments.get("project_id") or claims.get("project_id")
    if not isinstance(project_id, str) or not project_id:
        raise HTTPException(status_code=422, detail="project_id を渡してください（lab_projects で調べられます）")
    try:
        return project_lab.resolve_project(project_id), False, project_id
    except project_lab.ProjectLabError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _wait(arguments: dict[str, Any]) -> float:
    value = arguments.get("wait_s", 120)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= uses.WAIT_MAX:
        raise HTTPException(status_code=422, detail=f"wait_s は 0〜{uses.WAIT_MAX} の整数です")
    return value


async def run(name: str, arguments: dict[str, Any], *, user: User, claims: dict[str, Any], scope: dict[str, Any] | None, permissions: set[str],
              db: Session, request: Request) -> dict[str, Any]:
    if PERMISSION not in permissions:
        raise HTTPException(status_code=403, detail=f"権限がありません: {PERMISSION}")
    wait = _wait(arguments)
    if name == STATUS_TOOL:
        if set(arguments) - {"job_id", "wait_s"} or not isinstance(arguments.get("job_id"), str):
            raise HTTPException(status_code=422, detail="引数は job_id と wait_s だけです")
        try:
            return await uses.follow(arguments["job_id"], owner=user.id, wait=wait)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail="その頼みは見つかりません") from exc
    try:
        ask = uses.asked({key: value for key, value in arguments.items() if key not in ("wait_s", "project_id")})
    except WorkError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    folder, local_only, where = await asyncio.to_thread(_place, arguments, claims, scope)
    job = uses.start(folder, ask, owner=user.id, local_only=local_only)
    audit.record(db, "work.run", user=user, resource_type="job", resource_id=job.id, request=request,
                 metadata={"where": where, "via": "agent_mcp", **ask.record()})
    return await uses.follow(job.id, owner=user.id, wait=wait)
