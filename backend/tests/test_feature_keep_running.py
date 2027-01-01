"""止まっては困る常駐（非公開の目録の keep_running）。

目的: 印のある拡張機能の常駐だけを、どの終わり方でも起こし直し、回数で諦めず、ログインのときに OS が直接起こすこと。
      望む状態は 1 つ（有効なら強く動く＋ログイン時の起動に登録、無効なら停止＋登録なし）で、導入・更新・戻し・有効化・
      無効化・削除・起動時の復旧のどれの後も、そこへ合っていること（release_bundle.settle）。2 つ同時に動かさない・
      人が止めたら止まったまま・黙って止まったまま／動いたままにしない。
      印の無い物は、書き出す指示書も、呼ぶ操作も、今までと 1 バイトも変わらないこと。
評価: 常駐の操作（指示書の書き出し・起動・停止・自動起動の入切）を差し替え、書いた中身と呼ばれた順を見る。
      印の無い指示書は、変える前の全文と比べる。Linux では systemd に指示書を読ませて、文法の誤りが無いことも見る。
      本物の launchd での起こし直しは tests/test_launchd_units.py。
対象: feature:features-registry, file:backend/app/features/release_bundle.py, file:backend/app/features/registry.py, file:backend/app/applications/systemd.py
根拠: 2027-01-01 利用者の依頼と、別の組の評価（無効のまま更新すると動き出す・「拡張機能」の面からの無効化と削除が止めない・
      更新の最中の無効化が取り消される・無効化の途中で落ちると動いたまま残る、ほか）。拡張機能の常駐は、どれも「異常終了のときだけ・60 秒に 5 回まで・ログイン後は AONEXIS が起きてから」でしか
      起き直らなかった。更新で止まる時を人が選べるよう、毎日の自動更新からも外す。
"""
from __future__ import annotations

import fcntl
import json
import os
import subprocess
import threading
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
    """常駐の操作と Add-on の登録の代わり。書いた指示書・呼ばれた順・動いているか・自動起動の入切・有効かを覚える。offer(版) で次に配る束を決める。"""
    seen = SimpleNamespace(units=[], calls=[], running=False, autostart=False, healthy=True, installed=False, enabled=False, machine="",
                           stops=True, registers=True, readable=True, pid=None, folder="", broken=False, lost=False, reads=0)
    addons = release_bundle.addon_registry

    def write(name, body):
        seen.units.append(body)
        seen.calls.append("write")

    def run(verb, now):
        def act(name):
            assert name == UNIT
            seen.calls.append(verb)
            if verb == "stop" and not seen.stops:
                return False, "busy"
            seen.running = now
            return True, ""
        return act

    def set_enabled(name, enabled):
        seen.calls.append("enable" if enabled else "disable")
        seen.autostart = enabled and seen.registers

    def health(_url, timeout=30.0):
        if callable(seen.healthy):
            seen.healthy()
        elif not seen.healthy:
            raise release_bundle.ReleaseBundleError("feature service did not become healthy")

    def addon_status(_id, **_):
        if not seen.installed or seen.broken:       # broken: 登録フォルダが無い・権限がゆるい（状態のファイルは読める）
            raise addons.AddonRegistryError("not installed")
        # 本物と同じ: 登録の状態を読めないと、空の状態として「無効」と答える（これを信じて止めてはいけない）
        return {"enabled": seen.enabled and seen.readable and not seen.lost, "granted_capabilities": ["theme.read"]}

    def addon_enable(_id, enabled, *_a, **_k):
        addon_status(_id)
        if not seen.readable:
            raise addons.AddonRegistryError("the registry state cannot be read")
        seen.enabled = enabled

    def addon_local(_id):
        """本物の local_enabled と同じ答え: 登録の状態を 1 回だけ読んだ結果（フォルダは通さない）。lost は、状態のファイルごと無い。"""
        seen.reads += 1
        if not seen.readable:
            return None, "unreadable"
        if seen.lost:
            return False, "no-file"
        return (seen.enabled, "entry") if seen.installed else (False, "no-entry")

    def addon_remove(_id, **_):
        addon_status(_id)
        seen.installed = seen.enabled = False

    def offer(version: str) -> None:
        prepare(monkeypatch, tmp_path, version, bundle_bytes(version))
        for name, value in (("write_unit", write), ("start", run("start", True)), ("restart", run("restart", True)), ("stop", run("stop", False)),
                            ("set_enabled", set_enabled), ("read_unit", lambda _name: seen.units[-1] if seen.units else ""),
                            ("remove_unit", lambda _name: (seen.calls.append("remove"), setattr(seen, "autostart", False))),
                            ("query_status", lambda _name: {"status": "RUNNING" if seen.running else "STOPPED", "enabled": seen.autostart,
                                                            "pid": seen.pid, "working_directory": seen.folder})):
            monkeypatch.setattr(release_bundle.systemd, name, value)
        monkeypatch.setattr(release_bundle, "_wait_health", health)
        for name, value in (("status", addon_status), ("set_enabled", addon_enable), ("uninstall", addon_remove),
                            ("local_enabled", addon_local),
                            ("install", lambda parsed: seen.register(parsed)), ("machine_of", lambda _id: seen.machine)):
            monkeypatch.setattr(addons, name, value)

    def register(_parsed) -> None:
        if not seen.readable:
            raise addons.AddonRegistryError("the registry state cannot be read")
        seen.installed = True

    seen.register = register

    def put(definition: dict, version: str = "1.0.0", *, on: bool = True) -> None:
        """導入し、（on なら）有効にして、呼ばれた順の記録を空にする。"""
        offer(version)
        release_bundle.install("fake-addon", definition)
        if on:
            seen.enabled = True
            release_bundle.ensure_running("fake-addon", definition)
            release_bundle.settle("fake-addon", definition)
        del seen.calls[:]

    seen.offer, seen.put = offer, put
    return seen


