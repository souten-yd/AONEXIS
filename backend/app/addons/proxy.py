from __future__ import annotations

import re

from collections.abc import AsyncIterator
from urllib.parse import urlsplit, urlunsplit

import httpx
from app.http_tls import shared_ssl_context
import websockets
from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import Response, StreamingResponse
from sqlalchemy.orm import Session, joinedload

from app.addons import bridge, health, registry, remote, tokens
from app.addons.contract import FRAME_SANDBOX
from app.websocket_tasks import run_websocket_tasks
from app.auth.policy import totp_required_for
from app.database import SessionLocal, get_db
from app.models import User
from app.security.deps import ACTING, acting_user, authenticate_websocket_user, user_permissions
from app.security.rate_limit import api_rate_limiter
from app.security.sessions import FRAME_COOKIE, FRAME_HEADER, SESSION_COOKIE, resolve_session
from app.config import get_config

router = APIRouter(prefix="/addon-frame", tags=["addon-frame"])

MAX_REQUEST_BYTES = 16 * 1024 * 1024
# 普通の応答（JSON など）をメモリへ溜めてよい上限。溜めるのは、応答を一度
# 組み立ててから返す作りだからで、上限はそのための保護である。
MAX_RESPONSE_BYTES = 32 * 1024 * 1024

# 溜めずに流す応答の上限。
#
# 音や動画は元々大きい。SonicForge の音楽は最長 600 秒まで作れて、48kHz ステレオ
# 16bit なら 110MB を超える。実測 2026-09-16: 5 分 39 秒の曲（62MB）を画面で
# 再生しようとすると、proxy が 502 を返して「エラー」になっていた。上流は 206 を
# 返しているのに、こちらが中身の長さだけを見て断っていた。
#
# こういうものは溜める必要が無い。browser は範囲を指定して少しずつ取りに来るので、
# そのまま流せばメモリは要らない。上限は「流し続けてよい量」であって、溜める量では
# ないので、別の値にする。
MAX_STREAMED_RESPONSE_BYTES = 2 * 1024 * 1024 * 1024

# 溜めずに流す相手。
#
# 範囲を指定して取りに来たもの（206）は、相手が少しずつ読む気でいるという申告
# そのものである。音と動画は、範囲を使わなくても溜める意味が無い。
_STREAMED_CONTENT_PREFIXES = ("audio/", "video/")
_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
_HOP_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade", "host", "content-length",
}
_PRIVATE_REQUEST_HEADERS = {
    "cookie", "authorization", "proxy-authorization", "x-csrf-token", "x-requested-with",
    "x-control-deck-bridge-session", "origin", "referer",
}
_PRIVATE_RESPONSE_HEADERS = {"set-cookie", "set-cookie2"}
_BRIDGE_PROTOCOL_PREFIX = "control-deck-bridge."
_FRAME_COOKIE, _FRAME_BRIDGE_HEADER = FRAME_COOKIE, FRAME_HEADER
_FRAME_PREFLIGHT_HEADERS = {"content-type", _FRAME_BRIDGE_HEADER}
_FRAME_STATIC_DESTINATIONS = {"audio", "font", "image", "script", "style", "track", "video"}


def _sandbox_csp(policy: str, origin: str) -> str:
    """Keep upstream restrictions while resolving opaque-frame connect 'self'."""
    directives = [part.strip().split() for part in policy.split(';') if part.strip()]
    connect = next((part for part in directives if part[0].lower() == 'connect-src'), None)
    if connect is None:
        default = next((part for part in directives if part[0].lower() == 'default-src'), None)
        if default is not None and "'self'" in default:
            connect = ['connect-src', *default[1:]]
            directives.append(connect)
    if connect is not None and "'self'" in connect and origin not in connect:
        connect.append(origin)
    return '; '.join(' '.join(part) for part in directives)


def _new_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(verify=shared_ssl_context(), timeout=httpx.Timeout(10, read=60), follow_redirects=False)


def _upstream_headers(request: Request, addon_id: str, user_id: int) -> dict[str, str]:
    headers = {
        key: value for key, value in request.headers.items()
        if key.lower() not in _HOP_HEADERS | _PRIVATE_REQUEST_HEADERS
    }
    token = tokens.issue(addon_id, subject=str(user_id), kind="service", actor_user_id=user_id)
    headers["Authorization"] = f"Bearer {token}"
    headers["X-Control-Deck-Addon-ID"] = addon_id
    return headers


