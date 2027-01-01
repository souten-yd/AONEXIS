"""相手の側: 許可した機械（借り手）に、この機械の画面の API を、書いてある道だけそのまま使わせる。約束は docs/one-desk.md。

- 口は /api/v1/llm/v1/lend/desk/…。鍵と許可の見かたは、ほかの貸し出し（lending_router.py）と同じ。許可の名前は desk。
- 頼まれた道は、同じプロセスの中のアプリを、scope を作って呼ぶ。だれとして動くかは scope の印（security/deps.py の Acting）だけで渡す。
  Cookie・鍵・借り手の見出しは中へ渡さない。答えは溜めずに流し、線が切れたら中の要求も止まる。
- 鍵つきの会話と守る資料は、一覧から除き、id で呼ばれても断る。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Annotated, Any
from urllib.parse import parse_qs, quote, unquote

import anyio
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import Base64Bytes, Field, model_validator
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.addons import desk_started, lending
from app.addons.lending import LendError, Session
from app.addons.lending_router import Borrower, LendRoute, Strict, _gateway_key, _read
from app.security.deps import ACTING, Acting

logger = logging.getLogger("control_deck.desk")

API = "/api/v1/"
HOST = "desk.invalid"                   # 中の要求の Host。中で作られた自分の住所は、手元が自分の住所に書き直す
APP = "x-control-deck-app"              # 動かしている Web アプリ自身の答えに、下見の中継（project_lab/webview.py）が付ける。アプリが自分で名乗った物は、中継が捨てる
MARK = "x-control-deck-desk"            # この見出しがある答えは、中の API の答え（断りの番号でも）。無ければ、この口か手前の代理の断り
VERSION = "x-control-deck-version"      # 手元の版
BODY = "x-control-deck-desk-body"       # 本文の代わりの、預かり（lend/uploads）の id。借りた Add-on の画面の、BODY_LIMIT を超える本文だけ（APP_BODY_LIMIT まで）
HELD = "aonexis-body-"                  # その預かりの名前の頭。中へ渡したら捨てる
PLACE = "x-control-deck-desk-path"      # 頼む道（/api/v1/ から後。URL 符号化）。代理は /v1/lend/ の下を英数字の 5 区切りまでしか通さないので、URL には入れない
CUT = "aonexis.cut"
BODY_LIMIT = 8 * 1024 * 1024
APP_BODY_LIMIT = 16 * 1024 * 1024       # Add-on の画面の本文の上限（proxy.MAX_REQUEST_BYTES と同じ）
APPS = ("project-view/", "addon-frame/")                # /api/v1/ の外にある、動かしている物（Web アプリの下見・Add-on の画面）自身の通信
PASSED = ("accept", "accept-language", "content-type", "content-length", "range", "if-range", "if-none-match", "if-modified-since")     # 中へ渡す見出し
RECENT_S = 600.0                        # 最後に使ってからこの間は、この機械を眠らせない
BEAT_S = 20.0                           # WebSocket に何も流れない間の、生きている印の間
LEAVE_S = 5.0                           # 線が切れた後、中の WebSocket が片づくのを待つ長さ
MAX_SOCKETS = 32                        # 借り手ごと。代理が同時に中継するのは 128 本まで

# 通す道の全部。画面（Files・Project Lab・AI アシスタントのコードの会話・端末・Nexarch のコンソール・GitHub）が使う物だけで、機械全体の設定を変える道は入れない。
# Nexarch のコンソール（その機械で動く Claude Code・Codex・OpenCode）は、一覧と状態・開く・1 つ閉じるだけ。つなぐのは端末と同じ道（terminals/{id}/connect）。
# アカウントとログイン・自動再開の文・鍵かけ・一括で閉じる、は通さない（その機械の画面でする）。
# addon-frame は、貸している Add-on の画面（借りた側の /addon-frame/ が上流にする。addons/screen.py）。file-grants は、その画面で相手のファイルを選んだとき。どちらも、貸した Add-on だけ。
# アプリの入口と同じ字で書く（/api/v1/ から後。project-view と addon-frame は、/api/v1/ の外にある）。ほかの入口が巻き込まれないことは tests/test_desk.py が見る
ROUTES = """
GET         files/roots
GET         files/presets
GET         files/list
GET         files/download
GET         files/preview
GET PUT     files/text
POST        files/uploads
GET DELETE  files/uploads/{upload_id}
PUT         files/uploads/{upload_id}/chunk
POST        files/uploads/{upload_id}/complete
GET POST    files/url-saves
POST        files/url-saves/{job_id}/cancel
GET DELETE  files/trash
DELETE      files/trash/{item_id}
POST        files/trash/{item_id}/restore
POST        files/archive
POST        files/archive/inspect
POST        files/extract
POST        files/directory
POST        files/copy
POST        files/move
PATCH       files/rename
DELETE      files
GET         project-lab/settings
GET         project-lab/projects
GET DELETE  project-lab/projects/{project_id}
PUT         project-lab/projects/{project_id}/name
GET         project-lab/projects/{project_id}/team
GET         project-lab/projects/{project_id}/team/diff
GET         project-lab/projects/{project_id}/team/output
GET         project-lab/projects/{project_id}/artifacts/{artifact_path:path}
GET         project-lab/projects/{project_id}/previews/{artifact_path:path}
POST        project-lab/projects/{project_id}/preview-token
GET         project-lab/preview/{token}/{artifact_path:path}
POST        project-lab/projects/{project_id}/runs
POST        project-lab/projects/{project_id}/file-runs
GET         project-lab/runs
GET         project-lab/runs/{run_id}
GET         project-lab/runs/{run_id}/logs
POST        project-lab/runs/{run_id}/cancel
GET         project-lab/projects/{project_id}/export-plan
GET         project-lab/projects/{project_id}/archive
GET         project-lab/projects/{project_id}/publish-plan
POST DELETE project-lab/projects/{project_id}/publish
POST        project-lab/projects/{project_id}/publish/update
GET         project-lab/projects/{project_id}/cast
GET         project-lab/projects/{project_id}/cast/summary
GET         project-lab/projects/{project_id}/cast/file
GET PUT     project-lab/projects/{project_id}/cast/settings
GET         project-lab/projects/{project_id}/cast/import-candidates
POST        project-lab/projects/{project_id}/cast/import
GET         project-lab/projects/{project_id}/cast/presets/sonic-status
POST        project-lab/projects/{project_id}/cast/voices/import
GET         project-lab/projects/{project_id}/cast/lines/overview
POST        project-lab/projects/{project_id}/cast/lines/bulk
POST        project-lab/projects/{project_id}/cast/lines/bulk/plan
POST        project-lab/projects/{project_id}/cast/lines/bulk/cancel
POST        project-lab/projects/{project_id}/cast/people
GET PUT     project-lab/projects/{project_id}/cast/people/{pid}
PUT         project-lab/projects/{project_id}/cast/people/{pid}/request
POST        project-lab/projects/{project_id}/cast/people/{pid}/submit
POST        project-lab/projects/{project_id}/cast/people/{pid}/cancel
POST        project-lab/projects/{project_id}/cast/people/{pid}/retry
PUT         project-lab/projects/{project_id}/cast/people/{pid}/describe
POST        project-lab/projects/{project_id}/cast/people/{pid}/describe/redo
POST        project-lab/projects/{project_id}/cast/people/{pid}/describe/confirm
POST        project-lab/projects/{project_id}/cast/people/{pid}/image/pick
POST        project-lab/projects/{project_id}/cast/people/{pid}/image/star
POST        project-lab/projects/{project_id}/cast/people/{pid}/image/other
POST        project-lab/projects/{project_id}/cast/people/{pid}/image/redo
POST        project-lab/projects/{project_id}/cast/people/{pid}/image/adopt
PUT         project-lab/projects/{project_id}/cast/people/{pid}/image/prompt
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/pick
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/star
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/other
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/redo
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/adopt
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/reregister
POST        project-lab/projects/{project_id}/cast/people/{pid}/voice/retrial
PUT         project-lab/projects/{project_id}/cast/people/{pid}/voice/caption
GET         project-lab/projects/{project_id}/cast/people/{pid}/lines
POST        project-lab/projects/{project_id}/cast/people/{pid}/lines/rebuild
POST        project-lab/projects/{project_id}/cast/people/{pid}/lines/cancel
POST        project-lab/projects/{project_id}/cast/people/{pid}/lines/{stem}/accept
POST        project-lab/projects/{project_id}/cast/people/{pid}/lines/{stem}/accept/undo
GET POST    chat/conversations
PATCH DELETE chat/conversations/{conv_id}
GET         chat/conversations/{conv_id}/messages
DELETE      chat/conversations/{conv_id}/messages/{message_id}
GET         chat/conversations/{conv_id}/messages/{message_id}/images/{asset_id}
POST        chat/conversations/{conv_id}/attachments
GET DELETE  chat/conversations/{conv_id}/attachments/{attachment_id}
POST        chat/conversations/{conv_id}/fork
POST        chat/conversations/{conv_id}/send
POST        chat/conversations/{conv_id}/resume-turn
GET POST DELETE chat/conversations/{conv_id}/queue
POST        chat/conversations/{conv_id}/queue/dispatch
PATCH DELETE chat/conversations/{conv_id}/queue/{item_id}
POST        chat/conversations/{conv_id}/queue/{item_id}/restore
POST        chat/conversations/{conv_id}/queue/{item_id}/steer
GET         chat/conversations/{conv_id}/opencode/changes
POST        chat/conversations/{conv_id}/opencode/permission
POST        chat/conversations/{conv_id}/opencode/revert
POST        chat/conversations/{conv_id}/opencode/resume
GET         chat/opencode/permission-mode
GET         chat/auto-resume
POST        chat/route
WS          chat/messages/{message_id}/stream
GET         workflows/model-choices
GET         opencode/status
GET         opencode/workflow
GET POST    opencode/projects
DELETE      opencode/projects/{name}
GET PUT     opencode/projects/{name}/usb
POST        opencode/projects/{name}/usb/restart
GET         opencode/devices
GET POST    opencode/workspaces
GET         opencode/workspaces/progress
DELETE      opencode/workspaces/{name}
PUT         opencode/workspaces/{name}/devices
GET         opencode/workspaces/{name}/changes
GET         opencode/workspaces/{name}/diff
GET POST    opencode/workspaces/{name}/check
POST        opencode/workspaces/{name}/fix-check
POST        opencode/workspaces/{name}/adopt
GET         opencode/workspaces/{name}/checkpoints
POST        opencode/workspaces/{name}/restore
GET POST    opencode/workspaces/{name}/merge
POST        opencode/workspaces/{name}/resolve-conflict
GET         opencode/workspaces/{name}/lab
POST        opencode/workspaces/{name}/lab/run
POST        opencode/workspaces/{name}/lab/stop
GET DELETE  opencode/workspaces/{name}/media
GET DELETE  opencode/workspaces/{name}/media/file
GET POST    opencode/sessions
POST        opencode/sessions/forget
GET         jobs
GET         jobs/{job_id}
POST        jobs/{job_id}/cancel
GET POST    terminals
GET POST    terminals/attachments
POST        terminals/run
GET         terminals/run/{sid}
POST        terminals/run/{sid}/input
POST        terminals/run/{sid}/stop
DELETE      terminals/{session_id}
WS          terminals/{session_id}/connect
GET         commander/clis
GET POST    commander/consoles
DELETE      commander/consoles/{session_id}
GET         project-view/r/{run_id}/{token}/__cd/live.js
WS          project-view/r/{run_id}/{token}/__cd/live
GET HEAD OPTIONS POST PUT PATCH DELETE WS project-view/r/{run_id}/{token}/{path:path}
GET HEAD OPTIONS POST PUT PATCH DELETE WS project-view/w/{name}/{token}/{path:path}
GET HEAD OPTIONS POST PUT PATCH DELETE WS addon-frame/{addon_id}/{path:path}
POST        addons/{addon_id}/file-grants
GET POST    gitrepos
GET         gitrepos/auth-status
POST        gitrepos/login-terminal
DELETE      gitrepos/{repo_id}
GET         gitrepos/{repo_id}/log
POST        gitrepos/{repo_id}/update
POST        gitrepos/{repo_id}/save
POST        gitrepos/{repo_id}/revert
"""


def _pattern(path: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)(:path)?\}", path)            # 字・名前・「:path」か None、の繰り返し
    return re.compile("".join(re.escape(text) + (f"(?P<{name}>{'.*' if deep else '[^/]+'})" if name else "")
                              for text, name, deep in zip(parts[::3], [*parts[1::3], None], [*parts[2::3], None])))


_TABLE = [(method, path, _pattern(path)) for *methods, path in map(str.split, ROUTES.strip().splitlines()) for method in methods]
_NOT_LOGGED = ("files/uploads/{upload_id}/chunk", *APPS)        # 量が多い。アップロードは始まりと終わりが残る。下見と Add-on の画面は、動かしたアプリ自身の通信
JOB_KINDS = ("opencode.", "files.", "work.run")             # 題に守る資料の名前が入り得ない種類。会話の生成は、会話を見て決める


def find(method: str, path: str) -> tuple[str, dict[str, str]]:
    """通す道なら、その形と、道の中の値。無ければ 404。読んだとおりの道を中へ渡すので、「..」で別の口へは行けない。"""
    for allowed, shape, pattern in _TABLE:
        if allowed == method and (match := pattern.fullmatch(path)):
            return shape, match.groupdict()
    raise LendError(404, "desk_not_offered", "この操作は、ほかの機械からは使えません")


def need_desk(session: Session) -> None:
    if not session.desk:
        raise LendError(403, "lend_not_allowed", "この機械のファイル・プロジェクト・会話を使う許可がありません")


def need_lent(session: Session, values: dict[str, str]) -> None:
    """Add-on を指す道は、貸した Add-on だけ。"""
    if "addon_id" in values:
        lending._need_lent(session, values["addon_id"])  # noqa: SLF001


# ---------------------------------------------------------------- 鍵つきの会話・守る資料
def _protected() -> LendError:
    return LendError(403, "desk_protected", "鍵つきの会話と守る資料は、ほかの機械からは使えません")


def _locked(conversation_ids: set[str]) -> set[str]:
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Conversation

    with SessionLocal() as db:
        return set(db.scalars(select(Conversation.id).where(Conversation.id.in_(conversation_ids), Conversation.confidential_at.is_not(None))))


def _conversation_of(**wanted: str) -> str:
    """発言（id か job_id で探す）の会話の id。無ければ空。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import ChatMessage

    with SessionLocal() as db:
        return db.scalars(select(ChatMessage.conversation_id).filter_by(**wanted).limit(1)).first() or ""


