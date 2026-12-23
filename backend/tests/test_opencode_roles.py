"""OpenCode の「役割ごとのモデル」（plan / build / final_check / evaluate。調査・簡易検証・相談は 2026-12-20 に廃止）。

目的: 役割ごとに自由にモデルを選べ（全部同じでも全部違ってもよい）、全ての役割にそのモデルが明示されることを、
本番の session・開発の作業場の両方で守る。同じ段に別のローカルがあればお知らせだけ出す（断らない）。
根拠（2026-11-22 利用者、2 回目）: 「個別にモデルを設定できるようにして。全部同じも全部違うもできるように。変な制限は
設けなくて良い」。ゲートウェイは別々のローカルへの同時の要求を順番に載せ替え、生成中の要求は最後まで返す（Opus 実測）。
根拠: 2026-11-22 利用者「計画を実行するモデルと、調査、開発、検証、評価など。制約: 同時に 1 モデルしかできないので、
同時に実行する可能性のある作業は同じモデルにしたい」。ローカルは GPU で同時に 1 つしか動かせない。
最終検証が開発と同じモデルなら別の目で見られないので注意を出す。秘密（confidential）は全役割をローカルへ落とす。
旧 review_model は最終検証として読み、古い設定は動き続ける。廃止した役割（research・quick_check・advise）の値が設定に残っていても読み飛ばす。
"""
from __future__ import annotations

import json

import pytest

from app.integrations.opencode import provider, roles
from app.integrations.opencode.router import _role_info
from app.maintenance import sandbox
from tests.test_dev_sandbox import repo  # noqa: F401 - 箱を作る fixture
from tests.test_opencode_workflow import CLOUD, _v2, cloud_store, isolated  # noqa: F401


@pytest.fixture(autouse=True)
def _roomy_models(monkeypatch):
    """同時に流せる数に余裕のあるモデル（同時 1 だと reviewer を子で起こさない。その条件は test_opencode_review_policy.py）。"""
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "shared_limit", lambda model: 3)


def test_stage_defaults_follow_build_and_plan():
    res = roles.resolve({}, session_model="qwen-flash-next")
    assert res.models == {r: "qwen-flash-next" for r in roles.ROLES}
    assert roles.SAME_AS_BUILD in res.notes, "外部が無く計画も無ければ最終検証は開発と同じ（注意）"
    res = roles.resolve({"build": "maya-s"}, session_model="qwen-flash-next")
    assert res.models["build"] == "maya-s" and res.models["plan"] == "qwen-flash-next"
    res = roles.resolve({"plan": "cloud:x/y"}, session_model="a")
    assert res.models["final_check"] == res.models["evaluate"] == "cloud:x/y", "段 3 は計画と同じ"
    res = roles.resolve({}, session_model="a", first_external="cloud:x/first")
    assert res.models["final_check"] == "cloud:x/first" and res.models["plan"] == "a", "計画が未設定なら外部の最初"
    assert roles.SAME_AS_BUILD not in res.notes


def test_any_combination_is_allowed_and_only_noted():
    # 同じ段に別のローカルでも断らない・揃えない。お知らせだけ出す
    res = roles.resolve({"final_check": "maya-s", "evaluate": "qwen-flash-next"}, session_model="auto", strict=True)
    assert res.models["final_check"] == "maya-s" and res.models["evaluate"] == "qwen-flash-next"
    assert any("載せ替え" in n for n in res.notes)
    # 全部違うモデル
    every = {"plan": "a", "build": "b", "final_check": "e", "evaluate": "f"}
    res = roles.resolve(every, session_model="auto", strict=True)
    assert res.models == every
    # 全部同じモデルならお知らせも出ない（載せ替えは起きない）
    same = {role: "qwen-flash-next" for role in roles.ROLES}
    res = roles.resolve(same, session_model="auto", strict=True)
    assert set(res.models.values()) == {"qwen-flash-next"} and not any("載せ替え" in n for n in res.notes)


