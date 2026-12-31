"""OpenCode development-workflow extensions: Superpowers（Adversarial Review・Auto Advisor・開発担当は 2026-12-20 に廃止。test_opencode_roles.py に廃止の試験）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.integrations.opencode import provider


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    from app.models_mgmt import local_llm
    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path)
    rows = [{"alias": "qwen-flash-next", "role": "llm", "ctx_size": 65536},
            {"alias": "maya-s", "role": "llm", "ctx_size": 1048576}]
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: list(rows))
    monkeypatch.setattr(local_llm, "llm_instances", lambda **kw: list(rows))
    monkeypatch.setattr(provider, "_api_key_for", lambda base: "key")
    # The plugin installed by default; a test can remove one from `installed`.
    installed = {fid: tmp_path / "plugins" / fid for fid in provider.WORKFLOW_FEATURES.values()}
    monkeypatch.setattr(provider.registry, "plugin_path", lambda fid: installed.get(fid))
    return SimpleNamespace(path=tmp_path, installed=installed)


def _v2(env, model="qwen-flash-next"):
    root = provider._runtime_config("job", "http://127.0.0.1:8765/api/v1/llm/v1", model, runtime="v2")
    config = root / "opencode"
    payload = json.loads((config / "opencode.json").read_text())
    advisor = config / "auto-advisor.json"
    return payload, (json.loads(advisor.read_text()) if advisor.exists() else None)


def test_extensions_are_off_by_default(isolated):
    payload, advisor = _v2(isolated)
    assert "plugins" not in payload and advisor is None
    assert set(payload["providers"]["controldeck"]["models"]) == {"qwen-flash-next"}


def test_develop_with_flash_next_and_review_with_maya(isolated):
    provider.save_workflow({"superpowers": True, "review_model": "maya-s"})
    payload, advisor = _v2(isolated)
    # Loaded from ControlDeck's managed installs, never fetched by OpenCode at run time.
    assert payload["plugins"] == [(isolated.path / "plugins" / "opencode-superpowers").as_uri()]
    models = payload["providers"]["controldeck"]["models"]
    assert set(models) == {"qwen-flash-next", "maya-s"}
    assert models["maya-s"]["limit"]["context"] == 1048576
    assert payload["agents"]["reviewer"]["model"] == "controldeck/maya-s"
    assert advisor is None, "Auto Advisor は廃止（設定ファイルを書かない）"


def test_turning_off_removes_plugins(isolated):
    provider.save_workflow({"superpowers": True})
    payload, _ = _v2(isolated)
    assert "plugins" in payload
    provider.save_workflow({"superpowers": False})
    payload, _ = _v2(isolated)
    assert "plugins" not in payload


def test_an_enabled_extension_without_its_plugin_is_left_out(isolated):
    """Enabled in OpenCode settings but not installed in オプション機能: skip it, do not fetch."""
    isolated.installed.pop("opencode-superpowers")
    provider.save_workflow({"superpowers": True})
    payload, _ = _v2(isolated)
    assert "plugins" not in payload
    installed = provider.workflow_installed()
    assert installed["superpowers"] is False and "adversarial_review" not in installed and "auto_advisor" not in installed


def test_retired_plugins_are_not_registered_options():
    from app.features import registry

    assert "opencode-adversarial-review" not in registry.FEATURES and "opencode-auto-advisor" not in registry.FEATURES
    assert set(provider.WORKFLOW_FEATURES) == {"superpowers"}


def test_plugins_are_managed_options_requiring_opencode_v2(tmp_path, monkeypatch):
    import shutil
    import subprocess
    from types import SimpleNamespace

    from app.features import registry

    # The session TestClient's normal metrics worker also uses the stdlib
    # modules. Replace the registry's references, not shared module attributes.
    original_which = shutil.which
    original_run = subprocess.run
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(registry.host_support, "reason", lambda _: "")     # npm も偽物なので、この機械の Node.js の有無を問わない
    monkeypatch.setattr(registry, "shutil", SimpleNamespace(**{
        **vars(registry.shutil), "which": lambda name: "/usr/bin/npm" if name == "npm" else None,
    }))
    fid = "opencode-superpowers"
    spec = registry.FEATURES[fid]
    assert spec["kind"] == "opencode-plugin" and spec["requires"] == "opencode-v2"
    assert registry.status(fid)["installed"] is False
    assert registry.plugin_path(fid) is None
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        package = tmp_path / "data" / "features" / fid / "node_modules" / spec["module"]
        package.mkdir(parents=True, exist_ok=True)
        version = "9.0.0" if "#" not in argv[-1] else "7.0.2"
        (package / "package.json").write_text(json.dumps({"name": spec["module"], "version": version}))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(registry, "subprocess", SimpleNamespace(**{
        **vars(registry.subprocess), "run": run,
    }))
    assert shutil.which is original_which and subprocess.run is original_run
    monkeypatch.setattr(registry, "executable", lambda feature, _orig=registry.executable:
                        (tmp_path / "opencode2") if feature == "opencode-v2" else _orig(feature))
    installed = registry.install(fid)
    assert calls[-1][-1] == spec["package"]   # pinned
    assert installed["installed"] and installed["enabled"] and installed["version"] == "7.0.2"
    updated = registry.update(fid)
    assert calls[-1][-1] == spec["latest_package"]
    assert updated["previous_version"] == "7.0.2" and updated["version"] == "9.0.0"
    assert registry.plugin_path(fid).name == spec["module"]
    registry.uninstall(fid)
    assert registry.plugin_path(fid) is None


def test_workflow_validation(isolated):
    with pytest.raises(ValueError):
        provider.save_workflow({"review_model": "not-registered"})
    assert provider.save_workflow({"review_model": "auto"})["review_model"] == "auto"


def test_gateway_switch_request_loads_the_named_model(monkeypatch):
    import asyncio
    from fastapi.testclient import TestClient
    from app.main import app
    from app.models_mgmt import gateway, large_model_lifecycle, local_llm

    calls = []
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(gateway, "resolve_instance", lambda model: {"alias": model, "loaded": False})
    async def prepare(alias):
        calls.append(("prepare", alias))
    async def ready(alias, timeout_seconds=0):
        calls.append(("ready", alias))
        return True
    monkeypatch.setattr(large_model_lifecycle, "prepare_switch", prepare)
    monkeypatch.setattr(local_llm, "ensure_ready", ready)
    with TestClient(app) as client:
        response = client.post("/api/v1/llm/v1/models/maya-s/load")
    assert response.status_code == 200 and response.json()["ready"] is True
    assert calls == [("prepare", "maya-s"), ("ready", "maya-s")]


# ---- 役割（最終検証・評価）に外部モデルを選ぶ ----

CLOUD = "cloud:openrouter/anthropic/claude-x"


@pytest.fixture
def cloud_store(monkeypatch, tmp_path):
    from app.models_mgmt import cloud

    (tmp_path / "cloud").mkdir()
    monkeypatch.setattr(cloud, "data_dir", lambda: tmp_path / "cloud")
    cloud.save_provider("openrouter", {"api_key": "sk-or-v1-secretvalue1234"})
    cloud.save_provider("openrouter", {"enabled": True, "models": ["anthropic/claude-x"]})
    return cloud


def test_cloud_role_models_need_the_opencode_egress_switch(isolated, cloud_store):
    with pytest.raises(ValueError, match="外部への送信を許可"):
        provider.save_workflow({"review_model": CLOUD})
    assert provider.cloud_choices() == {"cloud_models": [], "cloud_blocked": True}
    cloud_store.save_egress({"assistant": True})
    with pytest.raises(ValueError):
        provider.save_workflow({"roles": {"evaluate": CLOUD}})  # AI アシスタントへの許可は OpenCode には効かない
    cloud_store.save_egress({"opencode": True})
    assert provider.cloud_choices() == {"cloud_blocked": False, "cloud_models": [
        {"id": CLOUD, "name": "OpenRouter / anthropic/claude-x", "provider": "openrouter"}]}
    with pytest.raises(ValueError):
        provider.save_workflow({"review_model": "cloud:openrouter/not/selected"})
    saved = provider.save_workflow({"review_model": CLOUD})
    assert saved["review_model"] == CLOUD   # 旧設定のまま最終検証として読まれる


def test_cloud_models_serve_as_reviewer_and_evaluator(isolated, cloud_store, monkeypatch):
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "shared_limit", lambda model: 3)
    cloud_store.save_egress({"opencode": True})
    provider.save_workflow({"roles": {"final_check": CLOUD, "evaluate": CLOUD}})
    payload, _ = _v2(isolated)
    models = payload["providers"]["controldeck"]["models"]
    assert models[CLOUD]["name"].endswith("（外部）"), "外部と分かる名前のまま並ぶ"
    assert payload["agents"]["reviewer"]["model"] == f"controldeck/{CLOUD}"
    assert payload["agents"]["evaluator"]["model"] == f"controldeck/{CLOUD}"


def test_revoking_egress_drops_cloud_role_models_from_new_sessions(isolated, cloud_store, monkeypatch):
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "shared_limit", lambda model: 3)
    cloud_store.save_egress({"opencode": True})
    provider.save_workflow({"roles": {"final_check": CLOUD, "evaluate": CLOUD}})
    cloud_store.save_egress({"opencode": False})
    payload, _ = _v2(isolated)
    assert CLOUD not in json.dumps(payload)
    # 使えなくなった外部モデルの役割は、既定（セッションと同じモデル）で動く
    assert payload["agents"]["evaluator"]["model"] == "controldeck/qwen-flash-next"
    # 保存済みの値を送り返すだけの保存（ほかの項目の変更）は止めない。新しく選ぶことはできない。
    saved = provider.save_workflow({"superpowers": True, "roles": {"final_check": CLOUD}})
    assert saved["superpowers"] is True
    provider.save_workflow({"roles": {}})
    with pytest.raises(ValueError):
        provider.save_workflow({"roles": {"evaluate": CLOUD}})


def test_workflow_api_exposes_roles_and_cloud_choices(isolated, cloud_store):
    # 経路は機能が有効なときだけ登録されるので、endpoint の関数を直接呼ぶ。
    from fastapi import HTTPException

    from app.integrations.opencode import router as api

    shown = api.get_workflow(user=None)
    assert "developer_agent" not in shown and "auto_advisor" not in shown and "adversarial_review" not in shown
    assert shown["cloud_models"] == [] and shown["cloud_blocked"] is True
    with pytest.raises(HTTPException) as refused:
        api.put_workflow(api.WorkflowBody(roles={"evaluate": CLOUD}), user=None)
    assert refused.value.status_code == 422
    cloud_store.save_egress({"opencode": True})
    saved = api.put_workflow(api.WorkflowBody(roles={"evaluate": CLOUD}), user=None)
    assert saved["roles"]["evaluate"] == CLOUD
    assert api.get_workflow(user=None)["cloud_models"][0]["id"] == CLOUD


def test_auto_review_is_on_by_default_and_adds_the_review_procedure(isolated, monkeypatch):
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "shared_limit", lambda model: 3)
    payload, _ = _v2(isolated)
    instructions = payload.get("instructions") or []
    assert any(path.endswith("auto-review.md") for path in instructions)
    text = (provider.Path(provider.__file__).with_name("auto-review.md")).read_text()
    assert "reviewer" in text and "advisor()" not in text
    # No review model chosen: the reviewer inherits the session model.
    assert payload["agents"]["reviewer"]["model"]  # 役割のモデルを明示する（2026-11-22）


def test_auto_review_can_be_turned_off(isolated):
    provider.save_workflow({"auto_review": False})
    payload, _ = _v2(isolated)
    assert not any(path.endswith("auto-review.md") for path in payload.get("instructions") or [])


def test_review_model_applies_to_the_builtin_reviewer(isolated, monkeypatch):
    from app.integrations.opencode import child_models

    monkeypatch.setattr(child_models, "shared_limit", lambda model: 3)
    provider.save_workflow({"review_model": "maya-s"})
    payload, _ = _v2(isolated)
    assert payload["agents"]["reviewer"]["model"] == "controldeck/maya-s"
    assert "maya-s" in payload["providers"]["controldeck"]["models"]


def test_confidential_scope_drops_external_role_models_to_local(isolated, cloud_store):
    """目的: 秘密の会話では最終検証・評価の外部モデルがローカルへ自動で落ちる。根拠: 2026-11-22 利用者「他の設定と競合しないように…自動で適用」。"""
    cloud_store.save_egress({"opencode": True})
    provider.save_workflow({"roles": {"final_check": CLOUD, "evaluate": CLOUD}})
    wf = provider._workflow("v2", "qwen-flash-next", local_only=True)
    assert CLOUD not in json.dumps(wf["agents"])