@pytest.fixture
def listed(monkeypatch, tmp_path, service):
    """「機能と拡張」の一覧に、架空の拡張機能を 1 つ置く。値を返す辞書の keep_running を変えると、目録の印が変わる。"""
    definition = {"name": "Fake", "kind": "release-bundle", "route_gated": True, "summary": "Fake", **spec()}
    monkeypatch.setattr(registry, "FEATURES", {"fake-addon": definition})
    monkeypatch.setattr(registry, "KNOWN_FEATURES", {"fake-addon"})
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(registry, "sync_private", lambda **_: None)
    monkeypatch.setattr(release_bundle, "health", lambda *_a: (service.running, "" if service.running else "service is stopped"))
    return definition


@pytest.fixture
def kept(listed):
    listed["keep_running"] = True
    return listed


def test_an_unmarked_service_is_written_and_driven_exactly_as_before(service, listed, tmp_path):
    """導入・更新の失敗からの戻し・止まっている物の復旧・無効化・「拡張機能」の面からの無効化のどれでも、指示書は前と同じ全文で、自動起動にも停止にも触れない。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", spec())
    assert service.units == [_text(BEFORE, tmp_path, "1.0.0")] and service.calls == ["write", "restart"]
    assert service.running, "印の無い物は、有効にする前でも今までどおり動いたまま"
    service.enabled = True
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
    service.enabled = True
    registry.withdraw_addon("fake-addon", lambda: setattr(service, "enabled", False))
    registry.restore_feature_services()
    assert service.calls == [] and service.running
    status = registry.status("fake-addon")
    assert "keep_running" not in status and "service" not in status


def test_a_kept_service_never_gives_up_and_starts_at_login(service, kept, tmp_path):
    """どの終わり方でも 1 秒後に起こし直し、回数で諦めない指示書。自動起動は、有効にして、起動できた後に入れる（Mac は登録した物と同じ中身を置く）。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", kept)
    assert service.units == [_text(KEPT, tmp_path, "1.0.0")]
    del service.calls[:]
    assert registry.enable("fake-addon")["enabled"] is True
    assert service.calls == ["write", "start", "enable"] and service.running and service.autostart


@pytest.mark.parametrize("mark", [None, False, "yes", 1])
def test_only_a_true_mark_counts(mark):
    assert release_bundle.kept({"keep_running": True}) and not release_bundle.kept({} if mark is None else {"keep_running": mark})


# ── 1. ログイン時の起動へは、有効なときだけ ─────────────────────────────

def test_a_first_install_is_never_started_before_it_is_turned_on(service, kept):
    """初めての導入は、起動しない（試運転と入れ替えだけ）。無効のまま、確かめは有効化のとき。画面には「まだ確かめていない」と出る。"""
    service.offer("1.0.0")
    release_bundle.install("fake-addon", kept)
    assert "restart" not in service.calls and "start" not in service.calls and "enable" not in service.calls
    assert not service.running and not service.autostart
    shown = registry.status("fake-addon")
    assert (shown["enabled"], shown["error"], shown["service"]["alert"], shown["service"]["unverified"]) == (False, "", "", True)
    registry.enable("fake-addon")
    assert service.running and registry.status("fake-addon")["service"]["unverified"] is False


def test_updating_one_that_is_off_never_starts_it(service, kept, tmp_path, monkeypatch):
    """無効のまま「更新」しても、一度も起動しない（確かめのためにも起こさない）。入れ替えだけ行い、ログイン時の起動にも入れない。
    失敗して前の版へ戻すときも、起こさない。"""
    service.put(kept)
    registry.disable("fake-addon")
    assert registry.status("fake-addon")["service"]["unverified"] is False, "動かして確かめた版を止めただけ"
    del service.calls[:]
    service.offer("2.0.0")
    release_bundle.install("fake-addon", kept)
    assert service.calls == ["write", "stop"] and not service.running and not service.autostart
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "2.0.0").resolve(), "版は新しくなる"
    assert registry.status("fake-addon")["service"]["unverified"] is True, "この版は、まだ動かして確かめていない"
    service.offer("3.0.0")

    def refuse(_parsed):
        raise release_bundle.addon_registry.AddonRegistryError("manifest is not acceptable")

    monkeypatch.setattr(release_bundle.addon_registry, "install", lambda parsed: refuse(parsed) if parsed.manifest.version == "3.0.0" else None)
    del service.calls[:]
    with pytest.raises(release_bundle.ReleaseBundleError, match="not acceptable"):
        release_bundle.install("fake-addon", kept)
    assert "restart" not in service.calls and "start" not in service.calls and "enable" not in service.calls
    assert not service.running and not service.autostart and (root / "current").resolve() == (root / "versions" / "2.0.0").resolve()


def test_one_that_is_off_but_was_left_running_is_stopped_by_the_update_not_restarted(service, listed, tmp_path):
    """印が後から付いた物: 無効でも（印の無い間の決まりで）動いたままだった。印のある目録で更新すると、起こし直さずに止める。"""
    service.put(listed)
    service.enabled = False
    assert service.running
    listed["keep_running"] = True
    service.offer("2.0.0")
    release_bundle.install("fake-addon", listed)
    assert service.calls == ["write", "stop"] and not service.running and service.units[-1] == _text(KEPT, tmp_path, "2.0.0")


def test_an_update_of_one_that_is_on_keeps_it_on(service, kept, tmp_path):
    service.put(kept)
    service.offer("2.0.0")
    release_bundle.install("fake-addon", kept)
    assert service.calls == ["write", "restart"] and service.running and service.autostart
    assert service.units[-1] == _text(KEPT, tmp_path, "2.0.0")


