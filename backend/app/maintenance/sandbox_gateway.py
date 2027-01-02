"""開発用サンドボックスの LLM ゲートウェイ中継（箱の外、ホストで動く）。

箱の AI が本番のゲートウェイへ届くのは、この中継の 127.0.0.1:<gateway_port> だけ。
本番のゲートウェイは「同じ機械（loopback）＋ x-requested-with: ControlDeck」なら鍵なしで通すので、
箱から本番へ直に届くと、モデルの切り替え（POST .../models/{m}/load）まで呼べてしまう
（2026-11-21 実測）。そこで中継が、許した 3 つの呼び出しだけを通し、受けた頭（Authorization・
Cookie など）は上流へ渡さない。

MCP（ControlDeck の道具）も同じ口で中継する（P2a）。箱の持ち主として動く MCP のトークンは、箱の外のこの
プロセスだけが持ち（環境変数 CONTROL_DECK_SANDBOX_MCP_TOKEN。systemd の EnvironmentFile で渡す）、上流へ
`Authorization: Bearer` を付ける。箱から来た Authorization は捨てる。箱から呼べる道具は MCP_ALLOWED_TOOLS だけ。

作業場の機能（2026-11-22）: 起動の引数で LLM（--allow-llm: models・chat・load）と道具（--allow-tools: MCP）を許す。
付けない機能のパスは 403（画面で隠すだけにしない）。

起動: python -m app.maintenance.sandbox_gateway --name N --port P --upstream http://127.0.0.1:8765 [--allow-llm] [--allow-tools] [--allow-load]
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import time
from urllib.parse import quote

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from app.platforms import host

logger = logging.getLogger("control_deck.sandbox_gateway")

API = "/api/v1/llm/v1"
MAX_BODY_BYTES = 32 * 1024 * 1024
MAX_CONCURRENT = 4
# x-opencode-parent-session-id は、OpenCode の子エージェントの依頼の印（usage_placement.PARENT_SESSION_HEADER）。用途は x-llm-usage でも名乗れるので、通しても箱にできる事は増えない
# x-control-deck-booked は、予約の中で始めた印（node_router.booked_header）。署名はゲートウェイが確かめる
FORWARD_REQUEST_HEADERS = {"content-type", "accept", "accept-encoding", "x-control-deck-confidential", "x-llm-usage", "x-opencode-parent-session-id", "x-control-deck-booked"}
_DROP_RESPONSE_HEADERS = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
    "transfer-encoding", "upgrade", "set-cookie",
    # 上流が返す更新後の MCP トークン。箱へ渡さない（トークンは箱の外に置く）
    "x-control-deck-mcp-token",
}


def redact_response_headers(headers) -> dict[str, str]:
    """上流の応答の頭から、箱へ渡さないもの（更新後の MCP トークン・Cookie・接続の頭）を除く（no_secrets）。
    大文字小文字は区別しない。content-length は中継が付け直す。"""
    return {k: v for k, v in headers.items() if k.lower() not in _DROP_RESPONSE_HEADERS and k.lower() != "content-length"}


MCP_API = "/api/v1/addons/agent-mcp"
MCP_TOKEN_ENV = "CONTROL_DECK_SANDBOX_MCP_TOKEN"
KEEPALIVE_SECONDS = 30 * 60
# 箱から呼べる ControlDeck の道具。これ以外（診断・ナレッジ・Add-on の道具など）は 403。
MCP_ALLOWED_TOOLS = frozenset({
    "control_deck.lab_projects", "control_deck.lab_run_start", "control_deck.lab_run_status",
    "control_deck.lab_run_logs", "control_deck.lab_run_stop", "control_deck.work_run", "control_deck.work_status",
    "control_deck.report", "control_deck.research", "control_deck.ui_check",
})
# Nexarch の担い手の箱にだけ足す道具（--team-worker）: 掲示板 4 本と、swarm の分割・受け渡し。開発の作業場の箱には足さない。
# どれも上流（addons/agent_mcp.py）が担い手の token の範囲で確かめる（swarm が切なら断る・板の書き込みは関所を通る）。ここは名前を通すだけ。
# 前はこの表に無く、箱の中の Claude Code・Codex の担い手だけが 403 だった（OpenCode の担い手は絞り込み無しで呼べた。docs/design-board-and-cli.md 2.2）。
TEAM_WORKER_TOOLS = frozenset({
    "control_deck.board_post", "control_deck.board_read", "control_deck.board_ask", "control_deck.board_claim",
    "control_deck.team_split_task", "control_deck.team_handoff",
})
# 本番の操作の道具（capability `ops` の箱にだけ中継が通す。addons/ops_tools.py の OPS_TOOLS と同じ集合を試験が確かめる）
OPS_TOOLS = frozenset({
    "control_deck.ops_status", "control_deck.ops_health", "control_deck.ops_logs", "control_deck.ops_resources",
    "control_deck.ops_history", "control_deck.ops_git", "control_deck.ops_backup_list", "control_deck.ops_backup_create",
    "control_deck.ops_restart", "control_deck.ops_update", "control_deck.ops_rollback",
    "control_deck.ops_config_read", "control_deck.ops_jobs", "control_deck.ops_addons", "control_deck.ops_runtimes",
    "control_deck.ops_unit_stop", "control_deck.ops_unit_start", "control_deck.ops_addon_update",
    "control_deck.ops_runtime_start", "control_deck.ops_runtime_stop", "control_deck.ops_job_cancel",
})
# capability `ops_read` の箱（クラウドの CLI の既定）へは、状態を変えない道具だけ通す（ops_tools.READ_TOOLS と同じ集合を試験が確かめる）
OPS_READ_TOOLS = frozenset({
    "control_deck.ops_status", "control_deck.ops_health", "control_deck.ops_logs", "control_deck.ops_resources",
    "control_deck.ops_history", "control_deck.ops_git", "control_deck.ops_backup_list",
    "control_deck.ops_config_read", "control_deck.ops_jobs", "control_deck.ops_addons", "control_deck.ops_runtimes",
})
_LOAD = re.compile(rf"^{re.escape(API)}/models/([^/\s?#%]+)/load$")


def _deny(detail: str, status: int = 403) -> JSONResponse:
    return JSONResponse({"detail": detail}, status_code=status)


def _wants_cloud(body: bytes) -> bool:
    """chat の model が外部のモデル（cloud:）か。読めない本文は上流の判断に任せる。"""
    try:
        model = json.loads(body).get("model")
    except (ValueError, AttributeError):
        return False
    return isinstance(model, str) and model.strip().lower().startswith("cloud:")


def create_app(*, name: str, upstream: str, allow_load: bool = False, allow_cloud: bool = False,
               transport: httpx.AsyncBaseTransport | None = None,
               max_concurrent: int = MAX_CONCURRENT, mcp_token: str = "",
               allow_llm: bool = True, allow_tools: bool = True, allow_ops: bool = False, ops_read_only: bool = False,
               keepalive_seconds: float = KEEPALIVE_SECONDS, mcp_api: str = MCP_API,
               any_tool: bool = False, team_worker: bool = False) -> Starlette:
    """mcp_api は中継する MCP の口（既定は担い手の道具。Nexarch のチームリーダーは /api/v1/commander/leader-mcp）。
    any_tool は道具の名前の絞り込みをしない（リーダーの口は token 自身が許す道具だけを持つ）。
    team_worker は Nexarch の担い手の箱: 掲示板と swarm の道具（TEAM_WORKER_TOOLS）も通す。"""
    base = upstream.rstrip("/")
    # 道具を許さない箱は ops も許さない（ops は道具の上に乗る）
    tool_names = (MCP_ALLOWED_TOOLS | (OPS_READ_TOOLS if ops_read_only else OPS_TOOLS)) if allow_ops and allow_tools else MCP_ALLOWED_TOOLS
    if team_worker:
        tool_names = tool_names | TEAM_WORKER_TOOLS
    if not allow_tools:
        mcp_token = ""            # 道具を許さない作業場は、MCP のトークンを中継も使わない
    state = {"active": 0}
    # 上流は期限切れのトークンを通さない（2026-11-29 安全の監査 6）。期限の半分を切ると上流が新しいトークンを
    # 返すので、それへ乗り換える。使われないあいだも keepalive が定期的に問い合わせて更新し続ける
    token = {"value": mcp_token}

    def adopt_renewed(headers) -> None:
        renewed = headers.get("x-control-deck-mcp-token")
        if renewed and renewed != token["value"]:
            token["value"] = renewed

    def allowed(method: str, path: str) -> str | None:
        """通してよい呼び出しなら上流のパスを返す。"""
        if allow_llm and method == "GET" and path == f"{API}/models":
            return path
        if allow_llm and method == "POST" and path == f"{API}/chat/completions":
            return path
        if mcp_token and method == "GET" and path == f"{mcp_api}/tools":
            return path
        if mcp_token and method == "POST" and path == f"{mcp_api}/call":
            return path
        match = _LOAD.fullmatch(path)
        if allow_llm and allow_load and method == "POST" and match and match.group(1) not in {".", ".."}:
            return f"{API}/models/{quote(match.group(1), safe='')}/load"
        return None

    async def healthz(request: Request) -> Response:
        return JSONResponse({"status": "ok", "sandbox": name, "mcp": bool(mcp_token), "llm": allow_llm, "tools": allow_tools, "ops": bool(allow_ops and allow_tools),
                             "ops_write": bool(allow_ops and allow_tools and not ops_read_only)})

    async def relay(request: Request) -> Response:
        started = time.monotonic()
        method, path = request.method, request.url.path
        upstream_path = allowed(method, path)
        if upstream_path is None:
            logger.info("%s %s 403 %.0fms", method, path[:120], (time.monotonic() - started) * 1000)
            if not allow_llm and path.startswith(API):
                return _deny("この作業場にはローカル LLM を借りる機能がありません")
            if not allow_tools and path.startswith(mcp_api):
                return _deny("この作業場には AONEXIS の道具を使う機能がありません")
            return _deny("このサンドボックスの中継は、モデル一覧・チャット・許可した AONEXIS の道具（・許可した場合のモデル読み込み）だけを通します")
        if state["active"] >= max_concurrent:
            logger.info("%s %s 429 %.0fms", method, path[:120], (time.monotonic() - started) * 1000)
            return _deny("同時に処理できる数の上限です。少し待ってからもう一度送ってください", 429)
        state["active"] += 1
        released = False

        def release() -> None:
            nonlocal released
            if not released:
                released = True
                state["active"] -= 1

        def done(status: int) -> None:
            logger.info("%s %s %s %.0fms", method, path[:120], status, (time.monotonic() - started) * 1000)

        try:
            declared = request.headers.get("content-length")
            try:
                too_big = declared is not None and int(declared) > MAX_BODY_BYTES
            except ValueError:
                release()
                done(400)
                return _deny("Content-Length が不正です", 400)
            body = bytearray()
            if not too_big:
                async for chunk in request.stream():
                    body.extend(chunk)
                    if len(body) > MAX_BODY_BYTES:
                        too_big = True
                        break
            if too_big:
                release()
                done(413)
                return _deny("リクエストが 32 MiB を超えています", 413)
            if not allow_cloud and upstream_path.endswith("/chat/completions") and _wants_cloud(bytes(body)):
                # 箱の OpenCode はローカル LLM だけ（2026-11-21 利用者）。外部のモデルの費用と外部送信を箱から起こさない。
                release()
                done(403)
                return _deny("このサンドボックスでは外部のモデル（cloud:）は使えません。ローカルのモデルを選んでください")
            is_mcp = upstream_path.startswith(mcp_api)
            if is_mcp and upstream_path.endswith("/call"):
                try:
                    tool = json.loads(bytes(body)).get("name")
                except (ValueError, AttributeError):
                    tool = None
                if not isinstance(tool, str) or (not any_tool and tool not in tool_names):
                    release()
                    done(403)
                    return _deny("この道具はサンドボックスからは呼べません")
            headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD_REQUEST_HEADERS}
            headers.update({"x-requested-with": "ControlDeck", "x-control-deck-client": "opencode",
                            "x-control-deck-sandbox": name})
            if is_mcp:
                # 箱の持ち主のトークンは箱の外のここだけが持つ。箱から来た Authorization は上で捨てている
                headers["authorization"] = f"Bearer {token['value']}"
                headers["accept-encoding"] = "identity"
            client = httpx.AsyncClient(timeout=httpx.Timeout(20, read=3600 if is_mcp else 900),
                                       follow_redirects=False, transport=transport)
            try:
                response = await client.send(
                    client.build_request(method, f"{base}{upstream_path}", headers=headers, content=bytes(body)),
                    stream=True,
                )
                if is_mcp:
                    adopt_renewed(response.headers)
            except httpx.HTTPError as exc:
                await client.aclose()
                release()
                done(502)
                logger.warning("上流へ接続できません (%s)", type(exc).__name__)
                return _deny("本番のゲートウェイへ接続できません", 502)
        except BaseException:
            release()
            raise
        out_headers = redact_response_headers(response.headers)
        if upstream_path == f"{mcp_api}/tools":
            # 道具の一覧も許可した道具だけに絞る（見えない道具は呼ばせない）
            try:
                raw = await response.aread()
            finally:
                await response.aclose()
                await client.aclose()
                release()
            done(response.status_code)
            out_headers = {k: v for k, v in out_headers.items() if k.lower() not in {"content-encoding", "content-type"}}
            if response.status_code != 200:
                return Response(raw, status_code=response.status_code, headers=out_headers,
                                media_type=response.headers.get("content-type"))
            try:
                listed = json.loads(raw)
                tools = [t for t in listed.get("tools", []) if isinstance(t, dict) and (any_tool or t.get("name") in tool_names)]
            except (ValueError, AttributeError):
                return _deny("本番の MCP の応答を読めません", 502)
            return JSONResponse({"tools": tools}, headers=out_headers)

        async def stream():
            try:
                async for chunk in response.aiter_raw():
                    yield chunk
            finally:
                await response.aclose()
                await client.aclose()
                release()
                done(response.status_code)

        return StreamingResponse(stream(), status_code=response.status_code, headers=out_headers)

    async def keepalive() -> None:
        while True:
            await asyncio.sleep(keepalive_seconds)
            try:
                async with httpx.AsyncClient(timeout=20, follow_redirects=False, transport=transport) as client:
                    response = await client.get(f"{base}{mcp_api}/tools", headers={
                        "x-requested-with": "ControlDeck", "authorization": f"Bearer {token['value']}"})
                    adopt_renewed(response.headers)
            except httpx.HTTPError:
                pass        # 上流の再起動中など。次の周期でやり直す

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        task = asyncio.create_task(keepalive()) if mcp_token else None
        try:
            yield
        finally:
            if task is not None:
                task.cancel()

    return Starlette(lifespan=lifespan, routes=[
        Route("/healthz", healthz, methods=["GET"]),
        Route("/{path:path}", relay, methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"]),
    ])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sandbox_gateway")
    parser.add_argument("--name", required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--upstream", default="")
    parser.add_argument("--allow-load", action="store_true")
    parser.add_argument("--allow-cloud", action="store_true")
    parser.add_argument("--allow-llm", action="store_true", help="ローカル LLM（models・chat・load）を通す")
    parser.add_argument("--allow-tools", action="store_true", help="AONEXIS の道具（MCP）を通す")
    parser.add_argument("--uds", default="", help="TCP ではなくこの Unix ソケットで待つ（CLI の箱。箱にネットワークは無い）")
    parser.add_argument("--mcp-api", default=MCP_API, help="中継する MCP の口のパス")
    parser.add_argument("--any-tool", action="store_true", help="道具の名前を絞らない（チームリーダーの口）")
    parser.add_argument("--team-worker", action="store_true", help="Nexarch の担い手の箱: 掲示板と swarm の道具も通す")
    parser.add_argument("--allow-ops", action="store_true", help="本番の操作の道具（ops_*）を通す（--allow-tools も要る）")
    parser.add_argument("--ops-read-only", action="store_true", help="--allow-ops のうち、状態を読む道具だけ通す（操作の道具は通さない）")
    args = parser.parse_args(argv)
    mcp_token = os.environ.get(MCP_TOKEN_ENV, "")
    host.forget_env(MCP_TOKEN_ENV)
    upstream = args.upstream
    if not upstream:
        from app.config import get_config

        upstream = f"http://127.0.0.1:{int(get_config().server.port)}"
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    uvicorn.run(create_app(name=args.name, upstream=upstream, allow_load=args.allow_load,
                           allow_cloud=args.allow_cloud, mcp_token=mcp_token,
                           allow_llm=args.allow_llm, allow_tools=args.allow_tools, allow_ops=args.allow_ops, ops_read_only=args.ops_read_only,
                           mcp_api=args.mcp_api, any_tool=args.any_tool, team_worker=args.team_worker),
                **({"uds": args.uds} if args.uds else {"host": "127.0.0.1", "port": args.port}),
                log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
