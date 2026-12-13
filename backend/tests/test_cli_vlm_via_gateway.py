"""目的: CLI など、サーバーの外（このプロセスの broker に GPU の機器が無い）から手元の LLM・VLM を呼ぶと、GPU の割り当てで必ず断られていた
  不具合の再発を防ぐ。(1) 機器が空なら同じ要求をサーバーの AI ゲートウェイ（loopback）へ HTTP で回す（画像・文章とも）
  (2) 行き先の保証は落ちない: 送る前に require_local_target を通り、local_only の要求は機密の印つきで loopback のゲートウェイへだけ出る
  (3) サーバーが無ければ「機器が登録されていません」と断る（「他の処理が GPU を使っています」と言わない）
  (4) サーバーの中（機器あり）は今までどおり自分の借り受けを通る。
根拠: 2026-12-14 の調査。ocw push --ocr の OCR が INSUFFICIENT_CAPACITY で断られた（機器 0 個で _physically_possible が常に偽）。
対象: feature:llm-gateway, route:llm-addon-ai, file:backend/app/addon_runtime/ai.py, file:backend/app/models_mgmt/gateway.py
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from app.addon_runtime import ai
from app.models_mgmt.ai_gateway import AITargetUnavailable
from app.models_mgmt.runtime_provider import RuntimeChatRequest


class _Target:
    base_url, model, gateway_managed = "http://127.0.0.1:8100/v1", "radiance-x", True


def _request(local_only=True, image=False):
    content = [{"type": "text", "text": "t"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}] if image else "t"
    return RuntimeChatRequest(base_url=_Target.base_url, model="radiance-x", messages=[{"role": "user", "content": content}],
                              local_only=local_only)


@pytest.fixture()
def outside(monkeypatch):
    monkeypatch.setattr(ai, "_is_outside_server", lambda: True)
    monkeypatch.setattr("app.models_mgmt.gateway.base_url", lambda: "http://127.0.0.1:8765/api/v1/llm/v1")
    checked: list = []
    monkeypatch.setattr(ai, "require_local_target", lambda t: checked.append(t))
    return checked


def test_empty_broker_routes_through_server_gateway(monkeypatch, outside):
    sent: list = []

    class Fake:
        async def complete(self, req):
            sent.append(req)
            return "ok"

    real = ai.provider_for_base_url
    monkeypatch.setattr(ai, "provider_for_base_url", lambda url: Fake() if "8765" in url else real(url))
    for image in (True, False):
        content, _ = asyncio.run(ai._complete_with_host_admission(_Target(), _request(image=image), object()))
        assert content == "ok"
    assert len(outside) == 2 and all(t.model == "radiance-x" for t in outside)         # 送る前に手元の検査
    assert all(r.base_url == "http://127.0.0.1:8765/api/v1/llm/v1" and r.local_only and not r.pre_admitted for r in sent)
    assert isinstance(sent[0].messages[0]["content"], list)                              # 画像もそのまま渡る


def test_local_only_request_carries_confidential_mark_to_gateway():
    from app.models_mgmt import runtime_provider as rp

    request = _request()
    request.base_url = "http://127.0.0.1:8765/api/v1/llm/v1"
    headers = rp._request_headers(request)
    assert headers.get("x-control-deck-confidential") == "1"
    assert "Bearer " in headers["Authorization"]
    rp.check_destination(request)                                                         # loopback のゲートウェイなら通る
    request.base_url = "http://203.0.113.5:8765/api/v1/llm/v1"
    with pytest.raises(rp.RuntimeProviderError):
        rp.check_destination(request)                                                     # 手元でない宛先は送らない


def test_non_local_target_is_not_sent(monkeypatch, outside):
    def refuse(target):
        raise AITargetUnavailable("local-only model is not Host managed")
    monkeypatch.setattr(ai, "require_local_target", refuse)

    class Never:
        async def complete(self, req):
            pytest.fail("手元でない target をゲートウェイへ送ってはいけない")
    monkeypatch.setattr(ai, "provider_for_base_url", lambda url: Never())
    with pytest.raises(AITargetUnavailable):
        asyncio.run(ai._complete_with_host_admission(_Target(), _request(), object()))


def test_server_missing_message(monkeypatch, outside):
    class Down:
        async def complete(self, req):
            raise httpx.ConnectError("refused")
    real = ai.provider_for_base_url
    monkeypatch.setattr(ai, "provider_for_base_url", lambda url: Down() if "8765" in url else real(url))
    with pytest.raises(AITargetUnavailable) as caught:
        asyncio.run(ai._complete_with_host_admission(_Target(), _request(), object()))
    assert "機器が登録されていません" in str(caught.value) and "他の処理" not in str(caught.value)


def test_inside_server_keeps_own_admission(monkeypatch):
    monkeypatch.setattr(ai, "_is_outside_server", lambda: False)
    called = []

    async def lease(alias, request):
        called.append(alias)
        raise RuntimeError("stop here")
    monkeypatch.setattr("app.models_mgmt.gateway._acquire_gateway_lease", lease)
    monkeypatch.setattr(ai.llm_admission, "enabled", lambda: False)
    with pytest.raises(RuntimeError, match="stop here"):
        asyncio.run(ai._complete_with_host_admission(_Target(), _request(), object()))
    assert called == ["radiance-x"]


def test_admission_message_when_no_devices(monkeypatch):
    from app.models_mgmt import gateway
    from app.resources.broker import broker

    monkeypatch.setattr(broker.devices, "list", lambda: [])
    requirement = SimpleNamespace(vram=SimpleNamespace(floor_bytes=49 * 1024**3), device="gpu0")
    status = SimpleNamespace(state=SimpleNamespace(value="rejected"), reason=SimpleNamespace(value="insufficient_capacity"))
    text = gateway._admission_failure_detail("radiance-x", requirement, status)
    assert "機器が登録されていません" in text and "他の処理が GPU を使っています" not in text