def test_a_failed_update_brings_the_previous_version_back_just_as_strong(service, kept, tmp_path):
    """新しい版が健康にならないとき: 止めて、前の版を同じ強さで書いて起こす。有効な物は、ログイン時の起動に入ったまま。"""
    service.put(kept)
    service.offer("2.0.0")
    service.healthy = False
    with pytest.raises(release_bundle.ReleaseBundleError, match="healthy"):
        release_bundle.install("fake-addon", kept)
    assert service.units[-2:] == [_text(KEPT, tmp_path, "2.0.0"), _text(KEPT, tmp_path, "1.0.0")]
    assert service.calls == ["write", "restart", "stop", "write", "restart"]
    assert service.running and service.autostart
    root = tmp_path / "data" / "features" / "fake-addon"
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()


def test_a_first_install_that_fails_leaves_nothing_behind(service, kept, monkeypatch, tmp_path):
    service.offer("1.0.0")

    def refuse(_parsed):
        raise release_bundle.addon_registry.AddonRegistryError("manifest is not acceptable")

    monkeypatch.setattr(release_bundle.addon_registry, "install", refuse)
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle.install("fake-addon", kept)
    assert not {"start", "restart", "enable"} & set(service.calls) and not service.running and not service.autostart
    assert not (tmp_path / "data" / "features" / "fake-addon" / "current").exists()


def test_a_previous_version_that_does_not_start_is_not_left_for_login(service, kept, monkeypatch):
    """戻した前の版が起動できなかったら、自動起動に置かない（動くと確かめていない物を、ログインのたびに起こさない）。"""
    service.put(kept)
    service.offer("2.0.0")
    service.healthy = False
    starts = iter([(True, ""), (False, "refused")])
    monkeypatch.setattr(release_bundle.systemd, "restart", lambda _name: next(starts))
    with pytest.raises(release_bundle.ReleaseBundleError):
        release_bundle.install("fake-addon", kept)
    assert not service.autostart


# ── 10. 登録の失敗を黙って捨てない ─────────────────────────────

def test_a_login_start_that_cannot_be_registered_is_not_passed_over(service, kept):
    """自動起動を登録できなかったら、黙って通さず失敗にする（有効化でも、復旧でも）。"""
    service.put(kept, on=False)
    service.registers = False
    with pytest.raises(registry.FeatureError, match="start at login"):
        registry.enable("fake-addon")
    assert not service.running and not service.enabled, "有効にできなかった物は、元の無効へ戻して止める"


def test_a_roll_back_that_cannot_register_says_so(service, kept):
    """前の版へ戻した後、ログイン時の起動に入れ直せなかったら、更新の失敗の理由に添えて伝える（黙って捨てない）。"""
    service.put(kept)
    service.autostart = False         # 登録が外れていて（落ちた後など）、入れ直しも通らない
    service.registers = False
    service.offer("2.0.0")
    service.healthy = False
    with pytest.raises(release_bundle.ReleaseBundleError, match=r"healthy.*start at login"):
        release_bundle.install("fake-addon", kept)
    assert service.running and "versions/1.0.0" in service.units[-1]


# ── 無効化・有効化・削除 ─────────────────────────────

def test_turning_it_off_stops_it_and_it_is_not_called_broken(service, kept):
    """無効化: 自動起動を先に消してから止める。止めた物を「修復が必要」と言わない。有効化で、同じ強さで戻る。"""
    service.put(kept)
    state = registry.disable("fake-addon")
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart
    assert (state["enabled"], state["error"], state["keep_running"]) == (False, "", True)
    assert state["service"] == {"running": False, "autostart": False, "alert": "", "running_version": "", "selected_version": "1.0.0", "pending_strong": False,
                                "unverified": False}
    del service.calls[:]
    registry.restore_feature_services()
    assert "start" not in service.calls and not service.running, "無効にした物を、起動時の復旧が起こさない"
    del service.calls[:]
    assert registry.enable("fake-addon")["enabled"] is True
    assert service.calls == ["write", "start", "enable"] and service.running and service.autostart


def test_a_stop_that_fails_is_reported(service, kept):
    service.put(kept)
    service.stops = False
    with pytest.raises(registry.FeatureError, match="busy"):
        registry.disable("fake-addon")
    assert not service.autostart, "止められなくても、次のログインでは起きない"


def test_removing_it_stops_it_and_removes_the_login_start(service, kept):
    service.put(kept)
    registry.uninstall("fake-addon")
    assert service.calls == ["disable", "stop", "stop", "remove"] and not service.running and not service.autostart


# ── 2. 「拡張機能」の面・Add-on 自身の画面からの無効化と削除 ─────────────────────────────

def test_turning_it_off_from_the_extension_side_stops_it_too(service, kept):
    """「拡張機能」の面と Add-on 自身の画面の無効化（/addons/<id>/disable）も、常駐を止めて、ログイン時の起動から外す。"""
    service.put(kept)
    registry.withdraw_addon("fake-addon", lambda: setattr(service, "enabled", False))
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart


def test_it_is_stopped_even_when_the_registry_side_fails(service, kept):
    """登録の側が失敗しても、この機械の物を無効にする操作なら、必ず止める（失敗はそのまま伝える）。"""
    service.put(kept)

    def broken():
        raise release_bundle.addon_registry.AddonRegistryError("state file is not writable")

    with pytest.raises(release_bundle.addon_registry.AddonRegistryError, match="not writable"):
        registry.withdraw_addon("fake-addon", broken)
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart


def test_removing_it_from_the_extension_side_stops_it_and_the_feature_can_still_be_removed(service, kept):
    """「拡張機能」の面で削除すると常駐も止まる。その後の「機能」の面のアンインストールも、登録がもう無いことでは失敗しない。"""
    service.put(kept)
    assert registry.remove_addon("fake-addon") is None
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart and not service.installed
    del service.calls[:]
    assert registry.uninstall("fake-addon")["installed"] is False
    assert service.calls[-1] == "remove"