def test_external_models_mix_freely_and_stages_may_swap_locals():
    res = roles.resolve({"build": "maya-s", "plan": "qwen-flash-next", "final_check": "cloud:c/d", "evaluate": "controldeck/x"},
                        session_model="auto", strict=True)
    assert res.models["final_check"] == "cloud:c/d" and res.models["evaluate"] == "controldeck/x"
    assert res.models["plan"] != res.models["build"], "段をまたぐ載せ替えは許す"


def test_final_check_same_as_build_warns_but_saves(isolated):
    saved = provider.save_workflow({"roles": {"build": "maya-s", "final_check": "maya-s"}})
    assert saved["roles"]["final_check"] == "maya-s"
    info = _role_info(saved, saved["roles"])
    assert roles.SAME_AS_BUILD in info["notes"] and info["error"] == ""
    assert "別の目で見られません" in roles.SAME_AS_BUILD


def test_save_accepts_two_locals_in_a_stage(isolated):
    saved = provider.save_workflow({"roles": {"final_check": "maya-s", "evaluate": "qwen-flash-next"}})
    assert saved["roles"]["final_check"] == "maya-s" and saved["roles"]["evaluate"] == "qwen-flash-next"
    with pytest.raises(ValueError, match="登録されていないモデル"):
        provider.save_workflow({"roles": {"plan": "not-registered"}})


def test_save_allows_cloud_in_a_stage_and_swapping_between_stages(isolated, cloud_store):
    cloud_store.save_egress({"opencode": True})
    saved = provider.save_workflow({"roles": {
        "plan": "maya-s", "build": "qwen-flash-next",
        "final_check": "maya-s", "evaluate": CLOUD}})
    assert saved["roles"]["evaluate"] == CLOUD and saved["roles"]["plan"] == "maya-s"


def test_review_model_migrates_to_final_check(isolated):
    """旧設定（review_model だけ）は、そのまま最終検証として動く。roles を保存したら空にする。"""
    provider.save_workflow({"review_model": "maya-s"})
    payload, _ = _v2(isolated)
    assert payload["agents"]["reviewer"]["model"] == "controldeck/maya-s"
    res = provider.role_resolution(provider.get_settings(), "qwen-flash-next")
    assert res.models["final_check"] == "maya-s" and "final_check" in res.explicit
    from app.integrations.opencode.router import _roles_for_screen
    assert _roles_for_screen(provider.get_settings())["final_check"] == "maya-s"
    saved = provider.save_workflow({"roles": {"final_check": "maya-s"}})
    assert saved["review_model"] == "" and saved["roles"] == {"final_check": "maya-s"}
    provider.save_workflow({"roles": {}})
    assert provider.role_resolution(provider.get_settings(), "qwen-flash-next").models["final_check"] == "qwen-flash-next"


def test_session_config_puts_a_model_on_every_role_agent(isolated):
    provider.save_workflow({"roles": {"plan": "maya-s", "build": "qwen-flash-next",
                                      "final_check": "maya-s", "evaluate": "maya-s"}})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    agents = payload["agents"]
    assert agents["plan"]["model"] == "controldeck/maya-s"
    assert agents["build"]["model"] == "controldeck/qwen-flash-next", "セッションと同じでも明示する"
    assert any(rule["effect"] == "deny" for rule in agents["plan"]["permissions"]), "道具の設定は残る"
    assert agents["evaluator"]["model"] == "controldeck/maya-s"
    assert agents["reviewer"]["model"] == "controldeck/maya-s"
    assert agents["evaluator"]["mode"] == "subagent" and agents["evaluator"]["system"]
    assert "目的" in agents["evaluator"]["description"]
    # 廃止した子（調査・簡易検証・開発担当・Adversarial Review）は載らない
    assert not {"researcher", "quick-checker", "developer", "adversarial-reviewer", "constructive-reviewer"} & set(agents)
    assert set(payload["providers"]["controldeck"]["models"]) >= {"qwen-flash-next", "maya-s"}