def _shown_job(job: dict[str, Any]) -> bool:
    if job.get("kind") == "chat.completion":                 # 題に、会話の書き出しが入っている
        conversation = _conversation_of(job_id=str(job.get("id")))
        return bool(conversation) and not _locked({conversation})
    return str(job.get("kind") or "").startswith(JOB_KINDS)


def _closed_team(project_id: str) -> bool:
    from app.project_lab import service, team_view

    try:
        team = team_view._team_of(service.resolve_project(project_id)) or {}  # noqa: SLF001
    except service.ProjectLabError:
        return False                                         # 無いプロジェクトは、中の API が断る
    attached = [row for row in team.get("attachments") or [] if isinstance(row, dict)]
    return bool(team.get("local_only")) or any(row.get("protected") for row in attached)


def _guard(shape: str, values: dict[str, str], query: str, body: dict[str, Any]) -> None:
    """鍵つきの会話・守る資料に触れる頼みを、中へ渡す前に断る。"""
    asked = parse_qs(query)
    ids = {values.get("conv_id", ""), str(body.get("conversation_id") or ""), *asked.get("conversation", []), *asked.get("conv_id", [])}
    if "message_id" in values:
        ids.add(_conversation_of(id=values["message_id"]))
    if body.get("confidential") or _locked(ids - {""}):      # 鍵つきの会話は、持ち主の機械の画面だけで始める
        raise _protected()
    if "/team" in shape and _closed_team(values["project_id"]):
        raise _protected()


