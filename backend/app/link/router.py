"""AONEXIS どうしを 6 桁でつなぐ口（docs/connect-machines.md）。

- router: 鍵の無い相手が使うのは /link/info と /link/pair の 2 つだけ。番号と鍵が見える道からは断る（offer.safe_path）。
  相手が仮の許可を確かめるのは、貸し借りの口（PUT・DELETE /llm/v1/lend/borrowers/me）。
- admin_router: 番号を出す・やめる（settings.manage・監査つき）。
- lent_router: つないだ相手だけの口（鍵と許可は、貸し借りの口と同じ）。電源を任せた相手の「眠らせる・電源を切る」と、
  つないだ直後の 1 回だけの「こちらの機械も使ってよい」（back.py）。
"""
from __future__ import annotations

import asyncio
import uuid
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Request
from pydantic import Field

from app.addons.lending import LendError
from app.addons.lending_router import Borrower, BorrowerRequest, LendBody, LendRoute, Manager, Strict, _gateway_key, _read
from app.audit import service as audit
from app.database import SessionLocal
from app.link import back, offer
from app.models import User
from app.power import lent
from app.security.rate_limit import api_rate_limiter

BODY_LIMIT, BACK_LIMIT = 4 * 1024, 16 * 1024
PAIRS_PER_MINUTE, LOOKS_PER_MINUTE = 10, 60          # 相手の住所ごと


def _guard(scope: str, limit: int):
    """道と回数を、本文を読む前に確かめる。"""
    def check(request: Request) -> None:
        if not offer.safe_path(request):
            raise LendError(403, "link_insecure", "この道は暗号化されていないため、番号と鍵が見えてしまいます。Tailscale の住所か https の住所でつないでください")
        allowed, retry_after = api_rate_limiter.check(scope, request.client.host if request.client else "", limit)
        if not allowed:
            raise LendError(429, "too_many_tries", f"続けて試しすぎです。{retry_after} 秒ほど待ってください")
    return Depends(check)


def _record(action: str, request: Request, *, user: User | None = None, result: str = "success", **metadata: Any) -> None:
    with SessionLocal() as db:
        audit.record(db, action, user=user, resource_type="aonexis_link", result=result, request=request, metadata=metadata)


router = APIRouter(prefix="/link", tags=["link"], route_class=LendRoute)


class PairRequest(BorrowerRequest):
    code: str = Field(pattern=r"^[0-9]{6}$")
    back: bool = False


@router.get("/info", dependencies=[_guard("link-info", LOOKS_PER_MINUTE)])
def link_info() -> dict[str, Any]:
    """つなぐ前に見せるのは、名前と、窓が開いているかだけ。"""
    return {**offer.about(), "open": offer.is_open()}


@router.post("/pair", dependencies=[_guard("link-pair", PAIRS_PER_MINUTE)])
async def link_pair(request: Request) -> dict[str, Any]:
    body = PairRequest.model_validate_json(await _read(request, BODY_LIMIT))
    try:
        given = await asyncio.to_thread(offer.pair, body.code, body.name, body.instance_id, body.back)
    except LendError as exc:
        if exc.code != "window_closed":              # 閉じている間の頼みは、だれでも何度でも送れるので残さない
            await asyncio.to_thread(_record, "link.pair", request, result="denied", name=body.name, code=exc.code)
        raise
    await asyncio.to_thread(_record, "link.pair", request, name=body.name, borrower_id=given["borrower_id"])
    return given


admin_router = APIRouter(prefix="/link/window", tags=["link"], route_class=LendRoute)


@admin_router.get("")
def link_window(user: Manager) -> dict[str, Any]:
    return offer.view(user.id)


@admin_router.post("")
def open_link_window(body: LendBody, request: Request, user: Manager) -> dict[str, Any]:
    chosen = body.model_dump()
    offer.open_window(user.id, chosen.pop("addons"), chosen)
    _record("link.open", request, user=user, addons=body.addons, **chosen)
    return offer.view(user.id)


@admin_router.delete("")
def close_link_window(request: Request, user: Manager) -> dict[str, Any]:
    offer.close_window()
    _record("link.close", request, user=user)
    return offer.view(user.id)


lent_router = APIRouter(prefix="/llm/v1/lend", tags=["addon-lending"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])


class PowerRequest(Strict):
    action: Literal["suspend", "poweroff"]


@lent_router.post("/power", status_code=202)
async def lent_power(request: Request, session: Borrower, background: BackgroundTasks) -> dict[str, Any]:
    action = PowerRequest.model_validate_json(await _read(request, BODY_LIMIT)).action
    await asyncio.to_thread(lent.accept, session, action)
    ask = uuid.uuid4().hex
    background.add_task(lent.run, session, action, ask)
    return {"accepted": True, "action": action, "ask": ask}


class BackHost(Strict):
    url: str = Field(max_length=200, pattern=r"^https?://[A-Za-z0-9.:\[\]-]+$")
    address: str = Field(max_length=45)


class BackRequest(Strict):
    os: str = Field(max_length=20)
    hosts: list[BackHost] = Field(min_length=1, max_length=back.MAX_HOSTS)
    api_key: str = Field(min_length=16, max_length=512, repr=False)
    secret: str = Field(min_length=16, max_length=512, repr=False)
    borrower_id: str = Field(min_length=16, max_length=64)
    network: dict[str, Any]


@lent_router.post("/back")
async def lend_back(request: Request, session: Borrower) -> dict[str, Any]:
    """つないだばかりの相手が、自分の機械もこちらから使ってよいと言ってきた。"""
    given = BackRequest.model_validate_json(await _read(request, BACK_LIMIT)).model_dump()

    def username() -> str:
        with SessionLocal() as db:
            user = db.get(User, session.owner_user_id)
            return user.username if user else ""

    try:
        node = await back.accept(session.id, given, await asyncio.to_thread(username))
    except LendError as exc:
        await asyncio.to_thread(_record, "link.back", request, result="denied", name=session.name, code=exc.code)
        raise
    await asyncio.to_thread(_record, "link.back", request, name=session.name, node=node["id"], base_url=node["base_url"])
    return {"state": "linked"}
