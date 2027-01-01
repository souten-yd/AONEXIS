"""目的: Add-on の登録簿（導入・有効化・健康・無効化・実効一覧）が、権限や互換性に応じて正しい範囲だけを出すこと。
評価: 新しく要る capability があっても Add-on 全体を隠さない。無効化の保留は完了まで有効。ETag・revision は決定的に変わる。非互換の manifest は見えても有効にならない。未知の grant・symlink は拒否。setup が要る間は実行の寄与を隠す。
対象: feature:addons, file:backend/app/addons
"""
from __future__ import annotations

from copy import deepcopy

import pytest

from tests.test_addon_contract import addon_manifest


@pytest.fixture()
def isolated_registry(monkeypatch, tmp_path):
    from app.addons import registry

    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    registry.reset_runtime_state_for_tests()
    return registry


def _install(registry, value: dict | None = None):
    from app.addons.schema import parse_manifest

    return registry.install(parse_manifest(value or addon_manifest()))


def _health(status: str = "healthy", contributions: dict | None = None):
    from app.addons.schema import AddonHealthReport

    value = {"status": status, "contract_version": "2.0", "contributions": contributions or {}}
    if status != "healthy" and not contributions:
        value.update({"reason_code": "service_unreachable", "message": "not ready", "action": {"kind": "retry"}})
    return AddonHealthReport.model_validate(value)


def test_registry_install_enable_health_and_uninstall_are_confined(isolated_registry, tmp_path):
    registry = isolated_registry
    installed = _install(registry)
    manifest_path = tmp_path / "data" / "addons" / "fake-addon" / registry.MANIFEST_NAME
    assert installed["state"] == "installed_disabled"
    assert manifest_path.stat().st_mode & 0o777 == 0o600

    enabled = registry.set_enabled("fake-addon", True)
    assert enabled["state"] == "enabling"
    assert enabled["granted_capabilities"] == addon_manifest()["host_capabilities"]
    healthy = registry.update_health("fake-addon", _health())
    assert healthy["state"] == "healthy"

    removed = registry.uninstall("fake-addon")
    assert removed["state"] == "not_installed"
    assert not manifest_path.exists()


def test_registry_rejects_unknown_grants_and_symlinked_directory(isolated_registry, tmp_path):
    registry = isolated_registry
    _install(registry)
    with pytest.raises(registry.AddonRegistryError, match="要求していない"):
        registry.set_enabled("fake-addon", True, ["theme.read", "files.delete.everything"])

    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "data" / "addons"
    (root / "escape-addon").symlink_to(outside, target_is_directory=True)
    with pytest.raises(registry.AddonRegistryError, match="symlink"):
        registry.status("escape-addon")


def test_effective_registry_filters_permission_health_and_partial_availability(isolated_registry):
    registry = isolated_registry
    value = deepcopy(addon_manifest())
    value["contributions"]["settings"][0]["permission"] = "settings.manage"
    _install(registry, value)
    registry.set_enabled("fake-addon", True)

    unavailable_video = {
        "navigation:workspace": "available",
        "workflow_executor:fake.generate": "available",
        "workflow_executor:fake.video": {
            "state": "unavailable", "reason_code": "worker_not_installed", "message": "missing",
            "action": {"kind": "open_route", "route": "/x/fake-addon/settings"},
        },
    }
    registry.update_health("fake-addon", _health("degraded", unavailable_video))
    effective = registry.effective_for_permissions({"apps.view", "workflows.run"})
    assert [item["id"] for item in effective["contributions"]["navigation"]] == ["workspace"]
    assert [item["id"] for item in effective["contributions"]["workflow_executors"]] == ["fake.generate"]
    assert "settings" not in effective["contributions"]

    registry.update_health("fake-addon", _health("unavailable"))
    effective = registry.effective_for_permissions({"apps.view", "workflows.run"})
    assert effective["contributions"]["navigation"][0]["availability"] == "available"
    assert "workflow_executors" not in effective["contributions"]

    registry.set_enabled("fake-addon", False)
    assert registry.effective_for_permissions({"apps.view"})["addons"] == []


def test_a_newly_requested_capability_does_not_hide_the_whole_addon(isolated_registry):
    """更新で機能が増えても、既に使えている画面を取り上げないこと。

    以前は未許可の host 機能が 1 つでもあると effective から丸ごと外れ、
    利用者は理由も分からないまま拡張機能を見失った。実際の防御は呼び出しごとに
    bridge が行う (capability_not_granted) ので、隠すのは締め出すだけだった。
    """
    registry = isolated_registry
    value = addon_manifest()
    _install(registry, value)
    registry.set_enabled("fake-addon", True, grants=list(value["host_capabilities"]))
    registry.update_health("fake-addon", _health())
    assert registry.effective_for_permissions({"apps.view"})["addons"][0]["pending_capabilities"] == []

    # 更新で新しい機能を要求し始める。許可はまだ増えていない。
    grown = deepcopy(value)
    grown["host_capabilities"] = [*value["host_capabilities"], "audio.capture"]
    grown["version"] = "9.9.9"
    _install(registry, grown)

    effective = registry.effective_for_permissions({"apps.view"})
    assert [item["id"] for item in effective["addons"]] == ["fake-addon"]
    assert effective["addons"][0]["pending_capabilities"] == ["audio.capture"]
    assert [item["id"] for item in effective["contributions"]["navigation"]] == ["workspace"]


