"""この機械で同時に動かしてよい仕事の数。貸す側も、司令塔が自分の機械で動かすときも、始める前にここで枠を取る（数え方を 1 つにする）。"""
from __future__ import annotations

import os
import secrets
import threading
import time

from app.platforms import host
from app.work.units import Needs

GB = 1024 ** 3
SETTLE_SECONDS = 60                       # 始めたばかりの仕事は、まだ使っていないメモリも数える
_LOCK = threading.Lock()
_held: dict[str, tuple[Needs, float]] = {}


def cores() -> int:
    return os.cpu_count() or 1


def memory() -> tuple[float, float]:
    """(空き, 全体) GB。読めなければ 0。"""
    found = host.memory()
    return (found.available / GB, found.total / GB) if found else (0.0, 0.0)


def load() -> float:
    try:
        return os.getloadavg()[0]
    except OSError:
        return 0.0


def _room(needs: Needs, share: float) -> int:
    if load() > cores():                  # もう手一杯。今ある分だけを続ける
        return 0
    free, total = memory()
    now = time.monotonic()
    coming = sum(held.memory_gb for held, since in _held.values() if now - since < SETTLE_SECONDS)
    by_memory = int((free - max(2.0, total / 10) - coming) / needs.memory_gb)
    by_cores = int((cores() * share - sum(held.cores for held, _since in _held.values())) / needs.cores)
    return max(0, min(by_memory, by_cores if _held else max(1, by_cores)))       # 何も動いていなければ、cores の見込みが大きい仕事も 1 つは動かす


def count(needs: Needs | None = None, *, share: float = 1.0) -> dict[str, int]:
    """{total, busy}。total は、いま動いている物と、あと入る物の合計。share は、仕事に使ってよい cores の割合。"""
    with _LOCK:
        return {"total": len(_held) + _room(needs or Needs(), share), "busy": len(_held)}


def take(needs: Needs, *, share: float = 1.0) -> str:
    """枠を 1 つ取る。空きが無ければ空。返した印は、終わったら give_back へ渡す。"""
    with _LOCK:
        if _room(needs, share) < 1:
            return ""
        ticket = secrets.token_hex(6)
        _held[ticket] = (needs, time.monotonic())
        return ticket


def give_back(ticket: str) -> None:
    with _LOCK:
        _held.pop(ticket, None)