def _service_headers(addon_id: str, user_id: int) -> dict[str, str]:
    token = tokens.issue(addon_id, subject=str(user_id), kind="service", actor_user_id=user_id)
    return {
        "Authorization": f"Bearer {token}",
        "X-Control-Deck-Addon-ID": addon_id,
    }


def _frame_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    requested_headers = {
        header.strip().lower()
        for header in request.headers.get("access-control-request-headers", "").split(",")
        if header.strip()
    }
    if (
        request.method == "OPTIONS"
        and request.headers.get("origin") == "null"
        and request.headers.get("access-control-request-method") in _METHODS
        and _FRAME_BRIDGE_HEADER in requested_headers
        and requested_headers <= _FRAME_PREFLIGHT_HEADERS
    ):
        return None
    resolved = resolve_session(db, request.cookies.get(SESSION_COOKIE, ""))
    if (acting := acting_user(request, db)) is not None:
        user = acting                    # ほかの機械が、借りた Add-on の画面を出している（addons/desk.py。許可した管理者として動く）
    elif resolved is not None:
        _session, user = resolved
    else:
        addon_id = request.path_params.get("addon_id", "")
        try:
            payload = tokens.verify(
                request.cookies.get(_FRAME_COOKIE, ""),
                addon_id=addon_id,
                kind="frame",
            )
            actor_user_id = payload.get("actor_user_id")
            if (
                not isinstance(actor_user_id, int)
                or isinstance(actor_user_id, bool)
                or payload.get("sub") != str(actor_user_id)
            ):
                raise tokens.AddonTokenError("frame token actorが不正です")
            user = db.get(User, actor_user_id, options=[joinedload(User.role)])
        except (tokens.AddonTokenError, ValueError, TypeError):
            user = None
        requires_bridge = request.method not in {"GET", "HEAD", "OPTIONS"} or (
            request.headers.get("origin") == "null"
            and request.headers.get("sec-fetch-dest", "") not in _FRAME_STATIC_DESTINATIONS
        )
        bridge_user: User | None = None
        if requires_bridge:
            try:
                bridge_user, _permissions = bridge.authenticate_websocket_session(
                    addon_id,
                    request.headers.get(_FRAME_BRIDGE_HEADER, ""),
                    db,
                )
            except bridge.BridgeAccessError as exc:
                if user is None:
                    # cookie も bridge session も無い。どちらで落ちたかは相手に
                    # 伝えない（どちらが有効かの手掛かりになる）。
                    raise HTTPException(status_code=401, detail="認証が必要です") from exc
                raise HTTPException(status_code=403, detail="Bridge sessionが必要です") from exc
        if user is None:
            # cookie が保存されていない経路。平文 HTTP の LAN アドレスでは、
            # browser の規則により `SameSite=None; Secure` の cookie を保存できない。
            # add-on は不透明 origin の sandbox で動くので `SameSite=None` は外せず、
            # `SameSite=None` は `Secure` を要求する——cookie では届かせようがない。
            #
            # bridge session は header で来るのでこの制限を受けない。中身は cookie と
            # 同じ利用者を指し、発行にはこの add-on を開ける第一者の session が要る。
            # 強さは変わらないので、cookie が無いときの身元はこちらから取る。
            user = bridge_user
        if user is None or not user.is_active:
            raise HTTPException(status_code=401, detail="認証が必要です")
        if bridge_user is not None and bridge_user.id != user.id:
            raise HTTPException(status_code=403, detail="Bridge session scopeが一致しません")
    if totp_required_for(user) and not user.totp_enabled:
        raise HTTPException(status_code=403, detail="totp_setup_required")
    # ここから先は DB を使わない。上流の Add-on への往復が終わるまで session を
    # 抱えていると、その間ずっと pool の接続を 1 本占める。frame は 1 画面で
    # 何十本も同時に飛ぶので、それだけで pool が空になり、次の要求が接続待ちで
    # event loop ごと止まる。用が済んだ時点で返す。
    db.close()
    return user


