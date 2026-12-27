"""`opencode run` を、箱に割り当てられた番号の窓口で動かす（箱の中で動く。標準ライブラリだけ）。

`run --standalone` は毎回ちがう番号に自分の窓口を開く。箱の 127.0.0.1 がこの機械と同じ OS（Mac）では、つなげる番号を
AONEXIS_DEV_PORTS だけに絞っているので、OpenCode が自分の窓口につながらず「EPERM」で終わる（2.6.7・2026-12-27 実測）。
そこで、窓口をその番号の中で起こし、`run --server` でつなぐ。番号の割り当てが無ければ、そのまま `--standalone` で動かす。

使い方: oneshot.py <opencode> run <引数…> --standalone
"""
from __future__ import annotations

import os
import secrets
import signal
import socket
import subprocess
import sys
import time

READY_SECONDS = 30


def _ports() -> list[int]:
    first, _, last = os.environ.get("AONEXIS_DEV_PORTS", "").partition("-")
    # 先頭は $PORT として開発サーバーに渡しているので、窓口は後ろから使う
    return list(range(int(last), int(first) - 1, -1)) if first.isdigit() and last.isdigit() else []


def _free(port: int) -> bool:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _answers(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), 0.5).close()
    except OSError:
        return False
    return True


def main(argv: list[str]) -> int:
    port = next((p for p in _ports() if _free(p)), 0)
    if not port or argv[1:2] != ["run"] or "--standalone" not in argv:
        os.execv(argv[0], argv)
    env = {**os.environ, "OPENCODE_PASSWORD": secrets.token_urlsafe(24)}
    server = subprocess.Popen([argv[0], "serve", "--hostname", "127.0.0.1", "--port", str(port)], env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
    client: subprocess.Popen | None = None

    def stop(number: int, _frame) -> None:
        for proc in (client, server):
            if proc is not None and proc.poll() is None:
                proc.send_signal(number)

    for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(number, stop)
    try:
        deadline = time.monotonic() + READY_SECONDS
        while not _answers(port):
            if server.poll() is not None or time.monotonic() > deadline:
                print("OpenCode の窓口が起きませんでした", file=sys.stderr)
                return 1
            time.sleep(0.05)
        rest = [arg for arg in argv[1:] if arg != "--standalone"]
        client = subprocess.Popen([argv[0], *rest, "--server", f"http://127.0.0.1:{port}"], env=env)
        code = client.wait()
        return code if code >= 0 else 128 - code
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(5)
            except subprocess.TimeoutExpired:
                server.kill()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