def test_a_borrowed_one_does_not_stop_this_machines_service(service, kept, monkeypatch):
    """ほかの機械から借りている間の無効化・削除は、借りている方に効く。この機械の常駐は止めない（削除は、借りるのをやめるだけ）。"""
    service.put(kept)
    service.machine = "node-b"
    registry.withdraw_addon("fake-addon", lambda: None)       # 借りている方だけが無効になる（この機械の登録は有効のまま）
    assert service.calls == [] and service.running and service.autostart
    returned = []
    monkeypatch.setattr(release_bundle.addon_registry, "return_home", lambda addon_id: returned.append(addon_id))
    assert registry.remove_addon("fake-addon")["returned_home"] is True
    assert returned == ["fake-addon"] and service.installed, "この機械に入れた物の登録は消さない"
    assert service.calls == [] and service.running and service.autostart


def test_turning_it_on_from_the_extension_side_starts_it(service, kept):
    """「拡張機能」の面から有効にしたときも、止まったまま有効にしない。起こせなければ、元の無効へ戻して伝える。"""
    service.put(kept, on=False)
    service.enabled = True             # /addons/<id>/enable が登録を有効にした後
    registry.addon_enabled("fake-addon", False)
    assert service.calls == ["write", "start", "enable"] and service.running and service.autostart
    registry.disable("fake-addon")
    service.enabled, service.healthy = True, False
    with pytest.raises(registry.FeatureError, match="healthy"):
        registry.addon_enabled("fake-addon", False)
    assert not service.enabled and not service.running and not service.autostart


# ── 3. 機能ごとの鍵 ─────────────────────────────

def test_the_feature_lock_holds_against_threads_and_other_processes(service, tmp_path):
    """鍵は、同じプロセスの別のスレッドにも、別のプロセス（ファイルの鍵）にも効く。同じスレッドからは重ねて取れる。"""
    service.offer("1.0.0")
    order: list[str] = []
    inside = threading.Event()

    def other():
        inside.wait(5)
        with release_bundle.feature_lock("fake-addon"):
            order.append("other")

    thread = threading.Thread(target=other)
    thread.start()
    with release_bundle.feature_lock("fake-addon"):
        with release_bundle.feature_lock("fake-addon"):
            pass
        inside.set()
        descriptor = os.open(tmp_path / "data" / "features" / "fake-addon" / ".lock", os.O_RDWR)      # 別のプロセスが開くのと同じ
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(descriptor)
        thread.join(0.3)
        assert thread.is_alive() and order == []
        order.append("first")
    thread.join(5)
    assert order == ["first", "other"]


def test_turning_it_off_during_an_update_is_not_undone_by_the_update(service, kept):
    """更新の最中の無効化は、更新が終わるのを待ってから効き、更新の終わりに取り消されない。"""
    service.put(kept)
    service.offer("2.0.0")
    waiting: list[threading.Thread] = []

    def while_checking():
        waiting.append(threading.Thread(target=registry.disable, args=("fake-addon",)))
        waiting[0].start()
        waiting[0].join(0.3)
        assert waiting[0].is_alive(), "更新が入れ替えている間は、無効化を待たせる"

    service.healthy = while_checking
    release_bundle.install("fake-addon", kept)
    waiting[0].join(5)
    assert not service.enabled and not service.running and not service.autostart


def test_the_update_reads_whether_it_is_on_again_before_registering(service, kept):
    """入れ替えの前に読んだ「有効」を信じない。登録の直前に読み直し、無効になっていれば、止めて登録もしない。"""
    service.put(kept)
    service.autostart = False
    service.offer("2.0.0")
    service.healthy = lambda: setattr(service, "enabled", False)        # 鍵を通らない所（別の道）で無効になった
    release_bundle.install("fake-addon", kept)
    assert "enable" not in service.calls and not service.running and not service.autostart


# ── 4. 8. 起動時の復旧で、食い違いを直す ─────────────────────────────

def test_boot_leaves_a_running_one_alone_and_brings_a_stopped_one_back_strong(service, kept, tmp_path):
    service.put(kept)
    registry.restore_feature_services()          # ログインのときに OS が先に起こしている
    assert service.calls == []
    service.running = False
    registry.restore_feature_services()
    assert service.calls == ["write", "start"] and service.units[-1] == _text(KEPT, tmp_path, "1.0.0") and service.autostart


def test_boot_stops_one_that_is_off_but_still_running_or_registered(service, kept):
    """無効化の途中で本体が落ちると、無効なのに動いたまま・ログイン時の起動に入ったままが残る。復旧で止めて外す。"""
    service.put(kept)
    service.enabled = False            # 登録だけ無効になり、止める前に落ちた
    registry.restore_feature_services()
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart
    service.autostart = True           # 止まっているが、登録だけ残っている
    del service.calls[:]
    registry.restore_feature_services()
    assert service.calls[0] == "disable" and not service.autostart and not service.running


def test_boot_registers_one_that_is_on_but_missing_from_the_login_start(service, kept):
    """有効で印付きなのに、ログイン時の起動に無い（登録の前に落ちた等）→ 復旧で入れ直す。動いている物は起こし直さない。"""
    service.put(kept)
    service.autostart = False
    assert registry.status("fake-addon")["service"]["alert"] == "not_registered"
    registry.restore_feature_services()
    assert service.calls == ["enable"] and service.autostart and service.running
    assert registry.status("fake-addon")["service"]["alert"] == ""


def test_a_version_that_differs_from_the_running_one_is_flagged_not_swapped(service, kept, tmp_path, caplog):
    """更新の途中で落ちると、前の版が動いたまま current だけが進む。復旧は要対応と出すだけで、勝手に入れ替えない。

    版は、動いている実物（OS に登録されている作業フォルダ・プロセスの作業フォルダ）から読む。"""
    service.put(kept)
    versions = tmp_path / "data" / "features" / "fake-addon" / "versions"
    service.folder = str(versions / "0.9.0")      # 動いているのは前の版
    registry.restore_feature_services()
    assert service.calls == [] and "0.9.0" in caplog.text
    shown = registry.status("fake-addon")["service"]
    assert (shown["alert"], shown["running_version"], shown["selected_version"]) == ("version_mismatch", "0.9.0", "1.0.0")
    registry.disable("fake-addon")
    registry.enable("fake-addon")      # 止めて起こし直すと、選ばれている版で動く
    service.folder = str(versions / "1.0.0")
    assert registry.status("fake-addon")["service"]["alert"] == ""