def test_retired_roles_and_plugins_are_ignored_when_they_remain_in_the_settings(isolated):
    """目的: 廃止した役割（research・quick_check・advise）と設定（adversarial_review・auto_advisor・developer_agent・advisor_model・
    developer_model）が設定ファイルに残っていても、読み飛ばして壊れないこと。session の設定・画面向けの値にも残らない。
    根拠: 2026-12-20 利用者「評価を最優先で進め、無駄な機能を排除して」。本番 3 週間で Auto Advisor の助言 0 件・Adversarial 0 回・調査/簡易検証/開発担当ほぼ 0 件。"""
    path = provider._settings_path()
    path.write_text(json.dumps({"adversarial_review": True, "auto_advisor": "active", "developer_agent": True,
                                "advisor_model": "maya-s", "developer_model": "maya-s",
                                "roles": {"research": "maya-s", "quick_check": "maya-s", "advise": "maya-s", "build": "qwen-flash-next"}}))
    settings = provider.get_settings()
    assert settings["roles"] == {"build": "qwen-flash-next"}
    for key in ("adversarial_review", "auto_advisor", "developer_agent", "advisor_model", "developer_model"):
        assert key not in settings
    payload, _ = _v2(isolated, model="qwen-flash-next")
    assert not {"researcher", "quick-checker", "developer", "adversarial-reviewer", "constructive-reviewer"} & set(payload["agents"])
    assert not any("advisor" in str(p) or "adversarial" in str(p) for p in payload.get("plugins", []))
    assert set(provider.save_workflow({"adversarial_review": True, "auto_advisor": "active", "roles": {"advise": "x"}})["roles"]) == set()
    assert not (provider._settings_path().parent / "auto-advisor.json").exists()


def test_confidential_drops_every_role_to_local(isolated, cloud_store):
    from app.security.offline import confidential_scope

    cloud_store.save_egress({"opencode": True})
    provider.save_workflow({"roles": {"plan": CLOUD, "final_check": CLOUD, "evaluate": CLOUD}})
    normal, _ = _v2(isolated, model="qwen-flash-next")
    assert normal["agents"]["reviewer"]["model"] == f"controldeck/{CLOUD}"
    with confidential_scope():
        secret, _ = _v2(isolated, model="qwen-flash-next")
    assert CLOUD not in json.dumps(secret), "外部が選ばれていても全役割をローカルへ（外部のモデルは並べもしない）"
    only = provider._config_payload("job", "http://127.0.0.1:8765/api/v1/llm/v1", "qwen-flash-next", local_only=True)
    assert CLOUD not in json.dumps(only)
    assert all("cloud:" not in str(spec.get("model", "")) for spec in only["agent"].values())


# ---- 開発の作業場（箱） ----

def test_box_agents_get_models_from_roles_and_the_chain(repo, monkeypatch):  # noqa: F811
    from app.integrations.opencode import zen

    monkeypatch.setattr(zen, "get", lambda: "zen-key")
    box = sandbox.create("role1", str(repo))
    config = json.loads(sandbox.opencode_config(box, roles={
        "plan": "opencode-go/glm-5.3", "build": "local",
        "final_check": "opencode/hy4-flash-free", "evaluate": "opencode/hy4-flash-free"}).read_text())
    agents = config["agents"]
    assert agents["plan"]["model"] == "opencode-go/glm-5.3"
    assert agents["reviewer"]["model"] == "opencode/hy4-flash-free"
    assert agents["evaluator"]["model"] == "opencode/hy4-flash-free"
    assert agents["build"]["model"], "空だと呼んだ側のモデルを引き継ぐ"
    assert "researcher" not in agents and "quick-checker" not in agents


