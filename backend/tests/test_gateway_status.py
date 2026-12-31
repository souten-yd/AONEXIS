"""目的: ゲートウェイが「いま前景（人のチャット・OpenCode など）で使われているか」を GET /v1/status で返すこと。
背景（X-LLM-Priority: background）の要求は前景に数えず、数は例外・ストリームの送り終わり・切断でも必ず戻ること。
根拠: 2026-11-30 Noesis が推論 PC の LLM が空いているときだけ Radiance を載せて 8 並列で分析を流すために必要な契約。
数が戻らないと「ずっと使用中」になり背景の分析が永久に止まる。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.responses import JSONResponse, StreamingResponse

from app.models_mgmt import gateway
from tests.conftest import CSRF_HEADERS, only_in


@pytest.fixture(autouse=True)
def _reset_usage():
    gateway._usage.update(foreground=0, background=0, last_foreground_at=None)  # noqa: SLF001
    yield
    gateway._usage.update(foreground=0, background=0, last_foreground_at=None)  # noqa: SLF001


def _request(priority: str | None = None):
    async def body():
        return {}

    async def disconnected():
        return False

    return SimpleNamespace(headers={gateway.PRIORITY_HEADER: priority} if priority else {}, json=body, is_disconnected=disconnected)


def _patch(monkeypatch, inner):
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(gateway, "_gateway_chat", inner)


def test_foreground_and_background_are_counted_separately(monkeypatch):
    seen = {}

    async def inner(request):
        seen[request.headers.get(gateway.PRIORITY_HEADER)] = dict(gateway._usage)  # noqa: SLF001
        return JSONResponse({"ok": True})

    _patch(monkeypatch, inner)
    asyncio.run(gateway.gateway_chat(_request()))
    asyncio.run(gateway.gateway_chat(_request("Background")))
    assert seen[None]["foreground"] == 1 and seen[None]["background"] == 0
    assert seen["Background"]["foreground"] == 0 and seen["Background"]["background"] == 1
    assert gateway._usage["foreground"] == 0 and gateway._usage["background"] == 0  # noqa: SLF001
    assert gateway._usage["last_foreground_at"] is not None  # noqa: SLF001


def test_background_never_touches_foreground_time(monkeypatch):
    async def inner(request):
        return JSONResponse({})

    _patch(monkeypatch, inner)
    asyncio.run(gateway.gateway_chat(_request("background")))
    assert gateway._usage["last_foreground_at"] is None  # noqa: SLF001


def test_foreground_time_updates_at_start_and_end(monkeypatch):
    times = iter([100.0, 200.0])
    only_in(monkeypatch, gateway, "time", time=lambda: next(times))
    started = {}

    async def inner(request):
        started["at"] = gateway._usage["last_foreground_at"]  # noqa: SLF001
        return JSONResponse({})

    _patch(monkeypatch, inner)
    asyncio.run(gateway.gateway_chat(_request()))
    assert started["at"] == 100.0 and gateway._usage["last_foreground_at"] == 200.0  # noqa: SLF001


def test_count_returns_when_the_request_raises(monkeypatch):
    async def inner(request):
        raise RuntimeError("boom")

    _patch(monkeypatch, inner)
    for priority in (None, "background"):
        with pytest.raises(RuntimeError):
            asyncio.run(gateway.gateway_chat(_request(priority)))
    assert gateway._usage["foreground"] == 0 and gateway._usage["background"] == 0  # noqa: SLF001


def _stream_inner(chunks=3):
    async def inner(request):
        async def body():
            for i in range(chunks):
                yield b"x"
        return StreamingResponse(body(), background=None)
    return inner


def test_stream_is_counted_until_the_last_chunk(monkeypatch):
    _patch(monkeypatch, _stream_inner())

    async def scenario():
        response = await gateway.gateway_chat(_request())
        during = gateway._usage["foreground"]  # noqa: SLF001
        chunks = [c async for c in response.body_iterator]
        return during, chunks, gateway._usage["foreground"]  # noqa: SLF001

    during, chunks, after = asyncio.run(scenario())
    assert during == 1 and len(chunks) == 3 and after == 0


def test_stream_count_returns_when_the_client_disconnects_before_reading(monkeypatch):
    _patch(monkeypatch, _stream_inner())

    async def scenario():
        response = await gateway.gateway_chat(_request("background"))
        during = gateway._usage["background"]  # noqa: SLF001
        await response.background()      # 本文が流れず、応答の終わりの後片付けだけが走る
        return during, gateway._usage["background"]  # noqa: SLF001

    assert asyncio.run(scenario()) == (1, 0)


def test_stream_count_returns_when_the_body_stops_midway(monkeypatch):
    async def inner(request):
        async def body():
            yield b"x"
            raise ConnectionError("cut")
        return StreamingResponse(body())

    _patch(monkeypatch, inner)

    async def scenario():
        response = await gateway.gateway_chat(_request())
        with pytest.raises(ConnectionError):
            async for _ in response.body_iterator:
                pass
        return gateway._usage["foreground"]  # noqa: SLF001

    assert asyncio.run(scenario()) == 0


def test_status_requires_the_gateway_key(admin_client):
    admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS)
    assert admin_client.get("/api/v1/llm/v1/status").status_code == 401
    assert admin_client.get("/api/v1/llm/v1/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_reports_counts_loaded_and_now(admin_client, monkeypatch):
    from app.models_mgmt import llama

    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    monkeypatch.setattr(llama, "list_instances", lambda: [
        {"alias": "a", "role": "llm", "port": 8090, "runtime": "llama.cpp", "loaded": True},
        {"alias": "b", "role": "llm", "port": 8091, "runtime": "llama.cpp"},
    ])
    gateway._usage.update(foreground=2, background=1, last_foreground_at=123.5)  # noqa: SLF001
    body = admin_client.get("/api/v1/llm/v1/status", headers={"Authorization": f"Bearer {key}"}).json()
    assert body["active_requests"] == 2 and body["background_requests"] == 1
    assert body["last_foreground_at"] == 123.5 and body["loaded"] == ["a"] and body["now"] > 0


def test_status_is_relayed_when_an_upstream_gateway_is_configured(admin_client, monkeypatch):
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    calls = []

    async def relay(request, upstream, method, path, body=b""):
        calls.append((upstream, method, path))
        return JSONResponse({"active_requests": 9})

    monkeypatch.setattr(gateway, "upstream_base", lambda: "http://up.invalid/v1")
    monkeypatch.setattr(gateway, "_relay_to_upstream", relay)
    body = admin_client.get("/api/v1/llm/v1/status", headers={"Authorization": f"Bearer {key}"}).json()
    assert body == {"active_requests": 9} and calls == [("http://up.invalid/v1", "GET", "/status")]
