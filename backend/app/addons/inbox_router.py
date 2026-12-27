"""受け取り箱の口: ほかの機械の Add-on が作った成果物を、見る・残す・Project Lab へ移す・消す。置き場の設定。"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.addons import inbox
from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.platforms import host
from app.project_lab.service import ProjectLabError
from app.security.deps import require_permission, require_permissions

# どの関数も def（別の thread）にする。外付けの読み書きは待つことがあり、event loop の上では行わない
router = APIRouter(prefix="/addon-inbox", tags=["addon-inbox"])


def _wrap(call: Callable, *args: Any) -> Any:
    try:
        return call(*args)
    except inbox.InboxError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except ProjectLabError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"ディスクの操作に失敗しました: {exc.strerror or type(exc).__name__}") from exc


def _owner(user: User) -> int | None:
    """見てよい物の持ち主。管理者は全部（None）。"""
    return None if user.role.name == "administrator" else user.id


def _mine(item_id: str, user: User) -> dict[str, Any]:
    return _wrap(inbox.get, item_id, _owner(user))


@router.get("")
def list_items(user: User = Depends(require_permission("files.view"))) -> dict:
    return inbox.listing(_owner(user))


def _settings() -> dict:
    return {**inbox.settings(), "drives": inbox.drives(), "drive_note": host.external_note, "notice": inbox.notice()}


@router.get("/settings")
def get_settings(user: User = Depends(require_permission("settings.manage"))) -> dict:
    return _wrap(_settings)


class SettingsBody(BaseModel):
    place: Literal["auto", "temp", "project"] | None = None
    project_id: str | None = Field(None, max_length=255)
    external: str | None = Field(None, max_length=1024)
    keep_days: int | None = Field(None, ge=1, le=365)
    max_gb: int | None = Field(None, ge=1, le=2000)


@router.put("/settings")
def put_settings(body: SettingsBody, request: Request, user: User = Depends(require_permission("settings.manage")),
                 db: Session = Depends(get_db)) -> dict:
    saved = _wrap(inbox.save_settings, body.model_dump(exclude_none=True))
    audit.record(db, "addon_inbox.settings", user=user, resource_type="addon_inbox", request=request, metadata=saved)
    return _wrap(_settings)


@router.get("/{item_id}/content")
def content(item_id: str, user: User = Depends(require_permission("files.view"))) -> FileResponse:
    """中身（Range つき）。画面の中で開くのは画像・音・動画だけで、HTML や SVG などは保存させる（開いても動かない見出しも付ける）。"""
    record = _mine(item_id, user)
    return FileResponse(
        _wrap(inbox.file_of, record), filename=record["name"], media_type=record["content_type"],
        content_disposition_type="inline" if inbox.viewable(record["content_type"]) else "attachment",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox; default-src 'none'"})


class KeepBody(BaseModel):
    keep: bool


@router.put("/{item_id}/keep")
def keep(item_id: str, body: KeepBody, user: User = Depends(require_permission("files.edit"))) -> dict:
    _mine(item_id, user)
    return inbox.view(_wrap(inbox.set_keep, item_id, body.keep))


class MoveBody(BaseModel):
    project_id: str = Field(min_length=1, max_length=255)


@router.post("/{item_id}/project")
def move(item_id: str, body: MoveBody, request: Request, user: User = Depends(require_permissions("files.edit", "project_lab.view")),
         db: Session = Depends(get_db)) -> dict:
    record = _mine(item_id, user)
    moved = _wrap(inbox.to_project, item_id, body.project_id)
    audit.record(db, "addon_inbox.move", user=user, resource_type="addon_inbox", resource_id=item_id, request=request,
                 metadata={"addon_id": record["addon_id"], "project_id": body.project_id, "size": record["size"]})
    return inbox.view(moved)


@router.delete("/{item_id}")
def remove(item_id: str, request: Request, user: User = Depends(require_permission("files.delete")), db: Session = Depends(get_db)) -> dict:
    """消す。Project Lab へ移した物は、一覧から外すだけ（プロジェクトの物は残る）。"""
    record = _mine(item_id, user)
    _wrap(inbox.remove, item_id)
    audit.record(db, "addon_inbox.delete", user=user, resource_type="addon_inbox", resource_id=item_id, request=request,
                 metadata={"addon_id": record["addon_id"], "size": record["size"], "file_removed": record["place"] == "temp"})
    return {"ok": True}