def _frame_cookie(addon_id: str, user_id: int) -> str:
    """add-on の画面を開いている利用者を指す cookie。

    `SameSite=None` は外せない。add-on は不透明 origin の sandbox iframe で
    動くので、そこから出る要求は常に cross-site として扱われる。そして
    `SameSite=None` は `Secure` を要求する——外すと browser が cookie ごと
    捨てるので、平文でも `Secure` を付けたままにする方が通る。`http://localhost`
    や `http://127.0.0.1` は browser 側が「信頼できる origin」として扱うため、
    TLS が無くてもこの cookie は保存される。
    """
    token = tokens.issue(
        addon_id,
        subject=str(user_id),
        kind="frame",
        actor_user_id=user_id,
        ttl_seconds=tokens.FRAME_TOKEN_TTL_SECONDS,
    )
    return (
        f"{_FRAME_COOKIE}={token}; Path=/addon-frame/{addon_id}/; "
        f"Max-Age={tokens.FRAME_TOKEN_TTL_SECONDS}; HttpOnly; Secure; SameSite=None"
    )


def _connect_websocket(url: str, headers: dict[str, str], subprotocols: list[str]):
    return websockets.connect(
        url,
        additional_headers=headers,
        subprotocols=subprotocols or None,
        proxy=None,
        open_timeout=10,
        close_timeout=5,
        max_size=16 * 1024 * 1024,
    )


def _authorized_runtime(addon_id: str, permissions: set[str], far: bool = False) -> tuple[str, str]:
    """開いてよい画面の (動かしている機械, 上流の住所)。この機械の Add-on なら機械は空で、借りている Add-on なら住所が空（上流は addons/screen.py が相手にする）。
    far は、ほかの機械からの頼み（addons/desk.py）。借りている物を、又貸しはしない。"""
    try:
        current = registry.status(addon_id)
    except registry.AddonRegistryError as exc:
        raise HTTPException(status_code=404, detail="拡張機能が登録されていません") from exc
    if not current["enabled"]:
        raise HTTPException(status_code=409, detail="拡張機能は無効です")
    if current["machine"] and far:
        raise HTTPException(status_code=409, detail=remote.screen_refusal(addon_id))
    effective = registry.effective_for_permissions(permissions)
    views = effective.get("contributions", {}).get("embedded_views", [])
    if not any(item["addon_id"] == addon_id for item in views):
        has_declared_view = bool(current.get("contributions", {}).get("embedded_views"))
        raise HTTPException(
            status_code=409 if has_declared_view else 404,
            detail="利用可能な埋め込み画面がありません",
        )
    if current["machine"]:
        return current["machine"], ""
    return "", health.approved_health_url(current["runtime"]["base_url"], "/").rstrip("/")


def _frame_headers(request: Request, addon_id: str, user_id: int) -> dict[str, str]:
    """画面の答えに、この機械が必ず付ける見出し（上流がこの機械の Add-on でも、ほかの機械でも同じ）。"""
    headers = {"cache-control": "no-store", "Set-Cookie": _frame_cookie(addon_id, user_id)}
    if request.headers.get("origin") == "null":
        headers |= {"Access-Control-Allow-Origin": "null", "Access-Control-Allow-Credentials": "true"}
    return headers


def _content_length(request: Request) -> int | None:
    value = request.headers.get("content-length")
    if value is None:
        return None
    try:
        parsed = int(value)
        if parsed < 0:
            raise ValueError
        return parsed
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Content-Lengthが不正です") from exc


