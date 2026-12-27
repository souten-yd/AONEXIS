"""この機械で同時に動かしてよい仕事の数。貸す側も、司令塔が自分の機械で動かすときも、始める前にここで枠を取る（数え方を 1 つにする）。"""
from __future__ import annotations

import os
import secrets
import threading
import time

import psutil

from app.platforms import host
from app.work.units import Needs

GB = 1024 ** 3
SETTLE_SECONDS = 60                       # 始めたばかりの仕事は、まだ使っていないメモリも数える
LOAD_SECONDS = 60                         # 1 分の load に、終わった仕事の分が残っている長さ
LOOK_SECONDS = 0.2
FULL = 0.7                                # これより使っていれば、手一杯と見る
_LOCK = threading.Lock()
_held: dict[str, tuple[Needs, float]] = {}
_were: list[tuple[float, int]] = []       # (仕事が 1 つ終わった時刻, そのとき動いていた数)


def cores() -> int:
    return os.cpu_count() or 1


def memory() -> tuple[float, float]:
    """(空き, 全体) GB。読めなければ 0。"""
    found = host.memory()
    return (found.available / GB, found.total / GB) if found else (0.0, 0.0)


def load() -> float:
    """1 分の load。手一杯に見えるときは、いま使われている cores で確かめる（仕事が終わったあとも 1 分ほどは高いままで、空いている機械を外してしまう）。"""
    try:
        minute = os.getloadavg()[0]
    except OSError:
        return 0.0
    if minute <= cores():
        return minute
    used = cores() * (1 - psutil.cpu_times_percent(interval=LOOK_SECONDS).idle / 100)       # ディスク待ちは、使っている方に数える
    return minute if used > cores() * FULL else used


def _room(needs: Needs, share: float, now_load: float) -> int:
    free, total = memory()
    now = time.monotonic()
    coming = sum(held.memory_gb for held, since in _held.values() if now - since < SETTLE_SECONDS)
    by_memory = int((free - max(2.0, total / 10) - coming) / needs.memory_gb)
    by_cores = int((cores() * share - sum(held.cores for held, _since in _held.values())) / needs.cores)
    if not _held:
        by_cores = max(1, by_cores)       # cores の見込みが大きい仕事も、1 つは動かす
    if now_load > cores():
        # 手一杯なので、増やさない。load は遅れて下がるので、さっきまで動いていた数までは入れ替えてよい（終わるたびに減らすと、空いているのに止まる）
        by_cores = min(by_cores, max([1, *(count for at, count in _were if now - at < LOAD_SECONDS)]) - len(_held))
    return max(0, min(by_memory, by_cores))


def count(needs: Needs | None = None, *, share: float = 1.0) -> dict[str, int]:
    """{total, busy}。total は、いま動いている物と、あと入る物の合計。share は、仕事に使ってよい cores の割合。"""
    now_load = load()
    with _LOCK:
        return {"total": len(_held) + _room(needs or Needs(), share, now_load), "busy": len(_held)}


def take(needs: Needs, *, share: float = 1.0, now_load: float | None = None) -> str:
    """枠を 1 つ取る。空きが無ければ空。返した印は、終わったら give_back へ渡す。event loop の上では、先に to_thread で load() を見て渡す。"""
    now_load = load() if now_load is None else now_load
    with _LOCK:
        if _room(needs, share, now_load) < 1:
            return ""
        ticket = secrets.token_hex(6)
        _held[ticket] = (needs, time.monotonic())
        return ticket


def give_back(ticket: str) -> None:
    with _LOCK:
        if ticket in _held:
            now = time.monotonic()
            _were[:] = [(at, count) for at, count in _were if now - at < LOAD_SECONDS] + [(now, len(_held))]
            del _held[ticket]
