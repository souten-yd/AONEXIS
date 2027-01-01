"""目的: Add-on の登録簿（導入・有効化・健康・無効化・実効一覧）が、権限や互換性に応じて正しい範囲だけを出すこと。
評価: 新しく要る capability があっても Add-on 全体を隠さない。無効化の保留は完了まで有効。ETag・revision は決定的に変わる。非互換の manifest は見えても有効にならない。未知の grant・symlink は拒否。setup が要る間は実行の寄与を隠す。
対象: feature:addons, file:backend/app/addons
"""
from __future__ import annotations

import json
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
    評価: 本物のファイルを壊す・安全でない権限にする・フォルダに替える、のそれぞれで local_enabled（この機械の分を 1 回で読む口）と書き込みを見る。
    ファイルがまだ無いのは「読めた・登録が無い」。ほかの読み手（status など）の答えは今までどおり。
    対象: addons/registry.py の _load_state・local_enabled・_write_state。"""
    registry = isolated_registry
    path = registry._state_path()
    assert registry.local_enabled("fake-addon") == (False, "no-file"), "ファイルがまだ無い: 読めた上で、登録が無い"
    _install(registry)
    registry.set_enabled("fake-addon", True)
    assert registry.local_enabled("fake-addon") == (True, "entry") and registry.status("fake-addon")["enabled"] is True
    good = path.read_bytes()

    def refused() -> None:
        before = path.read_bytes() if path.is_file() else None
        with pytest.raises(registry.AddonRegistryError, match="読めない"):
            registry.set_enabled("fake-addon", False)
        assert (path.read_bytes() if path.is_file() else None) == before, "読めない状態を元に、上書きしない"

    path.write_text('{"fake-addon": {"enabled": tr', encoding="utf-8")       # 書きかけ・壊れた
    assert registry.local_enabled("fake-addon") == (None, "unreadable")
    assert registry.status("fake-addon")["enabled"] is False, "ほかの読み手の答えは今までどおり"
    refused()
    path.write_bytes(good)
    path.chmod(0o666)                                                          # ほかの人が書ける（安全でない）
    assert registry.local_enabled("fake-addon") == (None, "unreadable")
    refused()
    path.chmod(0o600)
    assert registry.local_enabled("fake-addon") == (True, "entry") and registry.status("fake-addon")["enabled"] is True
    path.unlink()
    path.mkdir()                                                               # 読めない（通常のファイルでない）
    assert registry.local_enabled("fake-addon") == (None, "unreadable")
    refused()
    path.rmdir()
    path.write_bytes(good)
    path.chmod(0o600)               # 作り直したファイルは umask しだい（Linux の既定ではグループが書ける＝安全でない扱い）
    assert registry.set_enabled("fake-addon", False)["enabled"] is False and registry.local_enabled("fake-addon") == (False, "entry")


def test_whether_this_machines_one_is_on_is_read_straight_from_the_state_in_one_read(isolated_registry, tmp_path):
    """目的: この機械に入れた方が有効かを、登録の状態のファイル 1 回の読みだけで答えること（local_enabled）。「分からない」を「無効」と答えないこと。
    根拠: 2027-01-01 リーダーの評価。status() は登録フォルダと manifest も通るので、フォルダが無い・権限がゆるいだけで、
    状態には enabled: true とあるのに「無効」と読まれ、止まっては困る常駐が止まる道があった。読めたかと中身を別々に 2 度読む道もあった。
    評価: 本物のファイルで、有効・無効・項目なし・ファイルなし・項目の型が違う・登録フォルダが無い・借りている間、を見る。読む回数も数える。
    対象: addons/registry.py の local_enabled・_load_raw。"""
    import shutil

    registry = isolated_registry
    path = registry._state_path()
    assert registry.local_enabled("fake-addon") == (False, "no-file")
    _install(registry)
    assert registry.local_enabled("fake-addon") == (False, "entry")
    assert registry.local_enabled("another") == (False, "no-entry")
    registry.set_enabled("fake-addon", True)
    reads = []
    real = registry._load_raw
    registry._load_raw = lambda: (reads.append(1), real())[1]
    try:
        assert registry.local_enabled("fake-addon") == (True, "entry") and len(reads) == 1, "読むのは 1 回だけ"
    finally:
        registry._load_raw = real

    shutil.rmtree(registry._addon_dir("fake-addon"))             # 登録フォルダだけが消えた: status は答えられない
    with pytest.raises(registry.AddonRegistryError):
        registry.status("fake-addon")
    assert registry.local_enabled("fake-addon") == (True, "entry"), "状態に有効とあれば、有効"

    good = json.loads(path.read_text(encoding="utf-8"))
    for odd in ({"fake-addon": 5}, {"fake-addon": {**good["fake-addon"], "enabled": "yes"}},
                {"fake-addon": {"machine": "other", "local": [1]}}):
        path.write_text(json.dumps(odd), encoding="utf-8")
        path.chmod(0o600)
        assert registry.local_enabled("fake-addon") == (None, "entry"), f"型が違う項目は、分からない: {odd}"
    # 借りている間は、この機械に入れた方（local）を見る。貸す側の enabled は見ない
    for whole, expected in (({"machine": "other", "enabled": True, "local": {"enabled": False}}, (False, "entry")),
                            ({"machine": "other", "enabled": False, "local": {"enabled": True}}, (True, "entry")),
                            ({"machine": "other", "enabled": True}, (False, "no-entry"))):
        path.write_text(json.dumps({"fake-addon": whole}), encoding="utf-8")
        path.chmod(0o600)
        assert registry.local_enabled("fake-addon") == expected


def test_removing_fails_before_anything_is_deleted_when_the_state_is_unreadable(isolated_registry):
    """目的: 登録の状態を読めないとき、削除が失敗と返るなら、登録フォルダも消していないこと（半端に終わらない）。
    根拠: 2027-01-01 リーダーの評価。uninstall はフォルダを先に消してから状態を書き、書けずに失敗していた（フォルダだけが無くなる）。
    評価: 本物のファイルを壊してから uninstall。失敗し、フォルダと manifest が残る。直した後は、今までどおり消える（ふつうのときの結果は同じ）。
    対象: addons/registry.py の uninstall。"""
    registry = isolated_registry
    _install(registry)
    registry.set_enabled("fake-addon", True)
    path = registry._state_path()
    good = path.read_bytes()
    path.write_text('{"fake-addon": {"enabled": tr', encoding="utf-8")
    with pytest.raises(registry.AddonRegistryError, match="読めない"):
        registry.uninstall("fake-addon")
    assert (registry._addon_dir("fake-addon") / registry.MANIFEST_NAME).is_file(), "失敗と返るなら、消していない"
    path.write_bytes(good)
    path.chmod(0o600)
    registry.uninstall("fake-addon")
    assert not registry._addon_dir("fake-addon").exists() and "fake-addon" not in json.loads(path.read_text(encoding="utf-8"))


def test_an_update_in_the_middle_does_not_cancel_a_persons_disable(isolated_registry):
    """目的: 人が無効化を押してから済むまでの間に更新（install）が入っても、無効化が取り消されないこと。取り消すのは、有効化だけ。
    根拠: 2027-01-01 別の組の評価（46be5610）。更新の終わりの install が無効化の途中の印を消し、常駐が動き続けるのに「無効化しました」と出た。
    評価: 始める → 更新 → 済ませる で無効。始める → 有効化 → 済ませる は、今までどおり有効のまま。
    対象: addons/registry.py の install・begin_disable・complete_disable。"""
    registry = isolated_registry
    _install(registry)
    registry.set_enabled("fake-addon", True)
    assert registry.begin_disable("fake-addon")["state"] == "disable_pending"
    _install(registry)
    assert registry.complete_disable("fake-addon")["enabled"] is False
    registry.set_enabled("fake-addon", True)
    registry.begin_disable("fake-addon")
    registry.set_enabled("fake-addon", True)
    assert registry.complete_disable("fake-addon")["enabled"] is True


def test_every_change_refuses_when_its_own_read_fails(isolated_registry, tmp_path):
    """目的: 書き換えの元にする読みだけが失敗しても、空の状態から書いて、ほかの Add-on の登録を消さないこと。
    根拠: 2027-01-01 別の組の評価（46be5610）。書く直前の確かめは通り、元の読みだけが失敗すると、登録が 1 件だけの状態に置き換わった。
    評価: 導入・有効化・無効化・委譲の許可・借用・削除で、何回めの読みを落としても、もう 1 つの Add-on の登録が残る。
    対象: addons/registry.py の _state_to_change を使う書き手の全部。"""
    from app.addons.schema import parse_manifest

    registry = isolated_registry
    other = {**addon_manifest(), "id": "other-addon"}
    real = registry._load_raw
    changes = (
        lambda: _install(registry), lambda: registry.set_enabled("fake-addon", True), lambda: registry.set_enabled("fake-addon", False),
        lambda: registry.set_approved_delegations("fake-addon", []), lambda: registry.complete_disable("fake-addon"),
        lambda: registry.borrow(parse_manifest(addon_manifest()), "node-1", {}, "digest"), lambda: registry.uninstall("fake-addon"),
    )
    for change in changes:
        for broken in range(1, 9):
            registry._state_path().unlink(missing_ok=True)
            _install(registry)
            _install(registry, other)
            registry.set_enabled("other-addon", True)
            reads = []

            def load():
                reads.append(1)
                return ("unreadable", {}) if len(reads) == broken else real()

            registry._load_raw = load
            try:
                change()
            except registry.AddonRegistryError:
                pass
            finally:
                registry._load_raw = real
            assert registry.local_enabled("other-addon") == (True, "entry"), (changes.index(change), broken)
