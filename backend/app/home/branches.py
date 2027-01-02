"""動いている作業の、git の枝（ホームの「作業と分岐」が出す）。

呼ぶのは動いている作業の作業場所だけ。1 回 2 秒・60 秒使い回し・1 度の読み取り（Reader）の全部で 1 秒。イベントループの外で使う。
作業場所の .git は担い手が書けるので、git は守りつきの team_git.read でだけ動かす。読めない物は None（作り話をしない）。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from app.commander import team_git

KEEP_S, TIMEOUT_S, BUDGET_S, MAX_KEPT = 60.0, 2, 1.0, 100
_kept: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}


def _read(cwd: Path, base: str) -> dict[str, Any] | None:
    lines = team_git.read(cwd, "status", "--porcelain=v2", "--branch", "--untracked-files=no", timeout=TIMEOUT_S).splitlines()
    name = next((line.removeprefix("# branch.head ") for line in lines if line.startswith("# branch.head ")), "")
    if not name or name == "(detached)":
        return None
    common = Path(team_git.read(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=TIMEOUT_S).rstrip("\n"))
    changes = sum(not line.startswith("#") for line in lines)
    if base and base != name:          # 元の枝から変わった物（まだ commit していない物も）
        changes = len(team_git.read(cwd, "diff", "--name-only", "--merge-base", base, timeout=TIMEOUT_S).splitlines())
    return {"repo": common.parent.name if common.name == ".git" else common.stem, "name": name[:120], "base": base[:120] or None, "changes": changes}


class Reader:
    """要約 1 回分の読み手。時間を使い切ったら、残りは前の値（無ければ None）のままにして、次の回に読む。"""

    def __init__(self) -> None:
        self._until = time.monotonic() + BUDGET_S

    def of(self, folder: str, base: str = "") -> dict[str, Any] | None:
        now, key = time.monotonic(), (folder, base)
        at, value = _kept.get(key, (0.0, None))
        if not folder or key in _kept and now - at < KEEP_S or now >= self._until:
            return value
        try:
            cwd = Path(folder).expanduser()
            value = _read(cwd, base) if cwd.is_dir() else None
        except (team_git.GitError, OSError, ValueError):
            value = None
        while len(_kept) >= MAX_KEPT:
            _kept.pop(next(iter(_kept)))
        _kept[key] = (time.monotonic(), value)
        return value


def reset() -> None:
    _kept.clear()
