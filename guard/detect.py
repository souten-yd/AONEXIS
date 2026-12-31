"""ゲームと配信の見分け（標準ライブラリだけ）。ControlDeckNode の gamedetect.py から、番人に要る分を移した。

- ゲーム中 = `reaper SteamLaunch AppId=<数> -- …` が生きている（Steam は全部のゲームを reaper ごしに起こす。ライブラリの画面・ダウンロード・常駐は作らない）。
  Steam の道具（Proton・Steam Linux Runtime）の AppId とゾンビは数えない。Steam を通さないゲームは、設定の正規表現で足す。
- 配信中 = SteamShine の状態の口が idle 以外。口が読めないときだけ serverinfo の BUSY を見る。`gamescope` の有無では決めない
  （接続が無くても待機しているため。2026-12-19 の実機の不具合）。
"""
from __future__ import annotations

import os
import re
import socket
import ssl
import time

# 228980 再頒布物 / 1070560・1391110・1628350 Linux Runtime / 1493710・2180100・1887720・2348590・3658110 Proton
TOOLS = frozenset({"228980", "1070560", "1391110", "1628350", "1493710", "2180100", "1887720", "2348590", "3658110"})
STEAMSHINE_CONF = "~/.config/steamshine/sunshine.conf"
STEAMSHINE_PORT = 47989
ACTIVITY = "/api/steamshine/v1/host/activity"
YOUNG_S = 5.0            # 起きてすぐのプロセスは exec で名前が変わるので、この間は毎回読む
FULL_S = 10.0            # これごとに全部を読み直す


class Watch:
    """/proc の見張り。0.5 秒ごとに呼んでも軽いよう、前に見た関係の無いプロセスは読み直さない。"""

    def __init__(self, settings: dict, proc_root: str = "/proc") -> None:
        self.root = proc_root
        self.ignore = TOOLS | {str(x) for x in settings.get("ignore_app_ids", [])}
        self.extra = [re.compile(p) for p in settings.get("extra_game_patterns", [])]
        self.steamshine = settings.get("steamshine", True)
        self._dull: dict[str, float] = {}               # 関係の無い pid → 初めて見た時刻
        self._full_at = -FULL_S
        self._stream = (-1e9, False)                    # 次に読む時刻・前の答え

    def look(self, now: float | None = None) -> str:
        """"gaming"・"streaming"・""。"""
        now = time.monotonic() if now is None else now
        try:
            pids = [name for name in os.listdir(self.root) if name.isdigit()]
        except OSError:
            return ""
        full = now - self._full_at >= FULL_S
        if full:
            self._full_at = now
        dull, found, shining = {}, False, False
        for pid in pids:
            since = self._dull.get(pid)
            if since is not None and not full and now - since >= YOUNG_S:
                dull[pid] = since
                continue
            kind = self._kind(pid)
            if kind == "game":
                found = True
            elif kind == "steamshine":
                shining = True
            else:
                dull[pid] = now if since is None else since
        self._dull = dull
        if found:
            return "gaming"
        return "streaming" if shining and self.steamshine and self._streaming(now) else ""

    def _kind(self, pid: str) -> str:
        at = os.path.join(self.root, pid)
        try:
            with open(at + "/cmdline", "rb") as f:
                argv = [a for a in f.read().decode("utf-8", "replace").split("\0") if a]
            if not argv:
                return ""
            name = os.path.basename(argv[0])
            kind = ""
            if name == "reaper" and "SteamLaunch" in argv:
                app = next((a[6:] for a in argv if a.startswith("AppId=")), "")
                kind = "game" if app.isdigit() and app not in self.ignore else ""
            elif name == "steamshine":
                kind = "steamshine"
            if not kind and self.extra and any(p.search(" ".join(argv)) for p in self.extra):
                kind = "game"
            if kind:
                with open(at + "/stat", errors="replace") as f:
                    if f.read().rsplit(")", 1)[-1].split()[:1] == ["Z"]:
                        return ""
            return kind
        except OSError:                                  # 読む間に消えた・権限が無い
            return ""

    def _streaming(self, now: float) -> bool:
        due, before = self._stream
        if now < due:
            return before
        base = steamshine_port()
        state = activity(base + 1)
        busy = state != "idle" if state else serverinfo_busy(base)
        self._stream = (now + (1.0 if state else 10.0), busy)
        return busy


def steamshine_port(conf: str = STEAMSHINE_CONF) -> int:
    try:
        with open(os.path.expanduser(conf), errors="replace") as f:
            for line in f:
                key, _, value = line.partition("=")
                if key.strip() == "port" and value.strip().isdigit():
                    return int(value)
    except OSError:
        pass
    return STEAMSHINE_PORT


def _ask(port: int, path: str, tls: bool, timeout: float) -> bytes:
    """127.0.0.1 へ HTTP/1.0 で 1 回だけ聞く。http.client を使わない（常駐のメモリが 2 MB 増える）。"""
    end = time.monotonic() + timeout
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        if tls:                                          # 自己署名。相手はこの機械の中だけなので検証しない
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
            sock = context.wrap_socket(sock)
        sock.sendall(f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
        got = b""
        while len(got) < 65536 and time.monotonic() < end:
            piece = sock.recv(16384)
            if not piece:
                break
            got += piece
    finally:
        sock.close()
    head, _, body = got.partition(b"\r\n\r\n")
    return body if head.split(b" ", 2)[1:2] == [b"200"] else b""


def activity(port: int, timeout: float = 1.0) -> str:
    """SteamShine の streaming.state。読めない・知らない形なら空。知らない値はそのまま返す（idle 以外は配信中とみなす）。"""
    import json

    try:
        data = json.loads(_ask(port, ACTIVITY, True, timeout))
        return str(data["streaming"]["state"]) if data.get("status") is True and data.get("schema_version") == 1 else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def serverinfo_busy(port: int, timeout: float = 1.0) -> bool:
    try:
        return b"<state>SUNSHINE_SERVER_BUSY</state>" in _ask(port, "/serverinfo", False, timeout)
    except OSError:
        return False
