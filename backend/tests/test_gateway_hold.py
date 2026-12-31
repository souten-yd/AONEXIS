"""目的: 答えの頭が遅いモデルでも、要求が切れて送り直しが積み重ならないこと。
評価: 遅い相手・切断・待った後の失敗・モデルの途中終了を、偽の転送で 1 件ずつ確かめる。
対象: file:backend/app/models_mgmt/gateway.py, live_stats.py, strata_gateway.py, provider_adapters.py
根拠: 2026-12-31 Mistral 5 Flash が長い入力を 10 分読む間に OpenCode が 300 秒で打ち切って送り直し、列が詰まった。
画面は「起動中」のまま、止めると 500 になった。"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

from app.models_mgmt import gateway, live_stats


class _Request:
    def __init__(self, stream=True, leave_after=None):
        self.headers, self._stream, self._leave, self._asked = {}, stream, leave_after, 0

    async def json(self):
        return {"model": "m", "stream": self._stream}

    async def is_disconnected(self):
        self._asked += 1
        return self._leave is not None and self._asked >= self._leave


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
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


def test_a_request_whose_client_left_is_cancelled(monkeypatch):
    monkeypatch.setattr(gateway, "HOLD_AFTER_SEC", 30.0)
    ended = []

    async def inner(request):
        try:
            await asyncio.sleep(60)
        finally:
            ended.append(1)

    monkeypatch.setattr(gateway, "_gateway_chat", inner)
    for stream in (True, False):
        with pytest.raises(HTTPException) as left:
            asyncio.run(gateway.gateway_chat(_Request(stream, leave_after=1)))
        assert left.value.status_code == 499
    assert ended == [1, 1]


def test_reading_progress_comes_from_the_engine_comment():
    request, buffer = live_stats.begin(9931), bytearray()
    try:
        live_stats.feed_sse(request, b": prefill 4096/288", buffer)
        assert live_stats.reading() is None                      # 行の途中では読まない
        live_stats.feed_sse(request, b"68\n\n", buffer)
        assert live_stats.reading() == (4096, 28868)
        assert live_stats.snapshot(9931)["prefill_total_tokens"] == 28868
        assert request.first_at is None                          # 注釈は最初の文字に数えない
    finally:
        live_stats.end(request)
    assert live_stats.reading() is None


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
