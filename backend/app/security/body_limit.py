"""送られて来る本文の大きさの上限。

ログインや鍵を確かめる前に本文を読み始める口がある。大きな本文でメモリと置き場を埋められないように、受け口の外側で量る。
長さを名乗る物は読む前に、名乗らない物（chunked）は届いた分を数えて、上限を超えた所で断る（413）。
既定は config の security.max_body_mb（2 MB）。それより大きい物を受ける口は WIDE に書く。口ごとの細かい上限と言葉は、今までどおり口の側が持つ
（ここの値は、口の側の上限より少し大きくする）。表の漏れは tests/test_body_limit.py が、本体の口から見つける。
ログインの Cookie も鍵らしい物も付いていない要求には、広い上限を使わない（_has_key）。見るのは「付いているか」だけで、本物かは今までどおり口の側が
確かめる。だから、鍵の形だけを付けた要求の本文は、広い口ではその口の上限まで届き得る。
"""
from __future__ import annotations

import re
from collections.abc import Callable

from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_config
from app.security import log_keys
from app.security.deps import ACTING
from app.security.localhost import is_loopback
from app.security.sessions import FRAME_COOKIE, FRAME_HEADER, SESSION_COOKIE

MB = 1024 * 1024
APPVIEW = "/appview/"
GATEWAY = "/api/v1/llm/v1/"


def _document() -> int:
    return get_config().knowledge.max_upload_mb + 1


# (道, MB)。上から見て、最初に当たった行を使う。* は 1 段、末尾の ** は残り全部
WIDE: tuple[tuple[str, int | Callable[[], int]], ...] = (
    # 画面から送るファイル
    ("/api/v1/chat/conversations/*/attachments", 201),          # 会話の添付（書庫は 200 MB）
    ("/api/v1/chat/asr/transcribe", 26),                        # 声の入力
    ("/api/v1/speech/*/reference", 25),                         # 見本の声
    ("/api/v1/terminals/attachments", 21),                      # 端末へ貼る画像とファイル
    ("/api/v1/files/uploads/*/chunk", 9),                       # Files の小分け（1 つ 8 MB）
    ("/api/v1/files/text", 32),                                 # Files の文章の保存（5 MB。JSON にすると膨らむ）
    ("/api/v1/apps/*/icon", 3),
    ("/api/v1/knowledge/uploads", _document),                   # 資料（knowledge.max_upload_mb）
    ("/api/v1/knowledge/collections/*/import", 65),
    ("/api/v1/companion/firmware", 5),
    ("/api/v1/companion/apps/*/data", 769),                     # 素材の包み
    # 長い文章が入る JSON
    ("/api/v1/knowledge/**", 32),
    ("/api/v1/patents/**", 32),
    ("/api/v1/workflows", 16),                                  # 書き出した物の取り込み。保存（PATCH）と同じ大きさ
    ("/api/v1/workflows/**", 16),
    ("/api/v1/workflow-runner/**", 16),
    ("/api/v1/chat/register-workflow", 16),
    ("/api/v1/hooks/*", 16),                                    # 外からの知らせ。入力は「実行」と同じ大きさ（鍵は本文の前に確かめる）
    # Add-on が本体へ送る物
    ("/api/v1/addon-runtime/*/files/outputs/*/content", 1025),  # 成果物
    ("/api/v1/addon-runtime/*/jobs/*/staged", 51),
    ("/api/v1/addon-runtime/*/ai/**", 13),                      # 画像つきの頼み
    # ほかへ中継する口
    ("/addon-frame/**", 17),
    ("/project-view/**", 17),
    (f"{APPVIEW}**", 257),                                      # 登録したアプリの画面。大きいファイルを受けるアプリがある（中継は全部ためてから渡す）
    ("/api/v1/at/**", 9),                                       # ほかの機械の画面
    # ほかの機械と、LLM の口
    ("/api/v1/llm/v1/lend/**", 9),                              # 貸し借り・写し（どれも小分け）
    (f"{GATEWAY}**", 128),                                      # 長い文脈・画像・音声
)


def _pattern(path: str) -> str:
    return re.escape(path).replace(r"\*\*", ".*").replace(r"\*", "[^/]+")


_WIDE = re.compile("|".join(f"({_pattern(path)})" for path, _ in WIDE))


def limit_for(path: str) -> int | None:
    """この道で受ける本文の上限（バイト）。None は上限なし。"""
    usual = get_config().security.max_body_mb
    if usual == 0:
        return None
    found = _WIDE.fullmatch(path)
    wide = WIDE[found.lastindex - 1][1] if found is not None and found.lastindex else 0
    return max(usual, wide if isinstance(wide, int) else wide()) * MB


def _has_key(scope: Scope) -> bool:
    """ログインの Cookie か、鍵らしい物が付いているか（本物かは見ない）。"""
    asked = HTTPConnection(scope)
    return (any(name in asked.headers for name in ("authorization", FRAME_HEADER)) or any(name in asked.cookies for name in (SESSION_COOKIE, FRAME_COOKIE))
            or ACTING in scope                                       # 同じプロセスの中からの頼み
            or log_keys.in_path(scope["path"])                       # 鍵が道に入る口
            or scope["path"].startswith(GATEWAY) and is_loopback(Request(scope)))      # 手元の LLM の口は鍵が要らない


def _refusal(path: str, limit: int, known: bool) -> JSONResponse:
    if not known:                                                    # ログインが切れた人の大きな添付に「大きすぎる」と答えない。画面は 401 でログインへ移る
        return JSONResponse({"detail": "認証が必要です"}, 401)
    detail = f"大きすぎて受け取れません（ここで 1 回に受け取れるのは {limit // MB} MB まで）"
    if path.startswith(APPVIEW):
        detail += "。もっと大きい物を送るには、config.yaml の security.max_body_mb をその大きさ（MB。0 で上限なし）にして、AONEXIS を起動し直してください"
    return JSONResponse({"detail": detail}, 413)


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = {key: value for key, value in scope["headers"] if key in (b"content-length", b"transfer-encoding")}
        if not given:
            return await self.app(scope, receive, send)
        path = scope["path"]
        limit = limit_for(path)
        if limit is None:
            return await self.app(scope, receive, send)
        usual = get_config().security.max_body_mb * MB
        known = limit == usual or _has_key(scope)                    # ふだんの上限の口では、鍵を見ない（答えは 413）
        if not known:
            limit = usual
        length = given.get(b"content-length", b"")
        if length.isdigit() and int(length) > limit:
            return await _refusal(path, limit, known)(scope, receive, send)

        received, over, started = 0, False, False

        async def count() -> Message:
            nonlocal received, over
            message = {"type": "http.disconnect"} if over else await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    over, message = True, {"type": "http.disconnect"}          # 中には「途中で切れた」と見せる。書きかけの後始末は、切れたときと同じ
            return message

        async def answer(message: Message) -> None:
            nonlocal started
            if over and not started:
                return                                                         # 中の答えの代わりに、終わってから断りを返す
            started = True
            await send(message)

        try:
            await self.app(scope, count, answer)
        except Exception:
            if not over or started:
                raise
        if over and not started:
            await _refusal(path, limit, known)(scope, receive, send)
