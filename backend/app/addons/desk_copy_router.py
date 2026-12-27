"""機械の間の写しの口（約束は docs/one-desk.md）。

- lend_router: 相手の側（/api/v1/llm/v1/lend/desk/tree・look）。鍵・秘密の値・失敗の形は、Add-on を貸す口（lending_router.py）と同じ。中身は desk_tree.py。
- router: 手元の画面が使う口（/api/v1/at/transfers）。中身は desk_copy.py。
"""
from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as Db

from app.addons import desk_copy, desk_tree
from app.addons.lending import LendError
from app.addons.lending_router import Borrower, LendRoute, Strict, _gateway_key, _read
from app.addons.remote import RemoteError
from app.audit import service as audit
from app.database import get_db
from app.files.service import FileAccessError
from app.models import User
from app.security.deps import require_permission

lend_router = APIRouter(prefix="/llm/v1/lend/desk", tags=["addon-lending"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])
FilePath = Annotated[str, Query(min_length=1, max_length=4096)]


class TreeBody(Strict):
    upload_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    path: str = Field(min_length=1, max_length=4096)


@lend_router.get("/tree")
async def read_tree(session: Borrower, path: FilePath, block: Annotated[int, Query(ge=0, le=10**9)] = 0,
                    tag: Annotated[str, Query(max_length=64)] = "") -> StreamingResponse:
    headers, blocks = await desk_tree.send(session, path, block, tag)
    return StreamingResponse(blocks, media_type="application/octet-stream", headers=headers)


@lend_router.post("/tree")
async def put_tree(request: Request, session: Borrower) -> dict[str, Any]:
    body = TreeBody.model_validate_json(await _read(request, 16 * 1024))
    return await desk_tree.receive(session, body.upload_id, body.path)


@lend_router.delete("/tree")
async def drop_tree(session: Borrower, name: Annotated[str, Query(min_length=1, max_length=255)]) -> dict[str, Any]:
    await desk_tree.drop(session, name)
    return {"dropped": True}


@lend_router.get("/look")
async def look(session: Borrower, path: Annotated[str, Query(max_length=4096)] = "", text: Annotated[str, Query(max_length=200)] = "",
               offset: Annotated[int, Query(ge=0, le=10**15)] = 0, limit: Annotated[int, Query(ge=100, le=100_000)] = 20_000) -> dict[str, Any]:
    """エージェントの道具 machine_files が読む。path が空なら置き場、text があれば探す。"""
    if text and not path:
        raise LendError(422, "invalid_request", "探すフォルダを選んでください")
    return await desk_tree.look(session, path, text, offset, limit)


# ---------------------------------------------------------------- 手元の画面
router = APIRouter(prefix="/at", tags=["addons"])


class Place(BaseModel):
    machine: str = Field(max_length=64)                    # ノードの id。手元は local
    path: str = Field(min_length=1, max_length=4096)


class TransferBody(BaseModel):
    source: Place = Field(alias="from")
    to: Place                                              # path は入れ先のフォルダ


def refusal(exc: Exception) -> HTTPException:
    """写せない理由を、画面が読む形にする。"""
    if isinstance(exc, RemoteError):
        return HTTPException(exc.status, {"code": exc.code, "message": str(exc), **({"can_wake": True} if exc.data.get("can_wake") else {})})
    if isinstance(exc, FileNotFoundError):
        return HTTPException(404, {"code": "path_not_found", "message": str(exc)})
    return HTTPException(403 if isinstance(exc, FileAccessError) else 409, {"code": "path_refused", "message": str(exc)})


@router.post("/transfers", status_code=202)
async def start_transfer(body: TransferBody, request: Request, user: User = Depends(require_permission("settings.manage")), db: Db = Depends(get_db)):
    """機械の間の写しを始める。進み具合・取り消しは Job。"""
    ends = {"from": body.source.model_dump(), "to": body.to.model_dump()}
    machine = body.source.machine if body.to.machine == desk_copy.HERE else body.to.machine

    async def note(result: str, **more: str) -> None:
        await asyncio.to_thread(audit.record, db, "files.machine_copy", user=user, resource_type="inference_node", resource_id=machine, result=result,
                                request=request, metadata={**ends, **more})

    try:
        job = await desk_copy.start((body.source.machine, body.source.path), (body.to.machine, body.to.path), user.id)
    except (RemoteError, OSError) as exc:
        await note("failure", result_code=getattr(exc, "code", "path_refused"))
        raise refusal(exc) from exc
    await note("success", job_id=job.id)
    return job.to_dict()
