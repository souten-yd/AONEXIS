"""目的: Add-on が使うホスト AI（生成・視覚・思考・明示の解放・local-only・来歴）が、他の利用者を横取りせず、provider やモデルを露出しないこと。
評価: 宣言と manifest が正しい。生成はホストが選んだ対象で動き識別子を漏らさない。解放は認証が要り、他の利用者・管理外 runtime・埋め込みには触れず、配信中や operator の拒否では降ろさない。local-only は厳密な真偽で、未検証の runtime には送らない。来歴は opt-in で検証済みの連続性が要る。
対象: feature:addons, feature:llm-gateway, feature:models, file:backend/app/addon_runtime
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.models_mgmt.ai_gateway import AITarget
from tests.conftest import CSRF_HEADERS
from tests.test_addon_contract import addon_manifest


@pytest.fixture()
def runtime_ai_api(admin_client, monkeypatch, tmp_path):
    from app.addon_runtime import ai as runtime_ai
    from app.addons import health, registry, router as addon_router, tokens
    from app.addons.schema import AddonHealthReport
    from app.database import SessionLocal
    from app.models import User

    data = tmp_path / "runtime-ai-data"
    monkeypatch.setattr(registry, "data_dir", lambda: data)
    monkeypatch.setattr(tokens, "data_dir", lambda: data)
    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()

    async def healthy(addon_id: str, client=None):
        return registry.update_health(addon_id, AddonHealthReport.model_validate({
            "status": "healthy", "contract_version": "2.0",
        }))

    async def no_grace():
        return None

    async def available(_capability: str) -> bool:
        return True

    class FakeProvider:
        def __init__(self):
            self.requests = []

        async def complete(self, request):
            self.requests.append(request)
            return '{"ok":true}'

    provider = FakeProvider()
    monkeypatch.setattr(health, "recheck", healthy)
    monkeypatch.setattr(addon_router, "_wait_for_disable_grace", no_grace)
    monkeypatch.setattr(runtime_ai, "capability_available", available)
    monkeypatch.setattr(runtime_ai, "local_capability_available", available)
    monkeypatch.setattr(
        runtime_ai,
        "resolve_ai_target",
        lambda capability, **_kwargs: asyncio.sleep(0, result=AITarget("http://127.0.0.1:18080/v1", "host-selected")),
    )
    monkeypatch.setattr(runtime_ai, "provider_for_base_url", lambda _base: provider)

    manifest = deepcopy(addon_manifest())
    manifest["host_capabilities"].append("ai.inference")
    assert admin_client.post("/api/v1/addons", json=manifest, headers=CSRF_HEADERS).status_code == 201
    assert admin_client.post(
        "/api/v1/addons/fake-addon/enable",
        json={"granted_capabilities": ["ai.inference"]},
        headers=CSRF_HEADERS,
    ).status_code == 200
    with SessionLocal() as db:
        user_id = db.query(User).filter(User.username == "admin").one().id
    token = tokens.issue("fake-addon", subject=str(user_id), kind="service")
    headers = {"Authorization": f"Bearer {token}", "X-Control-Deck-Addon-ID": "fake-addon"}
    return admin_client, headers, provider


def test_addon_ai_capability_is_manifest_valid():
    from app.addons.schema import parse_manifest

    manifest = addon_manifest()
    manifest["host_capabilities"].append("ai.inference")
    parsed = parse_manifest(manifest)
    assert "ai.inference" in parsed.manifest.host_capabilities


def test_addon_ai_complete_uses_host_selected_target_without_leaking_identity(runtime_ai_api):
    client, headers, provider = runtime_ai_api
    response = client.post(
        "/api/v1/addon-runtime/fake-addon/ai/complete",
        headers=headers,
        json={
            "capability": "vision.analyze",
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": "describe"},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,eA=="}},
                ],
            }],
            "response_format": {"type": "json_object"},
            "max_tokens": 128,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"content": '{"ok":true}', "capability": "vision.analyze"}
    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert request.model == "host-selected"
    assert request.base_url == "http://127.0.0.1:18080/v1"
    assert request.disable_thinking is True


def test_addon_ai_capabilities_do_not_expose_provider_or_model(runtime_ai_api):
    client, headers, _provider = runtime_ai_api
    response = client.get("/api/v1/addon-runtime/fake-addon/ai/capabilities", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "text.generate": {"available": True, "stream": True, "request_options": {"thinking": {"default": False}, "local_only": {"default": False, "supported": True}, "require_provenance": {"default": False, "supported": True, "requires_local_only": True}}, "local_only_available": True},
        "vision.analyze": {"available": True, "stream": False, "request_options": {"thinking": {"default": False}, "local_only": {"default": False, "supported": True}, "require_provenance": {"default": False, "supported": True, "requires_local_only": True}}, "local_only_available": True},
    }


@pytest.mark.parametrize("thinking", [False, True])
@pytest.mark.parametrize("endpoint", ["complete", "stream"])
def test_addon_ai_thinking_is_per_request_and_private(runtime_ai_api, thinking, endpoint):
    from app.models_mgmt.runtime_provider import RuntimeChunk

    client, headers, provider = runtime_ai_api

    async def stream_chat(request):
        provider.requests.append(request)
        yield RuntimeChunk("thinking", content="private-reasoning")
        yield RuntimeChunk("content", content="final-answer")

    provider.stream_chat = stream_chat
    payload = {"capability": "text.generate", "messages": [{"role": "user", "content": "answer"}]}
    response = client.post(
        f"/api/v1/addon-runtime/fake-addon/ai/{endpoint}",
        headers=headers, json={**payload, "thinking": thinking},
    )
    assert response.status_code == 200, response.text
    assert "private-reasoning" not in response.text
    assert provider.requests[-1].thinking is thinking
    assert provider.requests[-1].disable_thinking is (not thinking)
    # A following caller omitting the option retains the old default.
    assert client.post(
        f"/api/v1/addon-runtime/fake-addon/ai/{endpoint}", headers=headers, json=payload,
    ).status_code == 200
    assert provider.requests[-1].thinking is False
    assert provider.requests[-1].disable_thinking is True


@pytest.mark.parametrize("thinking", [None, 0, 1, "true", "false", "high", {}, []])
def test_addon_ai_thinking_rejects_coercion_before_provider(runtime_ai_api, thinking):
    client, headers, provider = runtime_ai_api
    response = client.post(
        "/api/v1/addon-runtime/fake-addon/ai/complete", headers=headers,
        json={"capability": "text.generate", "messages": [{"role": "user", "content": "answer"}],
              "thinking": thinking},
    )
    assert response.status_code == 422
    assert not provider.requests


@pytest.mark.parametrize("payload", [
    {
        "capability": "vision.analyze",
        "messages": [{"role": "user", "content": "no image"}],
    },
    {
        "capability": "vision.analyze",
        "messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "https://example.com/image.png"}},
        ]}],
    },
])
def test_addon_ai_rejects_unbounded_or_missing_vision_input(runtime_ai_api, payload):
    client, headers, _provider = runtime_ai_api
    response = client.post(
        "/api/v1/addon-runtime/fake-addon/ai/complete",
        headers=headers,
        json=payload,
    )
    assert response.status_code == 422


def test_ai_gateway_llama_vision_requires_mmproj_and_prefers_loaded(monkeypatch):
    from app.models_mgmt import ai_gateway, llama, runtime_policy

    monkeypatch.setattr(runtime_policy, "get_policy", lambda: runtime_policy.RuntimePolicy(selected_runtime="llama.cpp"))
    monkeypatch.setattr(llama, "list_instances", lambda: [
        {
            "alias": "text-only", "role": "llm", "mmproj_path": "",
            "base_url": "http://127.0.0.1:8080/v1", "loaded": True, "order": 1,
        },
        {
            "alias": "vision-cold", "role": "llm", "mmproj_path": "/models/mmproj.gguf",
            "base_url": "http://127.0.0.1:8081/v1", "loaded": False, "order": 1,
        },
        {
            "alias": "vision-warm", "role": "llm", "mmproj_path": "/models/mmproj2.gguf",
            "base_url": "http://127.0.0.1:8082/v1", "loaded": True, "order": 5,
        },
    ])

    target = asyncio.run(ai_gateway.resolve_ai_target("vision.analyze"))
    assert target.model == "vision-warm"
    assert target.base_url == "http://127.0.0.1:8082/v1"


# ── 明示解放（generic ai.inference contract） ───────────────────────────────


def test_addon_ai_release_is_refused_while_another_consumer_is_using_the_model(
    runtime_ai_api, monkeypatch
):
    """ControlDeck chat / OpenCode / 他 add-on を横取りしないこと。"""
    from app.addon_runtime import ai as runtime_ai
    from app.models_mgmt import resource_provider

    class BusyProvider:
        async def release_on_request(self, **_kwargs):
            return False, "opencode_active", 0

    monkeypatch.setattr(
        runtime_ai,
        "resolve_ai_target",
        lambda capability, **_kwargs: asyncio.sleep(
            0, result=AITarget("http://127.0.0.1:18080/v1", "host-selected", gateway_managed=True)
        ),
    )
    monkeypatch.setattr(resource_provider, "provider", lambda: BusyProvider())
    client, headers, _provider = runtime_ai_api

    response = client.post("/api/v1/addon-runtime/fake-addon/ai/release", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"released": False, "reason": "opencode_active", "freed_bytes": 0}


def test_addon_ai_release_reports_the_freed_residency(runtime_ai_api, monkeypatch):
    from app.addon_runtime import ai as runtime_ai
    from app.models_mgmt import resource_provider

    class FreeProvider:
        async def release_on_request(self, **_kwargs):
            return True, "released", 17_000_000_000

    monkeypatch.setattr(
        runtime_ai,
        "resolve_ai_target",
        lambda capability, **_kwargs: asyncio.sleep(
            0, result=AITarget("http://127.0.0.1:18080/v1", "host-selected", gateway_managed=True)
        ),
    )
    monkeypatch.setattr(resource_provider, "provider", lambda: FreeProvider())
    client, headers, _provider = runtime_ai_api

    response = client.post("/api/v1/addon-runtime/fake-addon/ai/release", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "released": True, "reason": "released", "freed_bytes": 17_000_000_000,
    }


def test_addon_ai_release_does_not_touch_an_unmanaged_runtime(runtime_ai_api):
    """gateway 管理外の runtimeには手を出さない。"""
    client, headers, _provider = runtime_ai_api
    response = client.post("/api/v1/addon-runtime/fake-addon/ai/release", headers=headers)

    assert response.status_code == 200, response.text
    assert response.json()["released"] is False
    assert response.json()["reason"] == "runtime_not_gateway_managed"


def test_addon_ai_release_requires_a_valid_service_token(admin_client):
    """認証されていない要求で共有モデルを降ろさせない。"""
    response = admin_client.post(
        "/api/v1/addon-runtime/fake-addon/ai/release",
        headers={"Authorization": "Bearer not-a-token", "X-Control-Deck-Addon-ID": "fake-addon"},
    )
    assert response.status_code in (401, 403), response.text


# ── 明示解放は idle unload の 30 分窓を引き継がない ──────────────────────


def test_an_open_opencode_session_does_not_block_an_explicit_release(monkeypatch):
    """OpenCode から add-on へ生成を頼む経路を殺さないための境界。

    idle unload の 30 分窓を明示解放へ持ち込むと、OpenCode セッションが開いて
    いる間はどの add-on も GPU を取れず、この機能が必要な場面でだけ死ぬ。
    実行中の推論を切らない保証は drain 側が持つ。
    """
    from app.models_mgmt import llama

    instance = {"role": "llm", "alias": "llm-a", "port": 8096, "idle_exclude": False}
    monkeypatch.setattr(llama, "_has_connected_clients", lambda port: False)
    monkeypatch.setattr(
        llama,
        "_opencode_session_uses",
        lambda *args, **kwargs: pytest.fail("明示解放が idle unload の窓を見ている"),
    )

    assert llama.release_reason(instance) == ""


def test_a_live_stream_still_blocks_an_explicit_release(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_has_connected_clients", lambda port: True)

    assert llama.release_reason(
        {"role": "llm", "alias": "llm-a", "port": 8096}
    ) == "clients_connected"


def test_an_operator_opt_out_still_blocks_an_explicit_release(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "_has_connected_clients", lambda port: False)

    assert llama.release_reason(
        {"role": "llm", "alias": "llm-a", "port": 8096, "idle_exclude": True}
    ) == "idle_excluded"


def test_an_embedding_instance_is_never_released(monkeypatch):
    from app.models_mgmt import llama

    assert llama.release_reason(
        {"role": "embedding", "alias": "embed", "port": 8094}
    ) == "not_an_llm_instance"


@pytest.mark.parametrize("endpoint", ["complete", "stream"])
def test_local_only_rejects_unverified_runtime_without_sending_prompt(runtime_ai_api, endpoint):
    client, headers, provider = runtime_ai_api
    response = client.post(f"/api/v1/addon-runtime/fake-addon/ai/{endpoint}", headers=headers,
        json={"capability": "text.generate", "local_only": True,
              "messages": [{"role": "user", "content": "confidential invention"}]})
    assert response.status_code == 503
    assert not provider.requests
    assert "confidential" not in response.text


@pytest.mark.parametrize("value", [None, 0, 1, "true", "false", [], {}])
def test_local_only_is_strict_boolean(runtime_ai_api, value):
    client, headers, provider = runtime_ai_api
    response = client.post("/api/v1/addon-runtime/fake-addon/ai/complete", headers=headers,
        json={"capability": "text.generate", "local_only": value,
              "messages": [{"role": "user", "content": "private"}]})
    assert response.status_code == 422
    assert not provider.requests


@pytest.mark.parametrize("changed_after_admission", [False, True])
@pytest.mark.parametrize("endpoint", ["complete", "stream"])
def test_local_only_revalidates_after_host_admission(runtime_ai_api, monkeypatch, tmp_path, changed_after_admission, endpoint):
    from app.addon_runtime import ai
    from app.models_mgmt import llama, local_llm, gateway
    from app.models_mgmt.runtime_provider import RuntimeChunk
    client, headers, provider = runtime_ai_api
    model = tmp_path / "local.gguf"; model.write_bytes(b"synthetic model")
    target = AITarget("http://127.0.0.1:18080/v1", "host-selected", gateway_managed=True)
    monkeypatch.setattr(ai, "resolve_ai_target", lambda _: asyncio.sleep(0, result=target))
    instance = {"alias": target.model, "base_url": target.base_url, "model_path": str(model)}
    monkeypatch.setattr(llama, "list_instances", lambda: [instance])
    releases = []
    async def acquire(*args): return object(), "test-lease", object()
    async def release(*args): releases.append(True)
    async def ready(*args, **kwargs):
        if changed_after_admission: instance["base_url"] = "http://192.0.2.1:8080/v1"
        return True
    async def stream(request):
        provider.requests.append(request)
        yield RuntimeChunk("content", content="local answer")
    provider.stream_chat = stream
    monkeypatch.setattr(gateway, "_acquire_gateway_lease", acquire)
    monkeypatch.setattr(gateway, "_release_gateway_lease", release)
    monkeypatch.setattr(local_llm, "ensure_ready", ready)
    response = client.post(f"/api/v1/addon-runtime/fake-addon/ai/{endpoint}", headers=headers,
        json={"capability": "text.generate", "local_only": True,
              "messages": [{"role": "user", "content": "private"}]})
    assert releases == [True]
    if changed_after_admission:
        assert not provider.requests
        assert response.status_code == 502 if endpoint == "complete" else '"type":"error"' in response.text
    else:
        assert response.status_code == 200
        assert provider.requests[0].local_only is True
        if endpoint == "complete": assert response.json()["execution_policy"] == "local_only"


def test_local_target_requires_managed_matching_loopback_and_existing_gguf(monkeypatch, tmp_path):
    from app.models_mgmt import ai_gateway, llama
    model = tmp_path / "local.gguf"; model.write_bytes(b"synthetic")
    entry = {"alias": "local", "model_path": str(model), "base_url": "http://127.0.0.1:1234/v1"}
    monkeypatch.setattr(llama, "list_instances", lambda: [entry])
    ai_gateway.require_local_target(AITarget(entry["base_url"], "local", True))
    for url in ("https://example.com/v1", "http://localhost:1234/v1", "http://192.168.1.1:1234/v1",
                "http://127.0.0.1:1234/v1?relay=cloud", "http://secret@127.0.0.1:1234/v1"):
        with pytest.raises(ai_gateway.AITargetUnavailable):
            ai_gateway.require_local_target(AITarget(url, "local", True))
    with pytest.raises(ai_gateway.AITargetUnavailable):
        ai_gateway.require_local_target(AITarget(entry["base_url"], "other", True))
    model.unlink()
    with pytest.raises(ai_gateway.AITargetUnavailable):
        ai_gateway.require_local_target(AITarget(entry["base_url"], "local", True))


@pytest.mark.parametrize('endpoint', ['complete', 'stream'])
@pytest.mark.parametrize('drift', ['none', 'before', 'after'])
def test_opt_in_provenance_requires_verified_continuity(runtime_ai_api, monkeypatch, endpoint, drift):
    from app.addon_runtime import ai
    from app.models_mgmt import gateway, llama, local_llm
    from app.models_mgmt.ai_gateway import AITargetUnavailable
    from app.models_mgmt.runtime_provider import RuntimeChunk
    client, headers, provider = runtime_ai_api
    target = AITarget('http://127.0.0.1:18080/v1', 'private-alias', True)
    monkeypatch.setattr(ai, 'resolve_ai_target', lambda _: asyncio.sleep(0, result=target))
    monkeypatch.setattr(ai, 'require_local_target', lambda _: None)
    monkeypatch.setattr(ai.generation_provenance, 'configured', lambda _: 'selected')
    proof = dict(model_ref='a'*64, runtime_ref='b'*64, execution_policy='local_only', revision_kind='host_process_file_metadata_v1')
    captures = []
    releases = []
    def capture(target, expected):
        assert expected == 'selected'
        captures.append(True)
        if drift == 'before': raise AITargetUnavailable('unverified process')
        if drift == 'after' and len(captures) == 2: return dict(proof, runtime_ref='c'*64)
        return proof
    monkeypatch.setattr(ai.generation_provenance, 'capture', capture)
    async def acquire(*args): return object(), 'lease', object()
    async def release(*args): releases.append(True)
    async def stream(request):
        provider.requests.append(request)
        yield RuntimeChunk('content', content='synthetic answer')
    monkeypatch.setattr(gateway, '_acquire_gateway_lease', acquire)
    monkeypatch.setattr(gateway, '_release_gateway_lease', release)
    monkeypatch.setattr(local_llm, 'ensure_ready', lambda *a, **kw: asyncio.sleep(0, result=True))
    provider.stream_chat = stream
    response = client.post(f'/api/v1/addon-runtime/fake-addon/ai/{endpoint}', headers=headers,
        json={'capability': 'text.generate', 'local_only': True, 'require_provenance': True,
              'messages': [{'role': 'user', 'content': 'private synthetic input'}]})
    assert releases == [True]
    assert len(provider.requests) == (0 if drift == 'before' else 1)
    if drift == 'none':
        assert response.status_code == 200
        if endpoint == 'complete': assert response.json()['provenance'] == proof
        else:
            events = [__import__('json').loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
            assert events[-2:] == [{'type': 'provenance', 'provenance': proof}, {'type': 'done'}]
    elif endpoint == 'complete':
        assert response.status_code == 502 and 'provenance' not in response.json()
    else:
        assert '"type":"error"' in response.text
        assert '"type":"provenance"' not in response.text and '"type":"done"' not in response.text
    assert 'private-alias' not in response.text


@pytest.mark.parametrize('body', [
    {'require_provenance': True},
    {'require_provenance': 'true', 'local_only': True},
    {'require_provenance': 1, 'local_only': True},
])
def test_provenance_is_strict_opt_in_local_only(runtime_ai_api, body):
    client, headers, provider = runtime_ai_api
    response = client.post('/api/v1/addon-runtime/fake-addon/ai/complete', headers=headers,
        json={'capability': 'text.generate', 'messages': [{'role': 'user', 'content': 'synthetic'}], **body})
    assert response.status_code == 422
    assert not provider.requests


def test_provenance_stream_cancellation_releases_without_attesting(runtime_ai_api, monkeypatch):
    from app.addon_runtime import ai
    from app.models_mgmt import gateway, llama, local_llm
    from app.models_mgmt.runtime_provider import RuntimeChatRequest, RuntimeChunk
    _, _, provider = runtime_ai_api
    captures, releases = [], []
    monkeypatch.setattr(ai, 'require_local_target', lambda _: None)
    monkeypatch.setattr(ai.generation_provenance, 'configured', lambda _: 'selected')
    monkeypatch.setattr(ai.generation_provenance, 'capture', lambda *a: captures.append(True) or {'model_ref': 'synthetic'})
    async def acquire(*args): return object(), 'lease', object()
    async def release(*args): releases.append(True)
    async def stream(request):
        yield RuntimeChunk('content', content='partial')
        await asyncio.sleep(300)
    monkeypatch.setattr(gateway, '_acquire_gateway_lease', acquire)
    monkeypatch.setattr(gateway, '_release_gateway_lease', release)
    monkeypatch.setattr(local_llm, 'ensure_ready', lambda *a, **kw: asyncio.sleep(0, result=True))
    provider.stream_chat = stream
    async def run():
        target = AITarget('http://127.0.0.1:18080/v1', 'private-alias', True)
        body = RuntimeChatRequest(target.base_url, target.model, [], local_only=True)
        generator = ai._stream_with_host_admission(target, body, SimpleNamespace(), True)
        assert (await anext(generator)).type == 'content'
        await generator.aclose()
    asyncio.run(run())
    assert captures == [True] and releases == [True]


def test_strata_ai_target_uses_preference_after_capability_and_loaded_filters(monkeypatch):
    from app.models_mgmt import ai_gateway, runtime_policy, strata, strata_gateway
    monkeypatch.setattr(strata, 'installed', lambda: True)
    monkeypatch.setattr(runtime_policy, 'get_policy', lambda: runtime_policy.RuntimePolicy(
        selected_runtime='strata', preferred_models={'strata': 'second'}))
    rows = [{'alias': a, 'base_url': 'http://127.0.0.1:8090/v1', 'loaded': False,
             'activated': True, 'vision': 'on'} for a in ('first', 'second')]
    monkeypatch.setattr(strata_gateway, 'list_instances', lambda: rows)
    assert ai_gateway._strata_target('text.generate').model == 'second'
    rows[0]['loaded'] = True
    assert ai_gateway._strata_target('text.generate').model == 'first'
    rows[0]['loaded'] = False
    rows[1]['vision'] = 'off'
    assert ai_gateway._strata_target('vision.analyze').model == 'first'


@pytest.mark.parametrize('endpoint', ['complete', 'stream'])
def test_provenance_selection_waits_for_ensure_ready_when_model_is_stopped(runtime_ai_api, monkeypatch, endpoint):
    """目的: 止まっているモデル（Strata の起動の記録がまだ無い等）で configured が先に失敗しても、
    モデルを起こす処理（ensure_ready）まで進み、起こしたあとで構成を取り直して証明を返すこと。
    根拠: 2026-12-19 configured が最初に断るため、モデルが起こされず常に 502（LLM が応答しません）だった。"""
    from app.addon_runtime import ai
    from app.models_mgmt import gateway, local_llm
    from app.models_mgmt.ai_gateway import AITargetUnavailable
    from app.models_mgmt.runtime_provider import RuntimeChunk
    client, headers, provider = runtime_ai_api
    target = AITarget('http://127.0.0.1:18080/v1', 'private-alias', True)
    monkeypatch.setattr(ai, 'resolve_ai_target', lambda _: asyncio.sleep(0, result=target))
    monkeypatch.setattr(ai, 'require_local_target', lambda _: None)
    started = []

    def configured(_):
        if not started:
            raise AITargetUnavailable('Strata launch record does not exist yet')
        return 'selected'
    monkeypatch.setattr(ai.generation_provenance, 'configured', configured)
    proof = dict(model_ref='a'*64, runtime_ref='b'*64, execution_policy='local_only', revision_kind='host_process_file_metadata_v1')
    monkeypatch.setattr(ai.generation_provenance, 'capture', lambda target, expected: proof if expected == 'selected' else 1 / 0)

    async def acquire(*args): return object(), 'lease', object()
    async def release(*args): pass
    async def ensure_ready(*a, **kw):
        started.append(True)
        return True
    async def stream(request):
        provider.requests.append(request)
        yield RuntimeChunk('content', content='synthetic answer')
    monkeypatch.setattr(gateway, '_acquire_gateway_lease', acquire)
    monkeypatch.setattr(gateway, '_release_gateway_lease', release)
    monkeypatch.setattr(local_llm, 'ensure_ready', ensure_ready)
    provider.stream_chat = stream
    response = client.post(f'/api/v1/addon-runtime/fake-addon/ai/{endpoint}', headers=headers,
        json={'capability': 'text.generate', 'local_only': True, 'require_provenance': True,
              'messages': [{'role': 'user', 'content': 'private synthetic input'}]})
    assert started == [True] and response.status_code == 200
    if endpoint == 'complete':
        assert response.json()['provenance'] == proof


# ---- Add-on がモデルを選ぶ口（model・GET /ai/models）----
_PICK = [
    dict(alias='maya-x', runtime='maya-s', role='llm', loaded=False, base_url='http://127.0.0.1:18103/v1', port=18103,
         model_path='/secret/path/maya', ctx_size=65536, display_name='Maya X'),
    dict(alias='strata-q', runtime='strata', role='llm', loaded=True, base_url='http://127.0.0.1:18151/v1', port=18151,
         model_path='/secret/path/q', ctx_size=262144, family='qwen4-35b-a3b', vision='on'),
    dict(alias='table-vlm', runtime='sly-radiance', role='llm', doc_vlm=True, base_url='http://127.0.0.1:18140/v1', port=18140,
         model_path='/secret/path/t', ctx_size=16384),
]


def _call(client, headers, path, **json):
    return client.post(f'/api/v1/addon-runtime/fake-addon/ai/{path}', headers=headers,
                       json={'capability': 'text.generate', 'messages': [{'role': 'user', 'content': 'x'}], **json})


def test_models_list_exposes_no_path_pid_or_port(runtime_ai_api, monkeypatch):
    """目的: Add-on へ渡す一覧に、表示名・alias・runtime・起動中か・思考/画像の対応・文脈だけを出し、パス・PID・ポートを漏らさない。
    根拠: 利用者「ControlDeck で使える LLM はなんでも使えるように」（2026-12-19）。内部の置き場所は Add-on に要らない。"""
    from app.models_mgmt import local_llm
    client, headers, _ = runtime_ai_api
    monkeypatch.setattr(local_llm, 'list_instances', lambda **kw: [dict(i) for i in _PICK])
    response = client.get('/api/v1/addon-runtime/fake-addon/ai/models', headers=headers)
    assert response.status_code == 200
    rows = response.json()['models']
    assert [r['alias'] for r in rows] == ['maya-x', 'strata-q']          # 文書専用の VLM は出さない
    assert rows[1]['loaded'] is True and rows[1]['vision'] is True and rows[1]['thinking'] is True
    assert rows[0]['display_name'] == 'Maya X' and rows[1]['context_tokens'] == 262144
    assert '/secret' not in response.text and '18103' not in response.text and 'port' not in response.text


def test_chosen_alias_is_started_and_called(runtime_ai_api, monkeypatch):
    """目的: model で選んだ alias が、既定の選択ではなくそのモデルで、既存の受け入れ（ensure_ready）を通って呼ばれる。"""
    from app.models_mgmt import gateway, local_llm
    from app.models_mgmt import ai_gateway
    client, headers, provider = runtime_ai_api
    monkeypatch.setattr(local_llm, 'find', lambda alias: next((dict(i) for i in _PICK if i['alias'] == alias), None))
    monkeypatch.setattr(ai_gateway, 'require_local_target', lambda target: None)
    from app.addon_runtime import ai as addon_ai
    monkeypatch.setattr(addon_ai, 'require_local_target', lambda t: None)
    started = []
    async def acquire(*a): return object(), 'lease', object()
    async def release(*a): pass
    async def ensure_ready(alias, **kw):
        started.append(alias)
        return True
    monkeypatch.setattr(gateway, '_acquire_gateway_lease', acquire)
    monkeypatch.setattr(gateway, '_release_gateway_lease', release)
    monkeypatch.setattr(local_llm, 'ensure_ready', ensure_ready)
    response = _call(client, headers, 'complete', model='maya-x')
    assert response.status_code == 200, response.text
    assert started == ['maya-x'] and provider.requests[-1].model == 'maya-x'
    assert provider.requests[-1].base_url == 'http://127.0.0.1:18103/v1'


@pytest.mark.parametrize('alias,status', [('cloud:gpt', 400), ('no-such', 400), ('table-vlm', 400)])
def test_unregistered_cloud_or_doc_alias_is_refused(runtime_ai_api, monkeypatch, alias, status):
    from app.models_mgmt import local_llm
    client, headers, provider = runtime_ai_api
    monkeypatch.setattr(local_llm, 'find', lambda a: next((dict(i) for i in _PICK if i['alias'] == a), None))
    n = len(provider.requests)
    response = _call(client, headers, 'complete', model=alias)
    assert response.status_code == status and alias in response.text
    assert len(provider.requests) == n


def test_alias_not_verifiable_as_local_is_403(runtime_ai_api, monkeypatch):
    from app.models_mgmt import local_llm
    client, headers, provider = runtime_ai_api
    monkeypatch.setattr(local_llm, 'find', lambda a: next((dict(i) for i in _PICK if i['alias'] == a), None))
    response = _call(client, headers, 'complete', model='maya-x')   # /secret/path/maya は実在しない
    assert response.status_code == 403 and 'maya-x' in response.text and '/secret' not in response.text


def test_vision_needs_a_vision_model(runtime_ai_api, monkeypatch):
    from app.models_mgmt import local_llm
    client, headers, _ = runtime_ai_api
    monkeypatch.setattr(local_llm, 'find', lambda a: next((dict(i) for i in _PICK if i['alias'] == a), None))
    png = 'data:image/png;base64,' + __import__('base64').b64encode(b'x').decode()
    response = client.post('/api/v1/addon-runtime/fake-addon/ai/complete', headers=headers, json={
        'capability': 'vision.analyze', 'model': 'maya-x',
        'messages': [{'role': 'user', 'content': [{'type': 'image_url', 'image_url': {'url': png}}]}]})
    assert response.status_code == 400