def test_the_running_version_comes_from_the_real_thing_not_from_a_record(service, kept, tmp_path):
    """起動の成功と記録の間で落ちても、正常な物に要対応を出し続けない（記録を持たない）。実物から読めなければ、食い違いとは言わない。"""
    service.put(kept)
    root = tmp_path / "data" / "features" / "fake-addon"
    (root / "started-version").write_text("0.9.0", encoding="utf-8")      # 前の作りの、古いままの記録
    service.folder = str(root / "versions" / "1.0.0")
    assert registry.status("fake-addon")["service"]["alert"] == ""
    service.folder = ""                # 読めない
    assert registry.status("fake-addon")["service"]["alert"] == ""
    service.pid, service.folder = os.getpid(), ""      # プロセスの作業フォルダからも読む
    here = Path.cwd()
    try:
        (root / "versions" / "0.8.0").mkdir()
        os.chdir(root / "versions" / "0.8.0")
        assert registry.status("fake-addon")["service"]["running_version"] == "0.8.0"
    finally:
        os.chdir(here)


# ── 5. 黙って動いたまま・止まったままにしない ─────────────────────────────

def test_one_that_is_off_but_running_is_shown_as_needing_attention(service, kept):
    """「切なのに動いている」は、壊れていないことにしない。error を空にするのは、止まっていて登録も無いときだけ。"""
    service.put(kept)
    service.enabled = False
    shown = registry.status("fake-addon")
    assert shown["requested_enabled"] is False and shown["service"]["alert"] == "running_while_disabled" and shown["service"]["running"]
    service.running = False            # 止まったが、ログイン時の起動に残っている
    shown = registry.status("fake-addon")
    assert shown["service"]["alert"] == "running_while_disabled" and shown["error"], "登録が残っている間は、壊れていないとは言わない"


def test_one_that_keeps_failing_to_start_is_shown_and_can_be_turned_off(service, kept, monkeypatch):
    """起動に失敗し続ける物（登録はあり、応答が無い）: 「起動を繰り返している」と出し、無効化で止められる。"""
    service.put(kept)
    monkeypatch.setattr(release_bundle, "health", lambda *_a: (False, "service does not answer"))
    shown = registry.status("fake-addon")
    assert shown["enabled"] is False and shown["requested_enabled"] is True and shown["service"]["alert"] == "restarting"
    registry.disable("fake-addon")
    assert not service.running and not service.autostart and registry.status("fake-addon")["service"]["alert"] == ""


def test_one_that_is_on_but_stopped_is_called_stopped_not_restarting(service, kept):
    """有効なのに止まっている物を「起動を繰り返している」と言わない（D）。別の要対応「止まっています」で、起動して復旧できる。"""
    service.put(kept)
    service.running = service.autostart = False
    shown = registry.status("fake-addon")
    assert shown["service"]["alert"] == "stopped" and shown["service"]["running"] is False and shown["requested_enabled"] is True
    registry.enable("fake-addon")      # 「起動して復旧」
    assert service.running and service.autostart and registry.status("fake-addon")["service"]["alert"] == ""


# ── A. 登録の状態を読めないときは、止めない ─────────────────────────────

def test_an_unreadable_registry_never_stops_a_running_one(service, kept, caplog):
    """拡張機能の登録の状態を読めない（一時的な失敗・壊れたファイル）だけで、動いている有効な常駐を止めない・自動起動からも外さない。

    分からないときは、止めない・登録も外さない・起こさない。記録に残し、画面は要対応を出す。"""
    service.put(kept)
    service.readable = False
    assert release_bundle.wanted("fake-addon", kept) is None
    registry.restore_feature_services()
    release_bundle.settle("fake-addon", kept)
    assert service.calls == [] and service.running and service.autostart
    assert "登録の状態を読めない" in caplog.text
    shown = registry.status("fake-addon")
    assert shown["service"]["alert"] == "state_unreadable" and shown["service"]["running"] is True
    service.running = False            # 止まっている物も、分からない間は起こさない
    registry.restore_feature_services()
    assert service.calls == [] and service.autostart and registry.status("fake-addon")["error"], "壊れていないとは言わない"
    service.readable = True
    registry.restore_feature_services()
    assert service.calls == ["write", "start"] and service.running


def test_a_person_can_still_stop_it_when_the_registry_is_unreadable(service, kept):
    """人が無効化を押したときは、登録の状態を読めなくても止める（失敗は伝える）。"""
    service.put(kept)
    service.readable = False
    with pytest.raises(registry.FeatureError, match="cannot be read"):
        registry.disable("fake-addon")
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart


