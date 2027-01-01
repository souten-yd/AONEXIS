"""目的: この画面の外で動かし、登録だけしてある Add-on を「未導入」と見せず、「導入」で別の版を重ねないこと。
評価: 登録があり current が無いと、導入済み・管理外・登録の版と有効の状態で出る。配る物が無い OS（Mac）でも、動いていれば「利用中」と出る。観測がまだ無い間は壊れたと言わず、つながらないときは理由が出る。導入・有効化・無効化・削除・更新は断られ、取得も登録の変更も起きない。ここで導入した物（壊れた current も含む）と、登録の無い物は今までどおり。
対象: feature:features-registry, file:backend/app/features/registry.py, api:GET /api/v1/features
根拠: 2026-12-27 利用者「Linuxで導入されているはずなのに、ボタン出てるよ」。2027-01-01 Mac で動いている Add-on が「切」と出た
"""
from __future__ import annotations

import pytest

from app.addons import registry as addon_registry
from app.features import registry, release_bundle

FEATURE = "media-forge"


@pytest.fixture
def outside(monkeypatch, tmp_path):
    """登録だけしてある Add-on。返す dict を書き換えると、登録の状態が変わる。"""
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(release_bundle, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(registry.host_support, "reason", lambda _id: "")
    monkeypatch.setattr(registry.host_support, "unsupported", lambda _id: "")
    found = {"version": "9.8.7", "enabled": True, "health": None}
    addon_id = registry.FEATURES[FEATURE]["addon_id"]
    monkeypatch.setattr(addon_registry, "installed_ids", lambda: {addon_id} if found else set())
    monkeypatch.setattr(addon_registry, "status", lambda _id, **_: dict(found))
    return found


def test_a_registered_service_counts_as_installed(outside):
    value = registry.status(FEATURE)
    assert (value["installed"], value["managed"], value["enabled"]) == (True, False, True)
    assert value["version"] == "9.8.7" and value["error"] == ""
    assert value["outside"] == registry.FEATURES[FEATURE]["addon_id"]


@pytest.mark.parametrize("on", [True, False])
def test_the_switch_is_shown_as_it_is_where_no_package_exists(outside, monkeypatch, on):
    for name in ("reason", "unsupported"):
        monkeypatch.setattr(registry.host_support, name, lambda _id: "Linux 用だけが公開されています。Mac では使えません")
    outside["enabled"] = on
    value = registry.status(FEATURE)
    assert (value["enabled"], value["requested_enabled"]) == (on, on) and value["health"] == "healthy"
    assert "host_note" not in value


@pytest.mark.parametrize("state", ["healthy", "degraded", "setup_required"])
def test_a_service_that_answers_is_not_broken(outside, state):
    outside["health"] = {"status": state, "message": "x"}
    value = registry.status(FEATURE)
    assert value["enabled"] and not value["error"]


def test_a_silent_service_says_why(outside):
    outside["health"] = {"status": "unavailable", "message": "つながりません"}
    value = registry.status(FEATURE)
    assert value["installed"] and not value["enabled"] and value["requested_enabled"]
    assert value["error"] == "つながりません"


def test_a_switched_off_one_stays_installed(outside):
    outside["enabled"] = False
    value = registry.status(FEATURE)
    assert value["installed"] and not value["enabled"] and not value["requested_enabled"]


@pytest.mark.parametrize("change", ["install", "enable", "disable", "uninstall", "update"])
def test_nothing_is_changed_from_here(outside, monkeypatch, change):
    def touched(*_args, **_kwargs):
        raise AssertionError("外で動かしている物に触った")

    for name in ("install", "uninstall", "ensure_running"):
        monkeypatch.setattr(release_bundle, name, touched)
    for name in ("install", "uninstall", "set_enabled"):
        monkeypatch.setattr(addon_registry, name, touched)
    with pytest.raises(registry.FeatureError):
        getattr(registry, change)(FEATURE)


def test_one_installed_here_can_still_be_repaired(outside, tmp_path):
    root = tmp_path / "features" / FEATURE
    root.mkdir(parents=True, mode=0o700)
    (root / "current").symlink_to(root / "versions" / "gone")
    value = registry.status(FEATURE)
    assert "outside" not in value and not value["installed"]


def test_an_unregistered_one_still_offers_install(outside):
    outside.clear()
    value = registry.status(FEATURE)
    assert "outside" not in value and not value["installed"] and value["available"]
