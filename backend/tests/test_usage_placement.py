"""用途ごとの「どの機械で動かすか」の割り当て（models_mgmt/usage_placement.py）。

目的:
(1) 用途ごとに候補の順番が変わる（local・prefer・only）。auto と割り当て無しは今の動きのまま
(2) prefer は先頭の機械が使えなければ今の動き（この PC）へ、only は理由つきの 503（Retry-After）で、この PC へ落とさない
(3) 鍵の会話・守る資料では外部の機械を使わない（prefer は飛ばす・only は 403）
(4) 呼び手の名乗り（X-LLM-Usage・識別ヘッダ・addon id）から用途が決まり、addon:<id> → addon → other の順に引ける
(5) 別名のモデル（ノード側の alias）へ読み替えて送る。node_only・手元だけのモデル（PR #1198）と食い違わない
(6) OpenCode の子エージェントの依頼は、OpenCode が自分で付ける親の会話の番号で見分け、「子エージェント」の割り当てへ行く。割り当てが無ければ OpenCode と同じ
根拠: 2026-12-21 利用者「推論 PC でも使えるが、作業によってはゲーム PC 側へ出すようにする」。モデル単位の node_only は全部か無しかだった。
対象: feature:ai-gateway, api:PUT /api/v1/models/usage-placement/{usage}, file:backend/app/models_mgmt/usage_placement.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/addon_runtime/ai.py
評価: test_inference_nodes と同じ模擬ノード。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models_mgmt import node_only, node_router, nodes, usage_placement
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import _register, mocks  # noqa: F401 - fixture

# OpenCode 2.7.0 が実際に送った見出し（偽のモデルのサーバーで写した物。番号だけ短くした）
OPENCODE = {"x-control-deck-client": "opencode", "x-opencode-session": "ses_a", "x-opencode-session-id": "ses_a", "x-session-affinity": "ses_a", "x-session-id": "ses_a"}
CHILD = {**OPENCODE, "x-opencode-session-id": "ses_b", "x-opencode-parent-session-id": "ses_a", "x-parent-session-id": "ses_a"}


def _local(model):
    return node_router.Candidate(nodes.LOCAL_ID, None, False, 1, 0.0, False, 30000.0, True)


@pytest.fixture(autouse=True)
def local_has_model(monkeypatch):
    monkeypatch.setattr(node_router, "_local_candidate", _local)
    node_only.set_flag("mock-m", False)
    nodes.put_raw_setting("usage_placement", None)
    yield
    node_only.set_flag("mock-m", False)
    nodes.put_raw_setting("usage_placement", None)


def _plan(usage, model="mock-m", confidential=False):
    return node_router.plan_sync(model, "chat", confidential, usage=usage)


def _ids(plan):
    return [c.id for c in plan] if plan is not None else None


def test_unassigned_and_auto_keep_todays_order(mocks):
    _register(mocks(), "game")
    base = _ids(node_router.plan_sync("mock-m", "chat", False))
    assert _ids(_plan("assistant")) == base
    usage_placement.set_placement("assistant", "auto")
    assert _ids(_plan("assistant")) == base
    assert not usage_placement.has_active()


def test_order_changes_per_usage(mocks):
    _register(mocks(), "game")
    usage_placement.set_placement("assistant", "prefer", "game")
    usage_placement.set_placement("opencode", "local")
    usage_placement.set_placement("nexarch", "only", "game")
    assert _ids(_plan("assistant")) == ["game", nodes.LOCAL_ID]
    assert _plan("opencode") is None                      # この PC だけ（ノードは関わらない）
    plan = _plan("nexarch")
    assert _ids(plan) == ["game"] and plan[0].wait        # その機械だけ・枠が埋まれば待つ
    assert _ids(_plan("research")) == _ids(node_router.plan_sync("mock-m", "chat", False))   # 割り当ての無い用途は今のまま


def test_prefer_falls_back_and_only_refuses_without_local(mocks):
    node = _register(mocks(), "game", on_demand=True)
    usage_placement.set_placement("assistant", "prefer", "game")
    usage_placement.set_placement("nexarch", "only", "game")
    nodes.report_busy(node, "gaming")
    assert _ids(_plan("assistant")) == [nodes.LOCAL_ID]
    with pytest.raises(HTTPException) as exc:
        _plan("nexarch")
    assert exc.value.status_code == 503 and exc.value.headers["Retry-After"] and "この PC へは回しません" in exc.value.detail


def test_confidential_never_reaches_external_machine(mocks):
    _register(mocks(), "ext", trust="external")
    usage_placement.set_placement("assistant", "prefer", "ext")
    usage_placement.set_placement("nexarch", "only", "ext")
    assert nodes.LOCAL_ID in _ids(_plan("assistant", confidential=True)) and "ext" not in _ids(_plan("assistant", confidential=True))
    with pytest.raises(HTTPException) as exc:
        _plan("nexarch", confidential=True)
    assert exc.value.status_code == 403


def test_model_alias_is_rewritten_for_the_node(mocks):
    m = mocks(models=("radiance-x",))
    _register(m, "game")
    usage_placement.set_placement("assistant", "only", "game", "radiance-x")
    plan = _plan("assistant", model="strata-y")
    assert plan[0].model == "radiance-x"
    response = asyncio.run(node_router.dispatch(None, {"model": "strata-y", "messages": []}, plan, confidential=False))
    assert response.status_code == 200 and m.hits == 1


def test_local_mode_respects_node_only_and_hand_only_models(mocks):
    _register(mocks(), "game")
    usage_placement.set_placement("assistant", "local")
    node_only.set_flag("mock-m", True)
    with pytest.raises(HTTPException) as exc:
        _plan("assistant")
    assert exc.value.status_code == 409


def test_usage_names(mocks):
    assert usage_placement.usage_of_headers({"x-llm-usage": "nexarch"}) == "nexarch"
    assert usage_placement.usage_of_headers({"x-llm-usage": "addon:taleforge"}) == "addon:taleforge"
    assert usage_placement.usage_of_headers({"x-llm-usage": "bogus!"}) == "other"
    assert usage_placement.usage_of_headers({"x-control-deck-client": "opencode"}) == "opencode"
    assert usage_placement.usage_of_headers({"x-control-deck-client": "workflows"}) == "workflow"
    assert usage_placement.usage_of_headers({}) == "other"
    assert usage_placement.usage_of_headers({"x-llm-usage": "noesis"}) == "noesis"
    assert usage_placement.usage_of_headers({"x-llm-priority": "background"}) == "noesis"       # 名乗りの無い Noesis
    assert usage_placement.usage_of_headers({"x-llm-priority": "background", "x-control-deck-client": "assistant"}) == "assistant"


def test_lookup_chain_addon_then_group_then_other(mocks):
    _register(mocks(), "game")
    usage_placement.set_placement("other", "local")
    assert usage_placement.resolve("addon:taleforge")["mode"] == "local"
    usage_placement.set_placement("addon", "prefer", "game")
    assert usage_placement.resolve("addon:taleforge")["mode"] == "prefer"
    usage_placement.set_placement("addon:taleforge", "only", "game")
    assert usage_placement.resolve("addon:taleforge")["mode"] == "only"
    assert usage_placement.resolve("addon:other-one")["mode"] == "prefer"
    assert usage_placement.wants_nodes("addon:taleforge")


def test_validation_and_node_delete_resets(mocks):
    node = _register(mocks(), "game")
    with pytest.raises(usage_placement.PlacementError):
        usage_placement.set_placement("assistant", "prefer", "nope")
    with pytest.raises(usage_placement.PlacementError):
        usage_placement.set_placement("assistant", "prefer", "game", "not-served")
    with pytest.raises(usage_placement.PlacementError):
        usage_placement.set_placement("???", "local")
    usage_placement.set_placement("assistant", "prefer", "game")
    nodes.delete(node["id"])
    assert usage_placement.resolve("assistant")["mode"] == "auto"


def test_addon_ai_prefer_goes_to_node_then_local_when_down(mocks):
    from app.addon_runtime import ai
    from app.models_mgmt.ai_gateway import AITarget
    from app.models_mgmt.runtime_provider import RuntimeChatRequest

    m = mocks()
    node = _register(m, "game", on_demand=True)
    usage_placement.set_placement("addon:taleforge", "prefer", "game")
    target = AITarget(base_url="http://127.0.0.1:1/v1", model="mock-m", gateway_managed=True)
    req = RuntimeChatRequest(base_url=target.base_url, model="mock-m", messages=[{"role": "user", "content": "hi"}],
                             local_only=True, thinking=False, disable_thinking=True)
    request = SimpleNamespace(state=SimpleNamespace(), headers={}, path_params={"addon_id": "taleforge"})
    content, proof = asyncio.run(ai._complete_via_nodes(target, req, request, allow_local=True))   # noqa: SLF001
    assert content == "from-mock" and m.hits == 1
    nodes.report_busy(node, "gaming")
    assert asyncio.run(ai._complete_via_nodes(target, req, request, allow_local=True)) is None       # この PC の従来の道へ


def test_embedding_role_reorders_without_rewriting_model(mocks):
    m = mocks()
    _register(m, "game")
    nodes.set_models("game", ["mock-m"])
    nodes._remember_infer("game", {"emb-1": {"role": "embedding", "dim": 0}})            # noqa: SLF001
    usage_placement.set_placement("noesis", "only", "game")
    plan = node_router.plan_sync("emb-1", "batch", False, role="embedding", usage="noesis")
    assert _ids(plan) == ["game"] and not plan[0].model
    usage_placement.set_placement("noesis", "local")
    assert node_router.plan_sync("emb-1", "batch", False, role="embedding", usage="noesis") is not None


def test_chain_conditions_last_resort_and_log(mocks):
    m = mocks()
    g1 = _register(m, "game")
    usage_placement.set_chain("assistant", [{"node": "game", "model": "", "when": ["no_game", "free_slot"]}], "refuse")
    plan = _plan("assistant")
    assert _ids(plan) == ["game"] and not plan[0].wait
    logged = node_router.decisions()[-1]
    assert logged["usage"] == "assistant" and logged["placement"][0]["picked"] and "slots" in logged["placement"][0]["ledger"]
    nodes.state("game").inflight = 2                                     # 枠が埋まる → 条件に合わない → 断る（待たない）
    with pytest.raises(HTTPException) as exc:
        _plan("assistant")
    assert exc.value.status_code == 503 and "条件" in exc.value.detail and not (exc.value.headers or {}).get("Retry-After")
    nodes.state("game").inflight = 0
    usage_placement.set_chain("assistant", [{"node": "game", "model": "", "when": ["no_game"]}], "local")
    nodes.report_busy(g1, "gaming")
    assert _ids(_plan("assistant")) == [nodes.LOCAL_ID]                  # 最後の手段: この PC
    usage_placement.set_chain("assistant", [{"node": "game", "model": "", "when": []}], "wait")
    with pytest.raises(HTTPException) as exc:
        _plan("assistant")
    assert exc.value.headers["Retry-After"]                              # 待つ（Retry-After）


def test_child_usage_inherits_parent_and_defaults_unchanged(mocks):
    _register(mocks(), "game")
    base = _ids(node_router.plan_sync("mock-m", "chat", False))
    usage_placement.set_placement("assistant", "only", "game")
    assert _ids(_plan("research")) == ["game"] and _ids(_plan("opencode")) == ["game"]     # 子は親に従う
    usage_placement.set_placement("research", "local")
    assert _plan("research") is None and _ids(_plan("opencode")) == ["game"]
    usage_placement.set_placement("assistant", "auto"); usage_placement.set_placement("research", "auto")
    assert _ids(_plan("research")) == base


def test_stale_ledger_value_blocks_conditional_candidate(mocks):
    _register(mocks(), "game")
    usage_placement.set_chain("assistant", [{"node": "game", "model": "", "when": ["no_game"]}], "refuse")
    nodes.state("game").last_checked -= 600                              # 10 分前の値 = 分からない → 安全側で使わない
    with pytest.raises(HTTPException) as exc:
        _plan("assistant")
    assert "古い" in exc.value.detail


def test_subagent_usage_follows_opencode_then_assistant(mocks):
    _register(mocks(), "game")
    usage_placement.set_placement("assistant", "only", "game")
    assert usage_placement.resolve("subagent")["from"] == "assistant"
    usage_placement.set_placement("opencode", "local")
    assert usage_placement.resolve("subagent")["from"] == "opencode"
    assert usage_placement.usage_of_headers({"x-llm-usage": "subagent"}) == "subagent"


def test_opencode_child_is_told_from_its_parent_by_the_session_header():
    """子の会話の依頼だけが subagent。名乗り（Nexarch の担い手など）が先で、OpenCode と名乗らない相手の同じ見出しは見ない。"""
    of = usage_placement.usage_of_headers
    fork = {**OPENCODE, "x-opencode-session-id": "ses_c"}          # 分岐した会話: 番号は違うが、親の会話の番号は付かない
    assert [of(OPENCODE), of(fork), of(CHILD)] == ["opencode", "opencode", "subagent"]
    assert of({**CHILD, "x-opencode-parent-session-id": " "}) == "opencode"
    assert of({**CHILD, "x-llm-usage": "nexarch"}) == "nexarch"
    mark = {"x-opencode-parent-session-id": "ses_a"}
    assert [of(mark), of({**mark, "x-control-deck-client": "assistant"}), of({**mark, "x-llm-priority": "background"})] == ["other", "assistant", "noesis"]


def test_opencode_child_goes_to_its_own_machine(admin_client, mocks):
    """ゲートウェイの口から: 親と子が、それぞれの割り当ての機械へ行き、答えた機械の記録も分かれる。子の割り当てを外すと、親と同じ機械へ戻る。"""
    far, near = mocks(), mocks()
    _register(far, "game"), _register(near, "mac")
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]

    def ask(headers, model="mock-m") -> tuple[int, int]:
        before = far.hits, near.hits
        reply = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}", **headers},
                                  json={"model": model, "messages": [{"role": "user", "content": "hi"}]})
        assert reply.status_code == 200
        return far.hits - before[0], near.hits - before[1]

    usage_placement.set_placement("opencode", "only", "mac")
    assert [ask(OPENCODE), ask(CHILD)] == [(0, 1), (0, 1)]
    usage_placement.set_placement("subagent", "only", "game")
    assert [ask(OPENCODE), ask(CHILD)] == [(0, 1), (1, 0)]
    assert [node_router.answered(usage, "mock-m", 0) for usage in ("opencode", "subagent")] == [("mac", "mock-m"), ("game", "mock-m")]
    assert ask(CHILD, "auto") == (1, 0) and node_router.answered("subagent", "auto", 0) == ("game", "mock-m")          # 頼んだ名前と、動いたモデルの名前
    usage_placement.set_placement("subagent", "auto")
    assert ask(CHILD) == (0, 1)


def test_machine_name_is_display_only_and_ledger_prefers_newer_card(mocks):
    from app.models_mgmt import machine_ledger

    assert nodes.set_self_name("Prometheus") == "Prometheus" and nodes.LOCAL_ID == "local"
    assert machine_ledger.local_entry()["name"] == "Prometheus" and machine_ledger.local_entry()["id"] == "local"
    nodes.set_self_name("")
    assert machine_ledger.local_entry()["name"] == "この機械"
    probe = {"last_checked": 100.0, "status": "up", "game": False, "age_s": 1, "fresh": True}
    import time as _t
    card = {"last_checked": _t.time(), "status": "asleep", "game": False}
    assert machine_ledger.newer(probe, card)["source"] == "board" and machine_ledger.newer(probe, card)["status"] == "asleep"
    assert machine_ledger.newer({**probe, "last_checked": _t.time() + 5}, card)["source"] == "probe"


def test_abort_posts_a_state_card_only(mocks, monkeypatch):
    from app.models_mgmt import node_board

    m = mocks()
    node = _register(m, "game")
    posted = []
    monkeypatch.setattr(node_board, "_enabled", lambda: True)
    monkeypatch.setattr("app.board.outbox.enqueue", lambda post: posted.append(post) or True)
    nodes.report_busy(node, "gaming")
    node_router._announce_abort(node_router._remote_candidate(nodes.get("game"), "mock-m"), "mock-m")   # noqa: SLF001
    assert posted and posted[0]["body"]["event"] == "node_task_aborted" and "messages" not in str(posted[0])
