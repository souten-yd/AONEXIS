"""目的: 答えの頭が遅いモデルでも、要求が切れて送り直しが積み重ならないこと。
評価: 遅い相手・待った後の失敗は偽の転送で、切断とモデルの途中終了は本物の uvicorn・調停役・偽のエンジンで確かめる
（偽の Request では、middleware の下で切断に気づかない不具合と、借り受けが残る不具合を見つけられなかった）。
対象: file:backend/app/models_mgmt/gateway.py, live_stats.py, strata_gateway.py, provider_adapters.py
根拠: 2026-12-31 Mistral 5 Flash が長い入力を 10 分読む間に OpenCode が 300 秒で打ち切って送り直し、列が詰まった。
画面は「起動中」のまま、止めると 500 になった。"""
from __future__ import annotations

import asyncio
import json
import socket

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.models_mgmt import gateway, live_stats, local_llm, node_router, nodes, resource_provider, swap_scheduler
from tests.test_gateway_reuse_instances import _flag, _gateway, _runtimes

REAL_CLIENT = httpx.AsyncClient


class _Request:
    """つながったままの相手。"""
    headers: dict = {}

    async def json(self):
        return {"model": "m", "stream": True}

    async def receive(self):
        await asyncio.Event().wait()


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    async def gate(*args, **kwargs):
        return None
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(gateway, "_gate", gate)
    monkeypatch.setattr(gateway, "HOLD_AFTER_SEC", 0.0)
    monkeypatch.setattr(gateway, "HOLD_EVERY_SEC", 0.02)


async def _read(response) -> bytes:
    body = b"".join([chunk async for chunk in response.body_iterator])
    if response.background:
        await response.background()
    return body


def test_slow_stream_gets_a_signal_then_the_answer(monkeypatch):
    released = []

    async def inner(request):
        await asyncio.sleep(0.1)

        async def rows():
            yield b'data: {"x": 1}\n\n'

        async def after():
            released.append(1)
        return StreamingResponse(rows(), background=after)

    monkeypatch.setattr(gateway, "_gateway_chat", inner)

    async def run():
        return await _read(await gateway.gateway_chat(_Request()))
    body = asyncio.run(run())
    assert body.startswith(b": waiting\n\n") and body.endswith(b'data: {"x": 1}\n\n')
    assert released == [1]


@pytest.mark.parametrize("failure, code", [(HTTPException(503, "載せられません"), 503), (RuntimeError("x"), 500), (JSONResponse({"error": {"message": "長すぎます"}}, 400), 400)])
def test_failure_after_the_signal_is_an_error_event(monkeypatch, failure, code):
    async def inner(request):
        await asyncio.sleep(0.05)
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(gateway, "_gateway_chat", inner)

    async def run():
        return await _read(await gateway.gateway_chat(_Request()))
    last = asyncio.run(run()).decode().strip().split("\n\n")[-1]
    error = json.loads(last.removeprefix("data: "))["error"]
    assert error["code"] == code and error["message"]