async def _see_job(job_id: str, session: Session) -> None:
    """id で見せる仕事。一覧に出す種類のほかに、貸した Add-on が画面から始めた仕事（借りた側の画面が、進み具合を出す）。"""
    from app.jobs import service as jobs

    job = await jobs.get_any(job_id)
    lent = job is not None and not job.get("local_only") and any(job.get("kind") == f"addon.runtime.{addon}" for addon in session.addons)
    if job is not None and not lent and not await asyncio.to_thread(_shown_job, job):
        raise LendError(404, "desk_not_offered", "この仕事は、ほかの機械からは見えません")


def _without_locked_progress(answer: dict[str, Any]) -> dict[str, Any]:
    rows = answer.get("workspaces") or []
    locked = _locked({str((row.get("progress") or {}).get("conversation_id") or "") for row in rows})
    for row in rows:
        if (row.get("progress") or {}).get("conversation_id") in locked:
            row["progress"] = None
    return answer


# 一覧の答えから、見せない物を除く。ここにある道の答えだけは、溜めてから返す
_SIFT: dict[tuple[str, str], Callable[[Any], Any]] = {
    ("GET", "chat/conversations"): lambda rows: [row for row in rows if not row.get("confidential")],
    ("GET", "jobs"): lambda rows: [row for row in rows if _shown_job(row)],
    ("GET", "opencode/workspaces/progress"): _without_locked_progress,
}


