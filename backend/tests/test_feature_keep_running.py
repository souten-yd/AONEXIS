"""止まっては困る常駐（非公開の目録の keep_running）。

目的: 印のある拡張機能の常駐だけを、どの終わり方でも起こし直し、回数で諦めず、ログインのときに OS が直接起こすこと。
      無効化・更新・削除ではきちんと止まり、更新に失敗して前の版へ戻すときも同じ強さで上がること。
      印の無い物は、書き出す指示書も、呼ぶ操作も、今までと 1 バイトも変わらないこと。
評価: 常駐の操作（指示書の書き出し・起動・停止・自動起動の入切）を差し替え、書いた中身と呼ばれた順を見る。
      印の無い指示書は、変える前の全文と比べる。Linux では systemd に指示書を読ませて、文法の誤りが無いことも見る。
      本物の launchd での起こし直しは tests/test_launchd_units.py。
対象: feature:features-registry, file:backend/app/features/release_bundle.py, file:backend/app/features/registry.py, file:backend/app/applications/systemd.py
根拠: 2027-01-01 利用者の依頼。拡張機能の常駐は、どれも「異常終了のときだけ・60 秒に 5 回まで・ログイン後は AONEXIS が起きてから」でしか
      起き直らなかった。更新で止まる時を人が選べるよう、毎日の自動更新からも外す。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import get_config
from app.features import registry, release_bundle
from tests.machine import linux_only, needs
from tests.test_release_bundle_feature import bundle_bytes, prepare, spec

UNIT = "cdapp-feature-fake-addon.service"

# 変える前（2027-01-01 の main）が書いていた指示書の全文。印の無い物はこれと同じでなければならない
BEFORE = """[Unit]
Description=Control Deck: Optional feature: fake-addon
After=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=5

[Service]
Type=exec
WorkingDirectory={root}
Environment="CONTROL_DECK_FEATURE_ROOT={root}"
Environment="CONTROL_DECK_FEATURE_DATA_DIR={data}/feature-data/fake-addon"
Environment="CONTROL_DECK_SHARED_CACHE_DIR={data}/cache"
Environment="CONTROL_DECK_BASE_URL=http://127.0.0.1:{port}"
ExecStart="{root}/run.sh" "serve"
Restart=on-failure
RestartSec=3
TimeoutStopSec=30
KillSignal=SIGTERM
StandardOutput=append:{data}/features/fake-addon/logs/service.log
StandardError=append:{data}/features/fake-addon/logs/service.log

[Install]
WantedBy=default.target
"""
KEPT = BEFORE.replace("StartLimitIntervalSec=60\nStartLimitBurst=5\n", "StartLimitIntervalSec=0\n").replace(
    "Restart=on-failure\nRestartSec=3\n", "Restart=always\nRestartSec=1\n")


def _text(template: str, tmp_path: Path, version: str) -> str:
    data = tmp_path / "data"
    return template.format(root=data / "features" / "fake-addon" / "versions" / version, data=data, port=get_config().server.port)


@pytest.fixture(autouse=True)
def linux_host(monkeypatch):
    """配る物は Linux 用の架空の束（tests/test_release_bundle_feature.py と同じ）。Mac で流しても Linux として確かめる。"""
    from app.features import host_support
    from app.platforms.linux import LinuxPlatform

    monkeypatch.setattr(host_support, "host", LinuxPlatform())


@pytest.fixture
def service(monkeypatch, tmp_path):
    """常駐の操作の代わり。書いた指示書・呼ばれた順・動いているか・自動起動の入切を覚える。offer(版) で次に配る束を決める。"""
    seen = SimpleNamespace(units=[], calls=[], running=False, autostart=False, healthy=True)

    def write(name, body):
        seen.units.append(body)
        seen.calls.append("write")

    def run(verb, now):
        def act(name):
            assert name == UNIT
            seen.calls.append(verb)
            seen.running = now
            return True, ""
        return act

    def set_enabled(name, enabled):
        seen.calls.append("enable" if enabled else "disable")
        seen.autostart = enabled

    def health(_url, timeout=30.0):
        if not seen.healthy:
            raise release_bundle.ReleaseBundleError("feature service did not become healthy")

    def offer(version: str) -> None:
        prepare(monkeypatch, tmp_path, version, bundle_bytes(version))
        for name, value in (("write_unit", write), ("start", run("start", True)), ("restart", run("restart", True)), ("stop", run("stop", False)),
                            ("set_enabled", set_enabled),
                            ("query_status", lambda _name: {"status": "RUNNING" if seen.running else "STOPPED", "enabled": seen.autostart})):
            monkeypatch.setattr(release_bundle.systemd, name, value)
        monkeypatch.setattr(release_bundle, "_wait_health", health)

    seen.offer = offer
    return seen


@pytest.fixture
def listed(monkeypatch, tmp_path, service):
    """「機能と拡張」の一覧に、架空の拡張機能を 1 つ置く。値を返す辞書の keep_running を変えると、目録の印が変わる。"""
    definition = {"name": "Fake", "kind": "release-bundle", "route_gated": True, "summary": "Fake", **spec()}
    monkeypatch.setattr(registry, "FEATURES", {"fake-addon": definition})
    monkeypatch.setattr(registry, "KNOWN_FEATURES", {"fake-addon"})
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    addon = {"enabled": True, "granted_capabilities": ["theme.read"]}
    monkeypatch.setattr(release_bundle.addon_registry, "status", lambda _id, **_: dict(addon))
    monkeypatch.setattr(release_bundle.addon_registry, "set_enabled", lambda _id, enabled, **_: addon.update(enabled=enabled))
    monkeypatch.setattr(release_bundle, "health", lambda *_a: (service.running, "" if service.running else "service is stopped"))
    return definition


def test_an_unmarked_service_is_written_and_driven_exactly_as_before(service, listed, tmp_path):
    """導入・更新の失敗からの戻し・止まっている物の復旧・無効化のどれでも、指示書は前と同じ全文で、自動起動にも停止にも触れない。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", spec())
    assert service.units == [_text(BEFORE, tmp_path, "1.0.0")] and service.calls == ["write", "restart"]
    service.offer("2.0.0")
    service.healthy = False
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle.install("fake-addon", spec())
    assert service.units[1:] == [_text(BEFORE, tmp_path, "2.0.0"), _text(BEFORE, tmp_path, "1.0.0")]
    assert service.calls[2:] == ["write", "restart", "stop", "write", "restart"]
    service.healthy, service.running = True, False
    del service.calls[:]
    release_bundle.ensure_running("fake-addon", spec())
    assert service.units[-1] == _text(BEFORE, tmp_path, "1.0.0") and service.calls == ["write", "start"]
    del service.calls[:]
    assert registry.disable("fake-addon")["health"] == "healthy"
    assert service.calls == [] and service.running, "印の無い物は、無効にしても今までどおり動いたまま"
    assert "keep_running" not in registry.status("fake-addon")