def test_box_default_final_check_is_plan_then_the_reviewer_chain(repo, monkeypatch):
    """reviewer_model_for は final_check の既定に統合された: 計画が未設定なら、作業と別のモデル。"""
    from app.integrations.opencode import zen

    monkeypatch.setattr(zen, "get", lambda: "zen-key")
    box = sandbox.create("role2", str(repo))
    config = json.loads(sandbox.opencode_config(box).read_text())
    assert config["agents"]["reviewer"]["model"] == "opencode-go/glm-5.3"
    assert config["agents"]["evaluator"]["model"] == "opencode-go/glm-5.3"
    planned = json.loads(sandbox.opencode_config(box, roles={"plan": "opencode/hy4-flash-free"}).read_text())
    assert planned["agents"]["reviewer"]["model"] == "opencode/hy4-flash-free"
    external = json.loads(sandbox.opencode_config(box, model="opencode-go/glm-5.3", work_model="opencode-go/glm-5.3").read_text())
    assert external["agents"]["reviewer"]["model"] == "opencode/hy4-flash-free", "作業が外部なら別の外部を先に"


def test_box_without_llm_cannot_choose_a_local_model(repo, monkeypatch):
    from app.integrations.opencode import zen

    monkeypatch.setattr(zen, "get", lambda: "zen-key")
    box = sandbox.create("role3", str(repo), target="app", adopt="pr", capabilities=["tools"])
    assert "llm" not in box.capabilities
    res = sandbox.box_roles(box, "opencode-go/glm-5.3", {"final_check": "local", "evaluate": "controldeck/auto"})
    assert not roles.is_local(res.models["final_check"]) and not roles.is_local(res.models["evaluate"]), "ローカルは選べない"
    text = sandbox.opencode_config(box, model="opencode-go/glm-5.3", work_model="opencode-go/glm-5.3",
                                   roles={"final_check": "local"}).read_text()
    assert '"controldeck/auto"' not in json.dumps(json.loads(text)["agents"])


def test_box_keeps_two_locals_in_a_stage(repo):
    box = sandbox.create("role4", str(repo))
    res = sandbox.box_roles(box, "auto", {"final_check": "controldeck/auto", "evaluate": "controldeck/other"})
    assert res.models["final_check"] == "controldeck/auto" and res.models["evaluate"] == "controldeck/other"


def test_api_saves_any_combination_and_returns_the_notes(isolated):
    from app.integrations.opencode import router

    saved = router.put_workflow(router.WorkflowBody(roles={"final_check": "maya-s", "evaluate": "qwen-flash-next"}), user=None)
    assert saved["role_info"]["effective"]["evaluate"]["model"] == "qwen-flash-next"
    assert any("載せ替え" in n for n in saved["role_info"]["notes"])
    checked = router.check_roles(router.RolesCheckBody(roles={"final_check": "maya-s", "evaluate": "qwen-flash-next"}), user=None)
    assert not checked["error"]
    ok = router.put_workflow(router.WorkflowBody(roles={"build": "maya-s", "final_check": "maya-s"}), user=None)
    assert set(ok["role_info"]["effective"]) == {"plan", "build", "final_check", "evaluate"}
    assert roles.SAME_AS_BUILD in ok["role_info"]["notes"]


def test_host_never_defaults_a_role_to_an_external_model(isolated, cloud_store):
    """ホストの AI アシスタントでは、外部を許可していても、役割を明示しない限り外部へコードを送らない
    （2026-11-22 Opus の監査。既定の最終検証が黙って外部になっていた）。"""
    cloud_store.save_egress({"opencode": True})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    assert "cloud:" not in json.dumps(payload["agents"]), "既定の役割に外部のモデルが入った"


def test_box_lists_every_local_role_model(repo):  # noqa: F811
    """役割で選んだローカルのモデルが、箱の OpenCode のモデルの一覧に載ること。
    根拠: 2026-11-22 全部違うモデルの実機で「Model unavailable: controldeck/qwen-flash-next」で止まった。"""
    box = sandbox.create("role5", str(repo))
    config = json.loads(sandbox.opencode_config(box, roles={
        "build": "controldeck/qwen-flash-next", "final_check": "controldeck/maya-deepseek-xs",
        "evaluate": "controldeck/qwen-flash-next-uc"}).read_text())
    listed = set(config["providers"]["controldeck"]["models"])
    assert {"qwen-flash-next", "maya-deepseek-xs", "qwen-flash-next-uc"} <= listed


