"""子エージェントのモデルと同時数（child_models・権限プラグインの上限・設定の保存）。

目的: 同時 1 のモデルを親と裏の子が取り合って先頭の再利用が 0 になる問題（2026-12-20 本番）を、
(1) 子を別の機械のモデルへ回せること、(2) 同じモデルへ流す子をスロット数までにすること、で防ぐ。
根拠: docs/ISSUES.md「子エージェントがモデルのスロットを取り合う」。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.integrations.opencode import child_models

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
    monkeypatch.setattr(child_models, "node_model_choices", lambda: [
        {"alias": "radiance-x", "machine": "game", "hand": True, "node_id": "n1"},
        {"alias": "far-x", "machine": "far", "hand": False, "node_id": "n2"}])
    monkeypatch.setattr(child_models, "machine_of", lambda m: "この PC" if m in ("maya", "") else "game")
    monkeypatch.setattr(child_models, "_hand_only", lambda m: m != "far-x")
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
    assert got["model"] == ""


def test_apply_to_roles_respects_explicit_roles(world):
    roles = {"research": "maya", "quick_check": "maya", "final_check": "gpt", "evaluate": "maya", "plan": "maya", "build": "maya"}
    out = child_models.apply_to_roles(roles, {"final_check"}, {"model": "radiance-x"})
    assert out["research"] == out["quick_check"] == out["evaluate"] == "radiance-x"
    assert out["final_check"] == "gpt" and out["build"] == "maya"


def test_limits_group_agents_by_model(world, monkeypatch):
    monkeypatch.setattr(child_models, "shared_limit", lambda m: 1 if m == "maya" else 3)
    state = child_models.limits_for({"reviewer": "radiance-x", "ui-verifier": "", "researcher": "maya"}, "maya")
    assert state["agents"] == {"reviewer": "radiance-x", "ui-verifier": "maya", "researcher": "maya"}
    assert state["limits"] == {"maya": 1, "radiance-x": 3}


def test_shared_limit_follows_parallel_slots(monkeypatch):
    monkeypatch.setattr(child_models, "slots_for", lambda m: 1)
    assert child_models.shared_limit("maya") == 1
    monkeypatch.setattr(child_models, "slots_for", lambda m: 8)
    assert child_models.shared_limit("radiance") == 7


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_plugin_denies_second_child_on_one_slot_model_but_not_on_other_machine():
    children = {"agents": {"reviewer": "maya", "ui-verifier": "maya", "evaluator": "radiance-x"},
                "limits": {"maya": 1, "radiance-x": 3}, "running": {}, "updated_at": 0}
    script = f"""
      import {{ childLimit }} from {json.dumps((PLUGIN / "index.mjs").as_uri())};
      const c = {json.dumps(children)}; const pending = [];
      const out = [];
      out.push(childLimit("reviewer", c, 1000, pending));              // 1 本目: 通す
      out.push(childLimit("ui-verifier", c, 1500, pending)?.effect);   // 同じモデルの 2 本目: 断る
      out.push(childLimit("evaluator", c, 1600, pending));             // 別の機械のモデル: 通す
      c.running = {{ reviewer: 1 }}; c.updated_at = 2;                 // ControlDeck が 1 本動いていると知らせた後
      out.push(childLimit("ui-verifier", c, 3000, pending)?.effect);
      c.running = {{}}; c.updated_at = 40;                              // 終わった後は通す
      out.push(childLimit("ui-verifier", c, 40000, pending));
      console.log(JSON.stringify(out));
    """
    assert json.loads(_node(script)) == [None, "deny", None, "deny", None]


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
