"""アクセスログに、URL に入る鍵を残さない。

目的: 道そのものが鍵の口（Webhook・下見・画面の配信）の鍵が、ログのファイルや journal に残らない。鍵の入る口を足した人が、消す所を足し忘れない。
評価: 組み上がった本体のルートから鍵の入る道を全部数え、本番と同じ書き方のログに鍵の字が出ない。ふつうの道・番号・状態は読めるまま残る。
対象: file:backend/app/security/log_keys.py, file:backend/app/server.py, api:POST /hooks/{token}
根拠: 2027-01-02 の守りの見直し
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from app.security.log_keys import MARK, hide
from tests.routes_of import routes_of
from tests.test_every_entry_is_guarded import OTHER_KEYS, with_optional_entries  # noqa: F401 - 設定で足される入口も載せる

KEY = "K3yInTheUrl-0123456789abcdef"
NAMED = re.compile(r"token|secret|ticket|passw|credential|signature", re.I)


def _keyed_paths() -> list[str]:
    from app.main import app

    return sorted({r.path for r in routes_of(app.routes) if any(NAMED.search(name) for name in re.findall(r"\{(\w+)", r.path))})


def _fill(path: str) -> str:
    return re.sub(r"\{(\w+)[^}]*\}", lambda m: KEY if NAMED.search(m[1]) else "7", path)


def test_every_route_with_a_key_in_its_path_is_covered():
    """本体のルートから数える。守りが「道に入る鍵」だけの口は、鍵の所の名前も token などにする（名前で数えるため）。"""
    paths = _keyed_paths()
    assert len(paths) >= 6
    for path in paths:
        line = _fill(path)
        assert KEY in line and KEY not in hide(line) and MARK in hide(line), f"{path} の鍵がログに残ります。log_keys.PATHS へ足してください"
    for place, why in OTHER_KEYS.items():
        if "道に入る" in why:
            assert any(path.startswith(place) for path in paths), f"{place} の鍵の所の名前が、鍵と分かりません（{{token}} にする）"


def test_ordinary_lines_stay_readable():
    for line in ("/api/v1/terminals/1a2b3c4d/connect?rows=24&clientInstanceId=abc", "/project-view/12/index.html", "/api/v1/project-lab/projects?limit=5",
                 "/addon-frame/sample/app.js?v=3", "/api/v1/workflows/hooks", "/appview/3/hooks/list.js", "/addon-frame/sample/hooks/index.js",
                 "/addon-frame/sample/x?max_tokens=800&maxTokens=5&max_output_tokens=9", "/api/v1/commander/teams?cwd=a&encode=b"):
        assert hide(line) == line
    assert hide(f"/api/v1/hooks/{KEY}?x=1") == f"/api/v1/hooks/{MARK}?x=1"
    assert hide(f"/project-view/r/12/{KEY}/a/b.js") == f"/project-view/r/12/{MARK}/a/b.js"
    assert hide(f"/addon-frame/sample/x?a=1&access_token={KEY}&b=2") == f"/addon-frame/sample/x?a=1&access_token={MARK}&b=2"
    for path in ("/api/v1/hooks/", "//api/v1/hooks//", "/api/v1/at/m1/hooks/", "/api/v1/at/m1/project-lab/preview/"):
        assert KEY not in hide(path + KEY) and hide(path + KEY).startswith(path), path
    for name in ("pwd", "jwt", "session", "otp", "totp", "auth_key", "authKey", "authorization", "Authorization", "password", "token", "api_key", "sig"):
        assert hide(f"/x?a=1&{name}={KEY}&b=2") == f"/x?a=1&{name}={MARK}&b=2", name


SERVER = r'''
import asyncio, sys, uvicorn
from app.server import log_config

async def app(scope, receive, send):
    if scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.accept"})
        return await send({"type": "websocket.close"})
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})

async def main(paths):
    import httpx, websockets
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_level="info", log_config=log_config()))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)
    at = f"127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    async with httpx.AsyncClient(trust_env=False) as http:
        for path in paths:
            await http.get(f"http://{at}{path}")
    for path in paths:
        async with websockets.connect(f"ws://{at}{path}"):
            pass
    server.should_exit = True
    await task

asyncio.run(main(sys.argv[1:]))
'''


def test_the_real_log_lines_do_not_hold_the_keys():
    """本番と同じ書き方（server.log_config）の uvicorn を別のプロセスで起こし、HTTP と WebSocket の行を読む。"""
    paths = [_fill(path) + "?key=" + KEY for path in _keyed_paths()]
    done = subprocess.run([sys.executable, "-c", SERVER, *paths, "/api/v1/health"], capture_output=True, text=True, timeout=60,
                          cwd=Path(__file__).resolve().parents[1], env={**os.environ, "PYTHONPATH": "."})
    lines = done.stdout + done.stderr
    assert done.returncode == 0, lines[-2000:]
    assert lines.count('"GET /') == len(paths) + 1 and lines.count('"WebSocket /') == len(paths) + 1
    assert KEY not in lines and "GET /api/v1/health HTTP/1.1" in lines
