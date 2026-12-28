"""この機械にモデルが無くても、手元のノード（別の機械・別口の推論サーバー）のモデルで会話できること。

目的:
(1) 会話のモデルの一覧に、手元のノードだけが持つモデルと「自動」が並ぶこと（名前は配布元と -GGUF を除いた短い形）
(2) 「自動」は、この機械に使えるモデルが無いときだけ手元のノードのモデルになること（あるときは今までどおり）
(3) 手元でないノード・外れているノードのモデルは、一覧にも「自動」にも出さないこと（外へ黙って送らない）
(4) ゲートウェイへ「自動」で送った要求が、そのノードまで届くこと
根拠: 2026-12-20 Mac mini への移行。LLM（Splash）を home_lan のノードとして登録した Mac で、AI アシスタントの一覧が空になり、
「自動」で送ると 404「転送先のモデルが登録されていません」になっていた。
対象: feature:ai-gateway, api:GET /api/v1/workflows/model-choices, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/providers.py
評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。この機械の登録は空に差し替える。
"""
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException

from app.models_mgmt import gateway, local_llm, nodes
from app.security import caller_tier
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import _register, mocks  # noqa: F401 - fixture


@pytest.fixture(autouse=True)
def no_local_models(monkeypatch):
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])


def _choices(secret=False):
    from app.workflows.router import build_model_choices

    body = asyncio.run(build_model_choices(secret))
    return {m["id"]: m for g in body["groups"] if g["id"] == "local" for m in g["models"]}


def test_hand_node_model_is_listed_and_becomes_auto(mocks):
    _register(mocks(), "splash")
    listed = _choices()
    assert list(listed) == ["auto", "mock-m"]
    assert "mock-m" in listed["auto"]["hint"]
    assert gateway.settle_auto("auto") == gateway.settle_auto("") == gateway.settle_auto(gateway.RETIRED_DEFAULT_MODEL) == "mock-m"      # 古い既定の名前も「自動」と同じ
    assert gateway.resolve_internal_target(gateway.base_url(), "auto") == (gateway.base_url(), "mock-m")
    # 秘密の会話でも、手元のノードなので使える
    assert caller_tier.tier_of_target(gateway.base_url(), "auto") == caller_tier.LOCAL
    assert list(_choices(secret=True)) == ["auto", "mock-m"]


def test_auto_is_unchanged_when_this_machine_has_a_model(mocks, monkeypatch):
    _register(mocks(), "splash")
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: {"alias": "here", "port": 1})
    assert gateway.settle_auto("auto") == "auto"
    assert gateway.settle_auto("named") == "named"


def test_untrusted_or_down_node_is_never_chosen(mocks, monkeypatch):
    node = _register(mocks(), "splash")
    monkeypatch.setattr(nodes, "is_hand", lambda n: False)
    assert nodes.hand_models() == [] and _choices() == {}
    assert gateway.settle_auto("auto") == "auto"
    with pytest.raises(HTTPException) as exc:
        gateway.resolve_internal_target(gateway.base_url(), "auto")
    assert exc.value.status_code == 404
    monkeypatch.undo()
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    nodes.report_busy(node, "gaming")
    assert nodes.hand_models() == []


def test_gateway_auto_request_reaches_the_node(admin_client, mocks):
    mock = mocks()
    _register(mock, "splash")
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    auth = {"Authorization": f"Bearer {key}"}
    listed = admin_client.get("/api/v1/llm/v1/models", headers=auth)
    assert [m["id"] for m in listed.json()["data"]][:2] == ["auto", "mock-m"]
    before = mock.hits
    reply = admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth,
                              json={"model": "auto", "messages": [{"role": "user", "content": "こんにちは"}]})
    assert reply.status_code == 200 and mock.hits == before + 1


def test_names_are_short(monkeypatch):
    from app.workflows.router import _model_labels

    monkeypatch.setattr(nodes, "hand_models", lambda **_: ["unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL"])
    assert _model_labels()["unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL"] == "Qwen4-35B-A3B UD-Q4_K_XL"
