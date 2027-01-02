"""画面表示（ディスプレイマネージャ）の入・切（設定 → 画面表示）。

目的:
- 補助・sudoers が未設定なら「一度だけの設定が要ります」を返し、入・切は断る（systemctl を呼ばない）。
- 切る前に ControlDeck が巻き込まれない（linger）ことを確かめ、無ければ断る。
- 切ったあと状態を確かめ、切りきれなければ自動で戻す。入に戻す操作はいつでも通る。
- 補助に渡す命令は `display on|off` だけ（組み立ての固定）。helper 側は許可リストの unit の start/stop だけ。
- 権限は settings.manage だけ・監査に残る。検証用インスタンスは何も操作しない。
実機の画面・gdm は止めない（subprocess は全部差し替え）。
根拠: 利用者の依頼（2026-11-30）「RAM の占有を解放するため、ディスプレイ表示の有効化／無効化を選択できるように」。
特権の操作（L2）なので、強制の場所ごとに固定する。
"""
import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.display_power import service
from tests.conftest import CSRF_HEADERS
from tests.machine import linux_only

URL = "/api/v1/settings/display"


class Fake:
    """画面表示の状態と、呼ばれた命令を記録する模擬。"""
    def __init__(self, on=True, ready=True, linger=True, off_works=True):
        self.on, self.ready, self.linger, self.off_works = on, ready, linger, off_works
        self.helper_calls: list[str] = []

    def install(self, monkeypatch):
        monkeypatch.setattr(service, "manager_unit", lambda: "gdm.service")
        monkeypatch.setattr(service, "is_display_on", lambda unit: self.on)
        monkeypatch.setattr(service, "linger_enabled", lambda: self.linger)
        monkeypatch.setattr(service, "helper_ready", lambda: (self.ready, "" if self.ready else service.SETUP_MESSAGE))
        monkeypatch.setattr(service, "isolated", lambda: False)
        monkeypatch.setattr(service, "_wait", lambda unit, want, seconds=0: self.on == want)

        def call(action):
            self.helper_calls.append(action)
            if action == "on" or self.off_works:
                self.on = action == "on"
            return True, ""
        monkeypatch.setattr(service, "_call_helper", call)
        return self


def test_turn_off_and_back_on(monkeypatch):
    fake = Fake().install(monkeypatch)
    off = service.set_display(False)
    assert off["state"] == "ok" and off["status"]["on"] is False and fake.helper_calls == ["off"]
    on = service.set_display(True)
    assert on["state"] == "ok" and on["status"]["on"] is True and fake.helper_calls == ["off", "on"]


def test_not_set_up_refuses_both_directions_without_calling_helper(monkeypatch):
    fake = Fake(ready=False).install(monkeypatch)
    for want in (False, True):
        r = service.set_display(want)
        assert r["state"] == "needs_setup" and "一度だけ" in r["message"]
    assert fake.helper_calls == []
    s = service.status()
    assert s["can_turn_off"] is False and s["helper_ready"] is False


def test_off_is_refused_without_linger_but_on_is_allowed(monkeypatch):
    fake = Fake(linger=False).install(monkeypatch)
    assert service.set_display(False)["state"] == "blocked" and fake.helper_calls == []
    fake.on = False
    assert service.set_display(True)["state"] == "ok" and fake.helper_calls == ["on"]


def test_off_that_does_not_take_effect_is_rolled_back(monkeypatch):
    fake = Fake(off_works=False).install(monkeypatch)
    r = service.set_display(False)
    assert r["state"] == "error" and fake.helper_calls == ["off", "on"] and fake.on is True


def test_isolated_instance_touches_nothing(monkeypatch):
    fake = Fake().install(monkeypatch)
    monkeypatch.setattr(service, "isolated", lambda: True)
    assert service.set_display(False)["state"] == "skipped" and fake.helper_calls == []


def test_helper_command_is_fixed_display_on_off(monkeypatch):
    seen = []
    monkeypatch.setattr(service, "_run", lambda argv, timeout=30: (seen.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr="")))
    service._call_helper("off")
    assert seen == [[str(service.SUDO_PATH), "-n", str(service.HELPER_PATH), "display", "off"]]


