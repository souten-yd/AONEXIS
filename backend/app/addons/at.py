"""手元の側: ほかの機械の画面の API を /api/v1/at/<機械>/<相手の道> で使う。約束は docs/one-desk.md、相手の側は desk.py。

- 使えるのは settings.manage の人だけ。通信は、Add-on を借りるのと同じ Link（証明書のピン留め・宛先の検査・許可の秘密の値）。
- 相手の答えは信じない。見出しは許した物だけを通し、HTML などは sandbox に入れ、別の宛先への転送は通さない。
- 寝ている機械は起こさず、理由を返す（起こすかは、画面で人が決める）。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import re
import time
from collections.abc import AsyncIterator
from typing import Annotated, Any
from urllib.parse import quote

import anyio
import httpx
from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from app.addons import desk, desk_copy, remote
from app.addons.remote import RemoteError
from app.audit import service as audit
from app.database import SessionLocal, get_db
from app.models import User
from app.models_mgmt import node_status, nodes
from app.security.deps import authenticate_websocket, require_permission
from app.websocket_tasks import run_websocket_tasks

ASK_S = 4.0                             # 一覧を作るために、1 台へ聞いてよい長さ
TIMEOUT = httpx.Timeout(600.0, connect=5.0, write=60.0)               # 相手の中の処理（書き出し・確認など）が終わるまで待つ
SOCKET_TIMEOUT = httpx.Timeout(desk.BEAT_S * 2.5, connect=5.0)        # 生きている印が来なければ、切れたとみなす
FRAME_LIMIT = 1024 * 1024               # 画面から来る 1 枠。JSON にすると 6 倍まで膨らむので、本文の上限（8 MiB）に収まる大きさ
LINE_LIMIT = 16 * 1024 * 1024
LOST = 4503                             # 相手につなげない・続けられないときの、WebSocket の閉じる番号。理由は code
KEPT = ("content-type", "content-length", "content-encoding", "content-range", "accept-ranges", "content-disposition", "etag", "last-modified",
        "cache-control", "vary", "retry-after", "cross-origin-resource-policy")
# 開いても、中のプログラムが動かない種類。ほか（HTML・SVG・XML・分からない物）は sandbox に入れる
INERT = re.compile(r"application/(json|pdf|octet-stream|zip|x-ndjson|javascript)|text/(plain|css|csv|markdown|javascript|event-stream)|image/(?!svg)[\w.+-]+|(audio|video|font|model)/[\w.+-]+")
SANDBOX = ("allow-scripts", "allow-modals", "allow-forms", "allow-popups", "allow-downloads")          # 相手が付けていれば残してよい物。allow-same-origin は残さない
_ALLOW = {"lend_pending", "lend_not_approved", "lend_not_requested", "lend_not_allowed", "lend_owner_unavailable"}
# 下見の鍵が入っている答え。鍵は URL の中にあり、下見の枠（sandbox）からの要求には Cookie が付かないので、この機械が管理者に渡した鍵かどうかで見分ける
KEYED = re.compile(r"project-lab/(projects/[^/]+/(preview-token|runs|file-runs)|runs(/[^/]+(/cancel)?)?)|opencode/workspaces/[^/]+/lab(/run|/stop)?")
VIEW_KEY = re.compile(rb'"/project-view/[rw]/[\w-]+/([\w-]+)/"')
VIEW_S = 86400.0                        # 動かしている間、画面が読み直すたびに延びる
_keys: dict[str, tuple[str, float]] = {}        # 鍵 → 機械と期限


# ---------------------------------------------------------------- 失敗の言い方
def _away(node: dict) -> RemoteError | None:
    """寝ている・応答が無いと分かっている機械なら、その理由。送って待たせない。"""
    row = nodes.view(node)
    if row["status"] in ("asleep", "waking"):
        said = "起こしている途中です" if row["status"] == "waking" else "寝ています"
        return RemoteError("machine_asleep", f"{node['name']} は{said}", 409, data={"can_wake": True})
    if row["status"] == "down":
        return RemoteError("machine_unreachable", f"{node['name']} が応答しません", 503)
    return None


async def _said(node: dict, exc: RemoteError) -> RemoteError:
    """借りる側の失敗を、画面が見分ける言い方にそろえる。"""
    if exc.code in _ALLOW:
        return RemoteError("desk_not_allowed", str(exc), 403)
    if exc.code == "lend_unsupported":
        return RemoteError("desk_version", f"{node['name']} の AONEXIS が古い版です。自動で更新されるまで待ってください", 409)
    if exc.code == "lender_unreachable":
        await nodes.probe(node)                     # 使っている間に寝たのかを、起こさずに確かめる
        return await asyncio.to_thread(_away, node) or RemoteError("machine_unreachable", str(exc), 503)
    if exc.code.startswith("lender_"):
        return RemoteError("machine_unreachable", str(exc), 503)
    return exc


def _refusal(exc: RemoteError) -> JSONResponse:
    extra = {"can_wake": True} if exc.data.get("can_wake") else {}
    return JSONResponse({"detail": {"code": exc.code, "message": str(exc), **extra}}, exc.status)


async def _machine(machine: str) -> dict:
    try:
        node = await remote.lender(machine)
    except RemoteError as exc:
        raise RemoteError("machine_missing", "この機械は登録されていないか、無効になっています", 404) from exc
    if away := await asyncio.to_thread(_away, node):
        raise away
    return node


def _version() -> dict[str, str]:
    return {desk.VERSION: node_status.lender_name()["version"]}


# ---------------------------------------------------------------- 使える機械
async def _trouble(node: dict) -> RemoteError | None:
    """いま使えない理由。使えるなら None。"""
    if error := await asyncio.to_thread(_away, node):
        return error
    try:
        async with asyncio.timeout(ASK_S), remote.Link(node) as link:
            row = await asyncio.to_thread(remote.note, node, await link.call("GET", "/borrowers/me"))
    except TimeoutError:
        return RemoteError("machine_unreachable", f"{node['name']} の答えが遅すぎます", 503)
    except RemoteError as exc:
        return await _said(node, exc)
    if row.get("state") != "approved":
        return await _said(node, remote.not_allowed(node, row))
    if (row.get("lender") or {}).get("version") != node_status.lender_name()["version"]:
        return RemoteError("desk_version", f"{node['name']} と版が違います。両方が自動で更新されるまで待ってください", 409)
    if not row["allows"].get("desk"):
        return RemoteError("desk_not_allowed", f"{node['name']} の画面で、ファイル・プロジェクト・会話を使う許可をしてください", 403)
    return None


async def _look(node: dict) -> dict[str, Any] | None:
    """画面に並べる 1 台。頼んだことの無い機械は出さない。"""
    if not await asyncio.to_thread(remote.permission, node):
        return None
    error = await _trouble(node)
    state = {"machine_asleep": "asleep", "desk_not_allowed": "not_allowed", "desk_version": "old_version"}.get(error.code, "unreachable") if error else "ready"
    return {"id": node["id"], "name": node["name"], "state": state, "can_wake": state == "asleep", "message": str(error or "")}


# ---------------------------------------------------------------- HTTP
def _policy(answer: httpx.Response, here: str, app: bool) -> str:
    """相手の CSP。中の自分の住所を、この機械での住所に直す。開くとプログラムが動く種類は、必ず sandbox に入れる。
    app は、動かしている Web アプリの下見（プログラムは動かすが、生まれは別にする）。"""
    given = ", ".join(answer.headers.get_list("content-security-policy")).replace(f"http://{desk.HOST}{desk.API}", here)
    if answer.status_code in (204, 304) or INERT.fullmatch(answer.headers.get("content-type", "").partition(";")[0].strip().lower()):
        return given
    boxes = [set(words.lower().split()) for words in re.findall(r"(?:^|[;,])\s*sandbox\b([^;,]*)", given, re.IGNORECASE)]
    kept = [word for word in SANDBOX if (boxes or app) and all(word in box for box in boxes)]
    return ", ".join(filter(None, [given, " ".join(["sandbox", *kept])]))           # sandbox は、最後に書いた物が効く


def _headers(answer: httpx.Response, name: str, origin: str, place: str, app: bool) -> dict[str, str]:
    headers = {key: answer.headers[key] for key in KEPT if key in answer.headers and not (key == "content-length" and answer.status_code == 304)}
    headers["x-content-type-options"] = "nosniff"
    if policy := _policy(answer, origin + place, app):
        headers["content-security-policy"] = policy
    if answer.headers.get("x-frame-options", "").upper() == "SAMEORIGIN":
        headers["x-frame-options"] = "SAMEORIGIN"
    if answer.headers.get("access-control-allow-origin") == "*":
        headers["access-control-allow-origin"] = "*"
    if answer.has_redirect_location:
        target = answer.headers["location"].removeprefix(f"http://{desk.HOST}")
        if not target.startswith("/project-view/" if app else desk.API):
            raise RemoteError("machine_redirect", f"{name} が、別の宛先へ移そうとしました。通しません", 502)
        headers["location"] = target if app else place + target.removeprefix(desk.API)
    return headers


def _remember(machine: str, path: str, body: bytes) -> None:
    now = time.monotonic()
    for key in [key for key, (_machine, until) in _keys.items() if until < now]:
        del _keys[key]
    for found in VIEW_KEY.findall(body):
        _keys[found.decode()] = machine, now + VIEW_S
    if path.endswith("/preview-token"):
        given = json.loads(body)
        _keys[str(given["token"])] = machine, now + float(given["expires_in"])


def whose(token: str) -> str:
    """下見の鍵を渡した機械。知らない・期限が切れた鍵なら空。"""
    machine, until = _keys.get(token, ("", 0.0))
    return machine if until > time.monotonic() else ""


class Through(Response):
    """相手へ 1 回頼み、答えを溜めずに流す。"""

    def __init__(self, node: dict, request: Request, path: str, body: bytes | None) -> None:
        super().__init__()
        self.node, self.method, self.path, self.asked, self.origin = node, request.method, path, body, f"{request.url.scheme}://{request.url.netloc}"
        self.shown = {key: request.headers[key] for key in desk.PASSED if key in request.headers and key != "content-length"}
        self.query = request.url.query

    async def _flow(self, scope: Scope, answer: httpx.Response) -> AsyncIterator[bytes]:
        try:
            async for chunk in answer.aiter_raw():
                yield chunk
        except httpx.HTTPError as exc:
            raise desk.cut_short(scope, f"{self.node['name']} からの答えが途中で切れました") from exc

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        url = f"/desk/api{'?' + self.query if self.query else ''}"
        machine = str(self.node["id"])
        try:
            async with remote.Link(self.node) as link, link.through(
                    self.method, url, mark=desk.MARK, headers={**self.shown, **_version(), desk.PLACE: quote(self.path)}, content=self.asked, timeout=TIMEOUT) as answer:
                if answer.status_code == 401:           # この機械のログインが切れたのではない
                    raise RemoteError("desk_not_allowed", f"{link.name} で、許可した管理者が使えません", 403)
                headers = _headers(answer, link.name, self.origin, f"{desk.API}at/{quote(machine)}/", self.path.startswith("project-view/"))
                if KEYED.fullmatch(self.path) and answer.is_success:
                    _remember(machine, self.path, await answer.aread())
                    response: Response = Response(answer.content, answer.status_code, headers)
                else:
                    response = StreamingResponse(self._flow(scope, answer), answer.status_code, headers)
                await response(scope, receive, send)
        except RemoteError as exc:
            await _refusal(await _said(self.node, exc))(scope, receive, send)


# ---------------------------------------------------------------- WebSocket
async def _lines(answer: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """相手から来る行。空の行（生きている印）は飛ばす。"""
    kept = bytearray()
    async for chunk in answer.aiter_raw():
        kept += chunk
        while (end := kept.find(b"\n")) >= 0:
            line = json.loads(kept[:end])
            del kept[:end + 1]
            if line:
                yield line
        if len(kept) > LINE_LIMIT:
            raise ValueError("1 行が大きすぎます")


async def _connect(websocket: WebSocket, link: remote.Link, path: str) -> None:
    waiting: asyncio.Queue[str | None] = asyncio.Queue(256)           # 送る枠の JSON。None は、画面が閉じた

    async def read() -> None:
        while (message := await websocket.receive())["type"] != "websocket.disconnect":
            text, data = message.get("text"), message.get("bytes")
            if len(text if text is not None else data or b"") > FRAME_LIMIT:
                return await websocket.close(1009)
            await waiting.put(json.dumps({"t": text} if text is not None else {"b": base64.b64encode(data or b"").decode()}))
        await waiting.put(None)
        await anyio.sleep_forever()

    async def push(socket: str) -> None:
        """溜まった枠をまとめて順に送る。送り直さない（同じ打鍵を 2 度渡さない）。"""
        while True:
            batch = [await waiting.get()]
            while batch[-1] is not None and not waiting.empty() and len(batch) < 1000 and sum(map(len, filter(None, batch))) < FRAME_LIMIT:
                batch.append(waiting.get_nowait())
            frames = [frame if frame is not None else '{"close": 1000}' for frame in batch]
            await link.call("POST", f"/desk/sockets/{socket}", content=f'{{"frames": [{", ".join(frames)}]}}')
            if batch[-1] is None:
                return

    async def show() -> None:
        with contextlib.suppress(WebSocketDisconnect):
            async for line in lines:
                if "t" in line:
                    await websocket.send_text(str(line["t"]))
                elif "b" in line:
                    await websocket.send_bytes(base64.b64decode(line["b"]))
                elif "close" in line:
                    return await end(line)
            return await websocket.close(1011)
        await anyio.sleep_forever()             # 画面が先に閉じた。溜まっている枠を送り終えるのは push

    async def end(line: dict[str, Any]) -> None:
        code = line.get("close")
        await websocket.close(code if isinstance(code, int) and (code == 1000 or 3000 <= code < 5000) else 1011, str(line.get("reason") or "")[:120])

    async with link.through("POST", "/desk/sockets", mark=desk.MARK, headers=_version(), timeout=SOCKET_TIMEOUT,
                            content=json.dumps({"path": path, "query": websocket.url.query, "protocols": websocket.scope.get("subprotocols") or []}).encode()) as answer:
        lines = _lines(answer)
        first = await anext(lines, {})
        await websocket.accept(first.get("protocol"))          # 断る理由を画面へ渡すために、断るときも受けてから閉じる
        if "socket" not in first:
            return await end(first)
        await run_websocket_tasks(show, read, lambda: push(remote.opaque(first["socket"])))


# ---------------------------------------------------------------- 口
router = APIRouter(prefix="/at", tags=["one-desk"])
Manager = Annotated[User, Depends(require_permission("settings.manage"))]


@router.get("")
async def machines(user: Manager) -> list[dict[str, Any]]:
    rows = await asyncio.to_thread(lambda: [node for node in nodes.list_nodes() if not node.get("provider") and node.get("enabled", True)])
    return [row for row in await asyncio.gather(*map(_look, rows)) if row]


class Place(BaseModel):
    machine: str = Field(max_length=64)                    # ノードの id。手元は local
    path: str = Field(min_length=1, max_length=4096)


class TransferBody(BaseModel):
    source: Place = Field(alias="from")
    to: Place                                              # path は入れ先のフォルダ
    skip_rebuilt: bool = False                             # 作り直せる部品のフォルダ（node_modules・.venv など）を除く


@router.post("/transfers", status_code=202)                # 下の {machine} の口より前に置く
async def start_transfer(body: TransferBody, request: Request, user: Manager, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """機械の間の写しを始める。進み具合・取り消しは Job。"""
    ends = {"from": body.source.model_dump(), "to": body.to.model_dump()}
    machine = body.source.machine if body.to.machine == desk_copy.HERE else body.to.machine

    async def note(result: str, **more: str) -> None:
        await asyncio.to_thread(audit.record, db, "files.machine_copy", user=user, resource_type="inference_node", resource_id=machine, result=result,
                                request=request, metadata={**ends, **more})

    try:
        job = await desk_copy.start((body.source.machine, body.source.path), (body.to.machine, body.to.path), user.id, skip_rebuilt=body.skip_rebuilt)
    except (RemoteError, OSError) as exc:
        await note("failure", result_code=getattr(exc, "code", "path_refused"))
        raise desk_copy.refusal(exc) from exc
    await note("success", job_id=job.id)
    return job.to_dict()


async def _answer(machine: str, path: str, request: Request) -> Response:
    try:
        node = await _machine(machine)
        body = await _body(request) if request.method != "GET" else None
    except RemoteError as exc:
        return _refusal(exc)
    return Through(node, request, path, body)


async def _body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > desk.BODY_LIMIT:
            raise RemoteError("body_too_large", f"1 回に送れるのは {desk.BODY_LIMIT // 1024 ** 2} MiB までです", 413)
    return bytes(body)


@router.get("/{machine}/project-lab/preview/{token}/{path:path}")
async def at_preview(machine: str, token: str, path: str, request: Request) -> Response:
    """下見の中身。sandbox の枠から来るので Cookie を見ない。この機械が管理者に渡した、期限の内の鍵だけを通す。"""
    if whose(token) != machine:
        return _refusal(RemoteError("preview_expired", "下見の有効期限が切れました", 404))
    return await _answer(machine, f"project-lab/preview/{token}/{path}", request)


@router.api_route("/{machine}/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def at_machine(machine: str, path: str, request: Request, user: Manager) -> Response:
    return await _answer(machine, path, request)


@router.websocket("/{machine}/{path:path}")
async def at_socket(websocket: WebSocket, machine: str, path: str) -> None:
    with SessionLocal() as db:
        if await authenticate_websocket(websocket, db, "settings.manage") is None:
            return
    await _join(websocket, machine, path)


async def _join(websocket: WebSocket, machine: str, path: str) -> None:
    node: dict = {}
    try:
        node = await _machine(machine)
        async with remote.Link(node) as link:
            await _connect(websocket, link, path)
    except RemoteError as exc:
        await _lose(websocket, (await _said(node, exc)).code)
    except (httpx.HTTPError, ValueError):               # 途中で切れた・答えの形が違う
        await _lose(websocket, "machine_unreachable")


async def _lose(websocket: WebSocket, reason: str) -> None:
    from starlette.websockets import WebSocketState

    if websocket.client_state is WebSocketState.CONNECTING:
        await websocket.accept()
    if websocket.application_state is WebSocketState.CONNECTED and websocket.client_state is WebSocketState.CONNECTED:
        await websocket.close(LOST, reason)



# ---------------------------------------------------------------- 動かしている Web アプリの下見（/project-view/…。project_lab/webview.py が、渡した鍵なら呼ぶ）
# 開発サーバーは自分の道（/project-view/r/…/鍵/）を中身に書き込むので、相手の物も手元で同じ道のまま配る。
async def view(request: Request, token: str) -> Response:
    return await _answer(whose(token), request.scope["path"].removeprefix("/"), request)


async def view_socket(websocket: WebSocket, token: str) -> None:
    await _join(websocket, whose(token), websocket.scope["path"].removeprefix("/"))