# ---------------------------------------------------------------- 使っている間（眠らせない・取り消したら切る）
@dataclass(eq=False)
class _Use:
    borrower: str
    stoppable: bool                     # 変更の途中は、取り消されても終わりまで行う（書きかけを残さない）
    scope: anyio.CancelScope = field(default_factory=anyio.CancelScope)
    counted: bool = True                # 終わったときに「最後に使った時刻」を書くか。許可が無くなった物は書かない
    quiet: bool = False                 # 眠らせない理由に数えない（取り消しで切るためだけに覚える）。借りた Add-on の画面の、読むだけの通信


_uses: set[_Use] = set()
_last: dict[str, float] = {}            # 借り手ごとの、最後に使った時刻


@contextlib.contextmanager
def _using(borrower: str, stoppable: bool = True, quiet: bool = False) -> Iterator[_Use]:
    use = _Use(borrower, stoppable, counted=not quiet, quiet=quiet)
    _uses.add(use)
    if not quiet:
        _last[borrower] = time.monotonic()
    try:
        with use.scope:
            yield use
    finally:
        _uses.discard(use)
        if use.counted and not use.scope.cancel_called:
            _last[borrower] = time.monotonic()


def _quiet(method: str, place: str) -> bool:
    """借りた Add-on の画面（addon-frame）の、読むだけの通信か。開いたままの流れ（SSE・WebSocket）や GET を数えると、見ていない裏のタブが
    この機械をいつまでも起こしておく。数えるのは、見えている画面が送る HEAD と、変更（POST など）だけ。Add-on が始めた仕事は、Job として別に数わる。"""
    return place.startswith("addon-frame/") and method in ("GET", "OPTIONS", "WS")


