"""常駐の出力のファイルを、journalctl のように期間と重さで読む。

Mac の常駐はファイルへ書くので、行の時刻も重さも、書いた側が行の中に入れたものしか無い。
"""
from __future__ import annotations

import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TAIL = 8 * 1024 * 1024
UNTIMED = "時刻の無い行には、頼んだ期間より前の物が混ざっていることがあります"
_TIME = re.compile(r"\W?(\d{4})[-/](\d\d)[-/](\d\d)[T ](\d\d):(\d\d):(\d\d)(?:[.,]\d+)?\s?(Z|[+-]\d\d:?\d\d\b)?")
# Traceback は、重さの語を付けずに出る Python の異常終了
_LEVEL = re.compile(r"\b(?:(DEBUG|TRACE)|(INFO|NOTICE)|(WARN|WARNING)|(ERR|ERROR|CRITICAL|FATAL|PANIC|Traceback))\b")
_FLOOR = {"": 1, "info": 2, "warning": 3, "err": 4}


def _at(line: str) -> float | None:
    found = _TIME.match(line)
    if not found:
        return None
    zone = found.group(7)
    try:
        when = datetime(*(int(item) for item in found.groups()[:6]))
        if zone:
            digits = zone.replace(":", "")
            offset = timedelta(0) if zone == "Z" else timedelta(hours=int(digits[1:3]), minutes=int(digits[3:])) * (-1 if zone[0] == "-" else 1)
            when = when.replace(tzinfo=timezone(offset))
        return when.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _tail(path: Path) -> tuple[list[str], float]:
    """終わりの方の行と、最後に書かれた時刻。"""
    with path.open("rb") as handle:
        state = os.fstat(handle.fileno())
        handle.seek(max(0, state.st_size - TAIL))
        rows = handle.read().decode("utf-8", "replace").splitlines()
    return rows[1:] if state.st_size > TAIL else rows, state.st_mtime


def read(paths: list[Path], *, minutes: int, lines: int, priority: str = "") -> tuple[list[str], str]:
    """新しい方から lines 行（古い順）と、読む人への断り書き。

    時刻の無い行（例外の続きなど）は、前後の時刻の付いた行の間に書かれたことしか分からない。期間に入りうるなら出し、断り書きを付ける。"""
    since, kept, found = time.time() - minutes * 60, [], False
    for path in dict.fromkeys(paths):
        try:
            rows, after = _tail(path)
        except OSError:
            continue
        found = True
        times = [_at(row) for row in rows]
        latest = [after] * len(rows)                         # この行が書かれた時刻の、遅くとも
        for index in range(len(rows) - 1, -1, -1):
            after = latest[index] = after if times[index] is None else times[index]
        before, weight = None, 2                             # 早くとも・重さ（書いていない行は、前の行の続き）
        for row, at, late in zip(rows, times, latest):
            level = _LEVEL.search(row[:100])
            before, weight = before if at is None else at, level.lastindex if level else weight if at is None else 2
            if late >= since and weight >= _FLOOR[priority]:
                kept.append((late if before is None else before, before is None or before < since, row))
    if not found:
        return [], "この常駐の記録のファイルは、まだありません"
    kept = sorted(kept, key=lambda item: item[0])[-lines:]        # 標準出力と標準エラーが別のファイルなら、時刻の順に混ぜる
    return [row for _, _, row in kept], UNTIMED if any(unsure for _, unsure, _ in kept) else ""
