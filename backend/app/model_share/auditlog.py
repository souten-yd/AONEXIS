"""監査（1 要求 1 行）。同じ（接続元・パス）は 1 分に 1 行にまとめる（Range の大量の要求で溢れさせない）。

1 行目はすぐ書く。窓の中の 2 回目以降は数と量だけ数え、窓が閉じたとき（次の要求・終了時）に collapsed=N bytes=B の 1 行を書く。
秘密（鍵・トークン）は扱わない。パスは JSON 文字列として出す（改行・制御文字で行を偽装させない）。"""
from __future__ import annotations

import json
import logging
import sys
import threading
import time
from logging.handlers import RotatingFileHandler

from app.config import data_dir

WINDOW = 60.0


def _logger() -> logging.Logger:
    lg = logging.getLogger("model_share.audit")
    if lg.handlers:
        return lg
    lg.setLevel(logging.INFO)
    lg.propagate = False
    fmt = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    lg.addHandler(sh)
    try:
        d = data_dir() / "logs" / "model-share"
        d.mkdir(parents=True, exist_ok=True)
        fh = RotatingFileHandler(d / "audit.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(fmt)
        lg.addHandler(fh)
    except OSError:
        pass
    return lg


class Audit:
    def __init__(self, sink=None, clock=time.monotonic):
        self._emit = sink or _logger().info
        self._clock = clock
        self._lock = threading.Lock()
        self._win: dict[tuple[str, str], list] = {}   # key -> [start, collapsed_count, collapsed_bytes, last_status]

    def _line(self, peer: str, method: str, path: str, status: object, nbytes: int, extra: str = "") -> str:
        return f"peer={peer} method={method} path={json.dumps(path, ensure_ascii=True)} status={status} bytes={nbytes}{extra}"

    def record(self, peer: str, method: str, path: str, status: object, nbytes: int) -> None:
        now = self._clock()
        key = (peer, path)
        lines: list[str] = []
        with self._lock:
            for k, w in list(self._win.items()):
                if now - w[0] >= WINDOW:
                    if w[1]:
                        lines.append(self._line(k[0], "-", k[1], "collapsed", w[2], f" collapsed={w[1]} window={int(WINDOW)}s"))
                    del self._win[k]
            w = self._win.get(key)
            if w is None:
                self._win[key] = [now, 0, 0, status]
                lines.append(self._line(peer, method, path, status, nbytes))
            else:
                w[1] += 1
                w[2] += nbytes
        for ln in lines:
            self._emit(ln)

    def flush(self) -> None:
        with self._lock:
            lines = [self._line(k[0], "-", k[1], "collapsed", w[2], f" collapsed={w[1]} window={int(WINDOW)}s")
                     for k, w in self._win.items() if w[1]]
            self._win.clear()
        for ln in lines:
            self._emit(ln)