@router.api_route("/{addon_id}/{path:path}", methods=_METHODS)
async def addon_frame_proxy(
    addon_id: str,
    path: str,
    request: Request,
    user: User | None = Depends(_frame_user),
):
    if user is None:
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "null",
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Methods": request.headers["access-control-request-method"],
                "Access-Control-Allow-Headers": request.headers["access-control-request-headers"],
                "Access-Control-Max-Age": "600",
            },
        )
    origin = str(request.url.replace(path='', query='', fragment='')).rstrip('/')
    if not re.fullmatch(r'https?://[A-Za-z0-9.\-:\[\]]+', origin):
        raise HTTPException(status_code=400, detail="Host originが不正です")
    permissions = user_permissions(user)
    machine, base_url = _authorized_runtime(addon_id, permissions, ACTING in request.scope)
    if machine:
        from app.addons import screen          # 借りている物を開くときだけ読み込む（貸す専用の形では要らない）

        return await screen.answer(machine, addon_id, path, request, permissions, _frame_headers(request, addon_id, user.id))
    declared_length = _content_length(request)
    if declared_length is not None and declared_length > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="拡張機能へのrequestが16MiBを超えています")
    body = await request.body()
    if len(body) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail="拡張機能へのrequestが16MiBを超えています")
    url = f"{base_url}/{path.lstrip('/')}"
    if request.url.query:
        url += f"?{request.url.query}"
    client = _new_http_client()
    try:
        upstream = await client.send(
            client.build_request(
                request.method,
                url,
                headers=_upstream_headers(request, addon_id, user.id),
                content=body,
            ),
            stream=True,
        )
    except (httpx.HTTPError, httpx.InvalidURL) as exc:      # InvalidURL: 転送先（Location）が住所として読めない。httpx は、転送を追わなくても行き先を組もうとして投げる
        await client.aclose()
        registry.record_activity(addon_id, "addon-frame.http", "upstream_error")
        raise HTTPException(status_code=502, detail="拡張機能serviceへ接続できません") from exc

    content_type = upstream.headers.get("content-type", "")
    lowered = content_type.lower()
    # 溜めずに流すかどうか。event-stream は終わりが無いので元から流している。
    # 音と動画、および範囲で取りに来られたものも、溜める理由が無い。
    streaming = (
        lowered.startswith("text/event-stream")
        or lowered.startswith(_STREAMED_CONTENT_PREFIXES)
        or upstream.status_code == 206
    )
    upstream_length = upstream.headers.get("content-length")
    if not streaming and upstream_length:
        try:
            too_large = int(upstream_length) > MAX_RESPONSE_BYTES
        except ValueError:
            too_large = False
        if too_large:
            await upstream.aclose()
            await client.aclose()
            registry.record_activity(addon_id, "addon-frame.http", "response_too_large")
            raise HTTPException(status_code=502, detail="拡張機能のresponseが32MiBを超えています")

    headers: dict[str, str] = {}
    for key, value in upstream.headers.items():
        lower = key.lower()
        if lower in _HOP_HEADERS | _PRIVATE_RESPONSE_HEADERS:
            continue
        if lower == "location" and value.startswith("/"):
            value = f"/addon-frame/{addon_id}{value}"
        if lower == "content-security-policy":
            continue
        headers[lower] = value
    # The request origin is the browser-facing Host, never the upstream service.
    policies = [_sandbox_csp(policy, origin) for policy in upstream.headers.get_list('content-security-policy')]
    policies.append(FRAME_SANDBOX)
    headers["content-security-policy"] = ', '.join(policies)
    headers |= _frame_headers(request, addon_id, user.id)
    if lowered.startswith("text/event-stream"):
        # 途中で溜められると、送った端から届かなくなる。音や動画は途中で溜まっても
        # 困らないので、こちらは event-stream にだけ付ける。
        headers["X-Accel-Buffering"] = "no"

    if not streaming:
        transferred = 0
        chunks: list[bytes] = []
        try:
            async for chunk in upstream.aiter_raw():
                transferred += len(chunk)
                if transferred > MAX_RESPONSE_BYTES:
                    registry.record_activity(addon_id, "addon-frame.http", "response_too_large")
                    raise HTTPException(status_code=502, detail="拡張機能のresponseが32MiBを超えています")
                chunks.append(chunk)
        except httpx.HTTPError as exc:
            registry.record_activity(addon_id, "addon-frame.http", "upstream_error")
            raise HTTPException(status_code=502, detail="拡張機能のresponseを受信できません") from exc
        finally:
            await upstream.aclose()
            await client.aclose()
        registry.record_activity(
            addon_id,
            "addon-frame.http",
            "success",
            {"status_code": upstream.status_code, "byte_count": transferred},
        )
        return Response(content=b"".join(chunks), status_code=upstream.status_code, headers=headers)

    async def stream() -> AsyncIterator[bytes]:
        transferred = 0
        result = "success"
        try:
            async for chunk in upstream.aiter_raw():
                transferred += len(chunk)
                if transferred > MAX_STREAMED_RESPONSE_BYTES:
                    # 流す側にも上限は要る。終わらない応答に付き合い続けない。
                    result = "response_too_large"
                    break
                yield chunk
        except httpx.HTTPError:
            result = "upstream_error"
        finally:
            await upstream.aclose()
            await client.aclose()
            registry.record_activity(
                addon_id,
                "addon-frame.http",
                result,
                {"status_code": upstream.status_code, "byte_count": transferred},
            )

    return StreamingResponse(stream(), status_code=upstream.status_code, headers=headers)


