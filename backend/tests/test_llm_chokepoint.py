"""LLM の出口が runtime_provider（post_json・check_destination）の 1 か所であること。

目的: Workflow のノード・RAG・クラウドの管理通信が、呼び出し元の名乗り（client）・機密の印・ローカル限定・
秘密のスコープの検査を同じ関所で受けること、守るデータの関門が残ること、旧来の応答の形・エラー文が保たれることを、
実際には外へ出ない偽の通信で確かめる。
根拠: 2026-11-29 利用者「色々ルートがあるとどうにも防げないので、ルートの最適化と統廃合、整理整頓が大事」
（AGENTS.md「道は関所に集める」。route_verify.KNOWN_GAPS の LLM 直叩き 10 件を解消）。"""
import asyncio

import httpx
import pytest

from app.models_mgmt import cloud, gateway, runtime_provider as rp
from app.security.offline import confidential_scope
from app.workflows import nodes, rag, rag_graph
from app.workflows.nodes import NodeError


class _Seen:
    def __init__(self):
        self.calls: list[dict] = []


def _fake_transport(monkeypatch, seen: _Seen, body=None, status=200):
    """httpx.AsyncClient を MockTransport へ差し替える（rp.httpx は nodes.httpx と同じモジュール）。"""
    original = httpx.AsyncClient
    payload = body if body is not None else {"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 3}}

    def handler(request: httpx.Request) -> httpx.Response:
        import json as _json
        seen.calls.append({"url": str(request.url), "headers": dict(request.headers),
                           "json": _json.loads(request.content or b"{}")})
        return httpx.Response(status, json=payload)

    def factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return original(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", factory)


def _forbid_network(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("外へ通信してはいけない")

    monkeypatch.setattr(httpx, "AsyncClient", boom)


@pytest.fixture(autouse=True)
def _no_gpu_profile(monkeypatch):
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile", lambda **kw: None)


# ---- 出口そのもの -----------------------------------------------------------------------------------
def test_post_json_names_the_caller_and_marks_confidential_for_the_gateway(monkeypatch):
    seen = _Seen()
    _fake_transport(monkeypatch, seen)
    request = rp.RuntimeChatRequest(base_url=f"http://127.0.0.1:8000{gateway.API_PATH}", model="m", messages=[],
                                    client="workflows", confidential=True)
    asyncio.run(rp.post_json(request, "/chat/completions", {"model": "m"}))
    headers = seen.calls[0]["headers"]
    assert headers[gateway.CLIENT_HEADER] == "workflows"
    assert headers[gateway.CONFIDENTIAL_HEADER] == "1"
    assert seen.calls[0]["url"].endswith(f"{gateway.API_PATH}/chat/completions")


def test_post_json_refuses_external_destination_for_confidential_and_in_secret_scope(monkeypatch):
    _forbid_network(monkeypatch)
    secret = rp.RuntimeChatRequest(base_url="https://api.example.com/v1", model="m", messages=[], confidential=True)
    with pytest.raises(rp.RuntimeProviderError):
        asyncio.run(rp.post_json(secret, "/chat/completions", {}))
    cloud_model = rp.RuntimeChatRequest(base_url="http://127.0.0.1:9/v1", model="cloud:x/y", messages=[], local_only=True)
    with pytest.raises(rp.RuntimeProviderError):
        asyncio.run(rp.post_json(cloud_model, "/chat/completions", {}))
    # 機密の印が無くても、秘密の会話のスコープの中では外部の宛先へ出ない
    plain_external = rp.RuntimeChatRequest(base_url="https://api.example.com/v1", model="m", messages=[])
    with confidential_scope():
        from app.security.offline import ExternalResearchBlocked

        with pytest.raises(ExternalResearchBlocked):
            asyncio.run(rp.post_json(plain_external, "/embeddings", {}))


def test_post_json_allows_loopback_even_in_secret_scope(monkeypatch):
    seen = _Seen()
    _fake_transport(monkeypatch, seen)
    request = rp.RuntimeChatRequest(base_url="http://127.0.0.1:9999/v1", model="m", messages=[])
    with confidential_scope():
        asyncio.run(rp.post_json(request, "/chat/completions", {"model": "m"}))
    assert len(seen.calls) == 1


# ---- Workflow のノード --------------------------------------------------------------------------------
def _spy_post_json(monkeypatch, response_json=None):
    recorded: list[tuple] = []

    async def fake(request, path, payload, *, timeout=None, base=None, normalize=False):
        recorded.append((request, path, payload, base))
        return httpx.Response(200, json=response_json or {"choices": [{"message": {"content": "ok"}}],
                                                          "usage": {"total_tokens": 3}})

    monkeypatch.setattr(rp, "post_json", fake)
    return recorded


def test_node_llm_goes_through_the_chokepoint_as_workflows(monkeypatch):
    recorded = _spy_post_json(monkeypatch)
    out = asyncio.run(nodes.node_llm({"base_url": "http://127.0.0.1:9999/v1", "model": "m", "prompt": "hi",
                                      "auto_load": False}, {}))
    assert out["content"] == "ok" and out["tokens"] == 3 and out["model"] == "m"
    request, path, payload, _ = recorded[0]
    assert (request.client, path, request.local_only, request.confidential) == ("workflows", "/chat/completions", False, False)
    assert payload["messages"][-1] == {"role": "user", "content": "hi"}


def test_node_llm_after_protected_data_stays_local_only_and_marks_the_request(monkeypatch):
    from app.knowledge import protection

    monkeypatch.setattr("app.knowledge.access_gate.is_local_endpoint", lambda base_url, model: base_url.startswith("http://127.0.0.1:9999"))
    recorded = _spy_post_json(monkeypatch)
    ctx = {"rag": {"output": {"protected": True}}}
    asyncio.run(nodes.node_llm({"base_url": "http://127.0.0.1:9999/v1", "model": "m", "prompt": "hi",
                                "auto_load": False}, ctx))
    request = recorded[0][0]
    assert request.local_only is True and request.confidential is True
    # 守るデータの関門（接続先がローカルでないと断る）は残っている。出口まで行かない
    recorded.clear()
    with pytest.raises(NodeError) as err:
        asyncio.run(nodes.node_llm({"base_url": "https://api.example.com/v1", "model": "m", "prompt": "hi",
                                    "auto_load": False}, ctx))
    assert err.value.code == "PROTECTED_LOCAL_ONLY" and recorded == []


def test_node_llm_external_url_is_stopped_in_secret_scope(monkeypatch):
    _forbid_network(monkeypatch)
    with confidential_scope():
        with pytest.raises(NodeError) as err:
            asyncio.run(nodes.node_llm({"base_url": "https://api.example.com/v1", "model": "m", "prompt": "hi",
                                        "auto_load": False}, {}))
    assert err.value.code == "EXTERNAL_BLOCKED" and err.value.retryable is False


def test_node_llm_http_error_text_is_kept(monkeypatch):
    seen = _Seen()
    _fake_transport(monkeypatch, seen, body={"error": "bad"}, status=500)
    with pytest.raises(NodeError, match=r"LLM エラー 500"):
        asyncio.run(nodes.node_llm({"base_url": "http://127.0.0.1:9999/v1", "model": "m", "prompt": "hi",
                                    "auto_load": False}, {}))


def test_ai_utility_embedding_and_agent_use_the_chokepoint(monkeypatch):
    recorded = _spy_post_json(monkeypatch, {"data": [{"embedding": [0.1, 0.2]}], "model": "e"})
    out = asyncio.run(nodes.node_ai_utility({"operation": "embedding", "base_url": "http://127.0.0.1:9999/v1",
                                             "model": "e", "input": '["a"]'}, {}))
    assert out["dim"] == 2
    request, path, _, _ = recorded[0]
    assert (request.client, path) == ("workflows", "/embeddings")
    # 守るデータのあとは外部の宛先を断る（関門が残る）
    from app.knowledge import protection

    monkeypatch.setattr("app.knowledge.access_gate.is_local_endpoint", lambda base_url, model: base_url.startswith("http://127.0.0.1:9999"))
    recorded.clear()
    with pytest.raises(NodeError) as err:
        asyncio.run(nodes.node_ai_utility({"operation": "embedding", "base_url": "https://api.example.com/v1",
                                           "model": "e", "input": '["a"]'}, {"x": {"output": {"protected": True}}}))
    assert err.value.code == "PROTECTED_LOCAL_ONLY" and recorded == []

    recorded = _spy_post_json(monkeypatch)
    out = asyncio.run(nodes._agent_llm("http://127.0.0.1:9999/v1", "m", "k", "", "go", {}, {}))
    assert out["content"] == "ok"
    assert recorded[0][0].client == "workflows" and recorded[0][1] == "/chat/completions"
    assert "tools" in recorded[0][2]


# ---- RAG ---------------------------------------------------------------------------------------------
def test_rag_llm_embed_and_graph_go_through_the_chokepoint(monkeypatch):
    recorded = _spy_post_json(monkeypatch, {"choices": [{"message": {"content": "{\"triples\": []}"}}],
                                            "data": [{"embedding": [1.0, 0.0]}]})
    monkeypatch.setattr("app.models_mgmt.llama.ensure_ready_by_base_url", lambda *a, **k: _none())
    assert asyncio.run(rag._llm_complete("p", "http://127.0.0.1:9999/v1", "m", "")) == "{\"triples\": []}"
    assert recorded[-1][0].client == gateway.ASSISTANT_CLIENT   # 従来どおりアシスタントを名乗る
    vectors = asyncio.run(rag.embed(["a"], "http://127.0.0.1:9999/v1", "e", ""))
    assert len(vectors) == 1 and recorded[-1][1] == "/embeddings"
    assert asyncio.run(rag_graph._extract("text", "http://127.0.0.1:9999/v1", "m", "")) == []
    assert recorded[-1][1] == "/chat/completions"


async def _none():
    return None


def test_rag_embed_still_refuses_external_urls_and_post_llm_turns_refusals_into_rag_errors(monkeypatch):
    _forbid_network(monkeypatch)
    with pytest.raises(rag.RagError):
        asyncio.run(rag.embed(["a"], "https://api.example.com/v1", "e", ""))
    with confidential_scope():
        with pytest.raises(rag.RagError):
            asyncio.run(rag.post_llm("https://api.example.com/v1", "m", "/chat/completions", {}))


# ---- クラウドの管理通信 ------------------------------------------------------------------------------------
def test_cloud_provider_calls_stop_in_secret_scope_before_sending(monkeypatch):
    _forbid_network(monkeypatch)
    monkeypatch.setattr(cloud, "_read", lambda: {"providers": {"openrouter": {"key": "enc"}}})
    monkeypatch.setattr("app.security.crypto.decrypt_text", lambda value: "sk-secret")
    with confidential_scope():
        with pytest.raises(cloud.CloudError) as err:
            asyncio.run(cloud.remote_models_report("openrouter"))
        assert err.value.status == 403
        with pytest.raises(cloud.CloudError) as err:
            asyncio.run(cloud.account("openrouter"))
        assert err.value.status == 403
        # 公開情報の補助取得は黙って諦める（画面を壊さない）
        assert asyncio.run(cloud._excluded_by_account({"a"})) is None
        assert asyncio.run(cloud._zdr_models()) == set()


# ---- 地図 -------------------------------------------------------------------------------------------------
def test_route_gaps_for_the_llm_paths_are_gone():
    from app import route_map, route_verify

    gone = [("backend/app/models_mgmt/cloud.py", "egress_outside_map"),
            ("backend/app/models_mgmt/runtime_provider.py", "egress_outside_map"),
            ("backend/app/workflows/rag_graph.py", "egress_outside_map")]
    gone += [(f"backend/app/workflows/nodes.py::{name}", "egress_call_unguarded")
             for name in ("node_llm", "call", "node_ai_utility", "_agent_llm")]
    gone += [(f"backend/app/workflows/rag.py::{name}", "egress_call_unguarded") for name in ("embed", "_rerank", "_llm_complete")]
    assert not [key for key in gone if key in route_verify.KNOWN_GAPS]
    ids = {route.id for route in route_map.ROUTES}
    assert {"llm-cloud-egress", "llm-provider-egress"} <= ids
