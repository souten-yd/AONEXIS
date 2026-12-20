"""Strata の起動の段ごとの時間の記録（ControlDeck 側）。

目的: 起動が長く待ったとき、何に時間がかかったかを後から見分けられるようにする。
根拠: 2026-11-29、Strata の launch が 11:04:17 に始まり、エンジンが動いたのは 11:41:28（37 分、CPU は 1 分半）だった。
Strata のログは止めたときに消え、待ちの原因（メモリの空き待ち・取得・読み込み・調整）が分からなかった。
記録するもの: 段ごとの秒（準備・launch・確認・仕上げ）、launch のログの各行が出た時刻（起動からの秒）、
開始と終了のメモリの空き、失敗したときのログの末尾。`data/runtimes/strata/start-timings.jsonl`（最新 100 件）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from app.config import data_dir
from app.platforms import host

logger = logging.getLogger("control_deck.strata_start_trace")

KEEP = 100
MAX_LINES = 300
LINE_CHARS = 160
POLL_SECONDS = 1.0
_write_lock = threading.Lock()


def _path() -> Path:
    return data_dir().resolve() / "runtimes" / "strata" / "start-timings.jsonl"


def mem_available_gib() -> float | None:
    mem = host.memory()
    return round(mem.available / 1024 ** 3, 1) if mem else None


class StartTrace:
    def __init__(self, alias: str, log_dir: Path | None, *, explicit: bool = False):
        self.alias = alias
        self.explicit = explicit
        self.log_dir = log_dir
        self.started_at = time.time()
        self._t0 = time.monotonic()
        self._last = self._t0
        self.stages: dict[str, float] = {}
        self.lines: list[list[Any]] = []
        self.mem_start = mem_available_gib()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, int] = {}
        self._tail = ""

    def mark(self, stage: str) -> None:
        """前の印からの秒を、この段の時間として残す。"""
        now = time.monotonic()
        self.stages[stage] = round(now - self._last, 2)
        self._last = now

    def watch_log(self) -> None:
        """launch のログ（起動のたびに新しいファイル）の新しい行を、出た時刻つきで残す。"""
        if self.log_dir is None:
            return
        self._thread = threading.Thread(target=self._watch, name="strata-start-trace", daemon=True)
        self._thread.start()

    def _watch(self) -> None:
        while not self._stop.is_set():
            self._scan()
            self._stop.wait(POLL_SECONDS)
        self._scan()

    def _scan(self) -> None:
        try:
            for path in self.log_dir.glob("launch-*.log"):
                if path.stat().st_mtime < self.started_at - 1:
                    continue
                with path.open("rb") as handle:
                    handle.seek(self._seen.get(path.name, 0))
                    data = handle.read()
                    self._seen[path.name] = handle.tell()
                for raw in data.decode("utf-8", errors="replace").splitlines():
                    raw = raw.strip()
                    if raw and len(self.lines) < MAX_LINES:
                        self.lines.append([round(time.monotonic() - self._t0, 1), raw[:LINE_CHARS]])
                    if raw:
                        self._tail = (self._tail + raw + "\n")[-1500:]
        except OSError:
            return

    def finish(self, ok: bool, error: str = "") -> dict:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
        record = {
            "alias": self.alias, "at": self.started_at, "explicit": self.explicit, "ok": ok,
            "total_seconds": round(time.monotonic() - self._t0, 2), "stages": self.stages,
            "mem_available_gib_start": self.mem_start, "mem_available_gib_end": mem_available_gib(),
            "log_lines": self.lines,
        }
        if not ok:
            record["error"] = error[-400:]
            record["log_tail"] = self._tail
        logger.info("Strata 起動の段ごとの時間: %s ok=%s 合計=%.1f 秒 段=%s メモリ空き(GiB) %s→%s",
                    self.alias, ok, record["total_seconds"], self.stages,
                    record["mem_available_gib_start"], record["mem_available_gib_end"])
        _append(record)
        return record


def _append(record: dict) -> None:
    try:
        with _write_lock:
            path = _path()
            path.parent.mkdir(parents=True, exist_ok=True)
            rows = recent(KEEP - 1)
            rows.append(record)
            tmp = path.with_suffix(".tmp")
            tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
            tmp.replace(path)
    except OSError:
        logger.warning("起動の時間の記録を書けませんでした", exc_info=True)


def recent(limit: int = 20) -> list[dict]:
    """古い順に最大 limit 件。"""
    try:
        lines = _path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows[-limit:]