def test_a_kept_service_never_gives_up_and_starts_at_login(service, tmp_path):
    """どの終わり方でも 1 秒後に起こし直し、回数で諦めない指示書。自動起動は、起動できた後に入れる（Mac は登録した物と同じ中身を置く）。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", {**spec(), "keep_running": True})
    assert service.units == [_text(KEPT, tmp_path, "1.0.0")]
    assert service.calls == ["write", "restart", "enable"] and service.autostart


@pytest.mark.parametrize("mark", [None, False, "yes", 1])
def test_only_a_true_mark_counts(mark):
    assert release_bundle.kept({"keep_running": True}) and not release_bundle.kept({} if mark is None else {"keep_running": mark})


def test_a_failed_update_brings_the_previous_version_back_just_as_strong(service, tmp_path):
    """新しい版が健康にならないとき: 止めて自動起動を消し、前の版を同じ強さで書いて起こし、起きてから自動起動を入れ直す。"""
    kept = {**spec(), "keep_running": True}
    service.offer("1.0.0")
    release_bundle.install("fake-addon", kept)
    service.offer("2.0.0")
    service.healthy = False
    del service.calls[:]
    with pytest.raises(release_bundle.ReleaseBundleError, match="healthy"):
        release_bundle.install("fake-addon", kept)
    assert service.units[-2:] == [_text(KEPT, tmp_path, "2.0.0"), _text(KEPT, tmp_path, "1.0.0")]
    assert service.calls == ["write", "restart", "enable", "stop", "disable", "write", "restart", "enable"]
    assert service.running and service.autostart
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()


def test_a_first_install_that_fails_leaves_nothing_to_start_at_login(service):
    service.offer("1.0.0")
    service.healthy = False
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle.install("fake-addon", {**spec(), "keep_running": True})
    assert service.calls == ["write", "restart", "enable", "stop", "disable"] and not service.running and not service.autostart


def test_a_previous_version_that_does_not_start_is_not_left_for_login(service, monkeypatch):
    """戻した前の版が起動できなかったら、自動起動に置かない（動くと確かめていない物を、ログインのたびに起こさない）。"""
    kept = {**spec(), "keep_running": True}
    service.offer("1.0.0")
    release_bundle.install("fake-addon", kept)
    service.offer("2.0.0")
    service.healthy = False
    starts = iter([(True, ""), (False, "refused")])
    monkeypatch.setattr(release_bundle.systemd, "restart", lambda _name: next(starts))
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle.install("fake-addon", kept)
    assert not service.autostart


def test_a_login_start_that_cannot_be_registered_is_not_passed_over(service, monkeypatch):
    """自動起動を登録できなかったら、黙って通さず失敗にする（前の版へ戻し、理由を伝える）。"""
    kept = {**spec(), "keep_running": True}
    service.offer("1.0.0")
    release_bundle.install("fake-addon", kept)
    service.offer("2.0.0")
    monkeypatch.setattr(release_bundle.systemd, "set_enabled", lambda name, enabled: setattr(service, "autostart", False))
    with pytest.raises(release_bundle.ReleaseBundleError, match="start at login"):
        release_bundle.install("fake-addon", kept)
    assert service.running and "versions/1.0.0" in service.units[-1]


def test_turning_it_off_stops_it_and_it_is_not_called_broken(service, listed):
    """無効化: 自動起動を先に消してから止める。止めた物を「修復が必要」と言わない。有効化で、同じ強さで戻る。"""
    listed["keep_running"] = True
    service.offer("1.0.0")
    release_bundle.install("fake-addon", listed)
    del service.calls[:]
    state = registry.disable("fake-addon")
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart
    assert (state["enabled"], state["error"], state["keep_running"]) == (False, "", True)
    del service.calls[:]
    registry.restore_feature_services()
    assert service.calls == [], "無効にした物を、起動時の復旧が起こさない"
    assert registry.enable("fake-addon")["enabled"] is True
    assert service.calls == ["write", "start", "enable"] and service.running and service.autostart


def test_a_stop_that_fails_is_reported(service, listed, monkeypatch):
    listed["keep_running"] = True
    service.offer("1.0.0")
    release_bundle.install("fake-addon", listed)
    monkeypatch.setattr(release_bundle.systemd, "stop", lambda _name: (False, "busy"))
    with pytest.raises(registry.FeatureError, match="busy"):
        registry.disable("fake-addon")
    assert not service.autostart, "止められなくても、次のログインでは起きない"


def test_removing_it_stops_it_and_removes_the_login_start(service, listed, monkeypatch):
    listed["keep_running"] = True
    service.offer("1.0.0")
    release_bundle.install("fake-addon", listed)
    monkeypatch.setattr(release_bundle.systemd, "remove_unit", lambda name: service.calls.append("remove"))   # 中で自動起動も消す（systemd.remove_unit）
    monkeypatch.setattr(release_bundle.addon_registry, "uninstall", lambda _id, **_: None)
    del service.calls[:]
    registry.uninstall("fake-addon")
    assert service.calls == ["disable", "stop", "stop", "remove"] and not service.running


def test_a_running_one_is_left_alone_at_boot_and_a_stopped_one_comes_back_strong(service, listed, tmp_path):
    listed["keep_running"] = True
    service.offer("1.0.0")
    release_bundle.install("fake-addon", listed)
    del service.calls[:]
    registry.restore_feature_services()          # ログインのときに OS が先に起こしている
    assert service.calls == []
    service.running = False
    registry.restore_feature_services()
    assert service.calls == ["write", "start", "enable"] and service.units[-1] == _text(KEPT, tmp_path, "1.0.0")


def test_a_mark_added_or_removed_later_waits_for_the_next_write(service, listed, tmp_path):
    """目録の印が後から変わっても、動いている物はその場では変えない。次に書き出す時（更新・入れ直し、止まっている物の起動）に効く。

    外れた後も、強いまま動いている間は、無効化できちんと止まる。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", listed)
    del service.calls[:]
    listed["keep_running"] = True                 # 後から付いた
    registry.restore_feature_services()
    assert service.calls == [] and not service.autostart
    assert registry.status("fake-addon")["keep_running"] is True, "毎日の自動更新からは、すぐに外れる"
    release_bundle.install("fake-addon", listed)
    assert service.calls == ["write", "restart", "enable"] and service.units[-1] == _text(KEPT, tmp_path, "1.0.0")
    del service.calls[:]
    del listed["keep_running"]                    # 後から外れた
    registry.restore_feature_services()
    assert service.calls == [] and service.autostart
    registry.disable("fake-addon")
    assert service.calls == ["disable", "stop"] and not service.running
    registry.enable("fake-addon")
    assert service.units[-1] == _text(BEFORE, tmp_path, "1.0.0") and not service.autostart
    service.autostart = True                      # 強いまま動いている物を、印の無い目録で更新する
    del service.calls[:]
    release_bundle.install("fake-addon", listed)
    assert service.calls == ["write", "restart", "disable"] and service.units[-1] == _text(BEFORE, tmp_path, "1.0.0")


@linux_only("systemd が指示書を読む")
@needs("systemd-analyze")
def test_systemd_accepts_the_kept_unit(tmp_path):
    """諦めない指示書（StartLimitIntervalSec=0・Restart=always・RestartSec=1）を、本物の systemd が誤りなく読む。"""
    from app.applications import systemd

    program = tmp_path / "run.sh"
    program.write_text("#!/bin/sh\nexec sleep 300\n", encoding="utf-8")
    program.chmod(0o755)
    unit = tmp_path / "cdapp-feature-sample.service"
    unit.write_text(systemd.build_unit_content(
        name="sample", exec_argv=[str(program), "serve"], working_directory=str(tmp_path), environment={"A": "b"}, restart_policy="always",
        stop_timeout_seconds=30, stdout_path=tmp_path / "log", stderr_path=tmp_path / "log", restart_seconds=1, start_limit=False), encoding="utf-8")
    done = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], capture_output=True, text=True, timeout=60, check=False)
    problems = [line for line in (done.stdout + done.stderr).splitlines() if unit.name in line]
    assert problems == [], problems
