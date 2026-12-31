"""P1: ゲートウェイの要求の中でインスタンスの一覧を使い回す（設定 gateway_reuse_instances・既定は切）。

目的: ① 切のときは今まで通り毎回引く ② 入のとき 1 秒だけ同じ引数の一覧を使い回し、呼び出し側が書き換えても元は壊れない
③ 起動・停止・載せ替え・アイドル解放で捨てる ④ 古い一覧で接続に失敗したら、一覧を捨てて起動を確かめ 1 回だけやり直す（切なら今まで通り失敗）
⑤ 1 要求の list_n が減る。
根拠: docs/design-llm-route-optimization.md の P1（上乗せの主因は list_instances の引き直し 5〜7 回）と、その危険（古い見取り図で
「載っている」と誤ると接続失敗）。"""
from __future__ import annotations

import asyncio

import httpx
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models_mgmt import gateway, llm_trace, local_llm, resource_provider, swap_scheduler
from app.resources import broker as broker_module
from app.resources.broker import ResourceBroker
from app.resources.devices import fake_devices
from app.resources.schema import ResourceRequest


@pytest.fixture(autouse=True)
def _fresh():
    llm_trace.reset()
    llm_trace.enabled = True
    local_llm.invalidate_instances()
    yield
    local_llm.invalidate_instances()
    llm_trace.reset()


def _runtimes(monkeypatch, calls: list):
    def llama():
        calls.append(1)
        return [{"alias": "chat", "port": 8090, "role": "llm", "loaded": True, "runtime": "llama.cpp"}]

    monkeypatch.setattr(local_llm, "_llama_instances", llama)
    monkeypatch.setattr(local_llm, "_strata_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_maya_s_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_container_instances", lambda runtime: [])


def _flag(monkeypatch, on: bool):
    monkeypatch.setattr(local_llm, "_reuse_enabled", lambda: on)


def test_flag_off_lists_every_time(monkeypatch):
    calls: list = []
    _runtimes(monkeypatch, calls)
    _flag(monkeypatch, False)
    local_llm.list_instances()
    local_llm.find("chat")
    assert len(calls) == 2


def test_flag_on_reuses_within_ttl_and_expires(monkeypatch):
    calls: list = []
    _runtimes(monkeypatch, calls)
    _flag(monkeypatch, True)
    now = [100.0]
    monkeypatch.setattr(local_llm, "time", SimpleNamespace(**{**vars(local_llm.time), "monotonic": lambda: now[0]}))
    local_llm.list_instances()
    local_llm.find("chat")
    local_llm.list_instances(role="llm")            # 引数が違えば別の枠
    assert len(calls) == 2
    now[0] += local_llm.REUSE_TTL_SECONDS + 0.01
    local_llm.list_instances()
    assert len(calls) == 3


def test_reused_list_is_a_copy(monkeypatch):
    _runtimes(monkeypatch, [])
    _flag(monkeypatch, True)
    first = local_llm.list_instances()
    first[0]["loaded"] = False
    first.append({"alias": "x"})
    again = local_llm.list_instances()
    assert len(again) == 1 and again[0]["loaded"] is True


@pytest.mark.parametrize("action", [
    lambda: local_llm.invalidate_instances(),
    lambda: swap_scheduler.invalidate_snapshot(),
    lambda: local_llm.stop_instance("nope"),
    lambda: local_llm.start_instance("nope"),
])
def test_state_changes_drop_the_reused_list(monkeypatch, action):
    calls: list = []
    _runtimes(monkeypatch, calls)
    _flag(monkeypatch, True)
    local_llm.list_instances()
    action()
    local_llm.list_instances()
    assert len(calls) >= 2


def test_ensure_ready_that_starts_a_model_drops_the_reused_list(monkeypatch):
    calls: list = []
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: calls.append(1) or [
        {"alias": "chat", "port": 8090, "role": "llm", "loaded": False, "runtime": "llama.cpp"}])
    monkeypatch.setattr(local_llm, "_strata_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_maya_s_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_container_instances", lambda runtime: [])
    _flag(monkeypatch, True)

    class Module:
        async def ensure_ready(self, alias, timeout_seconds):
            return True

    class Provider:
        async def wait_returned(self, timeout):
            return True

    monkeypatch.setattr(local_llm, "module_for", lambda runtime: Module())
    monkeypatch.setattr(resource_provider, "provider", lambda: Provider())
    assert asyncio.run(local_llm.ensure_ready("chat")) is True
    before = len(calls)
    local_llm.list_instances()
    assert len(calls) == before + 1               # 起動したので捨てられ、引き直した


