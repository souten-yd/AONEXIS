"""ほかの機械の Add-on を借りる口（設定の「仕事の配り方」から開く「ほかの機械を使う」）。中身は remote.py、約束は docs/addon-lending.md。"""
from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.addons import health, registry, remote
from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.security.deps import get_current_user, require_permission, user_permissions

router = APIRouter(prefix="/addon-borrow", tags=["addons"])
MANAGE = Depends(require_permission("settings.manage"))


class PlaceRequest(BaseModel):
    machine: str = Field(default="", max_length=64)       # ノードの id。空ならこの機械（入っていなければ登録ごとやめる）


def _error(exc: remote.RemoteError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail={"code": exc.code, "message": str(exc)})


@router.get("")
async def overview(user: User = MANAGE):
    return await remote.overview()


@router.post("/machines/{node_id}/request")
async def request_permission(node_id: str, request: Request, db=Depends(get_db), user: User = MANAGE):
    """「借りたい」と頼む。返す番号を、相手の画面の番号と見くらべてもらう。"""
    try:
        view = await remote.request_permission(node_id)
    except remote.RemoteError as exc:
        audit.record(db, "addon.borrow.request", user=user, resource_type="inference_node", resource_id=node_id, request=request,
                     result="failure", metadata={"result_code": exc.code})
        raise _error(exc) from exc
    audit.record(db, "addon.borrow.request", user=user, resource_type="inference_node", resource_id=node_id, request=request)
    return view


@router.get("/machines/{node_id}")
async def check_permission(node_id: str, user: User = MANAGE):
    """許可されたかを聞き、許可されていれば貸している Add-on を返す。"""
    try:
        return await remote.check_permission(node_id)
    except remote.RemoteError as exc:
        raise _error(exc) from exc


@router.delete("/machines/{node_id}", status_code=204)
def forget(node_id: str, request: Request, db=Depends(get_db), user: User = MANAGE):
    remote.purge(node_id)
    audit.record(db, "addon.borrow.forget", user=user, resource_type="inference_node", resource_id=node_id, request=request)


@router.put("/addons/{addon_id}")
async def place(addon_id: str, body: PlaceRequest, request: Request, db=Depends(get_db), user: User = MANAGE):
    """Add-on をどの機械で動かすか。空なら借りるのをやめて、この機械の物へ戻す（無ければ登録を消す）。"""
    try:
        if body.machine:
            result = await remote.use(addon_id, body.machine)
            with contextlib.suppress(registry.AddonRegistryError):
                result = await health.recheck(addon_id)
        else:
            result = await asyncio.to_thread(registry.return_home, addon_id)
    except remote.RemoteError as exc:
        audit.record(db, "addon.borrow.place", user=user, resource_type="addon", resource_id=addon_id, request=request,
                     result="failure", metadata={"machine": body.machine, "result_code": exc.code})
        raise _error(exc) from exc
    except registry.AddonRegistryError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(db, "addon.borrow.place", user=user, resource_type="addon", resource_id=addon_id, request=request,
                 metadata={"machine": body.machine})
    return result


@router.get("/addons/{addon_id}")
async def where(addon_id: str, user: User = Depends(get_current_user)):
    """借りている Add-on の画面を出せるか（機械の名前・様子・出せない理由・手元へ届いた書き出し）と、予備の道（その機械の画面の住所）。"""
    from app.addons import screen

    return {**await remote.where(addon_id), **await screen.state(addon_id, "settings.manage" in user_permissions(user))}


class GrantRequest(BaseModel):
    grant_id: str = Field(pattern=r"^grant:[0-9a-f-]{36}$")


@router.post("/addons/{addon_id}/grants", status_code=201)
async def pass_grant(addon_id: str, body: GrantRequest, request: Request, db=Depends(get_db), user: User = MANAGE):
    """借りている Add-on の画面で選んだファイル・書き出し先（この機械の grant）を、動かしている機械の Add-on に通じる grant に替える。"""
    from app.addons import desk_copy, screen

    try:
        result = await screen.pass_grant(addon_id, body.grant_id, user.id)
    except remote.RemoteError as exc:
        await asyncio.to_thread(audit.record, db, "addon.borrow.grant", user=user, resource_type="addon", resource_id=addon_id, request=request,
                                result="failure", metadata={"result_code": exc.code})
        raise desk_copy.refusal(exc) from exc
    await asyncio.to_thread(audit.record, db, "addon.borrow.grant", user=user, resource_type="addon", resource_id=addon_id, request=request,
                            metadata={"kind": result["kind"], "size": result["size"]})
    return result