@router.websocket("/{addon_id}/{path:path}")
async def addon_frame_websocket(websocket: WebSocket, addon_id: str, path: str):
    db = SessionLocal()
    try:
        requested_protocols = list(websocket.scope.get("subprotocols") or [])
        bridge_protocol = next((item for item in requested_protocols if item.startswith(_BRIDGE_PROTOCOL_PREFIX)), None)
        if bridge_protocol is not None:
            peer = websocket.client.host if websocket.client else "unknown"
            allowed, _retry_after = api_rate_limiter.check(
                "websocket", peer, get_config().security.websocket_rate_limit_per_minute,
            )
            if not allowed:
                await websocket.close(code=4429, reason="rate limited")
                return
            if websocket.headers.get("origin") != "null":
                await websocket.close(code=4403)
                return
            try:
                user, permissions = bridge.authenticate_websocket_session(
                    addon_id,
                    bridge_protocol.removeprefix(_BRIDGE_PROTOCOL_PREFIX),
                    db,
                )
            except bridge.BridgeAccessError:
                await websocket.close(code=4403)
                return
            user_id = user.id
        else:
            user = await authenticate_websocket_user(websocket, db, allow_opaque_origin=True)
            if user is None:
                return
            user_id = user.id
            permissions = user_permissions(user)
    finally:
        db.close()
    try:
        machine, base_url = _authorized_runtime(addon_id, permissions, ACTING in websocket.scope)
    except HTTPException as exc:
        await websocket.close(code={403: 4403, 404: 4404, 409: 4409}.get(exc.status_code, 4500))
        return
    if machine:
        from app.addons import screen

        await screen.join(websocket, machine, addon_id, path, permissions,
                          [item for item in requested_protocols if not item.startswith(_BRIDGE_PROTOCOL_PREFIX)], bridge_protocol)
        return
    parsed = urlsplit(base_url)
    scheme = "wss" if parsed.scheme == "https" else "ws"
    upstream_path = f"/{path.lstrip('/')}"
    url = urlunsplit((scheme, parsed.netloc, upstream_path, websocket.url.query, ""))
    upstream_protocols = [item for item in requested_protocols if not item.startswith(_BRIDGE_PROTOCOL_PREFIX)]
    try:
        async with _connect_websocket(
            url,
            _service_headers(addon_id, user_id),
            upstream_protocols,
        ) as upstream:
            selected_protocol = getattr(upstream, "subprotocol", None)
            accepted_protocol = selected_protocol if selected_protocol in upstream_protocols else bridge_protocol
            await websocket.accept(subprotocol=accepted_protocol)

            async def browser_to_upstream() -> None:
                while True:
                    message = await websocket.receive()
                    if message.get("type") == "websocket.disconnect":
                        return
                    if message.get("text") is not None:
                        await upstream.send(message["text"])
                    elif message.get("bytes") is not None:
                        await upstream.send(message["bytes"])

            async def upstream_to_browser() -> None:
                async for message in upstream:
                    if isinstance(message, str):
                        await websocket.send_text(message)
                    else:
                        await websocket.send_bytes(message)

            await run_websocket_tasks(browser_to_upstream, upstream_to_browser)
            registry.record_activity(addon_id, "addon-frame.websocket", "success")
    except (OSError, TimeoutError, websockets.WebSocketException) as exc:
        registry.record_activity(addon_id, "addon-frame.websocket", "upstream_error")
        try:
            await websocket.close(code=4502, reason="拡張機能のWebSocketへ接続できません")
        except RuntimeError:
            pass
    except (WebSocketDisconnect, RuntimeError):
        registry.record_activity(addon_id, "addon-frame.websocket", "closed")