def _refused_use(use: _Use) -> None:
    """数え始めた後で、許可が無いと分かった。使ったことにしない（眠らせない理由を延ばさない）。"""
    if not use.quiet:                   # 数えていない物は、前に使った時刻も変えていない
        use.counted = False
        _last.pop(use.borrower, None)


async def cut(borrower: str) -> None:
    """許可が無くなった。開いている流れを切る。"""
    _last.pop(borrower, None)
    for use in [use for use in _uses if use.borrower == borrower]:
        use.counted = False              # 終わりまで行う変更も、終わったときに「使用中」を延ばさない
        if use.stoppable:
            use.scope.cancel()


lending.on_revoke(cut, "desk")                             # 先に切る。始めた物を先に止めると、端末は「ふつうに終わった」と届く
lending.on_revoke(desk_started.stop, "desk")


def _still_allowed(borrower: str) -> bool:
    """数え始めた後に、もう一度確かめる。許可を確かめてから数え始めるまでの間に取り消された物は、cut が切れない。"""
    return any(row["id"] == borrower and row["desk"] for row in lending._borrowers())  # noqa: SLF001


def in_use() -> list[str]:
    """ほかの機械の画面が使っている間の、この機械を眠らせない理由。"""
    now, open_ = time.monotonic(), {use.borrower for use in _uses if not use.quiet}
    count = len(open_ | {borrower for borrower, at in _last.items() if now - at < RECENT_S})
    return [f"ほかの機械の画面から使われている {count} 台"] if count else []


# ---------------------------------------------------------------- 中を呼ぶ
def _inner(outer: Scope, session: Session, kind: str, path: str, query: bytes, headers: list[tuple[bytes, bytes]]) -> Scope:
    """中の要求の scope。外の要求から持ち込むのは、確かめた道・query・許した見出しだけ。client は、回数の制限と監査に借り手の名前で出る。"""
    path = f"/{path}" if path.startswith(APPS) else API + path
    return {"type": kind, "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "scheme": "http" if kind == "http" else "ws", "root_path": "",
            "path": path, "raw_path": quote(path).encode(), "query_string": query, "headers": [(b"host", HOST.encode()), *headers],
            "client": (f"lend:{session.name}"[:64], 0), "server": outer.get("server"), "state": {}, ACTING: Acting(session.owner_user_id, session.name)}


async def _app(scope: Scope, receive: Receive, send: Send) -> None:
    from app.main import app

    await app(scope, receive, send)


def _log(session: Session, action: str, status: int = 0, **what: Any) -> None:
    lending._audit(action, borrower=session.id, name=session.name, result="failure" if status >= 400 else "success", **what)  # noqa: SLF001


def _refusal(error: LendError) -> JSONResponse:
    return JSONResponse({"detail": error.public_detail()}, error.status_code)


