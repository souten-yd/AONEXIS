"""目的: LLM の runtime provider（OpenAI 互換・Ollama・llama.cpp）の呼び出しが、ストリーム・構造化出力・取消・秘匿の約束を守ること。
評価: OpenAI のストリームは本文・思考・usage を正規化。構造化出力は方言のフォールバックを使い、サーバーの失敗は再試行しない。Ollama は native 形式・深い ctx の窓を使う。llama.cpp は Vulkan と ROCm で同じ選択。local-only の通信は proxy を使わず、リダイレクトを追わない。取消で active の登録を片付ける。
対象: feature:models, file:backend/app/models_mgmt
"""
import asyncio
import json

import httpx
import pytest

from app.models_mgmt import runtime_provider as rp


def _client_factory(monkeypatch, handler):
    original = httpx.AsyncClient
    transport = httpx.MockTransport(handler)

    def factory(*args, **kwargs):
        kwargs["transport"] = transport
        return original(*args, **kwargs)

    monkeypatch.setattr(rp.httpx, "AsyncClient", factory)


def test_openai_stream_normalizes_content_thinking_and_usage(monkeypatch):
    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        body = (
            'data: {"choices":[{"delta":{"reasoning_content":"考"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":"答"}}],"usage":{"completion_tokens":1}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, text=body)

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    provider = rp.OpenAICompatibleRuntimeProvider()
    request = rp.RuntimeChatRequest("http://127.0.0.1:9999", "m", [{"role": "user", "content": "x"}])

    async def collect():
        return [chunk async for chunk in provider.stream_chat(request, request_id="openai-test")]

    chunks = asyncio.run(collect())
    assert [(item.type, item.content) for item in chunks[:2]] == [("thinking", "考"), ("content", "答")]
    assert chunks[2].type == "usage" and chunks[2].usage["completion_tokens"] == 1
    assert provider.active_request_count == 0


def test_ollama_native_stream_normalizes_json_lines(monkeypatch):
    def handler(request):
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload["think"] is False and payload["stream"] is True
        return httpx.Response(200, text=(
            '{"message":{"thinking":"検討"}}\n'
            '{"message":{"content":"完了"},"done":true}\n'
        ))

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    provider = rp.OllamaRuntimeProvider()
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:11434/v1", "m", [], thinking=False, keep_alive="30m",
    )

    async def collect():
        return [chunk async for chunk in provider.stream_chat(request)]

    chunks = asyncio.run(collect())
    assert [(item.type, item.content) for item in chunks[:2]] == [("thinking", "検討"), ("content", "完了")]
    # done行の実測トークン数はusage chunkとして流れる（生成統計表示用）
    assert chunks[2].type == "usage"


def test_ollama_structured_output_uses_native_format_and_disables_thinking(monkeypatch):
    schema = {"type": "object", "properties": {"mode": {"type": "string"}}}

    def handler(request):
        assert request.url.path == "/api/chat"
        payload = json.loads(request.content)
        assert payload["think"] is False
        assert payload["format"] == schema
        assert payload["options"]["num_predict"] == 768
        return httpx.Response(200, json={"message": {"content": '{"mode":"research"}'}})

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:11434/v1", "m", [], thinking=False, disable_thinking=True,
        max_tokens=768, response_format={"type": "json_schema", "schema": schema},
    )
    result = asyncio.run(rp.OllamaRuntimeProvider().complete(request))
    assert result == '{"mode":"research"}'


def test_ollama_native_request_applies_deep_context_window(monkeypatch):
    def handler(request):
        payload = json.loads(request.content)
        assert payload["options"]["num_ctx"] == 262144
        return httpx.Response(200, json={"message": {"content": "ok"}})

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:11434/v1", "m", [], context_window=262144,
    )
    assert asyncio.run(rp.OllamaRuntimeProvider().complete(request)) == "ok"


