"""FastAPI 依存性: 認証・権限。REST と WebSocket の両方で使用する。"""
from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, WebSocket, status, Response
from sqlalchemy.orm import Session, joinedload
from starlette.requests import HTTPConnection

from app.auth.policy import totp_required_for
from app.database import get_db
from app.models import User
from app.security.rate_limit import api_rate_limiter
from app.security.sessions import SESSION_COOKIE, resolve_session, set_session_cookie

_TOTP_ENROLLMENT_PATHS = {
    "/api/v1/auth/me",
    "/api/v1/auth/logout",
    "/api/v1/auth/totp/setup",
    "/api/v1/auth/totp/verify",
}


ACTING = "aonexis.acting"


@dataclass(frozen=True)
class Acting:
    """許可した管理者として、ほかの機械の借り手が使っている印。addons/desk.py が同じプロセスの中で作る scope にだけ入る。
    外から届く scope は ASGI サーバーが作り、見出しも Cookie も URL もこの印にはならない。"""
    user_id: int
    borrower: str


def acting_user(connection: HTTPConnection, db: Session) -> User | None:
    acting = connection.scope.get(ACTING)
    if not isinstance(acting, Acting):
        return None
    user = db.get(User, acting.user_id, options=[joinedload(User.role)])
    db.commit()                       # 流れている間、DB の接続を持ち続けない
    return user if user is not None and user.is_active else None


def get_current_user(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> User:
    token = request.cookies.get(SESSION_COOKIE, "")
    acting = acting_user(request, db)
    resolved = (None, acting) if acting is not None else resolve_session(db, token)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="認証が必要です")
    row, user = resolved
    if getattr(row, "renewed", False):
        # 使っている間は cookie の期限も延ばす。サーバー側だけ延ばしても、
        # browser が login からの固定時間で cookie を捨てるので結局ログアウトする。
        set_session_cookie(response, token)
    if totp_required_for(user) and not user.totp_enabled and request.url.path not in _TOTP_ENROLLMENT_PATHS:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="totp_setup_required",
        )
    return user


def user_permissions(user: User) -> set[str]:
    try:
        return set(json.loads(user.role.permissions_json))
    except Exception:
        return set()


def sight(user: User) -> Callable[[object], bool]:
    """持ち主のある物（端末・コンソール・チーム・自動実行）を、この人に見せてよいか。本人と管理者だけ（sees(0) が真なら管理者）。
    持ち主の記録が無い物（前の版で作った物）は、管理者の物として扱う。見えない物は「無い」と答える（在ることも教えない）。"""
    if "settings.manage" in user_permissions(user):
        return lambda _owner: True
    return lambda owner: bool(owner) and str(owner) == str(user.id)


def require_permission(permission: str):
    def checker(user: User = Depends(get_current_user)) -> User:
        if permission not in user_permissions(user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"権限がありません: {permission}",
            )
        return user

    return checker


def require_permissions(*permissions: str):
    """指定した全権限を要求する。複合操作の片側だけを許可しない。"""
    required = tuple(dict.fromkeys(permissions))

    def checker(user: User = Depends(get_current_user)) -> User:
        missing = [permission for permission in required if permission not in user_permissions(user)]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"権限がありません: {', '.join(missing)}",
            )
        return user

    return checker


async def authenticate_websocket_user(
    websocket: WebSocket,
    db: Session,
    *,
    allow_opaque_origin: bool = False,
) -> User | None:
    """WebSocket の認証 + Origin確認。失敗時はcloseし、権限判定前のUserだけを返す。"""
    from app.config import get_config

    peer = websocket.client.host if websocket.client else "unknown"
    allowed, _retry_after = api_rate_limiter.check(
        "websocket", peer, get_config().security.websocket_rate_limit_per_minute,
    )
    if not allowed:
        await websocket.close(code=4429, reason="rate limited")
        return None
    origin = websocket.headers.get("origin", "")
    host = websocket.headers.get("host", "")
    # 同一オリジンのみ許可（Origin が付かない非ブラウザクライアントは Cookie 必須のため許容）
    if origin and not (allow_opaque_origin and origin == "null"):
        from urllib.parse import urlparse

        parsed = urlparse(origin)
        if parsed.netloc != host:
            await websocket.close(code=4403)
            return None
    acting = acting_user(websocket, db)
    resolved = (None, acting) if acting is not None else resolve_session(db, websocket.cookies.get(SESSION_COOKIE, ""))
    if resolved is None:
        await websocket.close(code=4401)
        return None
    _, user = resolved
    if totp_required_for(user) and not user.totp_enabled:
        await websocket.close(code=4403, reason="totp setup required")
        return None
    return user


async def authenticate_websocket(
    websocket: WebSocket, db: Session, permission: str
) -> User | None:
    """WebSocket の認証 + Origin + 権限確認。失敗時は close して None を返す。"""
    user = await authenticate_websocket_user(websocket, db)
    if user is None:
        return None
    if permission not in user_permissions(user):
        await websocket.close(code=4403)
        return None
    return user
