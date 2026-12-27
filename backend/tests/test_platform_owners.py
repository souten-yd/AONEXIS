"""待受の持ち主と、常駐の中のプロセスを答える OS の窓口（手元の LLM の証明の土台）。

目的: `listeners`・`unit_pids` が、本物の口とプロセスに対して正しく答え、言い切れない相手を「分からない」にすること。
根拠: 証明の側の試験はこの窓口を差し替えるので、窓口が常に空を返す壊れ方をしても合格していた（2026-12-27 の評価）。
そうなると、Linux では来歴の証明が、Mac では鍵の会話が全部断られる。
対象: platforms/linux.py・platforms/macos.py。評価: 自分で口を開け、子を起こして聞く。systemd と launchd の答えだけ差し替える。
"""
from __future__ import annotations

import os
import socket
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app.platforms import host, linux
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform


@pytest.fixture
def listen():
    opened = []

    def start(address: str) -> int:
        sock = socket.socket()
        opened.append(sock)
        sock.bind((address, 0))
        sock.listen()
        return sock.getsockname()[1]

    yield start
    for sock in opened:
        sock.close()


def test_the_owner_of_a_loopback_listener_is_known(listen):
    port = listen("127.0.0.1")
    assert host.listeners(port) == [("127.0.0.1", os.getpid())]
    assert host.client_pids(port) == set()
    with socket.create_connection(("127.0.0.1", port)):
        assert host.client_pids(port) == {os.getpid()}


def test_a_listener_on_every_address_has_no_certain_owner_on_the_mac(listen):
    port = listen("0.0.0.0")
    assert host.listeners(port) == [("0.0.0.0", None if sys.platform == "darwin" else os.getpid())]


def test_a_free_port_has_no_listener(listen):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        assert host.listeners(probe.getsockname()[1]) == []


def test_a_launchd_job_holds_its_descendants(monkeypatch):
    child = subprocess.Popen([sys.executable, "-c", "import subprocess, sys; p = subprocess.Popen(['/bin/sleep', '30']); print(p.pid, flush=True); p.wait()"],
                             stdout=subprocess.PIPE, text=True, start_new_session=True)
    try:
        grandchild, main = int(child.stdout.readline()), {"MainPID": str(child.pid)}
        mac, names = MacPlatform(), []
        monkeypatch.setattr(mac, "_units", lambda: SimpleNamespace(show=lambda name: names.append(name) or main))
        assert mac.unit_pids("a.service") == sorted([child.pid, grandchild]) and names == ["a.service"]
        assert mac.in_unit(grandchild, "a.service") and not mac.in_unit(os.getpid(), "a.service")
        main["MainPID"] = "0"
        assert mac.unit_pids("a.service") == []
    finally:
        os.killpg(child.pid, 9)
        child.wait()
        child.stdout.close()


@pytest.mark.parametrize("state, group, expected", [
    ("active", "/user.slice/a.service", [11, 12, 13]),          # 子の cgroup の中も数える
    ("activating", "/user.slice/a.service", []),
    ("active", "", []),
    ("active", "/../../outside", []),                           # cgroup の置き場の外は見ない
])
def test_a_systemd_unit_holds_its_whole_cgroup(monkeypatch, tmp_path, state, group, expected):
    top = tmp_path / "top" / "cgroup"
    for path, pids in ((top / "user.slice" / "a.service", "12\n11\n"), (top / "user.slice" / "a.service" / "sub", "13\n"),
                       (top / "user.slice" / "b.service", "99\n"), (tmp_path / "outside", "77\n")):
        path.mkdir(parents=True)
        (path / "cgroup.procs").write_text(pids)
    asked = []
    monkeypatch.setattr(linux, "CGROUPS", top)
    monkeypatch.setattr(linux.subprocess, "run", lambda argv, **kw: asked.append(argv) or SimpleNamespace(stdout=f"ActiveState={state}\nControlGroup={group}\n"))
    assert LinuxPlatform().unit_pids("a.service") == expected
    assert asked[0][:4] == ["systemctl", "--user", "show", "a.service"]
