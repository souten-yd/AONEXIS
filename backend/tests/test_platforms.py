"""OS との窓口（app/platforms）。どの OS でも同じ形で答え、使えない口は例外でなく「無い」を返す。"""
from __future__ import annotations

import sys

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


def test_the_terminal_uses_the_shell_of_the_os():
    """macOS で bash を開くと、zsh への切り替えの案内が毎回出ていた（2026-12-20）。設定で選んだシェルは優先する。"""
    from pathlib import Path

    from app.config import TerminalConfig

    assert TerminalConfig().shell == host.default_shell and Path(host.default_shell).exists()
    assert TerminalConfig(shell="/bin/sh").shell == "/bin/sh"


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
