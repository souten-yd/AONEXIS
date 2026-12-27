"""設定と機械の姿を集めて、どの機械で動かすかを決める（通信するのはここと machines.py だけ。選び方は choose.py）。"""
from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from app.placement import choose, machines, store, teams
from app.placement.choose import Choice, Task
from app.placement.store import Past, Setting


async def pick(kind: str, tasks: Sequence[Any] = (), *, on: Sequence[str] | None = None, spread: str | None = None, local_only: bool = False,
               unsendable: str = "", past: Past | None = None, fresh: bool = False) -> tuple[Choice, dict[str, dict[str, Any]]]:
    """(選んだ結果, 機械の id → 姿)。on・spread は、この 1 回だけ変える機械（優先の順。空の並びなら自動）と並べ方。"""
    rows = await machines.listing(fresh=fresh)
    if kind == "team":
        rows = await teams.with_reasons(rows, local_only=local_only)
    setting = await asyncio.to_thread(setting_of, kind)
    return (choose.choose(rows, list(tasks) or [Task()], changed(setting, on, spread), kind=kind, local_only=local_only, unsendable=unsendable, past=past),
            {row["id"]: row for row in rows})


def setting_of(kind: str) -> Setting:
    return teams.setting() if kind == "team" else store.get(kind)


def changed(setting: Setting, on: Sequence[str] | None, spread: str | None) -> Setting:
    mode = setting.mode if on is None else "fixed" if on else "auto"
    return Setting(mode=mode, machines=list(setting.machines if on is None else on), spread=spread or setting.spread, wake=setting.wake)
