"""Add-on をほかの機械へ貸す口。中身は lending.py、通信の約束は docs/addon-lending.md。

- router: 借りる側が使う口（/api/v1/llm/v1/lend/…）。ゲートウェイの鍵に加えて、見出し X-Control-Deck-Lend の秘密の値を見る。
- admin_router: 貸す側の管理者の画面（/api/v1/addon-lending）。settings.manage・監査つき。
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model, field_validator, model_validator
from starlette.requests import ClientDisconnect

from app.addon_runtime.grants import MAX_TRANSFER_BYTES
from app.addons import lending
from app.addons.execution import AddonExecutionError
from app.addons.lending import LendError, RunRequest, Session
from app.audit import service as audit
from app.database import SessionLocal
from app.files.router import Blocks
from app.models import User
from app.models_mgmt.gateway import _authorize, is_confidential_request
from app.security.deps import require_permission
from app.security.localhost import bearer_of

logger = logging.getLogger("control_deck.addon_lending")
JSON_LIMIT = 2 * 1024 * 1024
AHEAD_WAIT_S = 20.0                     # 前の続きが届くのを待つ長さ。過ぎたら、届いた所を答えて送り直してもらう
BODY_S = 120.0                          # 本文が届き終わるのを待つ長さ。8 MiB を、遅い線（毎秒 70 KB）でも送り終える


class LendRoute(APIRoute):
    """断る理由を、約束の形 {"detail": {"code", "message"}} にそろえる。届いた値は返さず、ログにも書かない。"""

    def get_route_handler(self) -> Callable:
        handle = super().get_route_handler()

        async def wrapped(request: Request):
            try:
                return await handle(request)
            except AddonExecutionError as exc:
                return JSONResponse({"detail": exc.public_detail()}, exc.status_code)
            except ClientDisconnect:                      # 送っている途中で切れた（やめた・つなぎ直す）。受け取る人はもういない
                return Response(status_code=499)
            except (RequestValidationError, ValidationError) as exc:
                places = "・".join(".".join(str(part) for part in error["loc"]) for error in exc.errors()[:5])
                return JSONResponse({"detail": {"code": "invalid_request", "message": f"頼みの形が違います（{places[:200]}）"}}, 422)

        return wrapped


def _gateway_key(request: Request) -> None:
    try:
        _authorize(request)
    except HTTPException as exc:
        raise LendError(exc.status_code, "gateway_key_refused", str(exc.detail)) from exc


router = APIRouter(prefix="/llm/v1/lend", tags=["addon-lending"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])
SECRET = "X-Control-Deck-Lend"
Secret = Annotated[str, Header(alias=SECRET, max_length=200)]


async def _session(request: Request, secret: Secret = "") -> Session:
    session = request.state.lend_session = await lending.open_session(secret)
    return session


Borrower = Annotated[Session, Depends(_session)]


async def _read(request: Request, limit: int) -> bytes:
    """本文を上限まで読む。鍵を確かめた後に呼ぶ（確かめる前に、大きな本文をメモリへ入れない）。
    本文は相手の都合の速さで届くので、待つ時間に上限を置き、届き終わったら許可をもう一度確かめる。待っている間に取り消された頼みは、ここで断る。"""
    body = bytearray()
    try:
        async with asyncio.timeout(BODY_S):
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    raise LendError(413, "body_too_large", f"1 回に送れるのは {limit // 1024} KiB までです")
    except TimeoutError:
        raise LendError(408, "body_too_slow", "本文が届き終わりませんでした") from None
    except ClientDisconnect:
        raise LendError(400, "body_cut", "本文が途中で切れました") from None
    session = getattr(request.state, "lend_session", None)
    # 端末の許しだけが変わっても、送っている途中のファイルは断らない。端末の口は、中へ渡す直前に確かめ直す（desk._still_allowed）
    if session is not None and replace(await lending.open_session(request.headers.get(SECRET, "")), **{"shell": session.shell}) != session:
        raise LendError(403, "lend_not_allowed", "本文を待つ間に、許可が変わりました")
    return bytes(body)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BorrowerRequest(Strict):
    name: str = Field(min_length=1, max_length=60)
    instance_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")

    @field_validator("name")
    @classmethod
    def printable(cls, value: str) -> str:
        if not value.strip() or not value.isprintable():
            raise ValueError("名前に制御文字は使えません")
        return value.strip()


class UploadRequest(Strict):
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(ge=0, le=lending.UPLOAD_TOTAL_LIMIT)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class ReceivedRequest(Strict):
    files: list[str] = Field(default_factory=list, max_length=lending.MAX_ASSETS)
    assets: list[str] = Field(default_factory=list, max_length=lending.MAX_ASSETS)


@router.post("/borrowers", status_code=201)
async def ask_to_borrow(request: Request) -> dict[str, Any]:
    body = BorrowerRequest.model_validate_json(await _read(request, 16 * 1024))
    return await asyncio.to_thread(lending.ask, body.name, body.instance_id, bearer_of(request))


@router.get("/borrowers/me")
async def who_am_i(secret: Secret = "") -> dict[str, Any]:
    return await lending.hello(secret)


class SettleRequest(Strict):
    known: list[Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]] = Field(default_factory=list, max_length=64)          # 前の許可を知っている印（lending.proof）


@router.put("/borrowers/me")
async def settle_link(request: Request, secret: Secret = "") -> dict[str, Any]:
    """6 桁でつなぐ相手が、これから登録する（仮の許可を本物にする）。"""
    from app.link import offer

    raw = await _read(request, 16 * 1024)
    row, known = await lending.settle(secret, SettleRequest.model_validate_json(raw).known if raw else [])
    offer.settled(row["id"])
    return {**await asyncio.to_thread(lending.me, secret), "known": known}


@router.delete("/borrowers/me", status_code=204)
async def leave_lender(secret: Secret = "") -> None:
    """借りる側がやめる。許可と、この相手だけの鍵を捨てる。"""
    from app.link import offer

    offer.settled(await lending.leave(secret), done=False)


@router.get("/addons")
def lent_addons(session: Borrower) -> dict[str, Any]:
    return lending.catalog(session)


@router.get("/addons/{addon}/schema")
async def lent_schema(addon: str, session: Borrower, path: Annotated[str, Query(max_length=512)]) -> dict[str, Any]:
    return await lending.schema(session, addon, path)


@router.post("/uploads", status_code=201)
async def create_upload(request: Request, session: Borrower) -> dict[str, Any]:
    body = UploadRequest.model_validate_json(await _read(request, 16 * 1024))
    if body.size > MAX_TRANSFER_BYTES and not session.desk:          # 大きい物は、機械の間の写し（docs/one-desk.md）だけ
        raise LendError(413, "upload_too_large", f"1 つに送れるのは {MAX_TRANSFER_BYTES // 1024 ** 3} GiB までです")
    return await asyncio.to_thread(lending.add_upload, session, body.name, body.size, body.sha256)


@router.put("/uploads/{upload_id}")
async def continue_upload(upload_id: str, request: Request, session: Borrower, offset: Annotated[int, Query(ge=0)]) -> dict[str, Any]:
    chunk = await _read(request, lending.CHUNK_LIMIT)
    until = time.monotonic() + AHEAD_WAIT_S
    while await asyncio.to_thread(lending.early, session, upload_id, offset) and time.monotonic() < until:       # 返事を待たずに送られた続き。前が届くのを待つ
        await asyncio.sleep(0.005)
    return await asyncio.to_thread(lending.put_upload, session, upload_id, offset, chunk)


@router.post("/runs", status_code=202)
async def start_run(request: Request, session: Borrower) -> dict[str, Any]:
    body = RunRequest.model_validate_json(await _read(request, JSON_LIMIT))
    if is_confidential_request(request):            # 代理が付ける印は、本文の local_only が偽でも下ろせない
        body.local_only = True
    return await lending.start(session, body)


@router.get("/runs/{run_id}")
async def run_status(run_id: str, session: Borrower, after: int = -1,
                     wait: Annotated[float, Query(ge=0, allow_inf_nan=False)] = 0) -> dict[str, Any]:
    return await lending.status(session.id, run_id, after=after, wait=wait)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, session: Borrower) -> dict[str, Any]:
    return await lending.cancel(session.id, run_id)


@router.post("/runs/{run_id}/received")
async def run_received(run_id: str, request: Request, session: Borrower) -> dict[str, Any]:
    body = ReceivedRequest.model_validate_json(await _read(request, JSON_LIMIT))
    return await asyncio.to_thread(lending.received, session.id, run_id, body.files, body.assets)


def _content(path: Path, item: dict[str, Any]) -> FileResponse:
    return Blocks(path, media_type=item["content_type"], headers={
        "ETag": f'"{item["sha256"]}"', "X-Content-SHA256": item["sha256"], "X-File-Name": quote(item["name"], safe=""),
        "Content-Disposition": "attachment", "Cache-Control": "private, no-store",
    })


@router.get("/runs/{run_id}/files/{file_id}")
def run_file(run_id: str, file_id: str, session: Borrower) -> FileResponse:
    return _content(*lending.open_file(session.id, run_id, file_id))


@router.get("/assets/{addon}/{asset_id}")
async def lent_asset(addon: str, asset_id: str, session: Borrower) -> FileResponse:
    return _content(*await lending.open_asset(session, addon, asset_id))


# ---------------------------------------------------------------- 貸す側の管理者
admin_router = APIRouter(prefix="/addon-lending", tags=["addon-lending"], route_class=LendRoute)
Manager = Annotated[User, Depends(require_permission("settings.manage"))]


class _Lent(Strict):
    """貸す物の全部（変えるときも、残す物を含めて送る）。lending.PERMITS はどれも、この機械を動かせる許可なので、書かなければ切
    （変えるときの shell だけは、書かなければ前のまま。lending.change）。"""
    addons: list[str] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def shell_needs_desk(self) -> "_Lent":
        if self.shell and not self.desk:
            raise ValueError("端末を許すには、ファイル・プロジェクト・会話も許してください")
        return self


LendBody = create_model("LendBody", __base__=_Lent, **{name: (bool, False) for name in lending.PERMITS})


def _record(action: str, user: User, request: Request, row: dict[str, Any]) -> None:
    with SessionLocal() as db:
        audit.record(db, action, user=user, resource_type="addon_borrower", resource_id=row["id"], request=request,
                     metadata={"name": row["name"], "addons": row["addons"], **{name: row[name] for name in lending.PERMITS}})


@admin_router.get("")
def lending_overview(user: Manager) -> dict[str, Any]:
    return lending.overview()


@admin_router.post("/{borrower_id}/approve")
async def approve_borrower(borrower_id: str, body: LendBody, request: Request, user: Manager) -> dict[str, Any]:
    row = await lending.approve(borrower_id, user_id=user.id, **body.model_dump())
    await asyncio.to_thread(_record, "addon.lend.approve", user, request, row)
    return await asyncio.to_thread(lending.overview)


@admin_router.put("/{borrower_id}")
async def change_borrower(borrower_id: str, body: LendBody, request: Request, user: Manager) -> dict[str, Any]:
    row = await lending.change(borrower_id, **{"addons": body.addons, **body.model_dump(exclude_unset=True)})
    await asyncio.to_thread(_record, "addon.lend.change", user, request, row)
    return await asyncio.to_thread(lending.overview)


@admin_router.delete("/{borrower_id}")
async def remove_borrower(borrower_id: str, request: Request, user: Manager) -> dict[str, Any]:
    """待ちの頼みを断る・許可を取り消す。"""
    row = await lending.revoke(borrower_id)
    await asyncio.to_thread(_record, "addon.lend.deny" if row["state"] == "pending" else "addon.lend.revoke", user, request, row)
    return await asyncio.to_thread(lending.overview)
