"""手元の側: ほかの機械の画面の API を /api/v1/at/<機械>/<相手の道> で使う。約束は docs/one-desk.md、相手の側は desk.py。

- 使えるのは settings.manage の人だけ。通信は、Add-on を借りるのと同じ Link（証明書のピン留め・宛先の検査・許可の秘密の値）。
- 相手の答えは信じない。見出しは許した物だけを、こちらで判断に使った字だけで組み直して通す（_shown）。HTML などは sandbox に入れ、
  転送はこの機械の同じ口の下だけにする（_moved）。溜めて読む物には上限がある（Link.whole）。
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
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

import anyio
import httpx
from fastapi import APIRouter, Depends, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.types import Receive, Scope, Send

from app import http_body
from app.addons import desk, desk_copy, remote
from app.addons.contract import FRAME_SANDBOX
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
FRAME_LIMIT = 1024 * 1024               # 画面から来る 1 枠（文字なら字数）。_frame の JSON で 6 倍まで膨らむので、まとめた 1 回分も本文の上限（8 MiB）に収まる大きさ
LINE_LIMIT = 16 * 1024 * 1024
LOST = 4503                             # 相手につなげない・続けられないときの、WebSocket の閉じる番号。理由は code
KEPT = ("content-length", "content-encoding", "content-range", "accept-ranges", "content-disposition", "etag", "last-modified",
        "cache-control", "vary", "retry-after", "cross-origin-resource-policy")
RENEWED = ("etag", "last-modified", "cache-control", "vary")          # 304 で通す見出し。種類と CSP は、ブラウザの控えにある、200 のときの物のままにする
KIND = re.compile(r"[\w.+-]+/[\w.+-]+", re.ASCII)
PARAMETER = re.compile(r";\s*(charset|boundary)=\"?([\w.:+-]+)\"?\s*(?=;|$)", re.ASCII | re.IGNORECASE)
# 開いても、中のプログラムが動かない種類。ほか（HTML・SVG・XML・分からない物）は sandbox に入れる。「+」の付く種類は、+xml が XML として開かれるので入れない
INERT = re.compile(r"application/(json|pdf|octet-stream|zip|x-ndjson|javascript)|text/(plain|css|csv|markdown|javascript|event-stream)|image/(?!svg)[\w.-]+|(audio|video|font|model)/[\w.-]+")
SANDBOX = ("allow-scripts", "allow-modals", "allow-forms", "allow-popups", "allow-downloads")          # 相手が付けていれば残してよい物。allow-same-origin は残さない
_ALLOW = {"lend_pending", "lend_not_approved", "lend_not_requested", "lend_not_allowed", "lend_owner_unavailable"}
# 下見の鍵が入っている答え。鍵は URL の中にあり、下見の枠（sandbox）からの要求には Cookie が付かないので、この機械が管理者に渡した鍵かどうかで見分ける
KEYED = re.compile(r"project-lab/(projects/[^/]+/(preview-token|runs|file-runs)|runs(/[^/]+(/cancel)?)?)|opencode/workspaces/[^/]+/lab(/run|/stop)?")
VIEW_KEY = re.compile(rb'"/project-view/[rw]/[\w-]+/([\w-]+)/"')
VIEW_S = 86400.0                        # 動かしている間、画面が読み直すたびに延びる
KEYS_MAX = 1000                         # 1 台の相手が渡せる鍵の数。超えたら古い物から忘れる
_keys: dict[str, tuple[str, float]] = {}        # 鍵 → 機械と期限


# ---------------------------------------------------------------- 失敗の言い方
def _away(node: dict) -> RemoteError | None:
    """寝ている・応答が無いと分かっている機械なら、その理由。送って待たせない。"""
    row = nodes.view(node)
    if row["status"] in ("asleep", "waking"):
        return RemoteError("machine_asleep", f"{node['name']}: {'起こしている途中です' if row['status'] == 'waking' else row['rest_text']}", 409, data={"can_wake": True})
    if row["status"] == "down":
        return RemoteError("machine_unreachable", f"{node['name']} が応答しません", 503)
    return None


def _where(node: dict) -> str:
    return f"{node['name']} の「設定 › まかせ方 › くわしく › 別の機械 › ほかの機械へ貸す」で、「端末と CLI」を許すと使えます"


async def _said(node: dict, exc: RemoteError) -> RemoteError:
    """借りる側の失敗を、画面が見分ける言い方にそろえる。"""
    if exc.code in _ALLOW:
        return RemoteError("desk_not_allowed", str(exc), 403)
    if exc.code == "desk_shell_not_allowed":
        return RemoteError(exc.code, f"{exc}。{_where(node)}", 403)
    if exc.code == "lend_unsupported":
        return RemoteError("desk_version", f"{node['name']} の AONEXIS が古い版です。自動で更新されるまで待ってください", 409)
    if exc.code == "lender_unreachable":
        await nodes.probe(node)                     # 使っている間に寝たのかを、起こさずに確かめる
        return await asyncio.to_thread(_away, node) or RemoteError("machine_unreachable", str(exc), 503)
    if exc.code.startswith("lender_") or exc.code == "response_too_large":
        playing = exc.data.get("reason") if exc.code == "lender_busy" and exc.data.get("reason") in remote.PLAYING else None
        return RemoteError("machine_unreachable", str(exc), 503, data={"playing": playing} if playing else None)       # ゲーム中・配信中は、不通と言わない（借りた Add-on の画面）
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
async def _trouble(node: dict, addon: str = "") -> RemoteError | None:
    """いま使えない理由。使えるなら None。addon があれば、その Add-on の画面を出せるか（貸してもらっているか）も見る。"""
    if error := await asyncio.to_thread(_away, node):
        return error
    try:
        async with asyncio.timeout(ASK_S), remote.Link(node) as link:
            me = await link.call("GET", "/borrowers/me")
            row = await asyncio.to_thread(remote.note, node, me)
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
    if addon and addon not in (me.get("addons") or []):
        return RemoteError("desk_not_allowed", f"{node['name']} の画面で、この Add-on を貸す許可をしてください", 403)
    return None


def told(error: RemoteError | None) -> str:
    """使えない理由を、画面に出す様子の字にする（機械の一覧と、借りた Add-on の画面とで同じ 1 つの表）。"""
    if error is None:
        return "ready"
    return {"machine_asleep": "asleep", "desk_not_allowed": "not_allowed", "desk_version": "old_version"}.get(error.code, "unreachable")


async def _look(node: dict) -> dict[str, Any] | None:
    """画面に並べる 1 台。頼んだことの無い機械は出さない。"""
    if not await asyncio.to_thread(remote.permission, node):
        return None
    error = await _trouble(node)
    state = told(error)
    # 端末だけを許されていないとき、画面は聞く前に理由を出す。寝ている機械は、前に聞いた許しで言う（分からなければ言わない）
    allows = (await asyncio.to_thread(remote.permission, node)).get("allows") or {}
    return {"id": node["id"], "name": node["name"], "state": state, "can_wake": state == "asleep", "message": str(error or ""),
            "shell_refusal": f"{node['name']} の端末を使う許可がありません。{_where(node)}" if allows.get("desk") and allows.get("shell") is False else "",
            **nodes.mood(nodes.view(node))}


# ---------------------------------------------------------------- HTTP
def _kind(given: str) -> str:
    """相手の言う種類を、読めた字だけで組み直す。相手の字のまま渡すと、ブラウザが「,」の後ろなどを別の種類として読む。形が違えば空。"""
    kind = given.partition(";")[0].strip().lower()
    if "," in given or not KIND.fullmatch(kind):
        return ""
    return kind + "".join(f"; {name.lower()}={value}" for name, value in PARAMETER.findall(given))


def _policy(answer: httpx.Response, kind: str, origin: str, place: str, path: str) -> str:
    """相手の CSP。中の自分の住所を、この機械での住所に直す。プログラムが動かないと分かっている種類のほかは、必ず sandbox に入れる。
    動かしている Web アプリの下見（プログラムは動かすが、生まれは別にする）は、種類によらず入れる。
    借りた Add-on の画面は、相手が何を付けていても、手元の Add-on に付けるのと同じ 1 行（FRAME_SANDBOX）を足す。"""
    given = ", ".join(answer.headers.get_list("content-security-policy")).replace(f"http://{desk.HOST}{desk.API}", origin + place).replace(f"http://{desk.HOST}", origin)
    app = path.startswith(desk.APPS)
    if path.startswith("addon-frame/"):
        return ", ".join(filter(None, [given, FRAME_SANDBOX]))
    if not app and INERT.fullmatch(kind.partition(";")[0]):
        return given
    boxes = [set(words.lower().split()) for words in re.findall(r"(?:^|[;,])\s*sandbox\b([^;,]*)", given, re.IGNORECASE)]
    kept = [word for word in SANDBOX if (boxes or app) and all(word in box for box in boxes)]
    return ", ".join(filter(None, [given, " ".join(["sandbox", *kept])]))           # sandbox は、最後に書いた物が効く


def _moved(answer: httpx.Response, method: str, path: str, place: str, app: bool) -> tuple[int, str] | None:
    """転送の (番号, 行き先)。相手の住所で読み解いた後の道が、この機械の同じ口（下見なら同じアプリ）の下にある物だけを、組み直して通す。
    転送の後は必ず GET で開かれるようにする。307・308 は、方法も本文も X-Requested-With も付けたまま、行き先へもう一度送らせる。"""
    status, given = answer.status_code, answer.headers["location"]
    if method not in ("GET", "HEAD"):
        if not app or not (status == 303 or status in (301, 302) and method == "POST"):       # アプリの、書き込んだ後に画面へ移る形だけ
            return None
        status = 303
    under = "/" + "/".join(path.split("/")[:2 if path.startswith("addon-frame/") else 4]) + "/" if app else desk.API      # project-view/r/<番号>/<鍵>/・addon-frame/<Add-on>/
    try:
        target = urlsplit(urljoin(f"http://{desk.HOST}{'/' if app else desk.API}{quote(path)}", given))
    except ValueError:
        return None
    if (re.search(r"[\\\x00-\x20\x7f]", given) or (target.scheme, target.netloc) != ("http", desk.HOST) or not target.path.startswith(under)
            or {".", ".."} & set(re.split(r"[/\\]", unquote(target.path)))):                    # ブラウザが道を畳む字・読み替える字は、残さない
        return None
    return status, urlunsplit(("", "", target.path if app else place + target.path.removeprefix(desk.API), target.query, target.fragment))


def _shown(answer: httpx.Response, name: str, origin: str, place: str, method: str, path: str) -> tuple[int, dict[str, str]]:
    """手元の画面へ返す番号と見出し。相手の見出しは、ここを通った物だけが出る。"""
    answer.headers.encoding = "latin-1"                      # 送る側と同じ。ほかの字が入っていても、そのままのバイトで返せる
    status, app = answer.status_code, path.startswith(desk.APPS)
    headers = {key: answer.headers[key] for key in (RENEWED if status == 304 else KEPT) if key in answer.headers}
    headers["x-content-type-options"] = "nosniff"
    if status != 304:
        kind = _kind(answer.headers.get("content-type", ""))
        if "content-type" in answer.headers:
            headers["content-type"] = kind or "application/octet-stream"
        if policy := _policy(answer, kind, origin, place, path):
            headers["content-security-policy"] = policy
        if kind.startswith("text/event-stream"):
            headers["x-accel-buffering"] = "no"              # 間の代理に溜められると、送った端から届かない
    if answer.headers.get("x-frame-options", "").upper() == "SAMEORIGIN":
        headers["x-frame-options"] = "SAMEORIGIN"
    if answer.headers.get("access-control-allow-origin") == "*":
        headers["access-control-allow-origin"] = "*"
    if answer.has_redirect_location:
        moved = _moved(answer, method, path, place, app)
        if moved is None:
            raise RemoteError("machine_redirect", f"{name} が、別の宛先へ移そうとしました。通しません", 502)
        status, headers["location"] = moved
    return status, headers


def _odd(name: str) -> RemoteError:
    return RemoteError("lender_invalid_response", f"{name} の答えの形が違います")


def _remember(machine: str, name: str, path: str, body: bytes) -> None:
    """答えに入っている下見の鍵を覚える。ほかの機械が渡した鍵は、取り替えられない。"""
    now, found = time.monotonic(), {key.decode(): VIEW_S for key in VIEW_KEY.findall(body)}
    if path.endswith("/preview-token"):
        given = http_body.json_of(body)
        token, seconds = (given.get("token"), given.get("expires_in")) if isinstance(given, dict) else (None, None)
        if not isinstance(token, str) or not isinstance(seconds, (int, float)) or not 0 < seconds <= VIEW_S:
            raise _odd(name)
        found[token] = seconds
    for key in [key for key, (_machine, until) in _keys.items() if until < now]:
        del _keys[key]
    for key, seconds in found.items():
        if _keys.get(key, (machine,))[0] == machine:
            _keys.pop(key, None)                             # 使っている鍵を、後ろ（新しい方）へ
            _keys[key] = machine, now + seconds
    for key in [key for key, (owner, _until) in _keys.items() if owner == machine][:-KEYS_MAX]:
        del _keys[key]


def whose(token: str) -> str:
    """下見の鍵を渡した機械。知らない・期限が切れた鍵なら空。"""
    machine, until = _keys.get(token, ("", 0.0))
    return machine if until > time.monotonic() else ""


class Through(Response):
    """相手へ 1 回頼み、答えを溜めずに流す。ask は相手へ足す見出し、add は手元の答え（断りも）に足す見出し。"""

    def __init__(self, node: dict, request: Request, path: str, body: bytes | None, *, ask: dict[str, str] | None = None, add: dict[str, str] | None = None) -> None:
        super().__init__()
        self.node, self.method, self.path, self.asked, self.origin = node, request.method, path, body, f"{request.url.scheme}://{request.url.netloc}"
        self.shown = {key: request.headers[key] for key in desk.PASSED if key in request.headers and key != "content-length"} | (ask or {})
        self.query, self.add = request.url.query, add or {}

    def _refuse(self, exc: RemoteError) -> Response:
        response = _refusal(exc)
        response.headers.update(self.add)
        return response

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
                # 相手の AONEXIS 自身の 401 は、この機械のログインが切れたのではない（画面がログインへ戻らないよう 403 に替える）。
                # 相手で動かしている Web アプリ自身の 401 は、アプリの答えなのでそのまま返す。見分けるのは、下見の中継だけが付ける印（desk.APP）。
                # WWW-Authenticate は通さない（KEPT に無い）: 通すとブラウザが「この機械の名前で」資格情報を尋ねる窓を出すが、
                # 打った物は相手のアプリへ届かない（Authorization は中へ渡さない）ので使えず、この機械のパスワードを打たせる騙しにだけ使える。
                if answer.status_code == 401 and not (self.path.startswith("project-view/") and desk.APP in answer.headers):
                    raise RemoteError("desk_not_allowed", f"{link.name} で、許可した管理者が使えません", 403)
                status, headers = _shown(answer, link.name, self.origin, f"{desk.API}at/{quote(machine)}/", self.method, self.path)
                headers |= self.add
                if KEYED.fullmatch(self.path) and answer.is_success:
                    read = await link.whole(answer)
                    _remember(machine, link.name, self.path, read.content)
                    headers.pop("content-encoding", None)              # もう開いてある
                    headers.pop("content-length", None)
                    response: Response = Response(read.content, status, headers)
                else:
                    response = StreamingResponse(self._flow(scope, answer), status, headers)
                await response(scope, receive, send)
        except RemoteError as exc:
            await self._refuse(await _said(self.node, exc))(scope, receive, send)
        except httpx.HTTPError:                             # 流し始める前に読む答え（鍵の入った物）が、途中で切れた・開けない
            await self._refuse(RemoteError("machine_unreachable", f"{self.node['name']} の答えを読めませんでした", 503))(scope, receive, send)


# ---------------------------------------------------------------- WebSocket
async def _lines(answer: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """相手から来る行。空の行（生きている印）は飛ばす。形が違えば ValueError。"""
    kept, seen = bytearray(), 0          # seen までは、もう探した（少しずつ届く長い行で、毎回初めから探すと全体が止まる）
    async for chunk in answer.aiter_raw():
        kept += chunk
        while (end := kept.find(b"\n", seen)) >= 0:
            line = http_body.json_of(kept[:end])
            del kept[:end + 1]
            seen = 0
            if not isinstance(line, dict):
                raise ValueError("行の形が違います")
            if line:
                yield line
        seen = len(kept)
        if seen > LINE_LIMIT:
            raise ValueError("1 行が大きすぎます")


def _frame(text: str | None, data: bytes | None) -> bytes:
    """相手へ送る 1 枠の JSON。字はそのまま UTF-8 で書く（\\uXXXX にすると、絵文字は 1 字が 12 バイトになり、本文の上限を超える）。
    いちばん膨らむのは制御文字の 6 倍。"""
    return json.dumps({"t": text} if text is not None else {"b": base64.b64encode(data or b"").decode()}, ensure_ascii=False).encode()


async def _connect(websocket: WebSocket, link: remote.Link, path: str, offered: list[str] | None = None, chosen_else: str | None = None) -> None:
    """offered は相手へ頼む protocol（無ければ、画面が頼んだ全部）。chosen_else は、相手が選ばなかったときに画面へ返す物（借りた Add-on の画面の、手元の bridge の印）。"""
    waiting: asyncio.Queue[bytes | None] = asyncio.Queue(256)         # 送る枠の JSON。None は、画面が閉じた

    async def read() -> None:
        while (message := await websocket.receive())["type"] != "websocket.disconnect":
            text, data = message.get("text"), message.get("bytes")
            if len(text if text is not None else data or b"") > FRAME_LIMIT:
                return await websocket.close(1009)
            await waiting.put(_frame(text, data))
        await waiting.put(None)
        await anyio.sleep_forever()

    async def push(socket: str) -> None:
        """溜まった枠をまとめて順に送る。送り直さない（同じ打鍵を 2 度渡さない）。"""
        while True:
            batch = [await waiting.get()]
            while batch[-1] is not None and not waiting.empty() and len(batch) < 1000 and sum(map(len, filter(None, batch))) < FRAME_LIMIT:
                batch.append(waiting.get_nowait())
            frames = [frame if frame is not None else b'{"close": 1000}' for frame in batch]
            await link.call("POST", f"/desk/sockets/{socket}", content=b'{"frames": [' + b", ".join(frames) + b"]}")
            if batch[-1] is None:
                return

    async def show() -> None:
        with contextlib.suppress(WebSocketDisconnect):
            async for line in lines:
                match line:
                    case {"t": str(text)}:
                        await websocket.send_text(text)
                    case {"b": str(data)}:
                        await websocket.send_bytes(base64.b64decode(data, validate=True))
                    case {"close": _}:
                        return await end(line)
                    case _:
                        raise ValueError("行の形が違います")
            return await websocket.close(1011)
        await anyio.sleep_forever()             # 画面が先に閉じた。溜まっている枠を送り終えるのは push

    async def end(line: dict[str, Any]) -> None:
        code = line.get("close")
        reason = str(line.get("reason") or "").encode(errors="ignore")[:120].decode(errors="ignore")             # 閉じる理由は 123 バイトまで
        await websocket.close(code if isinstance(code, int) and (code == 1000 or 3000 <= code < 5000) else 1011, reason)

    offered = websocket.scope.get("subprotocols") or [] if offered is None else offered
    async with link.through("POST", "/desk/sockets", mark=desk.MARK, headers=_version(), timeout=SOCKET_TIMEOUT,
                            content=json.dumps({"path": path, "query": websocket.url.query, "protocols": offered}).encode()) as answer:
        lines = _lines(answer)
        first = await anext(lines, {})
        chosen = first.get("protocol")
        await websocket.accept(chosen if chosen in offered else chosen_else)   # 画面が頼んだ字だけを返す。断る理由を画面へ渡すために、断るときも受けてから閉じる
        if "socket" not in first:
            return await end(first)
        socket = remote.opaque(first["socket"])
        await run_websocket_tasks(show, read, lambda: push(socket))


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


async def _join(websocket: WebSocket, machine: str, path: str, **protocols: Any) -> None:
    node: dict = {}
    try:
        node = await _machine(machine)
        async with remote.Link(node) as link:
            await _connect(websocket, link, path, **protocols)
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