def test_nothing_is_updated_or_turned_on_while_the_registry_is_unreadable(service, kept, tmp_path):
    """分からないなら、入れ替えの前に更新を断る。有効化も断る（起こさない）。"""
    service.put(kept)
    service.readable = False
    service.offer("2.0.0")
    with pytest.raises(release_bundle.ReleaseBundleError, match="cannot be read"):
        release_bundle.install("fake-addon", kept)
    root = tmp_path / "data" / "features" / "fake-addon"
    assert service.calls == [] and service.running and (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()
    service.running = False
    with pytest.raises(registry.FeatureError, match="読めない"):
        registry.enable("fake-addon")
    assert service.calls == [] and service.autostart


# ── F. G. 導入・更新の途中 ─────────────────────────────

def test_the_catalog_copy_is_written_before_the_swap_and_put_back_on_failure(service, kept, tmp_path, monkeypatch):
    """目録の写しは、入れ替えの前に書く（初めての導入の途中で本体が落ちても、起動時の復旧がこの機能を知っている）。

    失敗したら元へ戻す。書くのは、更新の初めに読んだ目録の中身で、途中で読み直した古い写しでは上書きしない。"""
    from app.features import host_support, private_catalog

    monkeypatch.setattr(private_catalog, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(host_support, "unsupported", lambda _id: "")
    kept["private_repo"] = "example-owner/fake-addon"
    saved = tmp_path / "data" / "features" / "fake-addon" / private_catalog.SAVED
    seen: list[object] = []
    real = release_bundle.install

    def watched(feature_id, definition, fail=False):
        seen.append(json.loads(saved.read_text(encoding="utf-8")).get("keep_running"))
        registry.FEATURES[feature_id] = {**definition, "summary": "re-read from an older copy"}      # 途中で読み直された
        if fail:
            raise release_bundle.ReleaseBundleError("download failed")
        return real(feature_id, definition)

    service.offer("1.0.0")
    monkeypatch.setattr(release_bundle, "install", lambda f, d: watched(f, d, fail=True))
    with pytest.raises(registry.FeatureError, match="download failed"):
        registry.install("fake-addon")
    assert seen == [True] and not saved.exists(), "初めての導入の失敗: 写しを残さない"
    registry.FEATURES["fake-addon"] = kept
    monkeypatch.setattr(release_bundle, "install", watched)
    registry.install("fake-addon")
    assert json.loads(saved.read_text(encoding="utf-8"))["summary"] == "Fake", "初めに読んだ中身のまま"
    before = saved.read_bytes()
    registry.FEATURES["fake-addon"] = {**kept, "summary": "Newer catalog"}
    service.offer("2.0.0")
    monkeypatch.setattr(release_bundle, "install", lambda f, d: watched(f, d, fail=True))
    with pytest.raises(registry.FeatureError):
        registry.update("fake-addon")
    assert saved.read_bytes() == before, "更新の失敗: 前の写しへ戻す"


def test_a_second_update_of_the_same_feature_is_refused_at_once(service, kept):
    """同じ機能の導入・更新を 2 つ同時に頼むと、2 つめは最初に「途中です」と断る（待たない・途中のファイルを踏まない）。無効化は断られない。"""
    service.put(kept)
    service.offer("2.0.0")
    second: list[str] = []

    def again():
        try:
            release_bundle.install("fake-addon", kept)
            second.append("ran")
        except release_bundle.ReleaseBundleError as exc:
            second.append(str(exc))

    def while_checking():
        thread = threading.Thread(target=again)
        thread.start()
        thread.join(3)
        assert not thread.is_alive(), "2 つめは待たずに返る"

    service.healthy = while_checking
    assert release_bundle.install("fake-addon", kept)["version"] == "2.0.0"
    assert len(second) == 1 and "途中" in second[0]
    service.healthy = True
    service.offer("3.0.0")
    assert release_bundle.install("fake-addon", kept)["version"] == "3.0.0", "終われば、次の更新は通る"




def test_turning_on_that_fails_goes_back_to_off(service, kept):
    """有効化に失敗したら、元が無効なら止めて、ログイン時の起動からも外す（起動を繰り返す物を残さない）。"""
    service.put(kept, on=False)
    service.healthy = False
    with pytest.raises(registry.FeatureError, match="healthy"):
        registry.enable("fake-addon")
    assert service.calls[-1] == "stop" and not service.running and not service.autostart and not service.enabled


def test_a_repair_that_fails_leaves_one_that_was_on_alone(service, kept):
    """元が有効な物の「修復」が失敗しても、止めない（人が止めていない物を、勝手に止めない）。"""
    service.put(kept)
    service.running = False
    service.healthy = False
    with pytest.raises(registry.FeatureError):
        registry.enable("fake-addon")
    assert "stop" not in service.calls and service.enabled and service.autostart


# ── 「分からない」を「無効」と読まない（登録の状態は 1 回だけ読む） ─────────────────────────────

def test_a_missing_addon_folder_is_not_taken_for_disabled(service, kept):
    """登録フォルダが無い・権限がゆるい（status が答えられない）だけでは、無効としない。状態に有効とあれば、有効。

    人の無効化は、無効と書けなかったら、常駐は止めた上で失敗として伝える（「成功」と返して、後の復旧でまた起きる、をなくす）。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。wanted() が status() の失敗を「無効」にし、disable() は書けない失敗を飲んでいた。"""
    service.put(kept)
    service.broken = True
    registry.restore_feature_services()
    release_bundle.settle("fake-addon", kept)
    assert service.calls == [] and service.running and service.autostart, "止めない・ログイン時の起動からも外さない"
    with pytest.raises(registry.FeatureError, match="常駐は止めましたが、拡張機能の登録は有効のままです。登録を直した後の復旧で、また起きます"):
        registry.disable("fake-addon")
    assert not service.running and not service.autostart and service.enabled is True


def test_turning_off_one_whose_entry_is_gone_is_done(service, kept):
    """無効と書けなくても、登録の状態を読めて、項目がもう無いと分かったときだけは、済んだことにする（止めて、成功）。"""
    service.put(kept)
    service.installed = service.enabled = False
    assert registry.disable("fake-addon")["enabled"] is False
    assert not service.running and not service.autostart


def test_a_lost_state_file_is_not_taken_for_disabled_while_something_is_left(service, kept, caplog):
    """状態のファイルごと消えたとき: 強い常駐が動いている・ログイン時の起動に登録があるなら、一度は書かれたはずなので「分からない」。
    何も動いておらず登録も無いなら、今までどおり無効（初めての導入の前と同じ）。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。state.json だけが消えると、有効な常駐が無効として止まった。"""
    service.put(kept)
    service.lost = True
    registry.restore_feature_services()
    release_bundle.settle("fake-addon", kept)
    assert service.calls == [] and service.running and service.autostart
    assert registry.status("fake-addon")["service"]["alert"] == "state_unreadable"
    service.running = False                                    # 止まっていても、登録が残っていれば同じ
    registry.restore_feature_services()
    assert service.calls == [] and service.autostart, "分からない物は、起こさない・外さない"
    service.autostart = False                                  # 何も残っていない: 無効
    shown = registry.status("fake-addon")
    assert (shown["enabled"], shown["service"]["alert"]) == (False, "")


def test_a_lost_entry_is_not_taken_for_disabled_while_the_addon_is_left(service, kept, monkeypatch):
    """状態のファイルはあるが、この Add-on の項目だけが無いとき: Add-on が残っていて、強い常駐が動いている・登録があるなら「分からない」。
    Add-on ごと消えた（削除した）後なら、今までどおり無効として止める。
    根拠: 2027-01-01 別の組の評価（46be5610）。状態のファイルを退けた後に別の Add-on が 1 つ書くと、項目の無いファイルができ、
    次の起動で、有効な常駐が黙って止まった。"""
    service.put(kept)
    addons = release_bundle.addon_registry
    monkeypatch.setattr(addons, "local_enabled", lambda _id: (False, "no-entry"))
    monkeypatch.setattr(addons, "local_present", lambda _id: True)
    registry.restore_feature_services()
    assert service.calls == [] and service.running and service.autostart
    assert registry.status("fake-addon")["service"]["alert"] == "state_unreadable"
    monkeypatch.setattr(addons, "local_present", lambda _id: False)
    registry.restore_feature_services()
    assert not service.running and not service.autostart


def test_whether_it_is_on_comes_from_one_read_only(service, kept, monkeypatch):
    """1 回の判定で、登録の状態を読むのは 1 回だけ。別の読み（status）が失敗して空を返しても、それを「無効」と読まない。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。読めるかの確かめと、中身の読みが別々で、後の方だけが失敗すると無効になった。"""
    service.put(kept)
    monkeypatch.setattr(release_bundle.addon_registry, "status", lambda _id, **_: {"enabled": False, "granted_capabilities": []})
    before = service.reads
    release_bundle.settle("fake-addon", kept)
    assert service.reads - before == 1 and service.calls == [] and service.running and service.autostart


# ── 「成功」と返すなら、望む形になっている ─────────────────────────────

def test_a_person_turning_it_off_stops_it_even_if_the_state_cannot_be_read_afterwards(service, kept):
    """人の無効化・削除は、登録の側が成功した後に状態を読めなくても、止める（読み直しに頼らない）。
    同時の有効化で無効化が取り消され、有効とはっきり読めるときだけは、止めない。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。change() の後の settle が「分からない」だと、何もせず成功を返していた。"""
    service.put(kept)
    registry.withdraw_addon("fake-addon", lambda: setattr(service, "readable", False))
    assert service.calls == ["disable", "stop"] and not service.running and not service.autostart
    service.readable = True
    service.put(kept, "1.0.0")
    registry.withdraw_addon("fake-addon", lambda: None)        # 取り消された無効化: 登録は有効のまま
    assert service.calls == [] and service.running and service.autostart


def test_turning_on_is_not_reported_done_when_the_state_cannot_be_read_afterwards(service, kept, monkeypatch):
    """有効化・更新は、終わりに有効かを読めなければ、成功と返さない（ログイン時の起動に登録できていないのに「有効」と言わない）。"""
    service.put(kept, on=False)

    def enable_then_break(_id, enabled, *_a, **_k):
        service.enabled = enabled
        service.readable = not enabled

    monkeypatch.setattr(release_bundle.addon_registry, "set_enabled", enable_then_break)
    with pytest.raises(registry.FeatureError, match="registry state cannot be read"):
        registry.enable("fake-addon")
    assert not service.running and not service.autostart, "有効にできなかった物は、止める"
    service.readable, service.enabled = True, True
    service.put(kept, "1.0.0")
    service.readable = False
    with pytest.raises(registry.FeatureError, match="読めない"):
        registry.addon_enabled("fake-addon", False)


# ── 確かめていない版が動かなかったら、確かめ済みの版へ戻す ─────────────────────────────

def test_an_unverified_version_that_does_not_run_falls_back_to_the_verified_one(service, kept, tmp_path):
    """無効のまま更新した版（まだ動かしていない）を有効化して、健康にならないとき: 止めて、current・指示書・manifest を
    確かめ済みの版へ戻し、無効のまま終える。もう一度有効にすれば、確かめ済みの版が動く。版の掃除は、確かめ済みの版を消さない。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。古い版へは導入し直せない（refusing to downgrade）ので、動かない版から戻る道が無かった。"""
    kept["retain_versions"] = 1
    service.put(kept)
    registry.disable("fake-addon")
    root = tmp_path / "data" / "features" / "fake-addon"
    for version in ("2.0.0", "2.5.0", "3.0.0"):                # 無効のまま 3 度更新: 掃除の数からあふれても、1.0.0 は残る
        service.offer(version)
        release_bundle.install("fake-addon", kept)
    assert (root / "versions" / "1.0.0").is_dir() and not (root / "versions" / "2.0.0").exists()
    assert (root / "current").resolve() == (root / "versions" / "3.0.0").resolve()
    del service.calls[:]
    registered = []
    service.register = lambda parsed: registered.append(parsed.manifest.version)
    service.healthy = False
    with pytest.raises(registry.FeatureError, match=r"新しい版 3\.0\.0 は動かなかったので、確かめ済みの版 1\.0\.0 に戻しました（無効のまま）"):
        registry.enable("fake-addon")
    assert not service.running and not service.autostart and not service.enabled
    assert (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()
    assert service.units[-1] == _text(KEPT, tmp_path, "1.0.0") and registered == ["1.0.0"]
    assert service.calls[-2:] == ["stop", "write"], "止めた後に書き、起こさない"
    assert registry.status("fake-addon")["service"]["unverified"] is False
    service.healthy = True
    registry.enable("fake-addon")
    assert service.running and service.autostart and release_bundle.current("fake-addon")[1].name == "1.0.0"


def test_a_broken_verified_version_is_not_fallen_back_to(service, kept, tmp_path, monkeypatch):
    """戻す先の manifest が壊れていたら、入れ替えずに、止めて無効のまま、元の理由で終える（生の例外で落とさない）。
    根拠: 2027-01-01 別の組の評価（46be5610）。壊れた manifest の ValueError が、そのまま有効化の口から出た。"""
    service.put(kept)
    registry.disable("fake-addon")
    service.offer("2.0.0")
    release_bundle.install("fake-addon", kept)
    root = tmp_path / "data" / "features" / "fake-addon"
    real = release_bundle.load_manifest_file

    def load(path):
        if "1.0.0" in str(path):
            raise ValueError("broken manifest")
        return real(path)

    monkeypatch.setattr(release_bundle, "load_manifest_file", load)
    service.healthy = False
    with pytest.raises(registry.FeatureError, match="did not become healthy"):
        registry.enable("fake-addon")
    assert (root / "current").resolve().name == "2.0.0" and not service.running and not service.enabled


def test_a_first_version_that_does_not_run_has_nowhere_to_fall_back(service, kept, tmp_path):
    """確かめ済みの版が無い（初めての導入）なら、戻さない。今までどおり、止めて無効のまま、元の失敗を伝える。"""
    service.put(kept, on=False)
    service.healthy = False
    with pytest.raises(registry.FeatureError, match="healthy") as caught:
        registry.enable("fake-addon")
    assert "戻しました" not in str(caught.value) and release_bundle.current("fake-addon")[1].name == "1.0.0"


# ── 戻した版の応答も待つ・確かめの記録で落とさない ─────────────────────────────

def test_a_roll_back_waits_for_the_previous_version_to_answer(service, kept, tmp_path):
    """更新に失敗して前の版へ戻したとき、戻した版の応答も待つ。応答しなければ「前の版も応答しません」を元の失敗に添える。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。戻した版を起動しただけで、応答を待たずに返っていた。"""
    service.put(kept)
    waits = []
    service.healthy = lambda: (waits.append(1), len(waits) == 1 and _unhealthy())
    service.offer("2.0.0")
    with pytest.raises(release_bundle.ReleaseBundleError, match="healthy") as caught:
        release_bundle.install("fake-addon", kept)
    assert len(waits) == 2 and "前の版も応答しません" not in str(caught.value), "戻した版を待ち、応答したら、添えない"
    del waits[:]
    service.healthy = lambda: (waits.append(1), _unhealthy())
    service.offer("2.0.0")
    with pytest.raises(release_bundle.ReleaseBundleError, match="healthy.*前の版も応答しません"):
        release_bundle.install("fake-addon", kept)
    root = tmp_path / "data" / "features" / "fake-addon"
    assert len(waits) == 2 and (root / "current").resolve() == (root / "versions" / "1.0.0").resolve()


def _unhealthy():
    raise release_bundle.ReleaseBundleError("feature service did not become healthy")


def test_a_verified_mark_that_cannot_be_written_fails_nothing(service, kept, tmp_path, caplog):
    """確かめ済みの版の記録を書けなくても（空きが無いなど）、有効化・更新は落ちない・戻しにも入らない。記録に残して続ける。
    根拠: 2027-01-01 リーダーの評価（175e85ee）。1 行の記録の失敗で、健康な版を止めて戻していた。"""
    service.put(kept, on=False)
    mark = tmp_path / "data" / "features" / "fake-addon" / "verified-version"
    mark.unlink(missing_ok=True)
    mark.with_suffix(".part").mkdir()                          # 書き込みが OSError になる
    registry.enable("fake-addon")
    assert service.running and service.autostart and service.enabled
    service.offer("2.0.0")
    assert release_bundle.install("fake-addon", kept)["version"] == "2.0.0"
    assert service.running and "stop" not in service.calls and "確かめ済みの版を記録できません" in caplog.text


# ── 印があるのに弱い形で動いている物 ─────────────────────────────

def test_one_marked_but_still_running_weak_says_when_the_strong_form_takes_effect(service, listed):
    """印を後から付けた物が、弱い形のまま動いている間は、要対応ではなく 1 行の知らせ（pending_strong）。書き直すと消える。"""
    service.put(listed)
    assert not (registry.status("fake-addon").get("service") or {}).get("pending_strong")
    listed["keep_running"] = True
    shown = registry.status("fake-addon")["service"]
    assert (shown["alert"], shown["pending_strong"]) == ("", True)
    registry.restore_feature_services()
    assert service.calls == [], "「起動して復旧」では変えない"
    registry.disable("fake-addon")
    registry.enable("fake-addon")
    assert registry.status("fake-addon")["service"]["pending_strong"] is False


# ── 9. 目録の印が外れた後も、強い形で動いている物は止める ─────────────────────────────

def test_turning_off_is_not_reported_done_while_it_still_runs(service, kept):
    """止めるのに失敗 → 目録の印が外れる → もう一度無効化。動いたままなのに、成功と返さない。"""
    service.put(kept)
    service.stops = False
    with pytest.raises(registry.FeatureError, match="busy"):
        registry.disable("fake-addon")
    del kept["keep_running"]
    with pytest.raises(registry.FeatureError, match="busy"):
        registry.disable("fake-addon")
    service.stops = True
    registry.disable("fake-addon")
    assert not service.running


def test_a_mark_added_or_removed_later_waits_for_the_next_write(service, listed, tmp_path):
    """目録の印が後から変わっても、動いている物はその場では変えない。次に書き出す時（更新・入れ直し、止まっている物の起動）に効く。

    外れた後も、強いまま動いている間は、無効化できちんと止まる。"""
    service.put(listed)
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
