"""ほかの機械からコマンドの実行を任される口（/api/v1/llm/v1/lend/work…）。中身は lent.py、約束は docs/distributed-work.md の 2 節。

鍵・秘密の値・失敗の形は、Add-on を貸す口（addons/lending_router.py）と同じ物を通る。
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from pydantic import Field

from app.addons.lending_router import JSON_LIMIT, Borrower, LendRoute, Strict, _content, _gateway_key, _read
from app.models_mgmt.gateway import is_confidential_request
from app.work import lent

router = APIRouter(prefix="/llm/v1/lend/work", tags=["addon-lending"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])
After = Annotated[str, Query(pattern=r"^[0-9]{0,18}$")]           # 初めて聞くときは空
Wait = Annotated[float, Query(ge=0, allow_inf_nan=False)]


class BundleBody(Strict):
    upload_id: str = Field(max_length=64)


@router.get("/machine")
def work_machine(session: Borrower) -> dict[str, Any]:
    return lent.machine(session)


@router.post("/trees")
async def open_tree(request: Request, session: Borrower) -> dict[str, Any]:
    body = lent.NewTree.model_validate_json(await _read(request, 16 * 1024))
    return await asyncio.to_thread(lent.open_tree, session, body)


@router.post("/trees/{tree_id}/bundle")
async def put_bundle(tree_id: str, request: Request, session: Borrower) -> dict[str, Any]:
    body = BundleBody.model_validate_json(await _read(request, 16 * 1024))
    return await asyncio.to_thread(lent.put_bundle, session, tree_id, body.upload_id)


@router.post("/runs", status_code=202)
async def start_run(request: Request, session: Borrower) -> dict[str, Any]:
    body = lent.NewRun.model_validate_json(await _read(request, JSON_LIMIT))
    if is_confidential_request(request):            # 代理が付ける印は、本文の local_only が偽でも下ろせない
        body.local_only = True
    return await lent.start(session, body)


@router.get("/runs")
async def list_runs(session: Borrower, after: After = "", wait: Wait = 0) -> dict[str, Any]:
    return await lent.listing(session, after=int(after or -1), wait=wait)


@router.get("/runs/{run_id}")
async def run_state(run_id: str, session: Borrower, after: After = "", wait: Wait = 0) -> dict[str, Any]:
    return await lent.status(session, run_id, after=int(after or -1), wait=wait)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, session: Borrower) -> dict[str, Any]:
    return await lent.cancel(session, run_id)


@router.get("/runs/{run_id}/files/{file_id}")
def run_file(run_id: str, file_id: str, session: Borrower) -> FileResponse:
    return _content(*lent.open_file(session, run_id, file_id))


@router.post("/runs/{run_id}/received")
def run_received(run_id: str, session: Borrower) -> dict[str, Any]:
    return lent.received(session, run_id)
