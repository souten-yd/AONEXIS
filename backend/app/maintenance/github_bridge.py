"""OpenCode 専用の Unix socket。GitHub の認証はホストの gh だけが行う。"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import Route

from app.web_collector import egress

GIT_PATH = re.compile(r"/[\w.-]+/[\w.-]+\.git/(info/refs|git-upload-pack|git-receive-pack)", re.ASCII)
LOG = logging.getLogger("github_bridge")


WAIT = 10.0
_asking: asyncio.Task[str] | None = None


async def _ask() -> str:
    proc = await asyncio.create_subprocess_exec(
        "gh", "auth", "token", "--hostname", "github.com",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    out, _ = await proc.communicate()
    return "" if proc.returncode else out.decode().strip()


async def credential() -> str:
    """gh のトークン。待つのは WAIT 秒までで、gh は止めない（トークンの入れ替えの途中で止めるとログインを失う）。返るまでは同じ問い合わせを待つ。"""
    global _asking
    if _asking is None or _asking.done():
        _asking = asyncio.create_task(_ask())
    return await asyncio.wait_for(asyncio.shield(_asking), WAIT)


def create_app(settings: Path) -> Starlette:
    async def relay(request: Request) -> Response:
        # 既存の会話でも管理者が連携を切ったら次の通信から拒否。
        try:
            enabled = json.loads(await asyncio.to_thread(settings.read_text)).get("github_box") is True
        except (OSError, ValueError, AttributeError):
            enabled = False
        if not enabled:
            return Response("GitHub integration disabled", 403)
        host = request.headers.get("host", "")
        path = request.url.path
        method = request.method
        if host == "github.com":
            match = GIT_PATH.fullmatch(path)
            if not match or method != ("GET" if match[1] == "info/refs" else "POST"):
                return Response(status_code=403)
        elif host in ("api.github.com", "uploads.github.com"):
            # gh の認証管理・秘密の操作は中継しない。URL はクライアントから受け取らない。
            if (not path.startswith("/") or "//" in path or "\\" in path or "%" in path
                    or set(path.lower().split("/")) & {"..", ".", "authorizations", "secrets", "variables",
                                                       "keys", "gpg_keys", "ssh_signing_keys", "access_tokens"}
                    or (method == "DELETE" and re.fullmatch(r"/repos/[^/]+/[^/]+/?", path))):
                return Response(status_code=403)
        else:
            return Response(status_code=403)
        try:
            token = await credential()
        except (OSError, TimeoutError, UnicodeError):
            token = ""
        if not token:
            return Response("Check gh auth login on host", 401)
        headers = {k: v for k, v in request.headers.items() if k in {
            "accept", "content-type", "content-length", "content-encoding", "git-protocol",
            "if-none-match", "if-modified-since", "x-github-api-version", "user-agent"}}
        headers["authorization"] = ("Basic " + base64.b64encode(f"x-access-token:{token}".encode()).decode()
                                    if host == "github.com" else f"Bearer {token}")
        # 固定した宛先へだけ送る。認証付きでリダイレクトを辿らない。
        url = httpx.URL(scheme="https", host=host, path=path, query=request.scope["query_string"])
        client = egress.pinned_client(("github.com", "api.github.com", "uploads.github.com"), timeout=120)
        try:
            req = client.build_request(method, url, headers=headers,
                                       content=request.stream() if method not in ("GET", "HEAD") else None)
            upstream = await client.send(req, stream=True, follow_redirects=False)
        except (httpx.HTTPError, egress.EgressRejected):
            await client.aclose()
            return Response("GitHub unavailable", 502)
        except BaseException:
            await client.aclose()
            raise
        # パス・クエリ・本文・認証はログに残さない。
        LOG.warning("github %s %s %s %d", method, host, path.rsplit("/", 1)[-1] if host == "github.com" else "api",
                    upstream.status_code)

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for chunk in upstream.aiter_bytes():
                    yield chunk
            finally:
                await upstream.aclose()
                await client.aclose()

        response_headers = {k: v for k, v in upstream.headers.items() if k in {
            "content-type", "link", "etag", "last-modified", "retry-after", "x-oauth-scopes",
            "x-github-request-id", "x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset"}}
        return StreamingResponse(stream(), status_code=upstream.status_code, headers=response_headers)

    return Starlette(routes=[Route("/{path:path}", relay, methods=["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE"])])


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(create_app(Path(sys.argv[2])), uds=sys.argv[1], access_log=False, log_level="warning")
