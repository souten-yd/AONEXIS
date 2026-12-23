"""egress_proxy の終わり方を守る: SIGTERM（無視を引き継いでいても）で止まり、親が死んだら止まる。

目的: 試験の補助として起こした proxy が、止める合図・親の死で確実に終わる（残らない）。
根拠: 2026-12-01 試験の後に egress_proxy が 12 本残り、SIGTERM でも止まらなかった（docs/ISSUES.md）。
SIGTERM を無視する設定は exec をまたいで引き継がれるので、起動時に既定へ戻す。
"""
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
CMD = [sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", "claude"]


def wait_exit(pid: int, seconds: float = 8.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
            with open(f"/proc/{pid}/stat") as handle:
                if handle.read().rsplit(")", 1)[1].split()[0] == "Z":
                    return True
        except (ProcessLookupError, FileNotFoundError):
            return True
        time.sleep(0.1)
    return False


def wait_socket(sock: Path) -> None:
    for _ in range(100):
        if sock.exists():
            return
        time.sleep(0.1)
    raise AssertionError("proxy が起きない")


def test_sigterm_stops_proxy_even_when_the_parent_ignored_sigterm(tmp_path, socket_dir):
    sock = socket_dir / "e.sock"
    proc = subprocess.Popen([*CMD, "--uds", str(sock)], cwd=BACKEND, preexec_fn=lambda: signal.signal(signal.SIGTERM, signal.SIG_IGN))
    try:
        wait_socket(sock)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=8) is not None
        assert not sock.exists()
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_proxy_stops_when_its_parent_is_killed(tmp_path, socket_dir):
    sock, pidfile = socket_dir / "e.sock", tmp_path / "pid"
    launcher = textwrap.dedent(f'''
        import subprocess, sys, time
        p = subprocess.Popen({CMD!r} + ["--uds", {str(sock)!r}], cwd={str(BACKEND)!r})
        open({str(pidfile)!r}, "w").write(str(p.pid))
        time.sleep(300)
    ''')
    parent = subprocess.Popen([sys.executable, "-c", launcher])
    proxy_pid = 0
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text():
                proxy_pid = int(pidfile.read_text())
                break
            time.sleep(0.1)
        wait_socket(sock)
        parent.kill()                 # 親が SIGKILL で死ぬ（後始末をしない）
        parent.wait()
        assert wait_exit(proxy_pid), "親が死んだのに proxy が残っている"
    finally:
        if proxy_pid:
            try:
                os.kill(proxy_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def test_tcp_port_option_also_listens_on_loopback_and_stops_with_the_proxy(tmp_path, socket_dir):
    """目的: `--tcp-port` で loopback のポートでも許可リスト proxy が待ち、許可外を断る。止める合図で終わる。
    根拠: OpenCode の pod を関所に通す設定（pod の `-T` で届けるには TCP のポートが要る。docs/ISSUES.md 2026-12-02）。"""
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    sock = socket_dir / "e.sock"
    proc = subprocess.Popen([*CMD[:-1], "opencode", "--uds", str(sock), "--tcp-port", str(port)], cwd=BACKEND)
    try:
        wait_socket(sock)
        for _ in range(50):
            try:
                client = socket.create_connection(("127.0.0.1", port), 1)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise AssertionError("TCP のポートが開かない")
        client.sendall(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
        assert b" 403" in client.recv(100).split(b"\r\n")[0]
        client.close()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=8) is not None
    finally:
        if proc.poll() is None:
            proc.kill()
