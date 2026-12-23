"""目的: 停止中の管理下の runtime（Strata・Maya・Radiance）を、ワークフローの LLM・AI 補助ノードが起動してから呼び、外部の endpoint には手を出さないこと。
評価: AI ユーティリティ・LLM ノードは止まった runtime を起動してから呼ぶ（Strata は local LLM 経由）。撤去した Ollama の宛先（127.0.0.1:11434）は管理外として素通しする。起動失敗は起動エラーとして出す。外部 endpoint は起動もロードもしない。
対象: feature:models, feature:workflows, file:backend/app/workflows/nodes.py
根拠: 以前の ensure_chat_model_ready は llama.cpp 専用で、Strata などの管理ポートは「管理外」として素通しされ、停止中なら接続失敗だった（段 1・R4）。
"""
import asyncio

import pytest

from app.models_mgmt import runtime_lifecycle
from app.workflows import nodes


def test_removed_ollama_endpoint_is_passed_through_as_external(monkeypatch):
    """目的: 撤去した Ollama の宛先（127.0.0.1:11434）を、起動もロードもせず素通しすること（古いワークフローが残っていても落とさない）。
    根拠: Ollama のランタイムを撤去した（2026-12-19）。以前はこの宛先へモデルのロードを要求していた。"""
    async def llama_ready(base_url: str, *, timeout_seconds: int = 240) -> bool:
        return True

    monkeypatch.setattr(runtime_lifecycle.local_llm, "instance_for_port", lambda port: None)
    monkeypatch.setattr(runtime_lifecycle.local_llm, "ensure_ready_by_base_url", llama_ready)
    result = asyncio.run(runtime_lifecycle.ensure_chat_model_ready("http://localhost:11434/v1", "local-model", timeout_seconds=90))
    assert result == {"managed": False, "runtime": "external", "ready": True}


def test_external_endpoint_is_not_started_or_loaded(monkeypatch):
    async def llama_ready(base_url: str, *, timeout_seconds: int = 240) -> bool:
        return True

    monkeypatch.setattr(runtime_lifecycle.local_llm, "instance_for_port", lambda port: None)
    monkeypatch.setattr(runtime_lifecycle.local_llm, "ensure_ready_by_base_url", llama_ready)

    result = asyncio.run(runtime_lifecycle.ensure_chat_model_ready("https://llm.example/v1", "remote"))
    assert result["managed"] is False


def test_llm_node_reports_managed_runtime_start_failure(monkeypatch):
    async def fail(*args, **kwargs):
        raise runtime_lifecycle.RuntimeStartupError("モデルロード失敗")

    monkeypatch.setattr(runtime_lifecycle, "ensure_chat_model_ready", fail)
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile", lambda **kwargs: None)

    with pytest.raises(nodes.NodeError, match="LLM準備失敗: モデルロード失敗"):
        asyncio.run(nodes.node_llm({"base_url": "http://127.0.0.1:8123/v1", "model": "local", "prompt": "hello"}, {}))


# （上のファイルの目的を参照）停止中の Strata・Maya・Radiance を、ワークフローの LLM・AI 補助ノードが起動して答えられること。
# 根拠: 以前の ensure_chat_model_ready は llama.ensure_ready_by_base_url（llama.cpp 専用）しか呼ばず、
#       Strata などの管理ポートは「管理外」として素通しされ、停止中なら接続失敗だった（段 1・R4）。
def test_stopped_strata_is_started_through_local_llm(monkeypatch):
    started: list[str] = []

    async def ready(base_url: str, *, timeout_seconds: int = 240) -> bool:
        started.append(base_url)
        return True

    monkeypatch.setattr(runtime_lifecycle.local_llm, "instance_for_port",
                        lambda port: {"alias": "strata-a", "runtime": "strata", "port": port})
    monkeypatch.setattr(runtime_lifecycle.local_llm, "ensure_ready_by_base_url", ready)

    asyncio.run(runtime_lifecycle.ensure_chat_model_ready("http://127.0.0.1:8123/v1", "m"))
    assert started == ["http://127.0.0.1:8123/v1"]


