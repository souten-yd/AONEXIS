"""番人（guard/aonexis_guard.py）の子として動くときの、AONEXIS の側（docs/design-one-code.md 3 節）。

- 待ち受けの口は番人から受け取る（AONEXIS_GUARD_FD）。
- 番人が理由を書いてから SIGTERM を送ったとき（ゲームが始まった など）は、走っている要求の終わりを待たずに、頼んだ側に理由が分かる形で全部を閉じる。
  ふつうの停止（更新・再起動）は、今までどおり終わりを待つ。
`python -m app.guarded` は、番人が使う設定を JSON で出す。
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from typing import Any

FD, DOWN = "AONEXIS_GUARD_FD", "AONEXIS_GUARD_DOWN"
SAID = {"gaming": "ゲーム中のため止めました", "streaming": "配信中のため止めました", "manual": "手で「使わない」にしたため止めました"}


def active() -> bool:
    return FD in os.environ


def _error(reason: str) -> dict:
    return {"error": {"message": SAID.get(reason, "止めました"), "type": "node_busy", "code": reason, "reason": reason}}


class Cut:
    """いちばん外の ASGI。明け渡すとき、走っている要求を理由つきで閉じる。それまでは要求を覚えるだけで、何も変えない。"""

    def __init__(self, app: Any) -> None:
        self.app, self.reason = app, ""
        self.running: set[asyncio.Task] = set()

    def now(self, reason: str) -> None:
        self.reason = reason
        for task in self.running:
            task.cancel()

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        stage = {"open": True, "started": False, "events": False}

        async def sending(message: dict) -> None:
            if message["type"] in ("http.response.start", "websocket.accept"):
                heads = {k.lower(): v for k, v in message.get("headers") or []}
                stage.update(started=True, events=heads.get(b"content-type", b"").startswith(b"text/event-stream") and b"content-encoding" not in heads)
            elif message["type"] == "websocket.close" or message["type"] == "http.response.body" and not message.get("more_body"):
                stage["open"] = False
            await send(message)

        task = asyncio.current_task()
        self.running.add(task)
        try:
            if not self.reason:
                await self.app(scope, receive, sending)
                return
        except asyncio.CancelledError:
            if not self.reason:
                raise
            task.uncancel()
        finally:
            self.running.discard(task)
        if stage["open"]:
            await self._close(scope["type"], stage, send)

    async def _close(self, kind: str, stage: dict, send: Any) -> None:
        raw = json.dumps(_error(self.reason), ensure_ascii=False).encode()
        if kind == "websocket":
            await send({"type": "websocket.close", "code": 1012, "reason": self.reason})
        elif not stage["started"]:
            await send({"type": "http.response.start", "status": 503, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode()), (b"x-node-busy", self.reason.encode()), (b"connection", b"close")]})
            await send({"type": "http.response.body", "body": raw})
        elif stage["events"]:
            await send({"type": "http.response.body", "body": b"\n\ndata: " + raw + b"\n\n"})
        else:                               # 途中まで送ったファイルなど。終わりの印を付けずに切り、欠けた物を全部だと思わせない
            raise ConnectionAbortedError(self.reason)


def _told(what: str) -> str:
    """番人の言づて。reason = 落とす理由、hold = 番人が戻したので、自動の更新で入れ直さない版。"""
    try:
        return str(json.loads(Path(os.environ.get(DOWN, "")).read_text(encoding="utf-8")).get(what) or "")
    except (OSError, ValueError, AttributeError):
        return ""


def serve(**options: Any) -> None:
    import uvicorn

    from app.main import app
    from app.maintenance import auto_update

    if version := _told("hold"):
        auto_update.set_hold(version)
    door = socket.socket(fileno=int(os.environ.pop(FD)))        # 子のプロセスには渡らない（この口は継がれず、環境からも消す）
    os.set_inheritable(door.fileno(), False)
    cut = Cut(app)

    class Server(uvicorn.Server):
        def handle_exit(self, sig: int, frame: Any) -> None:
            if reason := _told("reason"):
                self.config.timeout_graceful_shutdown = 1
                loop.call_soon_threadsafe(cut.now, reason)
            super().handle_exit(sig, frame)

        async def serve(self, sockets: list[socket.socket] | None = None) -> None:
            nonlocal loop
            loop = asyncio.get_running_loop()
            await super().serve(sockets)

    loop: asyncio.AbstractEventLoop
    Server(uvicorn.Config(cut, **options)).run(sockets=[door])


def settings() -> dict:
    from app.config import get_config

    cfg, repo = get_config(), Path(__file__).resolve().parents[2]
    return {**cfg.guard.model_dump(), "host": os.environ.get("CONTROL_DECK_HOST") or cfg.server.host, "port": int(os.environ.get("CONTROL_DECK_PORT") or cfg.server.port),
            "command": [sys.executable, "-m", "app.server"], "cwd": str(repo / "backend"),
            "check": [sys.executable, "-m", "app.database.cli", "validate-env-file", str(repo / "config" / "database.env")]}


if __name__ == "__main__":
    print(json.dumps(settings(), ensure_ascii=False))
