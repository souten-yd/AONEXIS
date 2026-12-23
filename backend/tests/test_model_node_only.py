"""モデルごとの設定「この PC では動かさない（別の機械のノードだけで使う）」。

目的:
(1) 入のモデルは、ゲートウェイの振り分けがこの PC のインスタンスを候補に入れず、自動でも載せない（local_llm.ensure_ready が起こさない）こと
(2) ノードがゲーム中・外れている・持っていないとき、この PC へ落ちずに 503 + Retry-After（あとで再試行）を返すこと
(3) ノードの枠（並列数）が埋まっているときは、断らず枠が空くまで待つこと（上限を超えたら 503 + Retry-After）
(4) 切（既定）のモデルは今までどおり（ノードが外れたらこの PC へ落ちる）こと。守る資料（is_hand）の決まりは変えないこと
(5) Add-on 用 AI（TaleForge など）も、この PC の受け入れ・起動を通さずノードへ回り、来歴にどのノードが答えたかが入ること
根拠: 2026-12-20 利用者「ゲーム PC 側へ委譲したい。メイン PC（推論 PC）は別で使いたい」。従来はノードが外れると推論 PC で Strata を自動で載せ、
GPU を使っていた。Add-on 用 AI は実インスタンスを直に叩くため、ノードがあっても通らなかった。
対象: feature:ai-gateway, api:PUT /api/v1/models/node-only/{alias}, file:backend/app/models_mgmt/node_only.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/addon_runtime/ai.py
評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models_mgmt import node_only, node_router, nodes
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import Mock, _register, mocks  # noqa: F401 - fixture


def _local(model):
    return node_router.Candidate(nodes.LOCAL_ID, None, False, 1, 0.0, False, 30000.0, True)


@pytest.fixture(autouse=True)
def local_has_model(monkeypatch):
    """この PC にもそのモデルがある（推論 PC とゲーム PC の両方に登録されている状況）。"""
    monkeypatch.setattr(node_router, "_local_candidate", _local)
    node_only.set_flag("mock-m", False)
    yield
    node_only.set_flag("mock-m", False)


def _plan(model="mock-m", intent="batch", confidential=False):
    return node_router.plan_sync(model, intent, confidential)


def test_off_keeps_local_as_fallback_and_on_removes_it(mocks):
    _register(mocks(), "game")
    assert nodes.LOCAL_ID in [c.id for c in _plan()]                 # 切: 今までどおり候補にこの機械が入る
    node_only.set_flag("mock-m", True)
    assert [c.id for c in _plan()] == ["game"]                         # 入: ノードだけ


def test_on_never_falls_back_to_local_when_node_is_gaming_or_down(mocks):
    m = mocks()
    node = _register(m, "game", on_demand=True)
    node_only.set_flag("mock-m", True)
    nodes.report_busy(node, "gaming")
    with pytest.raises(HTTPException) as exc:
        _plan()
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"]
    assert "この PC へは回しません" in exc.value.detail
    # 切なら、同じ状況でこの機械へ落ちる（従来の動き）
    node_only.set_flag("mock-m", False)
    assert [c.id for c in _plan()] == [nodes.LOCAL_ID]
    # 守る資料でも同じ（手元のノードが無ければ 503。この機械へも回さない）
    node_only.set_flag("mock-m", True)
    with pytest.raises(HTTPException) as exc:
        _plan(confidential=True)
    assert exc.value.status_code == 503


def test_on_without_any_node_is_503_not_local(mocks):
    node_only.set_flag("mock-m", True)
    with pytest.raises(HTTPException) as exc:
        _plan()
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"]


def test_dispatch_goes_to_node_and_busy_answer_is_retry_later_not_local(mocks):
    m = mocks()
    _register(m, "game", on_demand=True)
    node_only.set_flag("mock-m", True)
    response = asyncio.run(node_router.dispatch(None, {"model": "mock-m", "messages": []}, _plan(), confidential=False))
    assert json.loads(response.body)["choices"][0]["message"]["content"] == "from-mock"
    m.mode = "busy_503"                                                # ゲームが始まった（応答で busy を受ける）
    plan = _plan()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(node_router.dispatch(None, {"model": "mock-m", "messages": []}, plan, confidential=False))
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"]


def test_full_slots_wait_for_a_free_slot_then_go(mocks, monkeypatch):
    monkeypatch.setattr(node_router, "NODE_ONLY_POLL_S", 0.02)
    m = mocks()
    _register(m, "game", slots=1)
    node_only.set_flag("mock-m", True)
    st = nodes.state("game")

    async def scenario():
        st.inflight = 1                                               # 1 本埋まっている
        plan = _plan()
        task = asyncio.create_task(node_router.dispatch(None, {"model": "mock-m", "messages": []}, plan, confidential=False))
        await asyncio.sleep(0.15)
        assert not task.done() and m.hits == 0                        # 断らず、送らず、待っている
        st.inflight = 0                                               # 枠が空いた
        return await asyncio.wait_for(task, 5)

    response = asyncio.run(scenario())
    assert response.status_code == 200 and m.hits == 1


def test_full_slots_over_the_wait_limit_is_503_retry_after(mocks, monkeypatch):
    monkeypatch.setattr(node_router, "NODE_ONLY_POLL_S", 0.02)
    monkeypatch.setattr(node_router, "NODE_ONLY_WAIT_S", 0.1)
    m = mocks()
    _register(m, "game", slots=1)
    node_only.set_flag("mock-m", True)
    nodes.state("game").inflight = 1
    with pytest.raises(HTTPException) as exc:
        asyncio.run(node_router.dispatch(None, {"model": "mock-m", "messages": []}, _plan(), confidential=False))
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"] and m.hits == 0


def test_off_does_not_wait_on_full_slots(mocks, monkeypatch):
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: None)       # この PC に無いモデル（従来の「ノードだけ」）
    m = mocks()
    _register(m, "game", slots=1)
    nodes.state("game").inflight = 1
    response = asyncio.run(node_router.dispatch(None, {"model": "mock-m", "messages": []}, _plan(), confidential=False))
    assert response.status_code == 200                                 # 切は従来どおり（待たずに送る）


def test_ensure_ready_does_not_start_a_node_only_model(monkeypatch):
    from app.models_mgmt import local_llm

    started: list[str] = []
    monkeypatch.setattr(local_llm, "find", lambda alias: {"alias": alias, "runtime": "strata", "loaded": False})
    monkeypatch.setattr(local_llm, "module_for", lambda runtime: SimpleNamespace(ensure_ready=lambda *a, **k: started.append("x")))
    node_only.set_flag("mock-m", True)
    assert asyncio.run(local_llm.ensure_ready("mock-m")) is False and started == []


def test_internal_generation_goes_through_gateway_for_node_only(monkeypatch):
    from app.models_mgmt import gateway

    monkeypatch.setattr(gateway, "upstream_base", lambda: "")
    base = gateway.base_url()
    node_only.set_flag("mock-m", True)
    assert gateway.resolve_internal_target(base, "mock-m") == (base, "mock-m")


def test_api_toggle_validates_audits_and_lists(admin_client, monkeypatch):
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "find", lambda alias: {"alias": alias} if alias == "mock-m" else None)
    r = admin_client.put("/api/v1/models/node-only/mock-m", json={"enabled": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and node_only.is_on("mock-m")
    assert admin_client.get("/api/v1/models/node-only").json()["aliases"] == ["mock-m"]
    assert admin_client.put("/api/v1/models/node-only/unknown", json={"enabled": True}, headers=CSRF_HEADERS).status_code == 404
    admin_client.put("/api/v1/models/node-only/mock-m", json={"enabled": False}, headers=CSRF_HEADERS)
    assert not node_only.is_on("mock-m")


def _request():
    return SimpleNamespace(state=SimpleNamespace(), headers={})


def test_addon_ai_goes_to_hand_node_with_provenance_and_waits_503_when_gaming(mocks):
    from app.addon_runtime import ai
    from app.models_mgmt.ai_gateway import AITarget
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    m = mocks()
    node = _register(m, "game", on_demand=True)
    node_only.set_flag("mock-m", True)
    target = AITarget(base_url="http://127.0.0.1:1/v1", model="mock-m", gateway_managed=True)
    req = RuntimeChatRequest(base_url=target.base_url, model="mock-m", messages=[{"role": "user", "content": "hi"}],
                             local_only=True, thinking=False, disable_thinking=True)
    content, proof = asyncio.run(ai._complete_via_nodes(target, req, _request()))    # noqa: SLF001
    assert content == "from-mock" and m.hits == 1
    assert proof["execution_policy"] == "local_only" and proof["revision_kind"] == "hand_node_v1" and proof["model_ref"]
    nodes.report_busy(node, "gaming")
    with pytest.raises(HTTPException) as exc:
        asyncio.run(ai._complete_via_nodes(target, req, _request()))                 # noqa: SLF001
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"]


def test_work_inside_the_server_may_pass_a_request_without_state(mocks):
    """目的: サーバーの中の仕事（Job）が渡す代わりの request でも、手元のノードへ流せること。根拠: 2026-12-23、特許の調査とナレッジの要点が Mac で
    「no attribute 'state'」になった。対象: file:backend/app/addon_runtime/ai.py。評価: 接続を見る口だけの request で答えが返る。"""
    from app.addon_runtime import ai
    from app.models_mgmt.ai_gateway import AITarget
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    class JobRequest:
        async def is_disconnected(self):
            return False

    _register(mocks(), "game", on_demand=True)
    node_only.set_flag("mock-m", True)
    target = AITarget(base_url="http://127.0.0.1:1/v1", model="mock-m", gateway_managed=True)
    req = RuntimeChatRequest(base_url=target.base_url, model="mock-m", messages=[{"role": "user", "content": "hi"}],
                             local_only=True, thinking=False, disable_thinking=True)
    assert asyncio.run(ai._complete_via_nodes(target, req, JobRequest()))[0] == "from-mock"          # noqa: SLF001


def test_addon_can_name_a_model_only_a_hand_node_has(mocks, monkeypatch):
    """目的: この PC に登録が無く、手元のノードだけが持つモデル（ゲーム PC の Radiance 版）を Add-on が alias で選べ、
    ノードへ回ること（以前は 400 で選べず、既定の選択へ落ちていた）。手元でないノードのモデルは選べない。
    対象: file:backend/app/models_mgmt/ai_gateway.py, file:backend/app/models_mgmt/node_only.py, file:backend/app/addon_runtime/ai.py"""
    from app.addon_runtime import ai
    from app.models_mgmt import ai_gateway, local_llm
    from app.models_mgmt.ai_gateway import AIModelRejected
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    m = mocks()
    _register(m, "game", on_demand=True)
    assert node_only.via_nodes("mock-m") and not node_only.is_on("mock-m")
    assert [r["alias"] for r in ai_gateway.addon_selectable_models()] == ["mock-m"]
    target = ai_gateway.resolve_addon_model("mock-m", "text.generate")
    assert target.model == "mock-m" and target.gateway_managed
    with pytest.raises(AIModelRejected):
        ai_gateway.resolve_addon_model("nothing-here", "text.generate")
    req = RuntimeChatRequest(base_url=target.base_url, model="mock-m", messages=[{"role": "user", "content": "hi"}],
                             local_only=True, thinking=False, disable_thinking=True)
    content, proof = asyncio.run(ai._complete_with_host_admission(target, req, _request()))   # noqa: SLF001
    assert content == "from-mock" and m.hits == 1 and proof["revision_kind"] == "hand_node_v1"


def test_addon_cannot_name_a_model_of_a_non_hand_node(mocks, monkeypatch):
    from app.models_mgmt import ai_gateway, local_llm
    from app.models_mgmt.ai_gateway import AIModelRejected

    monkeypatch.setattr(local_llm, "find", lambda alias: None)
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    _register(mocks(), "far", trust="external", key="")
    assert not node_only.via_nodes("mock-m") and ai_gateway.addon_selectable_models() == []
    with pytest.raises(AIModelRejected):
        ai_gateway.resolve_addon_model("mock-m", "text.generate")
