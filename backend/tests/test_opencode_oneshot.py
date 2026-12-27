"""OpenCode の 1 回だけの実行を、箱に割り当てられた番号の窓口で動かす（integrations/opencode/oneshot.py）。

目的: つなげる番号が決まっている箱（Mac）でも `opencode run` が動くこと。
評価: 偽の opencode が受けた引数と、終了コード・合図・割り当てが無いときのふるまいを見る。
対象: oneshot.py と provider._run_argv。
根拠: 2026-12-27 の実機（2.6.7）。`run --standalone` は毎回ちがう番号を使い、箱の決まりに断られて EPERM で終わった。"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.integrations.opencode import oneshot, provider

FAKE = '''#!{python}
import json, os, signal, socket, sys, time
log = open(os.environ["FAKE_LOG"], "a")
log.write(json.dumps([sys.argv[1:], os.environ.get("OPENCODE_PASSWORD", ""), os.getpid()]) + "\\n"); log.close()
if sys.argv[1] == "serve":
    if os.environ.get("FAKE_SERVE") == "die": sys.exit(3)
    s = socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1]))); s.listen(); time.sleep(60)
if os.environ.get("FAKE_RUN") == "wait": time.sleep(60)
print("本文"); sys.exit(int(os.environ.get("FAKE_CODE", "0")))
'''


@pytest.fixture
def fake(tmp_path):
    binary = tmp_path / "opencode"
    binary.write_text(FAKE.replace("{python}", sys.executable), encoding="utf-8")
    binary.chmod(0o755)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def start(**env) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-I", oneshot.__file__, str(binary), "run", "直して", "--standalone"],
                                env={"PATH": "/usr/bin:/bin", "FAKE_LOG": str(tmp_path / "log"), "AONEXIS_DEV_PORTS": f"{port}-{port}", **env},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def calls() -> list:
        path = tmp_path / "log"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []

    return start, calls, port


def _gone(pid: int) -> bool:
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_runs_against_its_own_server_on_the_given_port(fake):
    start, calls, port = fake
    proc = start(FAKE_CODE="7")
    out, _ = proc.communicate(timeout=30)
    serve, run = calls()
    assert (proc.returncode, out) == (7, "本文\n")
    assert serve[0] == ["serve", "--hostname", "127.0.0.1", "--port", str(port)]
    assert run[0] == ["run", "直して", "--server", f"http://127.0.0.1:{port}"]
    assert len(serve[1]) >= 24 and serve[1] == run[1]       # 専用の合言葉。引数には出さない
    assert _gone(serve[2])


def test_without_a_given_port_it_runs_as_before(fake):
    start, calls, _port = fake
    proc = start(AONEXIS_DEV_PORTS="")
    proc.communicate(timeout=30)
    assert proc.returncode == 0 and [c[0] for c in calls()] == [["run", "直して", "--standalone"]]


def test_stopping_it_stops_the_server_too(fake):
    start, calls, _port = fake
    proc = start(FAKE_RUN="wait")
    for _ in range(200):
        if len(calls()) == 2:
            break
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    proc.communicate(timeout=30)
    assert proc.returncode == 128 + signal.SIGTERM and all(_gone(call[2]) for call in calls())


def test_a_server_that_dies_is_reported(fake):
    start, _calls, _port = fake
    _, err = (proc := start(FAKE_SERVE="die")).communicate(timeout=30)
    assert proc.returncode == 1 and "窓口が起きませんでした" in err


@pytest.mark.parametrize("shared", [True, False])
def test_only_the_shared_loopback_box_uses_it(monkeypatch, tmp_path, shared):
    from app.maintenance import sandbox

    seen: list = []
    monkeypatch.setattr(provider.host, "shared_loopback", shared)
    monkeypatch.setattr(provider, "isolation_mode", lambda: "box")
    monkeypatch.setattr(provider, "_opencode_home", lambda: tmp_path / "home")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sandbox, "container_argv", lambda command, **_kw: seen.append(command) or command)
    argv = provider._run_argv("v2", Path("/x/opencode"), "直して", "auto", tmp_path)
    provider._launch("v2", argv, tmp_path, tmp_path / "config", interactive=False)
    provider._launch("v2", ["/x/opencode", "serve", "--port", "4100"], tmp_path, tmp_path / "config", interactive=False)
    assert seen[0] == ([sys.executable, "-I", str(Path(oneshot.__file__).resolve()), *argv] if shared else argv)
    assert seen[1][:2] == ["/x/opencode", "serve"]