async def _serve(monkeypatch, engine):
    """本物のアプリと同じように middleware を重ねたゲートウェイと、生の口で答える偽のエンジン。"""
    async def connection(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        size = next(int(line.split(b":")[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length"))
        await reader.readexactly(size)
        try:
            await engine(reader, writer)
        finally:
            writer.close()
    upstream = await asyncio.start_server(connection, "127.0.0.1", 0)
    port = upstream.sockets[0].getsockname()[1]
    _runtimes(monkeypatch, [])
    _flag(monkeypatch, False)
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: [
        {"alias": "chat", "port": port, "role": "llm", "loaded": True, "runtime": "llama.cpp"}])
    _gateway(monkeypatch, None, [])
    monkeypatch.setattr(gateway.httpx, "AsyncClient", REAL_CLIENT)
    app = FastAPI()
    for _ in range(3):
        @app.middleware("http")
        async def layer(request: Request, call_next):
            return await call_next(request)
    app.add_api_route("/c", gateway.gateway_chat, methods=["POST"])
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", timeout_graceful_shutdown=1))
    serving = asyncio.create_task(server.serve([sock]))
    while not server.started:
        await asyncio.sleep(0.02)

    async def stop():
        server.should_exit = True
        await serving
        upstream.close()
    return sock.getsockname()[1], stop


BODY = {"model": "chat", "messages": [{"role": "user", "content": "x"}]}
HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"


@pytest.mark.parametrize("stream, hold", [(True, 0.1), (True, 60.0), (False, 60.0)])
def test_everything_is_returned_when_the_client_leaves(monkeypatch, stream, hold):
    """合図を流している間・最初の 45 秒・ストリームでない要求のどれで切れても、転送を止めて借り受けと枠を返す。"""
    monkeypatch.setattr(gateway, "HOLD_AFTER_SEC", hold)

    async def run():
        arrived, closed = asyncio.Event(), asyncio.Event()

        async def engine(reader, writer):
            arrived.set()
            await reader.read(1)              # 転送が切られるまで答えない
            closed.set()
        port, stop = await _serve(monkeypatch, engine)
        _, writer = await asyncio.open_connection("127.0.0.1", port)
        body = json.dumps({**BODY, "stream": stream}).encode()
        writer.write(b"POST /c HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        async with asyncio.timeout(20):
            await arrived.wait()
            await asyncio.sleep(0.3)
            assert resource_provider._provider._active_requests == 1  # noqa: SLF001
            writer.close()
            await closed.wait()
            while resource_provider._provider._active_requests or swap_scheduler.get_scheduler()._running:  # noqa: SLF001
                await asyncio.sleep(0.02)
        await stop()
    asyncio.run(run())


@pytest.mark.parametrize("hold", [0.0, 60.0])
@pytest.mark.parametrize("sent", [b": prefill 0/30000\n\n", b'data: {"choices": [{"delta": {"content": "a"}, "finish_reason": null}]}\n\n'])
def test_an_engine_that_stops_midway_is_reported(monkeypatch, hold, sent):
    """頭（200）の後に止まったエンジンは、正常な終わりに見える。空の答えにせず、理由を流す。"""
    monkeypatch.setattr(gateway, "HOLD_AFTER_SEC", hold)

    async def engine(reader, writer):
        await asyncio.sleep(0.1)
        writer.write(HEAD + sent)
        await writer.drain()

    async def run():
        port, stop = await _serve(monkeypatch, engine)
        async with REAL_CLIENT(timeout=20) as client:
            response = await client.post(f"http://127.0.0.1:{port}/c", json={**BODY, "stream": True})
        await stop()
        return response.text
    text = asyncio.run(run())
    assert sent.decode() in text
    assert json.loads(text.strip().split("\n\n")[-1].removeprefix("data: "))["error"]["code"] == 502


def test_a_complete_answer_gets_no_error(monkeypatch):
    done = b'data: {"choices": [{"delta": {}, "finish_reason": "stop"}]}\n\ndata: [DO'

    async def engine(reader, writer):
        writer.write(HEAD + done)
        await writer.drain()
        await asyncio.sleep(0.1)
        writer.write(b"NE]\n\n")
        await writer.drain()

    async def run():
        port, stop = await _serve(monkeypatch, engine)
        async with REAL_CLIENT(timeout=20) as client:
            response = await client.post(f"http://127.0.0.1:{port}/c", json={**BODY, "stream": True})
        await stop()
        return response.content
    assert asyncio.run(run()).endswith(done + b"NE]\n\n")


@pytest.mark.parametrize("code, moved", [(503, True), (400, False)])
def test_a_node_that_fails_after_its_signals_hands_over(monkeypatch, code, moved):
    """別の機械が合図だけ流して失敗したら、次の機械へ振り直す。こちらの頼み方の誤り（4xx）は振り直さない。"""
    async def rows():
        yield b": waiting\n\n"
        yield b'data: {"error": {"message": "x", "code": %d}}\n\n' % code
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=rows()))
    monkeypatch.setattr(nodes, "http_client", lambda *args, **kwargs: REAL_CLIENT(transport=transport))

    async def run():
        try:
            await node_router._relay({"id": "hold-pc", "name": "pc", "base_url": "http://127.0.0.1:9/v1"}, {"model": "m", "stream": True})  # noqa: SLF001
        except node_router._Retry:  # noqa: SLF001
            return True
        return False
    assert asyncio.run(run()) is moved


def test_a_relayed_request_is_not_held(monkeypatch):
    class Relayed(_Request):
        headers = {node_router.RELAY_HEADER: "1"}

    async def inner(request):
        await asyncio.sleep(0.05)
        raise HTTPException(503, "載せられません")
    monkeypatch.setattr(gateway, "_gateway_chat", inner)
    with pytest.raises(HTTPException) as failed:
        asyncio.run(gateway.gateway_chat(Relayed()))
    assert failed.value.status_code == 503


def test_reading_progress_comes_from_the_engine_comment():
    request, buffer = live_stats.begin(9931, kind="gateway", model="flash"), bytearray()
    try:
        live_stats.feed_sse(request, b": prefill 4096/288", buffer)
        assert live_stats.reading("flash") is None                      # 行の途中では読まない
        live_stats.feed_sse(request, b"68\n\n", buffer)
        assert live_stats.reading("flash") == (4096, 28868)
        assert live_stats.snapshot(9931)["prefill_total_tokens"] == 28868
        assert live_stats.reading("ほかのモデル") is None
        assert request.first_at is None                          # 注釈は最初の文字に数えない
    finally:
        live_stats.end(request)
    assert live_stats.reading("flash") is None


def test_a_busy_flash_is_not_shown_as_starting(monkeypatch):
    """1 件ずつ答えるエンジンは、読んでいる間 /health に答えない。ポートが開いていれば載っている。"""
    from app.models_mgmt import strata_gateway

    class Busy:
        def __init__(self, **kwargs): ...
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def get(self, url): raise httpx.ReadTimeout("busy")
    monkeypatch.setattr(httpx, "Client", Busy)
    assert strata_gateway._api_ready(9932, "flash") is True  # noqa: SLF001
    assert not strata_gateway._api_ready(9932)  # noqa: SLF001


def test_strata_rows_show_their_size(monkeypatch, tmp_path):
    from app.models_mgmt import provider_adapters, strata_catalog, strata_flash, strata_gateway

    monkeypatch.setattr(strata_flash, "folder", lambda model: tmp_path)
    (tmp_path / strata_flash.PACKS["iq2_xxs"][2][0].rsplit("/", 1)[-1]).write_bytes(b"x" * 10)
    family = next(f for f in strata_catalog.families() if any(q.download_gib for q in f.quantizations))
    quant = next(q for q in family.quantizations if q.download_gib)
    base = {"loaded": False, "port": 1, "base_url": "", "runtime_status": "", "context": "32k"}
    monkeypatch.setattr(strata_gateway, "list_instances", lambda: [
        {**base, "alias": "f", "family": strata_flash.FAMILY, "model": "iq2_xxs"},
        {**base, "alias": "q", "family": family.id, "model": quant.id}])
    async def provider(_):
        return {"provider": "strata", "managed": True}
    monkeypatch.setattr(provider_adapters, "_provider", provider)
    rows = asyncio.run(provider_adapters.list_models("strata"))
    assert [row["size_bytes"] for row in rows] == [10, int(quant.download_gib * 2**30)]
