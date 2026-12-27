"""OS との窓口（app/platforms）。どの OS でも同じ形で答え、使えない口は例外でなく「無い」を返す。"""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import psutil
import pytest

from app.platforms import host
from app.platforms.base import HostPlatform


def test_the_running_os_is_selected():
    expected = {"linux": "linux", "darwin": "macos"}.get(sys.platform, "unknown")
    assert host.name == expected


def test_memory_is_readable_on_supported_systems():
    mem = host.memory()
    assert mem is not None and 0 < mem.available <= mem.total
    assert abs(mem.total - psutil.virtual_memory().total) < 2**30


def test_a_broken_cpu_clock_does_not_stop_monitoring(monkeypatch):
    """macOS 27 の psutil は cpu_freq で SystemError を投げ、監視の全体が止まっていた（2026-12-20）。"""
    def broken():
        raise SystemError("returned a result with an exception set")

    # ランナーによっては関数自体がない。欠如と呼び出し時の例外の両方を確かめる。
    monkeypatch.delattr(psutil, "cpu_freq", raising=False)
    assert host.cpu_mhz() is None
    monkeypatch.setattr(psutil, "cpu_freq", broken, raising=False)
    assert host.cpu_mhz() is None
    from app.monitoring.collector import MetricsCollector

    sample = MetricsCollector()._collect_once()
    assert sample["cpu"]["freq_mhz"] is None


def test_services_report_failure_where_there_is_no_manager():
    result = HostPlatform().service("is-active", "x.service")
    assert result.returncode != 0 and result.stdout == "" and "未対応" in result.stderr


@pytest.mark.parametrize("user, prefix", [(True, ["systemctl", "--user"]), (False, ["systemctl"])])
def test_linux_runs_systemctl_without_a_shell(monkeypatch, user, prefix):
    from app.platforms import linux

    seen = {}
    monkeypatch.setattr(linux.subprocess, "run", lambda argv, **kwargs: seen.update(argv=argv, **kwargs))
    linux.LinuxPlatform().service("stop", "x.service", user=user, timeout=40)
    assert seen["argv"] == [*prefix, "stop", "x.service"]
    assert seen["timeout"] == 40 and not seen.get("shell")


def test_only_the_resident_process_can_restart_the_web_service(monkeypatch):
    """目的: 同じ機械で別に起こした本体（検証用・控えの試し）が、名前だけを頼りに本番の常駐を再起動しないこと。
    評価: 常駐の主プロセスが自分の pid のときだけ、再起動できる常駐とみなす。違えば systemd-run を呼ばずに理由を返す。
    対象: LinuxPlatform.web_active / reload_web。根拠: 2026-12-28、実機の試験で検証用の本体が本番の本体を再起動した。"""
    from app.platforms.linux import LinuxPlatform

    calls = []
    main_pid = ["4242"]

    def run(argv, **_kw):
        calls.append(argv[0])
        return SimpleNamespace(returncode=0, stdout=main_pid[0] + "\n", stderr="")

    monkeypatch.setattr("app.platforms.linux.subprocess.run", run)
    box = LinuxPlatform()
    assert not box.web_active(lambda argv, **_kw: main_pid[0]) and box.reload_web()[0] is False and calls == ["systemctl"]
    main_pid[0] = str(os.getpid())
    assert box.web_active(lambda argv, **_kw: main_pid[0]) and box.reload_web() == (True, "") and calls[-1] == "systemd-run"


def test_the_terminal_uses_the_shell_of_the_os():
    """macOS で bash を開くと、zsh への切り替えの案内が毎回出ていた（2026-12-20）。設定で選んだシェルは優先する。"""
    from pathlib import Path

    from app.config import TerminalConfig

    assert TerminalConfig().shell == host.default_shell and Path(host.default_shell).exists()
    assert TerminalConfig(shell="/bin/sh").shell == "/bin/sh"


