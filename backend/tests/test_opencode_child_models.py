"""子エージェントのモデルと同時数（child_models・権限プラグインの上限・設定の保存）。

目的: 同時 1 のモデルを親と裏の子が取り合って先頭の再利用が 0 になる問題（2026-12-20 本番）を、
(1) 子を別の機械のモデルへ回せること、(2) 同じモデルへ流す子をスロット数までにすること、で防ぐ。
(3) 「子エージェント」の割り当て（設定 › AI を動かす場所）があれば、上限・順番待ち・カードの機械が、子の行き先で決まること。
根拠: docs/ISSUES.md「子エージェントがモデルのスロットを取り合う」。
対象: feature:opencode, file:backend/app/integrations/opencode/child_models.py, file:backend/app/models_mgmt/node_router.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.integrations.opencode import child_models
from tests.test_inference_nodes import _register, mocks  # noqa: F401

PLUGIN = Path(__file__).resolve().parents[1] / "app" / "integrations" / "opencode" / "plugins" / "controldeck-permission"


def _node(script: str) -> str:
    result = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def world(monkeypatch):
    """この PC の同時 1 のモデル（maya）と、手元のノードのモデル（radiance-x）、外部のノードのモデル（far-x）。"""
    local = {"alias": "maya", "runtime": "maya-s", "port": 8106}
    state = {"up": {"radiance-x"}, "slots": {"maya": 1}}
    monkeypatch.setattr(child_models, "_is_local_instance", lambda a: a == "maya")
    monkeypatch.setattr(child_models, "slots_for", lambda m: state["slots"].get(str(m).removeprefix("controldeck/"), 1))
    monkeypatch.setattr(child_models, "usable_now", lambda m: m in state["up"] or m == "maya")
    rows = [
        {"alias": "maya", "label": "maya", "kind": "local", "machine": "この PC", "cost": "free", "tier": "local"},
        {"alias": "radiance-x", "label": "radiance-x", "kind": "node", "machine": "game", "cost": "free", "tier": "local"},
        {"alias": "far-x", "label": "far-x", "kind": "node", "machine": "far", "cost": "free", "tier": "external"},
        {"alias": "pod-x", "label": "pod-x", "kind": "runpod", "machine": "RunPod", "cost": "paid", "tier": "external"},
        {"alias": "cloud:openrouter/x/y", "label": "x/y", "kind": "cloud", "machine": "openrouter", "cost": "paid", "tier": "external"}]
    monkeypatch.setattr(child_models, "choices", lambda: rows)
    monkeypatch.setattr(child_models, "machine_of", lambda m: "この PC" if m in ("maya", "") else "game")
    monkeypatch.setattr(child_models, "_tier", lambda m: next((r["tier"] for r in rows if r["alias"] == m), "external"))
    state["rows"] = rows
    state["up"].update({"pod-x", "cloud:openrouter/x/y"})
    return state


def test_parent_mode_keeps_child_on_parent_model(world):
    assert child_models.plan({"child_mode": "parent"}, "maya")["model"] == ""


def test_specified_model_used_when_up(world):
    got = child_models.plan({"child_mode": "model", "child_model": "radiance-x"}, "maya")
    assert got["model"] == "radiance-x" and got["machine"] == "game" and not got["fallback"]


def test_specified_model_down_falls_back_to_parent_by_default(world):
    world["up"].clear()
    got = child_models.plan({"child_mode": "model", "child_model": "radiance-x"}, "maya")
    assert got["model"] == "" and got["fallback"] and "親のモデルへ戻" in got["reason"]


def test_specified_model_down_can_wait(world):
    world["up"].clear()
    got = child_models.plan({"child_mode": "model", "child_model": "radiance-x", "child_unavailable": "wait"}, "maya")
    assert got["model"] == "radiance-x" and not got["fallback"]


def test_auto_goes_to_other_model_only_when_parent_has_one_slot(world):
    settings = {"child_mode": "auto", "child_candidates": ["radiance-x"]}
    assert child_models.plan(settings, "maya")["model"] == "radiance-x"
    world["slots"]["maya"] = 8
    assert child_models.plan(settings, "maya")["model"] == ""      # 8 スロットなら今のまま


def test_auto_skips_down_candidates_then_runs_one_at_a_time(world):
    world["up"].clear()
    got = child_models.plan({"child_mode": "auto", "child_candidates": ["radiance-x"]}, "maya")
    assert got["model"] == "" and got["fallback"]


def test_confidential_never_picks_external_machine(world):
    world["up"].add("far-x")
    got = child_models.plan({"child_mode": "auto", "child_candidates": ["far-x", "radiance-x"]}, "maya", confidential=True)
    assert got["model"] == "radiance-x"
    got = child_models.plan({"child_mode": "model", "child_model": "far-x"}, "maya", confidential=True)
    assert got["model"] == "" and got["fallback"] and "親のモデルへ戻しました" in got["reason"]
    for external in ("pod-x", "cloud:openrouter/x/y"):       # RunPod・クラウドも鍵の会話では断る
        got = child_models.plan({"child_mode": "model", "child_model": external}, "maya", confidential=True)
        assert got["model"] == "" and got["locked"]
    got = child_models.plan({"child_mode": "model", "child_model": "radiance-x"}, "maya", confidential=True)
    assert got["model"] == "radiance-x"                       # home_lan の手元のノードは選べる


def test_without_key_any_destination_can_be_specified(world):
    world["up"].add("far-x")
    for target in ("pod-x", "cloud:openrouter/x/y", "far-x"):
        got = child_models.plan({"child_mode": "model", "child_model": target}, "maya", confidential=False)
        assert got["model"] == target and not got["fallback"], target


def test_auto_never_uses_paid_destinations_unless_the_user_listed_them(world):
    world["up"].update({"pod-x", "cloud:openrouter/x/y", "radiance-x"})
    # 候補を空にすると、既定は手元の無料のノードだけ（RunPod・クラウドは入らない）
    assert child_models.plan({"child_mode": "auto"}, "maya")["model"] == "radiance-x"
    world["up"].discard("radiance-x")
    got = child_models.plan({"child_mode": "auto"}, "maya")
    assert got["model"] == "" and got["fallback"]             # 手元が使えなくても有料へ勝手に出ない
    # 利用者が候補に入れたときだけ使う
    assert child_models.plan({"child_mode": "auto", "child_candidates": ["pod-x"]}, "maya")["model"] == "pod-x"


def test_choices_label_each_destination_with_tier_and_cost(monkeypatch):
    from app.integrations.opencode import provider
    from app.models_mgmt import local_llm, nodes, runpod

    monkeypatch.setattr(local_llm, "llm_instances", lambda: [{"alias": "maya"}])
    monkeypatch.setattr(nodes, "list_nodes", lambda: [
        {"id": "g", "name": "ゲーム用 PC", "models": ["radiance-x"], "enabled": True},
        {"id": "p", "name": "RunPod", "models": ["pod-x"], "enabled": True, "provider": runpod.PROVIDER}])
    monkeypatch.setattr(provider, "_cloud_models_for_opencode", lambda: [{"id": "cloud:or/x", "name": "x", "provider": "openrouter"}])
    monkeypatch.setattr(child_models, "_tier", lambda m: "local" if m in ("maya", "radiance-x") else "external")
    from app.integrations.opencode import zen
    monkeypatch.setattr(zen, "configured", lambda: True)
    got = {c["alias"]: (c["kind"], c["tier"], c["cost"]) for c in child_models.choices()}
    assert got["maya"] == ("local", "local", "free")
    assert got["radiance-x"] == ("node", "local", "free")
    assert got["pod-x"] == ("runpod", "external", "paid")
    assert got["cloud:or/x"] == ("cloud", "external", "paid")
    assert got["opencode-go/glm-5.3"] == ("zen", "external", "paid")


def test_external_child_gets_no_protected_material_through_opencode_tools():
    """OpenCode から ControlDeck の知識の道具を呼ぶ側は、子のモデルが手元でも外でも常に cloud（外部）として関所へ渡る。"""
    import re
    from app.knowledge import access_gate
    from app.addons import agent_mcp

    source = Path(agent_mcp.__file__).read_text(encoding="utf-8")
    assert len(re.findall(r'consumer="cloud"', source)) >= 3 and 'consumer="local"' not in source
    protected = {"classification": "local_only"}
    assert access_gate.allowed(protected, "cloud") is False


def test_child_models_judges_nothing_itself():
    """区分の判定は caller_tier の 1 か所。child_models に cloud/手元の判定を書かない（tier の比較だけ）。"""
    text = Path(child_models.__file__).read_text(encoding="utf-8")
    assert "tier_of_target" in text and "_hand_http" not in text and "is_hand(" not in text.split("def choices")[0]


def test_apply_to_roles_respects_explicit_roles(world):
    roles = {"final_check": "gpt", "evaluate": "maya", "plan": "maya", "build": "maya"}
    out = child_models.apply_to_roles(roles, {"final_check"}, {"model": "radiance-x"})
    assert out["evaluate"] == "radiance-x"
    assert out["final_check"] == "gpt" and out["build"] == "maya"


def test_limits_group_agents_by_model(world, monkeypatch):
    monkeypatch.setattr(child_models, "shared_limit", lambda m: 1 if m == "maya" else 3)
    state = child_models.limits_for({"reviewer": "radiance-x", "developer": "", "researcher": "maya"}, "maya")
    assert state["agents"] == {"reviewer": "radiance-x", "developer": "maya", "researcher": "maya"}
    assert state["limits"] == {"maya": 1, "radiance-x": 3}


def test_shared_limit_follows_parallel_slots(monkeypatch):
    monkeypatch.setattr(child_models, "slots_for", lambda m: 1)
    assert child_models.shared_limit("maya") == 1
    monkeypatch.setattr(child_models, "slots_for", lambda m: 8)
    assert child_models.shared_limit("radiance") == 7


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_plugin_denies_second_child_on_one_slot_model_but_not_on_other_machine():
    children = {"agents": {"reviewer": "maya", "developer": "maya", "evaluator": "radiance-x"},
                "limits": {"maya": 1, "radiance-x": 3}, "running": {}, "updated_at": 0}
    script = f"""
      import {{ childLimit }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      const c = {json.dumps(children)}; const pending = [];
      const out = [];
      out.push(childLimit("reviewer", c, 1000, pending));              // 1 本目: 通す
      out.push(childLimit("developer", c, 1500, pending)?.effect);   // 同じモデルの 2 本目: 断る
      out.push(childLimit("evaluator", c, 1600, pending));             // 別の機械のモデル: 通す
      c.running = {{ reviewer: 1 }}; c.updated_at = 2;                 // ControlDeck が 1 本動いていると知らせた後
      out.push(childLimit("developer", c, 3000, pending)?.effect);
      c.running = {{}}; c.updated_at = 40;                              // 終わった後は通す
      out.push(childLimit("developer", c, 40000, pending));
      console.log(JSON.stringify(out));
    """
    assert json.loads(_node(script)) == [None, "deny", None, "deny", None]


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_plugin_names_the_machine_not_a_model_when_the_limit_is_per_machine():
    """機械ごとの上限で断るとき、機械の名前を「モデル」と呼ばない。"""
    children = {"agents": {"reviewer": "機械 game", "evaluator": "機械 game"}, "limits": {"機械 game": 1}, "running": {"evaluator": 1}, "updated_at": 0}
    script = f"""
      import {{ childLimit }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      console.log(JSON.stringify(childLimit("reviewer", {json.dumps(children)}, 1000, []).message));
    """
    assert json.loads(_node(script)).startswith("機械 game は同時 1 本まで")


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_plugin_has_no_limit_without_state():
    script = f"""
      import {{ childLimit }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      console.log(JSON.stringify([childLimit("reviewer", null), childLimit("unknown", {{agents: {{}}, limits: {{}}}})]));
    """
    assert json.loads(_node(script)) == [None, None]


def test_waiting_state_reports_queue(monkeypatch):
    from app.models_mgmt import live_stats, local_llm

    monkeypatch.setattr(local_llm, "find", lambda a: {"alias": a, "runtime": "maya-s", "port": 8106})
    monkeypatch.setattr(live_stats, "snapshot", lambda port: {"busy": 3})
    assert child_models.waiting_state("maya") == {"slots": 1, "busy": 3, "waiting": 2}
    monkeypatch.setattr(live_stats, "snapshot", lambda port: {"busy": 1})
    assert child_models.waiting_state("maya") is None


PC = {"id": "pc", "name": "推論 PC", "slots": 2}


@pytest.fixture
def placed(world, monkeypatch):
    """「子エージェント」の割り当て。state["subagent"] が子の行き先、state["home"] が親の居場所（None はこの機械）。on を False にすると割り当てなし。"""
    from app.models_mgmt import node_router, nodes, usage_placement

    state = {"on": True, "subagent": node_router.Outlook(PC, "small"), "home": None}
    monkeypatch.setattr(node_router, "look", lambda model, usage, **_: state[usage])
    monkeypatch.setattr(node_router, "destination", lambda model, usage="": state["home"])
    monkeypatch.setattr(node_router, "_answers", {})
    monkeypatch.setattr(usage_placement, "resolve", lambda usage: {"chain": [{"node": "pc", "model": "small", "when": []}], "last": "auto", "mode": "prefer", "from": "subagent"}
                        if state["on"] and usage == "subagent" else {"chain": [], "last": "auto", "mode": "auto", "from": ""})
    monkeypatch.setattr(nodes, "is_hand", lambda node: True)
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)
    monkeypatch.setattr(nodes, "get", lambda ident: PC if ident == "pc" else None)
    return state


def test_card_names_the_machine_the_placement_sends_children_to(placed):
    """子のカードの機械は、「子エージェント」の割り当ての行き先（動き始めた子は、実際に送った機械）。割り当てが無い時・外部のモデルは、今までどおり。"""
    from app.models_mgmt import node_router

    assert child_models.card_info("maya", "maya") == {"machine": "推論 PC", "external": False, "note": "", "ran": "small"}
    node_router.note_answer("subagent", "maya", "local", "maya")
    assert child_models.card_info("maya", "maya", 1.0) == {"machine": "この PC", "external": False, "note": ""}
    assert child_models.card_info("cloud:openrouter/x/y", "maya")["external"] is True
    placed["on"] = False
    assert child_models.card_info("maya", "maya")["machine"] == "この PC"


def test_card_does_not_say_this_machine_when_the_child_is_refused(placed):
    """「その機械だけ」の相手がゲーム中などで断られるとき、カードに「この PC」と出さず、訳を出す（ホーム・早見表と同じ）。"""
    from app.models_mgmt import node_router

    placed["subagent"] = node_router.Outlook(None, "", "refuse", "機械 推論 PC はゲーム中です")
    assert child_models.card_info("maya", "maya") == {"machine": "", "external": False, "note": "いまは動かせません。機械 推論 PC はゲーム中です"}


def test_limits_follow_the_machine_children_are_sent_to(placed, monkeypatch):
    """同時の上限は、子の行き先の枠。親と分け合わない枠は全部使い、分け合うなら 1 つ残す。割り当てが無ければ親のモデルの枠（今までどおり）。"""
    from app.models_mgmt import node_router

    agents = {"reviewer": "", "developer": "radiance-x"}
    assert child_models.limits_for(agents, "maya") == {"agents": {"reviewer": "機械 推論 PC", "developer": "機械 推論 PC"}, "limits": {"機械 推論 PC": 2}}
    assert not child_models.contends("maya")          # 親の同時 1 の枠を使わないので、レビューも子で起こせる
    placed["home"] = (PC, "big")          # 親も同じ機械: 枠を分け合う
    assert child_models.limits_for(agents, "maya")["limits"] == {"機械 推論 PC": 1} and child_models.contends("maya")
    placed["home"], placed["subagent"] = (PC, "big"), node_router.Outlook(None, "maya")          # 親だけが別の機械
    assert child_models.limits_for({"reviewer": ""}, "big") == {"agents": {"reviewer": "maya"}, "limits": {"maya": 1}} and not child_models.contends("big")
    placed["subagent"] = node_router.Outlook(None, "", "refuse", "x")
    assert child_models.limits_for({"reviewer": ""}, "maya")["limits"] == {"maya": 1}
    placed["on"] = False
    monkeypatch.setattr(child_models, "slots_for", lambda m: 4)
    assert child_models.limits_for(agents, "maya") == {"agents": {"reviewer": "maya", "developer": "radiance-x"}, "limits": {"maya": 3, "radiance-x": 3}}


def test_the_parent_reviews_by_itself_while_the_child_is_refused(placed):
    """子の行き先がいま断る間は、断られる子を起こさず、親が自分でレビューする（割り当てを足す前と同じ）。"""
    from app.models_mgmt import node_router

    placed["subagent"] = node_router.Outlook(None, "", "refuse", "機械 推論 PC はゲーム中です")
    assert child_models.contends("maya")


@pytest.fixture
def real_nodes(mocks, monkeypatch):  # noqa: F811
    """2 枠の機械 game（モデル small・big）と、この機械の同時 1 の maya。返す関数で、この機械の使用中の数を変える。"""
    from app.models_mgmt import gateway, live_stats, local_llm, node_router, nodes

    _register(mocks(models=("small", "big"), loaded=["small"]), "game", slots=2)
    mine = {"alias": "maya", "runtime": "llama.cpp", "n_parallel": 1, "port": 1, "loaded": True, "role": "llm"}
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: False)
    monkeypatch.setattr(nodes, "fact_of", lambda ident, model: {"ctx": 200000, "tools": True})
    monkeypatch.setattr(nodes, "has_loaded", lambda ident, model: True)
    monkeypatch.setattr(local_llm, "find", lambda alias: mine if alias == "maya" else None)
    monkeypatch.setattr(gateway, "resolve_instance", lambda model: mine)
    monkeypatch.setattr(gateway, "settle_auto", lambda model: model)
    monkeypatch.setattr(node_router, "_answers", {})

    def busy(count: int) -> None:
        monkeypatch.setattr(live_stats, "snapshot", lambda port: {"busy": count})
        monkeypatch.setattr(node_router, "_local_candidate", lambda alias: node_router.Candidate(nodes.LOCAL_ID, None, True, 1 - count, 0.0, False, 0.0, True)
                            if alias in ("maya", "auto") else None)

    yield busy
    nodes.put_raw_setting("usage_placement", None)


@pytest.mark.parametrize("children", ["game", "local"])
def test_an_auto_parent_gets_the_same_limits_however_busy_this_machine_is(real_nodes, children):
    """親が「自動」でも、上限と「親が自分でするか」は、この機械の混み具合で変わらない。親が来るかもしれない枠は、1 つ残す。"""
    from app.models_mgmt import node_router, usage_placement

    usage_placement.set_placement("subagent", *(("only", "game", "small") if children == "game" else ("local",)))
    seen, heads = [], []
    for count in (0, 1):
        real_nodes(count)
        heads.append((node_router.look("auto", "opencode").node or {}).get("id"))
        seen.append((list(child_models.limits_for({"reviewer": ""}, "auto")["limits"].values()), child_models.contends("auto")))
    assert heads == [None, "game"], "混むと親の行き先が変わる場面で確かめる"
    assert seen == [([1], children == "local")] * 2


def test_children_of_two_models_share_the_slots_of_one_machine(real_nodes):
    """別の機械の枠は、モデルが違っても機械ごとに 1 つに数える（2 枠の機械に 4 本出さない）。"""
    from app.models_mgmt import usage_placement

    real_nodes(0)
    usage_placement.set_placement("subagent", "only", "game", "")
    limits = child_models.limits_for({"reviewer": "small", "evaluator": "big"}, "maya")
    assert limits["agents"]["reviewer"] == limits["agents"]["evaluator"] and list(limits["limits"].values()) == [2]


def test_the_card_is_settled_by_the_record_of_where_it_was_sent(placed):
    """起こした時の見込みは、送った記録で上書きする。断りの文は、動いた子・終わった子に残さない。記録も割り当ても無ければ触らない。"""
    from app.models_mgmt import node_router

    def card(**more):
        return {"model": "controldeck/maya", "started_at": 1.0, "machine": "推論 PC", "external": True, "ran": "small", **more}

    refused = child_models.REFUSED + "機械 推論 PC はゲーム中です"
    waiting, ended = card(note=refused), card(note=refused)
    assert not child_models.settle_card(waiting) and waiting["note"] == refused          # まだ送っていない
    assert child_models.settle_card(ended, over=True) and not ended["note"]
    node_router.note_answer("subagent", "maya", "local", "maya")
    moved = card(note="親へ戻しました")
    assert child_models.settle_card(moved) and (moved["machine"], moved["external"], moved["ran"], moved["note"]) == ("この PC", None, None, "親へ戻しました")
    assert not child_models.settle_card(moved)          # 2 度目は変えない
    placed["on"] = False
    kept = card()
    assert not child_models.settle_card(kept, over=True) and kept == card()


def test_waiting_is_read_from_the_machine_children_are_sent_to(placed, monkeypatch):
    """順番待ちの印は、子の行き先の枠で決まる（親の機械が混んでいても出さず、行き先で枠が空くのを待っていれば出す）。"""
    from app.models_mgmt import live_stats, local_llm, node_router, nodes

    monkeypatch.setattr(local_llm, "find", lambda a: {"alias": a, "runtime": "maya-s", "port": 8106})
    monkeypatch.setattr(live_stats, "snapshot", lambda port: {"busy": 3})
    at = type("S", (), {"inflight": 0, "slots_busy_remote": 0, "slots_auto": 0})()
    monkeypatch.setattr(nodes, "state", lambda ident: at)
    monkeypatch.setattr(node_router, "_lined", {})
    assert child_models.waiting_state("maya") is None
    at.inflight = 2
    node_router._lined["pc"] = 1  # noqa: SLF001
    assert child_models.waiting_state("maya") == {"slots": 2, "busy": 3, "waiting": 1}
    placed["on"] = False
    assert child_models.waiting_state("maya") == {"slots": 1, "busy": 3, "waiting": 2}


def test_requests_waiting_for_a_slot_are_counted(monkeypatch):
    """枠が空くのを送る前に待つ依頼も、その機械の待ちに数える。終われば戻る。"""
    import asyncio

    from app.models_mgmt import node_router, nodes

    at = type("S", (), {"inflight": 2, "slots_busy_remote": 0, "slots_auto": 0})()
    monkeypatch.setattr(nodes, "state", lambda ident: at)
    monkeypatch.setattr(nodes, "is_available", lambda node: True)
    monkeypatch.setattr(node_router, "NODE_ONLY_POLL_S", 0.01)
    monkeypatch.setattr(node_router, "_lined", {})

    async def go() -> list[int]:
        task = asyncio.create_task(node_router._wait_for_slot(PC, "small"))  # noqa: SLF001
        await asyncio.sleep(0.03)
        seen = [node_router.crowd(PC)]
        at.inflight = 1
        await task
        return [*seen, node_router.crowd(PC)]

    assert asyncio.run(go()) == [3, 1]


def test_changing_the_child_placement_renews_the_chat_server(placed):
    """子の割り当てを変えると、会話のサーバーの作り直しの印が変わる（外したときも）。"""
    on = child_models.place_mark()
    placed["on"] = False
    assert on != child_models.place_mark() == "子"