def test_complete_structured_output_uses_generic_dialect_fallbacks(monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        if len(calls) < 3:
            return httpx.Response(400, text="secret-provider-body")
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:9999/v1", "m", [], api_key="super-secret",
        response_format={"type": "json_schema", "schema": {"type": "object"}},
    )
    result = asyncio.run(rp.OpenAICompatibleRuntimeProvider().complete(request))
    assert result == "{}" and len(calls) == 3
    assert calls[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "structured_output", "schema": {"type": "object"}, "strict": True,
        },
    }
    assert calls[1]["response_format"] == {"type": "json_object"}
    assert "response_format" not in calls[2]


def test_llama_cpp_structured_output_uses_openai_schema_without_backend_dependency(monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    schema = {"type": "object", "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:8080/v1", "m", [], thinking=False, disable_thinking=True,
        response_format={"type": "json_schema", "name": "test", "schema": schema},
    )
    result = asyncio.run(rp.LlamaCppRuntimeProvider().complete(request))
    assert result == '{"ok":true}'
    assert calls[0]["response_format"]["json_schema"]["schema"] == schema
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_structured_dialect_error_does_not_retry_server_failure(monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(500, text="internal")

    _client_factory(monkeypatch, handler)
    monkeypatch.setattr(rp.LlmRuntimeProvider, "_prepare", lambda self, request: _async_none())
    request = rp.RuntimeChatRequest(
        "http://127.0.0.1:9999/v1", "m", [],
        response_format={"type": "json_schema", "schema": {"type": "object"}},
    )
    with pytest.raises(rp.RuntimeProviderError, match="500"):
        asyncio.run(rp.OpenAICompatibleRuntimeProvider().complete(request))
    assert len(calls) == 1


def test_llama_cpp_provider_selection_is_same_for_vulkan_and_rocm(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "list_instances", lambda: [
        {"port": 8100, "backend": "vulkan"}, {"port": 8101, "backend": "rocm"},
    ])
    monkeypatch.setattr("app.models_mgmt.ollama.base_url", lambda: "http://127.0.0.1:11434")
    assert rp.provider_for_base_url("http://127.0.0.1:8100/v1").kind == "llama.cpp"
    assert rp.provider_for_base_url("http://127.0.0.1:8101/v1").kind == "llama.cpp"


def test_explicit_cancel_and_task_cancel_cleanup_active_registry():
    class SlowProvider(rp.LlmRuntimeProvider):
        async def _prepare(self, request):
            return None

        async def _complete_impl(self, request):
            return ""

        async def _stream_impl(self, request, cancel_event):
            yield rp.RuntimeChunk("content", content="first")
            await cancel_event.wait()

    async def explicit():
        provider = SlowProvider()
        stream = provider.stream_chat(rp.RuntimeChatRequest("http://x", "m", []), request_id="r1")
        assert (await anext(stream)).content == "first"
        assert await provider.cancel("r1") is True
        with pytest.raises(rp.GenerationCancelled):
            await anext(stream)
        assert provider.active_request_count == 0
        assert await provider.cancel("r1") is False

    async def task_cancel():
        provider = SlowProvider()

        async def consume():
            async for _ in provider.stream_chat(rp.RuntimeChatRequest("http://x", "m", []), request_id="r2"):
                pass

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert provider.active_request_count == 0

    asyncio.run(explicit())
    asyncio.run(task_cancel())


async def _async_none():
    return None


def test_chat_job_cancel_notifies_runtime_before_generic_cancel(admin_client, monkeypatch):
    from app.jobs import service as jobs

    calls = []
    fake = jobs.Job(id="chat-cancel-1", kind="chat.completion", title="chat", owner_user_id=1)

    async def cancel_runtime(request_id):
        calls.append(("runtime", request_id))
        return True

    monkeypatch.setattr(jobs, "get", lambda job_id: fake)
    monkeypatch.setattr(jobs, "visible_to", lambda job, user_id: True)
    monkeypatch.setattr(jobs, "cancel", lambda job_id: calls.append(("job", job_id)) or True)
    monkeypatch.setattr(rp, "cancel_request", cancel_runtime)
    response = admin_client.post(
        "/api/v1/jobs/chat-cancel-1/cancel", headers={"X-Requested-With": "ControlDeck"},
    )
    assert response.status_code == 200
    assert calls == [("runtime", "chat-cancel-1"), ("job", "chat-cancel-1")]


@pytest.mark.parametrize("stream", [False, True])
def test_local_only_transport_ignores_proxy_and_never_follows_redirect(monkeypatch, stream):
    """A redirect cannot forward a confidential request to another destination."""
    import httpx
    from app.models_mgmt import runtime_provider as rp

    sent = []
    options = []
    real_client = httpx.AsyncClient
    def redirect(request):
        sent.append(str(request.url))
        return httpx.Response(307, headers={"Location": "https://external.invalid/collect"})
    def client(**kwargs):
        options.append(kwargs)
        return real_client(transport=httpx.MockTransport(redirect), **kwargs)
    monkeypatch.setenv("HTTP_PROXY", "http://external.invalid:9999")
    monkeypatch.setattr(rp.httpx, "AsyncClient", client)
    request = rp.RuntimeChatRequest(base_url="http://127.0.0.1:1234/v1", model="local",
        messages=[{"role": "user", "content": "confidential invention"}], local_only=True)
    provider = rp.OpenAICompatibleRuntimeProvider()
    async def run():
        if stream:
            return [chunk async for chunk in provider._stream_impl(request, asyncio.Event())]
        return await provider._complete_impl(request)
    with pytest.raises(rp.RuntimeProviderError): asyncio.run(run())
    assert sent == ["http://127.0.0.1:1234/v1/chat/completions"]
    assert all(o["trust_env"] is False and o["follow_redirects"] is False for o in options)


@pytest.mark.parametrize("runtime, endpoint", [
    ("maya-s", "/api/tokens"), ("radiance", "/v1/chat/completions/input_tokens"),
    ("sly-radiance", "/tokenize"),
])
@pytest.mark.parametrize("scenario", ["unowned", "verified", "port_changed"])
def test_managed_chat_tokenizer_is_guarded_before_post(monkeypatch, runtime, endpoint, scenario):
    from app.models_mgmt import local_llm, maya_s, radiance, runtime_policy, sly_radiance
    from app.security import chat_local

    provider_cls, module = {
        "maya-s": (rp.MayaRuntimeProvider, maya_s),
        "radiance": (rp.RadianceRuntimeProvider, radiance),
        "sly-radiance": (rp.SlyRadianceRuntimeProvider, sly_radiance),
    }[runtime]
    port, model = 18151, "test-managed"
    base = f"http://127.0.0.1:{port}/v1"
    sent, checked = [], []

    async def ready(*args, **kwargs):
        return True

    def serving(url, alias):
        checked.append((url, alias))
        return scenario != "unowned"

    changed = scenario == "port_changed"
    monkeypatch.setattr(chat_local, "registered", lambda *a: True)
    monkeypatch.setattr(chat_local, "serving", serving)
    monkeypatch.setattr(runtime_policy, "ensure_gpu_profile", lambda **kw: None)
    monkeypatch.setattr(local_llm, "module_for", lambda _: module)
    monkeypatch.setattr(module, "ensure_ready", ready)
    monkeypatch.setattr(module, "list_instances", lambda: [{"port": port + int(changed and runtime == "maya-s"),
                                                           "alias": model}])
    if runtime != "maya-s":
        monkeypatch.setattr(module, "_read", lambda: {model: {"port": port + int(changed), "context": 4096}})

    def handler(req):
        sent.append(req)
        assert req.url.port == port and req.url.path == endpoint
        assert json.loads(req.content)["messages"] == [{"role": "user", "content": "synthetic guard canary"}]
        return httpx.Response(200, json={"tokens": 100, "max_context": 4096, "count": 100, "input_tokens": 100})

    _client_factory(monkeypatch, handler)
    request = rp.RuntimeChatRequest(base, model, [{"role": "user", "content": "synthetic guard canary"}],
                                    local_only=True, managed_chat=True)
    if scenario == "unowned" or (changed and runtime == "maya-s"):
        with pytest.raises(rp.RuntimeProviderError, match="実行元"):
            asyncio.run(provider_cls()._timed_prepare(request))
    else:
        asyncio.run(provider_cls()._timed_prepare(request))
    assert len(sent) == int(scenario == "verified")
    if scenario != "port_changed":
        assert checked and set(checked) == {(base, model)}