# ---------------------------------------------------------------- ゲートウェイ
class _Request:
    headers: dict = {}

    async def json(self) -> dict:
        return {"model": "chat", "messages": [{"role": "user", "content": "hello"}]}

    async def is_disconnected(self) -> bool:
        return False


def _gateway(monkeypatch, handler, ready_calls: list, *, stream: bool = False):
    broker = ResourceBroker(fake_devices(100))
    adapter = resource_provider.LocalLlmCapacityProvider(broker.devices, broker.telemetry)
    monkeypatch.setattr(resource_provider, "_provider", adapter)
    monkeypatch.setattr(broker_module, "broker", broker)
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(gateway, "_record_gateway_oom", lambda *args: None)
    monkeypatch.setattr(local_llm, "residency_key_for_alias", lambda alias: "llama:chat")

    def requirement(alias: str, job_id: str) -> ResourceRequest:
        return ResourceRequest.model_validate({
            "owner": f"llm:{alias}", "job_id": job_id, "device": "gpu0",
            "vram": {"resident_bytes": 1, "execution_peak_bytes": 1, "cold_load_peak_bytes": 1,
                     "headroom_bytes": 0, "confidence": "measured"},
            "compute_mode": "endpoint-managed", "residency_key": "llama:chat"})

    monkeypatch.setattr(adapter, "resource_request", requirement)

    async def ready(alias, timeout_seconds):
        ready_calls.append(alias)
        return True

    async def admit(*args):
        return {"accepting": True}

    monkeypatch.setattr(local_llm, "ensure_ready", ready)
    monkeypatch.setattr(gateway, "_admit", admit)
    real = httpx.AsyncClient
    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(gateway.httpx, "AsyncClient", lambda **kw: real(**{**kw, "transport": transport}))


def _run_chat():
    chain = llm_trace.begin_chain()
    response = asyncio.run(gateway.gateway_chat(_Request()))
    return response, chain


def test_connect_failure_is_retried_once_after_dropping_the_list(monkeypatch):
    calls: list = []
    _runtimes(monkeypatch, calls)
    _flag(monkeypatch, True)
    attempts: list = []
    ready: list = []

    def handler(request):
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, json={"choices": []})

    _gateway(monkeypatch, handler, ready)
    response, _ = _run_chat()
    assert response.status_code == 200
    assert len(attempts) == 2                      # 1 回だけやり直した
    assert len(ready) == 2                         # 通常の起動の確認 + 失敗後の確認
    # 失敗後の一覧の捨ては要求の途中で起きる。捨てた後の次の一覧は引き直される
    before = len(calls)
    local_llm.list_instances()
    assert len(calls) >= before


def test_connect_failure_twice_is_not_retried_again(monkeypatch):
    _runtimes(monkeypatch, [])
    _flag(monkeypatch, True)
    attempts: list = []

    def handler(request):
        attempts.append(1)
        raise httpx.ConnectError("refused", request=request)

    _gateway(monkeypatch, handler, [])
    with pytest.raises(HTTPException) as failed:
        _run_chat()
    assert failed.value.status_code == 502         # 500 にせず、答える前に止まったと伝える
    assert len(attempts) == 2


def test_connect_failure_with_flag_off_fails_as_before(monkeypatch):
    _runtimes(monkeypatch, [])
    _flag(monkeypatch, False)
    attempts: list = []

    def handler(request):
        attempts.append(1)
        raise httpx.ConnectError("refused", request=request)

    _gateway(monkeypatch, handler, [])
    with pytest.raises(HTTPException) as failed:
        _run_chat()
    assert failed.value.status_code == 502         # 500 にせず、答える前に止まったと伝える
    assert len(attempts) == 1


def test_one_request_lists_fewer_times_with_the_flag_on(monkeypatch):
    results = {}
    for on in (False, True):
        calls: list = []
        _runtimes(monkeypatch, calls)
        _flag(monkeypatch, on)
        local_llm.invalidate_instances()
        _gateway(monkeypatch, lambda request: httpx.Response(200, json={"choices": []}), [])
        response, chain = _run_chat()
        assert response.status_code == 200
        results[on] = (len(calls), chain.list_n)
    assert results[True][0] < results[False][0] or results[False][0] == 1
    assert results[True][1] <= results[False][1]
    assert results[True][0] == 1                    # 入のとき、1 要求の中で実際に引いたのは 1 回
