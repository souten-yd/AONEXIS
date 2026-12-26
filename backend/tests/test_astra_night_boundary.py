import asyncio
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request
from fastapi import HTTPException

from app.addons import health, night_judge
from app.addons.schema import AddonHealthReport
from app.alerts import events
from app.models_mgmt import cloud, gateway
from app.security import crypto
from app.news import hub_main

HELD = "SYNTHETIC-PRIVATE-BOOK-ALPHA"
ERROR = "SYNTHETIC-PRIVATE-USER-BETA"
MODEL = "cloud:openai/fixture"


def cloud_state(allowed):
    return {"egress": {"alerts": allowed, "api": False},
            "providers": {"openai": {"enabled": True, "key": "synthetic-encrypted-key", "models": ["fixture"]}}}


@pytest.mark.parametrize("allowed", [False, True])
def test_health_message_only_local_when_no_proven_external_schema(monkeypatch, allowed):
    health.reset_for_tests()
    clock = [1000.0]
    monkeypatch.setattr(health, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(events, "notify_event", lambda *args, **kwargs: {"users": 0, "resting": [7]})
    monkeypatch.setattr(cloud, "_read", lambda: cloud_state(allowed))
    current = {"id": "fixture-addon", "name": "Fixture", "contributions": {}}
    health._watch(current, AddonHealthReport(status="healthy", contract_version="2.0", message=HELD))
    clock[0] += 18
    health._watch(current, AddonHealthReport(status="degraded", contract_version="2.0", reason_code="service_not_running", message=ERROR))
    row = health._trouble["fixture-addon"]
    calls = []
    async def fake_complete(model, text, seconds):
        calls.append((model, text, seconds))
        return '{"decision":"wait","reason":"fixture"}'
    monkeypatch.setattr(night_judge, "_complete", fake_complete)
    assert asyncio.run(night_judge.ask(row, clock[0]+200, 480)).wake is False
    assert len(calls) == 1
    assert calls[0][0] == "auto"
    assert HELD in calls[0][1] and ERROR in calls[0][1]  # local path retains useful diagnostics
    health.reset_for_tests()


@pytest.mark.parametrize("remote", [False, True])
def test_gateway_header_cannot_use_alerts_permission_for_arbitrary_payload(monkeypatch, remote):
    monkeypatch.setattr(cloud, "_read", lambda: cloud_state(True))
    monkeypatch.setattr(crypto, "decrypt_text", lambda _: "synthetic-provider-key")
    monkeypatch.setattr(hub_main, "link_of_key", lambda key: None)
    monkeypatch.setattr(gateway, "get_api_key", lambda *a, **kw: "synthetic-gateway-key")
    async def guard(*args):
        pass   # no real protected data access
    monkeypatch.setattr(gateway.content_guard, "refuse_protected_content", guard)
    monkeypatch.setattr(cloud, "begin_call", lambda *args: None)
    monkeypatch.setattr(cloud, "record_usage", lambda *args, **kw: None)
    sent = []
    original_client = httpx.AsyncClient
    def fake_client(**kwargs):
        def respond(req):
            sent.append((str(req.url), req.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": "fixture"}}]})
        return original_client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(gateway.httpx, "AsyncClient", fake_client)
    request = Request({"type": "http", "method": "POST", "scheme": "http", "path": "/v1/chat/completions",
                       "headers": [(b"x-control-deck-client", b"alerts"),(b"authorization", b"Bearer synthetic-gateway-key")],
                       "client": ("192.0.2.1" if remote else "127.0.0.1", 123),
                       "server": ("127.0.0.1", 8765), "query_string": b""})
    gateway._authorize(request)
    payload = {"model": MODEL, "messages": [{"role":"user", "content": ERROR}]}
    assert cloud.models_for("api") == [] and cloud.models_for("alerts")[0]["id"] == MODEL
    with pytest.raises(HTTPException) as exc:
        asyncio.run(gateway._cloud_chat(request, payload))
    assert exc.value.status_code == 403
    assert not sent


@pytest.mark.parametrize("caller", ["api", "assistant", "workflows", "news", "opencode"])
def test_existing_cloud_caller_permission_is_unchanged(monkeypatch, caller):
    state = cloud_state(False)
    state["egress"][caller] = True
    monkeypatch.setattr(cloud, "_read", lambda: state)
    monkeypatch.setattr(crypto, "decrypt_text", lambda _: "synthetic-provider-key")
    async def guard(*args):
        pass
    monkeypatch.setattr(gateway.content_guard, "refuse_protected_content", guard)
    monkeypatch.setattr(cloud, "begin_call", lambda *args: None)
    monkeypatch.setattr(cloud, "record_usage", lambda *args, **kw: None)
    sent = []
    original_client = httpx.AsyncClient
    def fake_client(**kwargs):
        def respond(req):
            sent.append(req.content)
            return httpx.Response(200, json={"choices": [{"message": {"content": "fixture"}}]})
        return original_client(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(gateway.httpx, "AsyncClient", fake_client)
    request = Request({"type": "http", "method": "POST", "scheme": "http", "path": "/v1/chat/completions",
                       "headers": [(b"x-control-deck-client", caller.encode())],
                       "client": ("127.0.0.1", 123), "server": ("127.0.0.1", 8765), "query_string": b""})
    payload = {"model": MODEL, "messages": [{"role":"user", "content": "fixture-public"}]}
    result = asyncio.run(gateway._cloud_chat(request, payload))
    assert result.status_code == 200 and len(sent) == 1
    state["egress"][caller] = False
    with pytest.raises(HTTPException) as exc:
        asyncio.run(gateway._cloud_chat(request, payload))
    assert exc.value.status_code == 403 and len(sent) == 1


def test_local_runtime_request_still_confidential_and_has_no_tools(monkeypatch):
    from app.models_mgmt import llama, runtime_policy, runtime_provider

    async def ready(base):
        pass
    monkeypatch.setattr(llama, "ensure_ready_by_base_url", ready)
    monkeypatch.setattr(runtime_policy, "ensure_gpu_profile", lambda **kw: None)
    monkeypatch.setattr(gateway, "base_url", lambda: "http://127.0.0.1:8765/api/v1/llm/v1")
    calls = []
    async def complete(req):
        calls.append(req)
        return '{"decision":"wait","reason":"fixture"}'
    monkeypatch.setattr(runtime_provider, "provider_for_request", lambda request: SimpleNamespace(complete=complete))
    answer = asyncio.run(night_judge._complete("auto", HELD, 240))
    assert night_judge.parse(answer)[0] is False and len(calls) == 1
    req = calls[0]
    assert req.local_only is True and req.client == "alerts" and req.tools is None
    assert req.messages[1]["content"] == HELD and req.model == "auto"