def test_runtime_that_fails_to_start_raises_startup_error(monkeypatch):
    async def not_ready(base_url: str, *, timeout_seconds: int = 240) -> bool:
        return False

    monkeypatch.setattr(runtime_lifecycle.local_llm, "instance_for_port",
                        lambda port: {"alias": "maya", "runtime": "maya-s", "port": port})
    monkeypatch.setattr(runtime_lifecycle.local_llm, "ensure_ready_by_base_url", not_ready)

    with pytest.raises(runtime_lifecycle.RuntimeStartupError, match="maya-s"):
        asyncio.run(runtime_lifecycle.ensure_managed_runtime_ready("http://127.0.0.1:8124/v1"))


def test_ai_utility_node_starts_stopped_runtime_before_calling(monkeypatch):
    order: list[str] = []

    async def ready(base_url: str, *, timeout_seconds: float = 240) -> None:
        order.append("ready")

    async def post(request, path, payload, **kwargs):
        order.append("post")

        class _R:
            content = b"{}"
            status_code = 200

            def json(self):
                return {"data": [{"embedding": [0.1]}], "model": "m"}

        return _R()

    monkeypatch.setattr(runtime_lifecycle, "ensure_managed_runtime_ready", ready)
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile", lambda **kw: None)
    monkeypatch.setattr("app.models_mgmt.runtime_provider.resolve_target", lambda b, m: (b, m))
    monkeypatch.setattr(nodes, "_llm_post", post)

    out = asyncio.run(nodes.node_ai_utility(
        {"operation": "embedding", "base_url": "http://127.0.0.1:8125/v1", "model": "m", "input": "hi"}, {}))
    assert order == ["ready", "post"] and out["count"] == 1


@pytest.mark.parametrize("node", ["llm", "agent", "judge"])
@pytest.mark.parametrize("given,base,sent", [
    ("", "own", "gw-key"),                                               # 自分のゲートウェイ（推論ノードのモデルはここへ戻る）
    ("mine", "own", "mine"),                                             # 利用者が書いた鍵はそのまま
    ("", "http://192.0.2.7:8765/api/v1/llm/v1", "sk-no-key"),            # 道の形が同じだけの、よその機械
    ("", "https://llm.example/api/v1/llm/v1", "sk-no-key"),
    ("", "http://127.0.0.1:9/v1", "sk-no-key"),                          # 直結のランタイム
])
def test_llm_nodes_send_the_gateway_key_only_to_our_own_gateway(monkeypatch, node, given, base, sent):
    """目的: 推論ノードのモデルを Workflow の LLM ノードで使え、そのための鍵が、ほかの宛先へ漏れない。
    根拠: 鍵が無いときに "sk-no-key" を入れて渡していたので、ゲートウェイが本物の鍵と比べて 401 にした（2026-12-23 Mac で再現）。
          宛先は Workflow を作る人が書けるので、URL に同じ道が入っているだけのよその機械へ、発行済みの鍵を付けてはいけない。
    対象: file:backend/app/workflows/nodes.py, file:backend/app/models_mgmt/gateway.py
    評価: LLM・エージェント・AI 補助（judge）の 3 つで、実際に送るヘッダの鍵を見る。"""
    import httpx

    from app.models_mgmt import gateway, runtime_provider

    seen: list[str] = []

    class Client(httpx.AsyncClient):
        def __init__(self, **kwargs):
            super().__init__(transport=httpx.MockTransport(self.answer))

        @staticmethod
        def answer(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers["authorization"])
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"score": 1, "reason": "x"}'}}]})

    monkeypatch.setattr(gateway, "get_api_key", lambda create=False: "gw-key")
    monkeypatch.setattr(runtime_provider, "resolve_target", lambda base_url, model: (base_url, model))
    monkeypatch.setattr("app.models_mgmt.runtime_policy.ensure_gpu_profile", lambda **kwargs: None)
    monkeypatch.setattr(runtime_provider.httpx, "AsyncClient", Client)
    config = {"base_url": gateway.base_url() if base == "own" else base, "model": "m", "api_key": given, "auto_load": False,
              "prompt": "hi", "input": "hi", "operation": "judge", "agent_tools": "1" if node == "agent" else ""}
    asyncio.run((nodes.node_ai_utility if node == "judge" else nodes.node_llm)(config, {}))
    assert seen == [f"Bearer {sent}"]