@pytest.mark.parametrize("rows,used", [
    ("Type=wayland\nClass=user\nState=active\nRemote=no\nIdleHint=no\nLockedHint=no", True),
    ("Type=wayland\nClass=user\nState=active\nRemote=no\nIdleHint=yes\nLockedHint=no", False),       # しばらく触っていない
    ("Type=x11\nClass=user\nState=active\nRemote=no\nIdleHint=no\nLockedHint=yes", False),           # ロックして離れた
    ("Type=wayland\nClass=greeter\nState=active\nRemote=no\nIdleHint=no\nLockedHint=no", False),     # ログインの画面
    ("Type=tty\nClass=user\nState=active\nRemote=yes\nIdleHint=no\nLockedHint=no", False),           # SSH は別に数える
])
def test_linux_knows_whether_someone_is_at_the_screen(monkeypatch, rows, used):
    from types import SimpleNamespace

    from app.platforms import linux

    def loginctl(argv, **_kw):
        return SimpleNamespace(stdout="2 1000 someone seat0 tty2\n5 1000 someone - -\n" if argv[1] == "list-sessions" else f"Type=tty\nClass=user\n\n{rows}\n")

    monkeypatch.setattr(linux.subprocess, "run", loginctl)
    assert linux.LinuxPlatform().desktop_in_use() is used and HostPlatform().desktop_in_use() is False


def test_shell_idle_requires_a_live_shell_without_children(monkeypatch):
    from types import SimpleNamespace

    from app.platforms.macos import MacPlatform

    assert not HostPlatform().shell_idle(123)
    shell = SimpleNamespace(children=lambda: [], is_running=lambda: True, status=lambda: psutil.STATUS_SLEEPING)
    monkeypatch.setattr(psutil, "Process", lambda pid: shell)
    mac = MacPlatform()
    assert mac.shell_idle(123)
    shell.children = lambda: [object()]
    assert not mac.shell_idle(123)
    shell.children = lambda: []
    shell.status = lambda: psutil.STATUS_ZOMBIE
    assert not mac.shell_idle(123)
    shell.is_running = lambda: False
    assert not mac.shell_idle(123)

    def denied(pid):
        raise psutil.AccessDenied(pid)

    monkeypatch.setattr(psutil, "Process", denied)
    assert not mac.shell_idle(123)


def test_one_unreadable_process_does_not_hide_the_others(monkeypatch):
    """目的: 読めないプロセスが 1 つあっても、プロセスの一覧（監視・負荷の記録・RAM の内訳・引数での検索）が残りを出す。
    根拠: 2026-12-26 Mac の全試験で、終わりかけのプロセスの引数を読んだ psutil が SystemError を投げ、一覧の全体が止まった（約 1 万回に 2 回）。
    対象: platforms.base.processes と、それを使う所。評価: 自分の子の 1 つだけ、引数と名前で SystemError にして、もう 1 つの子と自分が出る。"""
    from app.diagnostics import recorder
    from app.monitoring import router
    from app.platforms.base import processes
    from app.server_mode import service

    code = "import time; time.sleep(60)  # seen-by-argument"
    bad, good = (subprocess.Popen([sys.executable, "-I", "-c", code]) for _ in range(2))
    try:
        for name in ("cmdline", "name"):
            real = getattr(psutil.Process, name)

            def broken(self, _real=real):
                if self.pid == bad.pid:
                    raise SystemError("returned a result with an exception set")
                return _real(self)
            monkeypatch.setattr(psutil.Process, name, broken)
        pids = {p.pid for p in processes("pid", "name", "cmdline")}
        assert good.pid in pids and os.getpid() in pids and bad.pid not in pids
        found = HostPlatform().pids_with_argument("seen-by-argument")
        assert good.pid in found and bad.pid not in found
        assert recorder.memory_sample()["top"] and service.ram_snapshot()["top"] and router.top_processes(limit=5, user=None)
        table = host.process_table()
        assert table is None or good.pid in {pid for pid, _ in table}
    finally:
        for child in (bad, good):
            child.kill()
            child.wait()
