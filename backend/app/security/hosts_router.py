"""設定の「開ける名前」（security/hosts.py）と、API の一覧。どちらも管理者だけ。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.security import hosts
from app.security.deps import require_permission

router = APIRouter(tags=["settings"])
MANAGE = Depends(require_permission("settings.manage"))


class HostBody(BaseModel):
    name: str = Field(min_length=1, max_length=300)


@router.get("/settings/hosts")
def list_hosts(_: User = MANAGE) -> dict:
    return hosts.view()


@router.post("/settings/hosts")
def add_host(body: HostBody, request: Request, user: User = MANAGE, db: Session = Depends(get_db)) -> dict:
    try:
        name = hosts.add(body.name)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "host.add", user=user, resource_type="host", resource_id=name, request=request)
    return hosts.view()


@router.delete("/settings/hosts/{name}")
def forget_host(name: str, request: Request, user: User = MANAGE, db: Session = Depends(get_db)) -> dict:
    if not hosts.forget(name):
        raise HTTPException(status_code=404, detail="その名前は覚えていません")
    audit.record(db, "host.forget", user=user, resource_type="host", resource_id=name, request=request)
    return hosts.view()


@router.get("/openapi.json")
def api_list(request: Request, _: User = MANAGE) -> dict:
    """この本体の API の一覧（OpenAPI の形）。"""
    return request.app.openapi()