def test_setup_required_keeps_setup_ui_but_hides_execution_contributions(isolated_registry):
    registry = isolated_registry
    _install(registry)
    registry.set_enabled("fake-addon", True)
    registry.update_health("fake-addon", _health("setup_required"))

    effective = registry.effective_for_permissions(
        {"apps.view", "settings.manage", "workflows.run"}
    )

    assert [item["id"] for item in effective["contributions"]["navigation"]] == ["workspace"]
    assert [item["id"] for item in effective["contributions"]["embedded_views"]] == ["workspace"]
    assert [item["id"] for item in effective["contributions"]["settings"]] == ["settings"]
    assert "commands" not in effective["contributions"]
    assert "quick_actions" not in effective["contributions"]
    assert "workflow_executors" not in effective["contributions"]
    assert "agent_tools" not in effective["contributions"]
    assert "context_actions" not in effective["contributions"]


def test_effective_etag_and_revision_change_deterministically(isolated_registry):
    registry = isolated_registry
    _install(registry)
    before = registry.effective_for_permissions({"apps.view"})
    registry.set_enabled("fake-addon", True)
    after = registry.effective_for_permissions({"apps.view"})
    assert before["etag"] != after["etag"]
    assert after["revision"] > before["revision"]
    assert registry.wait_for_revision(after["revision"], timeout=0.001) == after["revision"]


def test_disable_pending_remains_effective_until_completion_and_can_be_canceled(isolated_registry):
    registry = isolated_registry
    _install(registry)
    registry.set_enabled("fake-addon", True)
    registry.update_health("fake-addon", _health())

    pending = registry.begin_disable("fake-addon")
    assert pending["enabled"] is True
    assert pending["state"] == "disable_pending"
    assert registry.effective_for_permissions({"apps.view"})["addons"][0]["state"] == "disable_pending"
    disabled = registry.complete_disable("fake-addon")
    assert disabled["enabled"] is False
    assert registry.effective_for_permissions({"apps.view"})["addons"] == []

    registry.set_enabled("fake-addon", True)
    registry.begin_disable("fake-addon")
    registry.set_enabled("fake-addon", True)
    assert registry.complete_disable("fake-addon")["enabled"] is True


def test_incompatible_managed_manifest_remains_visible_but_never_effective(isolated_registry, tmp_path):
    registry = isolated_registry
    _install(registry)
    path = tmp_path / "data" / "addons" / "fake-addon" / registry.MANIFEST_NAME
    path.write_text('{"api_version":"3"}', encoding="utf-8")
    item = registry.list_addons()[0]
    assert item["state"] == "incompatible"
    assert item["health"]["reason_code"] == "contract_incompatible"
    with pytest.raises(registry.AddonRegistryError, match="有効化できません"):
        registry.set_enabled("fake-addon", True)
    assert registry.effective_for_permissions({"apps.view"})["addons"] == []
    assert registry.uninstall("fake-addon")["state"] == "not_installed"


def test_an_unreadable_state_is_not_taken_for_disabled_and_is_never_overwritten(isolated_registry, tmp_path):
    """目的: 登録の状態（有効・許可・借り先）を読めないとき、読めないと分かること（status は空の状態として無効と答えるので、それだけを信じない）。読めなかった空の状態を元に
    書き換えて、ほかの Add-on の登録を消さないこと。
    根拠: 2027-01-01 リーダーの評価。_read_state は読めない・壊れているときも {} を返すので、一時的な OSError や壊れたファイル 1 つで、
    有効な Add-on が無効に見え、止まっては困る常駐が黙って止まる道があった。書き込みは、その {} を元に全体を上書きしていた。
    評価: 本物のファイルを壊す・安全でない権限にする・フォルダに替える、のそれぞれで state_readable と書き込みを見る。
    ファイルがまだ無いのは「読めた・登録が無い」。ほかの読み手（status など）の答えは今までどおり。
    対象: addons/registry.py の _load_state・state_readable・_write_state。"""
    registry = isolated_registry
    path = registry._state_path()
    assert registry.state_readable() is True, "ファイルがまだ無い: 読めた上で、登録が無い"
    _install(registry)
    registry.set_enabled("fake-addon", True)
    assert registry.state_readable() is True and registry.status("fake-addon")["enabled"] is True
    good = path.read_bytes()

    def refused() -> None:
        before = path.read_bytes() if path.is_file() else None
        with pytest.raises(registry.AddonRegistryError, match="読めない"):
            registry.set_enabled("fake-addon", False)
        assert (path.read_bytes() if path.is_file() else None) == before, "読めない状態を元に、上書きしない"

    path.write_text('{"fake-addon": {"enabled": tr', encoding="utf-8")       # 書きかけ・壊れた
    assert registry.state_readable() is False
    assert registry.status("fake-addon")["enabled"] is False, "ほかの読み手の答えは今までどおり"
    refused()
    path.write_bytes(good)
    path.chmod(0o666)                                                          # ほかの人が書ける（安全でない）
    assert registry.state_readable() is False
    refused()
    path.chmod(0o600)
    assert registry.state_readable() is True and registry.status("fake-addon")["enabled"] is True
    path.unlink()
    path.mkdir()                                                               # 読めない（通常のファイルでない）
    assert registry.state_readable() is False
    refused()
    path.rmdir()
    path.write_bytes(good)
    path.chmod(0o600)               # 作り直したファイルは umask しだい（Linux の既定ではグループが書ける＝安全でない扱い）
    assert registry.set_enabled("fake-addon", False)["enabled"] is False and registry.state_readable() is True
