"""ほかの機械からチームを任される口（/api/v1/llm/v1/lend/teams…）。中身は lent_teams.py、約束は docs/remote-teams.md。

鍵・秘密の値・失敗の形は、Add-on を貸す口（addons/lending_router.py）と同じ物を通る。
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import Field

from app.addons.lending_router import JSON_LIMIT, Borrower, LendRoute, Strict, _content, _gateway_key, _read
from app.commander import lent_teams
from app.models_mgmt.gateway import is_confidential_request

router = APIRouter(prefix="/llm/v1/lend/teams", tags=["addon-lending"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])


class HaveBody(Strict):
    have: str = Field(default="", max_length=64)


@router.get("/choices")
def team_choices(session: Borrower) -> dict[str, Any]:
    return lent_teams.choices(session)


@router.post("", status_code=201)
async def start_team(request: Request, response: Response, session: Borrower) -> dict[str, Any]:
    body = lent_teams.NewTeam.model_validate_json(await _read(request, JSON_LIMIT))
    if is_confidential_request(request):            # 代理が付ける印は、本文の local_only が偽でも下ろせない
        body.local_only = True
    made, new = await asyncio.to_thread(lent_teams.start, session, body)
    response.status_code = 201 if new else 200
    return made


@router.get("/{team_id}")
async def team_state(team_id: str, session: Borrower, after: Annotated[str, Query(max_length=64)] = "",
                     wait: Annotated[float, Query(ge=0, allow_inf_nan=False)] = 0) -> dict[str, Any]:
    return await lent_teams.status(session, team_id, after=after, wait=wait)


@router.post("/{team_id}/tool")
async def team_tool(team_id: str, request: Request, session: Borrower) -> dict[str, Any]:
    body = lent_teams.ToolCall.model_validate_json(await _read(request, JSON_LIMIT))
    return await asyncio.to_thread(lent_teams.tool, session, team_id, body)


@router.post("/{team_id}/bundle")
async def team_bundle(team_id: str, request: Request, session: Borrower) -> dict[str, Any]:
    body = HaveBody.model_validate_json(await _read(request, 16 * 1024))
    return await asyncio.to_thread(lent_teams.bundle, session, team_id, body.have)


@router.get("/{team_id}/files/{file_id}")
def team_file(team_id: str, file_id: str, session: Borrower) -> FileResponse:
    return _content(*lent_teams.open_file(session, team_id, file_id))


@router.post("/{team_id}/received")
def team_received(team_id: str, session: Borrower) -> dict[str, Any]:
    return lent_teams.received(session, team_id)