def test_helper_ready_checks_sudoers_for_both_commands_without_running_them(monkeypatch, tmp_path):
    fake_helper = tmp_path / "helper"
    fake_helper.write_text("")
    monkeypatch.setattr(service, "HELPER_PATH", fake_helper)
    seen = []

    def run(argv, timeout=30):
        seen.append(argv)
        return SimpleNamespace(returncode=0 if "on" in argv else 1, stdout="", stderr="")
    monkeypatch.setattr(service, "_run", run)
    fake_sudo = tmp_path / "sudo"
    fake_sudo.write_text("")
    monkeypatch.setattr(service, "SUDO_PATH", fake_sudo)
    ok, message = service.helper_ready()
    assert ok is False and "一度だけ" in message
    assert seen == [[str(fake_sudo), "-n", "-l", str(fake_helper), "display", action] for action in ("on", "off")]  # -l は実行しない


def test_api_requires_permission_and_audits(admin_client, monkeypatch):
    Fake().install(monkeypatch)
    assert admin_client.get(URL).json()["unit"] == "gdm.service"
    r = admin_client.put(URL, json={"enabled": False}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["state"] == "ok"
    r = admin_client.put(URL, json={"enabled": True}, headers=CSRF_HEADERS)  # ControlDeck の Web から戻せる
    assert r.json()["status"]["on"] is True
    audits = admin_client.get("/api/v1/audit?limit=20").json()
    text = str(audits)
    assert "display.disable" in text and "display.enable" in text


def _helper_module():
    path = Path(__file__).resolve().parents[2] / "helper" / "control-deck-hw-helper.py"
    spec = importlib.util.spec_from_file_location("hw_helper_display", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("said", "manager"), [
    ("Id=gdm.service\nLoadState=loaded\n", "gdm.service"), ("LoadState=loaded\nId=sddm.service\n", "sddm.service"),
    ("Id=display-manager.service\nLoadState=not-found\n", None), ("Id=unknown-dm.service\nLoadState=loaded\n", None)])
def test_the_manager_is_the_one_the_os_uses(monkeypatch, said, manager):
    """目的: 画面を止める機能が、Ubuntu でも使える。評価: OS が決めている 1 つ（display-manager.service の本名）に決まり、無い・表に無い物なら決めない。
    対象: 本体（manager_unit）と特権補助（_display_manager）。根拠: 実機の Ubuntu には gdm の別名 gdm3 と、使っていない lightdm も読み込まれていて、
    1 つずつ数えると 3 つになり、「見つかりません」で一度も押せなかった（2027-01-02）。"""
    helper = _helper_module()
    asked = []
    for module, name in ((service, "_run"), (helper, "_systemctl")):
        monkeypatch.setattr(module, name, lambda *args, **kw: asked.append(args) or SimpleNamespace(returncode=0, stdout=said))
    assert service.manager_unit() == manager
    if manager:
        assert helper._display_manager() == manager  # noqa: SLF001
    else:
        with pytest.raises(SystemExit):
            helper._display_manager()  # noqa: SLF001
    assert len(asked) == 2 and all("display-manager.service" in str(args) for args in asked)


@linux_only("systemd と sudo の補助プログラム")
def test_privileged_helper_only_starts_or_stops_one_allowlisted_manager(monkeypatch, capsys):
    helper = _helper_module()
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        if "show" in argv:
            return SimpleNamespace(returncode=0, stdout="Id=gdm.service\nLoadState=loaded\n")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(helper.subprocess, "run", run)
    helper.control_display("off")
    helper.control_display("on")
    verbs = [c[2] for c in calls if "show" not in c]
    assert verbs == ["stop", "start"] and all(c[-1] == "gdm.service" for c in calls if "show" not in c)
    assert not any("isolate" in c or "set-default" in c for c in calls)
    for bad in ("isolate", "restart", "off; reboot", ""):
        with pytest.raises(SystemExit):
            helper.control_display(bad)


def test_sudoers_template_allows_only_display_on_and_off():
    text = (Path(__file__).resolve().parents[2] / "deploy" / "sudoers" / "control-deck-hw-helper.in").read_text()
    lines = [l for l in text.splitlines() if " display" in l]
    assert [l.rsplit("helper ", 1)[1] for l in lines] == ["display on", "display off"]
    assert not any("display *" in l for l in lines)