class CutShort:
    """途中で切れた答えを、切れたまま届ける（main.py で、いちばん外に置く）。間の BaseHTTPMiddleware は、中が失敗しても本文の終わりを送るので、
    長さの分からない物（書き出しなど）が、途中までで「届いた」ことになる。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        cut = scope[CUT] = []

        async def unless_cut(message: Message) -> None:
            if cut and message["type"] == "http.response.body" and not message.get("more_body"):
                raise ConnectionAbortedError(cut[0])             # 線を閉じるのは uvicorn
            await send(message)

        await self.app(scope, receive, unless_cut)


def cut_short(scope: Scope, why: str) -> ConnectionAbortedError:
    scope[CUT].append(why)
    return ConnectionAbortedError(why)


class Relay(Response):
    """中の API を呼び、答えを流したまま返す。body は、先に読み終えた本文（GET は None）。"""

    def __init__(self, session: Session, method: str, path: str, shape: str, values: dict[str, str], body: bytes | None) -> None:
        super().__init__()
        self.session, self.method, self.path, self.shape, self.values, self.given = session, method, path, shape, values, body

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started: dict[str, Any] | None = None
        sift, held = _SIFT.get((self.method, self.shape)), bytearray()
        starts, copy = self.method == "POST" and not self.shape.startswith(APPS), bytearray()

        async def read() -> Message:
            if self.given is None:
                return await receive()
            body, self.given = self.given, None
            return {"type": "http.request", "body": body, "more_body": False}

        async def answer(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                headers = [(k, v) for k, v in message.get("headers", ()) if k.lower() != b"set-cookie"]
                started = {**message, "headers": [*headers, (MARK.encode(), b"1")]}
                if not (sift and message["status"] == 200):
                    await send(started)
            elif sift and started and started["status"] == 200:
                held.extend(message.get("body", b""))
                if not message.get("more_body"):
                    body = json.dumps(await asyncio.to_thread(sift, json.loads(held)), ensure_ascii=False).encode()
                    headers = [(k, v) for k, v in started["headers"] if k.lower() != b"content-length"]
                    await send({**started, "headers": [*headers, (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
            else:
                if starts and len(copy) <= desk_started.ANSWER_LIMIT:
                    copy.extend(message.get("body", b""))              # 流しながら写す。始めた物の番号を読むため
                await send(message)

        given = [(k, v) for k, v in scope["headers"] if k.decode("latin-1").lower() in PASSED and (self.given is None or k.lower() != b"content-length")]
        if self.given is not None:                          # 読み終えた本文の長さ（預かりから読んだ本文は、外の要求の長さと違う）
            given.append((b"content-length", str(len(self.given)).encode()))
        inner = {**_inner(scope, self.session, "http", self.path, scope["query_string"], [*given, (b"x-requested-with", b"ControlDeck")]), "method": self.method}
        with _using(self.session.id, stoppable=self.method == "GET" or self.shape.startswith(APPS), quiet=_quiet(self.method, self.shape)) as use:
            if not await asyncio.to_thread(_still_allowed, self.session.id):
                _refused_use(use)
                await _refusal(LendError(403, "lend_not_allowed", "許可が取り消されました"))(scope, receive, send)
                return
            done = False
            try:
                await _app(inner, read, answer)
                done = True
            finally:                                        # 途中で失敗した変更も、書いた物は残っている。失敗として記録する
                with anyio.CancelScope(shield=True):
                    if self.method != "GET" and not self.shape.startswith(_NOT_LOGGED):
                        await asyncio.to_thread(_log, self.session, "desk.change", started["status"] if started and done else 500, method=self.method, path=self.path)
                    if (starts and started and started["status"] < 300 and await desk_started.note(self.session, self.shape, self.values, copy)
                            and not await asyncio.to_thread(_still_allowed, self.session.id)):          # 始めている間に取り消された。取り消しの片づけは、もう済んでいる
                        await desk_started.stop(self.session.id)
        if use.scope.cancelled_caught:
            if started is None:
                await _refusal(LendError(403, "lend_not_allowed", "許可が取り消されました"))(scope, receive, send)
            else:
                raise cut_short(scope, "許可が取り消されたので、流れを切りました")


_sockets: dict[str, "Socket"] = {}


class Socket(Response):
    """中の WebSocket を開き、来た物を 1 行ずつ流す。答えが終わるまでが、その WebSocket の一生。"""

    def __init__(self, session: Session, asked: "NewSocket", conversation: str) -> None:
        super().__init__()
        self.id, self.session, self.asked, self.conversation = uuid.uuid4().hex, session, asked, conversation
        self._in: asyncio.Queue[Message] = asyncio.Queue(256)
        self._out: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(64)
        self._over = False              # どちらかが閉じた
        self._ended = asyncio.Event()   # 中へ渡せなくなった。渡すのを待っている送り込みを起こす
        self._tasks: anyio.abc.TaskGroup | None = None
        self._in.put_nowait({"type": "websocket.connect"})

    async def push(self, frames: list["Frame"]) -> None:
        """手元から来た枠を、順に中へ渡す。中が読むのを待つので、手元の送り手も待つ。"""
        for frame in frames:
            if self._over:
                raise _no_socket()
            if frame.close is not None:
                return self.leave(frame.close)
            await self._give({"type": "websocket.receive", **({"text": frame.t} if frame.t is not None else {"bytes": frame.b})})

    async def _give(self, message: Message) -> None:
        """中が読むのを待つ。読まずに終わったら、待つのをやめる（送り込みの要求と本文を、残さない）。"""
        try:
            return self._in.put_nowait(message)
        except asyncio.QueueFull:
            pass
        put, ended = asyncio.ensure_future(self._in.put(message)), asyncio.ensure_future(self._ended.wait())
        try:
            await asyncio.wait({put, ended}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiting in (put, ended):
                waiting.cancel()
        if self._ended.is_set():
            raise _no_socket()

    def _end(self) -> None:
        """もう中へ渡さない。溜まった枠を捨て、待っている送り込みを起こす。"""
        self._over = True
        self._ended.set()
        while not self._in.empty():
            self._in.get_nowait()

    def leave(self, code: int = 1006) -> None:
        """手元がいなくなった。中に知らせ、片づかなければ止める。"""
        if self._tasks is None:
            return
        if not self._over:
            self._over = True
            self._ended.set()
            while self._in.full():
                self._in.get_nowait()
            self._in.put_nowait({"type": "websocket.disconnect", "code": code})
        self._tasks.cancel_scope.deadline = min(self._tasks.cancel_scope.deadline, anyio.current_time() + LEAVE_S)     # 中が先に閉じたのに戻らないときも、残さない

    async def _said(self, message: Message) -> None:
        """中の WebSocket が送った物。"""
        if self._over:
            raise OSError("WebSocket は閉じています")          # Starlette が WebSocketDisconnect に替える
        if message["type"] == "websocket.accept":
            chosen = message.get("subprotocol")
            await self._out.put({"socket": self.id, **({"protocol": chosen} if chosen else {})})
        elif message["type"] == "websocket.close":
            self._over = True
            self._ended.set()
            await self._out.put({"close": message.get("code", 1000), "reason": str(message.get("reason") or "")})
        elif message["type"] == "websocket.send":
            if self.conversation and await asyncio.to_thread(_locked, {self.conversation}):         # 流している間に、鍵がかかった
                self._over = True
                self._ended.set()
                await self._out.put({"close": 4403, "reason": "desk_protected"})
                raise OSError("鍵のかかった会話は流しません")
            text = message.get("text")
            await self._out.put({"t": text} if text is not None else {"b": base64.b64encode(message.get("bytes") or b"").decode()})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        inner = {**_inner(scope, self.session, "websocket", self.asked.path, self.asked.query.encode(), []), "subprotocols": self.asked.protocols}

        async def write(line: dict[str, Any]) -> None:
            await send({"type": "http.response.body", "body": json.dumps(line).encode() + b"\n", "more_body": True})       # 全部 ASCII なので、改行は行の終わりだけ

        async def work() -> None:
            try:
                await _app(inner, self._in.get, self._said)
            except Exception:  # noqa: BLE001 - 中の失敗は、閉じたこととして手元へ伝える
                if not self._over:
                    logger.exception("中の WebSocket が失敗しました %s", self.asked.path)
                    await self._out.put({"close": 1011, "reason": ""})
            await self._out.put(None)

        async def watch() -> None:
            while (await receive())["type"] != "http.disconnect":
                pass
            self.leave()

        if sum(socket.session.id == self.session.id for socket in _sockets.values()) >= MAX_SOCKETS:
            await _refusal(LendError(429, "too_many_sockets", f"同時に開けるのは {MAX_SOCKETS} 本までです"))(scope, receive, send)
            return
        _sockets[self.id] = self                             # 数えてから載せるまでに待ちを挟まない。挟むと、同時に来た物が上限を超える
        try:
            await send({"type": "http.response.start", "status": 200, "headers": [
                (b"content-type", b"application/x-ndjson"), (b"cache-control", b"no-store"), (MARK.encode(), b"1")]})
            with _using(self.session.id, quiet=_quiet("WS", self.asked.path)) as use:
                if await asyncio.to_thread(_still_allowed, self.session.id):
                    if self.asked.path.startswith("terminals/"):
                        await asyncio.to_thread(_log, self.session, "desk.terminal", path=self.asked.path)
                    async with anyio.create_task_group() as self._tasks:
                        self._tasks.start_soon(work)
                        self._tasks.start_soon(watch)
                        while True:
                            try:
                                async with asyncio.timeout(BEAT_S):
                                    line = await self._out.get()
                            except TimeoutError:
                                line = {}
                            if line is None:
                                break
                            await write(line)
                        self._tasks.cancel_scope.cancel()
                else:
                    _refused_use(use)
                    await write({"close": 4403, "reason": "lend_not_allowed"})
            if use.scope.cancelled_caught:
                await write({"close": 4403, "reason": "lend_not_allowed"})
        finally:
            self._end()
            _sockets.pop(self.id, None)
        await send({"type": "http.response.body", "body": b""})


# ---------------------------------------------------------------- 口
class NewSocket(Strict):
    path: str = Field(min_length=1, max_length=2000)
    query: str = Field(default="", max_length=8000)
    protocols: list[Annotated[str, Field(max_length=100)]] = Field(default_factory=list, max_length=10)


class Frame(Strict):
    """1 つの枠。t（文字）・b（base64）・close（閉じる番号）のどれか 1 つ。"""
    t: str | None = None
    b: Base64Bytes | None = None
    close: int | None = Field(default=None, ge=1000, le=4999)

    @model_validator(mode="after")
    def one(self) -> "Frame":
        if (self.t is not None) + (self.b is not None) + (self.close is not None) != 1:
            raise ValueError("枠は t・b・close のどれか 1 つです")
        return self


class Frames(Strict):
    frames: list[Frame] = Field(min_length=1, max_length=1000)


def _no_socket() -> LendError:
    return LendError(404, "socket_closed", "この接続は、もう閉じています")


def _need_same_version(request: Request) -> None:
    from app.models_mgmt.node_status import lender_name

    if request.headers.get(VERSION, "") != lender_name()["version"]:
        raise LendError(409, "desk_version", "2 台の AONEXIS の版が違います。両方が自動で更新されるまで待ってください")


router = APIRouter(prefix="/llm/v1/lend/desk", tags=["one-desk"], route_class=LendRoute, dependencies=[Depends(_gateway_key)])


def _held(session: Session, upload_id: str) -> bytes:
    """預かりで届いた本文。読んだら捨てる（同じ中身の別の預かり＝名前が違う物は、捨てない）。"""
    path, name = lending.ready_uploads(session.id, {"": upload_id})[""]
    if path.stat().st_size > APP_BODY_LIMIT:
        raise LendError(413, "body_too_large", f"1 回に送れるのは {APP_BODY_LIMIT // 1024 ** 2} MiB までです")
    body = path.read_bytes()
    if name.startswith(HELD):
        lending.drop_uploads(session.id, name)
    return body


@router.api_route("/api", methods=["GET", "HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"], include_in_schema=False)
async def desk_api(request: Request, session: Borrower) -> Response:
    need_desk(session)
    _need_same_version(request)
    path = unquote(request.headers.get(PLACE, ""))
    shape, values = find(request.method, path)
    need_lent(session, values)
    if "transfer-encoding" in request.headers or int(request.headers.get("content-length") or 0) > BODY_LIMIT:
        raise LendError(413, "body_too_large", f"1 回に送れるのは {BODY_LIMIT // 1024 ** 2} MiB までです")
    body = None if request.method == "GET" else await _read(request, BODY_LIMIT)          # 変更は、本文が届き終わり、許可を確かめ直してから中へ渡す
    if body is not None and shape.startswith("addon-frame/") and (held := request.headers.get(BODY, "")):
        body = await asyncio.to_thread(_held, session, held)
    asked: Any = None
    if body and shape.startswith("chat/"):                  # 本文でも会話を指せる
        try:
            asked = json.loads(body)
        except ValueError:                                  # JSON でない物（添付など）は、中の API が見る
            pass
        except RecursionError:                              # 確かめられない物は、中へ渡さない
            raise LendError(422, "invalid_request", "頼みの入れ子が深すぎます") from None
    await asyncio.to_thread(_guard, shape, values, request.url.query, asked if isinstance(asked, dict) else {})
    if "job_id" in values and shape.startswith("jobs/"):
        await _see_job(values["job_id"], session)
    return Relay(session, request.method, path, shape, values, body)


@router.post("/sockets")
async def open_socket(request: Request, session: Borrower) -> Response:
    need_desk(session)
    _need_same_version(request)
    body = NewSocket.model_validate_json(await _read(request, 64 * 1024))
    shape, values = find("WS", body.path)
    need_lent(session, values)
    await asyncio.to_thread(_guard, shape, values, body.query, {})
    conversation = await asyncio.to_thread(lambda: _conversation_of(id=values["message_id"])) if "message_id" in values else ""
    return Socket(session, body, conversation)


@router.post("/sockets/{socket_id}")
async def push_frames(socket_id: str, request: Request, session: Borrower) -> dict[str, bool]:
    body = Frames.model_validate_json(await _read(request, BODY_LIMIT))
    socket = _sockets.get(socket_id)
    if socket is None or socket.session.id != session.id:
        raise _no_socket()
    await socket.push(body.frames)
    return {"ok": True}