def test_child_mode_routes_unspecified_children_to_another_machine(isolated, monkeypatch):
    """子のモデルの指定（child_mode=model）は、役割で選ばなかった子だけに効き、親（build・plan）は変えない。
    ノードのモデルは session のモデル一覧にも載る（親の GPU を取り合わない）。"""
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "choices", lambda: [
        {"alias": "radiance-x", "label": "radiance-x", "kind": "node", "machine": "game", "cost": "free", "tier": "local"}])
    monkeypatch.setattr(child_models, "_tier", lambda m: "local")
    monkeypatch.setattr(child_models, "usable_now", lambda m: True)
    monkeypatch.setattr(child_models, "machine_of", lambda m: "game" if m == "radiance-x" else "この PC")
    provider.save_workflow({"child_mode": "model", "child_model": "radiance-x", "roles": {"final_check": "maya-s"}})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    agents = payload["agents"]
    assert agents["build"]["model"] == "controldeck/qwen-flash-next"
    assert agents["evaluator"]["model"] == "controldeck/radiance-x"
    assert agents["reviewer"]["model"] == "controldeck/maya-s", "役割で選んだ子は変えない"
    assert "radiance-x" in payload["providers"]["controldeck"]["models"]
    with pytest.raises(ValueError):
        provider.save_workflow({"child_mode": "model", "child_model": "no-such"})
    with pytest.raises(ValueError):
        provider.save_workflow({"child_mode": "bogus"})


def _external_world(monkeypatch):
    from app.integrations.opencode import child_models

    rows = [{"alias": "pod-x", "label": "pod-x", "kind": "runpod", "machine": "RunPod", "cost": "paid", "tier": "external"},
            {"alias": "cloud:openrouter/x/y", "label": "x/y", "kind": "cloud", "machine": "openrouter", "cost": "paid", "tier": "external"},
            {"alias": "opencode-go/glm-5.3", "label": "GLM", "kind": "zen", "machine": "OpenCode Go/Zen", "cost": "paid", "tier": "external"}]
    monkeypatch.setattr(child_models, "choices", lambda: rows)
    monkeypatch.setattr(child_models, "_tier", lambda m: "external")
    monkeypatch.setattr(child_models, "usable_now", lambda m: True)
    monkeypatch.setattr(provider, "_cloud_usable", lambda m: True)


@pytest.mark.parametrize("target", ["pod-x", "cloud:openrouter/x/y", "opencode-go/glm-5.3"])
def test_child_can_run_on_runpod_cloud_or_zen_without_a_key(isolated, monkeypatch, target):
    """鍵の無い会話では、RunPod・クラウド・OpenCode Go も子のモデルに指定でき、session の設定に入る
    （Zen は provider 付きの参照のまま、それ以外はゲートウェイ経由）。"""
    _external_world(monkeypatch)
    provider.save_workflow({"child_mode": "model", "child_model": target})
    payload, _ = _v2(isolated, model="qwen-flash-next")
    ref = target if target.startswith("opencode-go/") else f"controldeck/{target}"
    assert payload["agents"]["evaluator"]["model"] == ref
    assert payload["agents"]["reviewer"]["model"] == ref
    assert payload["agents"]["build"]["model"] == "controldeck/qwen-flash-next", "親は変えない"


def test_locked_work_never_sends_children_outside(isolated, monkeypatch):
    """守る条件のある作業（Nexarch の local_only・未公開の箱など、呼び出し側が local_only を立てる）では、
    外部が指定されていても子は親のモデルのまま。"""
    from app.integrations.opencode import child_models

    _external_world(monkeypatch)
    provider.save_workflow({"child_mode": "model", "child_model": "pod-x"})
    decision = child_models.plan(provider.get_settings(), "qwen-flash-next", confidential=True)
    assert decision["model"] == "" and decision["locked"]
    workflow = provider._workflow("v2", "qwen-flash-next", local_only=True)
    assert workflow["child_plan"]["locked"] and workflow["agents"]["evaluator"]["model"] == "controldeck/qwen-flash-next"
