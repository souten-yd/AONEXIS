"""動いている作業の、git の枝（ホームの「作業と分岐」が出す）。

呼ぶのは動いている作業の作業場所だけ。60 秒使い回し・1 度の要約（Reader）の全部で 1 秒まで。イベントループの外で使う。
作業場所の .git は担い手が書けるので、git は守りつきの team_git.read でだけ動かす。読めない物は None（作り話をしない）。
外付けのディスクが固まると、フォルダを確かめるだけの呼び出しも返らない（git を止める時間切れも効かない）。そこで、ディスクに触るのは別の
スレッドにして待つ時間を区切る。返らない置き場は当分読まず、同じ置き場に 2 本目を出さない（遅いだけなら、読めた値を次の要約で出す）。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from app.commander import team_git

KEEP_S, TIMEOUT_S, BUDGET_S, MAX_KEPT = 60.0, 2.0, 1.0, 100
WORK_S = 4.0                          # 1 つの作業場所を読む全部の時間（git の各回には、残りの時間を渡す）
REST_S, MAX_STUCK = 300.0, 4          # 返らない置き場を休ませる秒・返らないスレッドの上限
_DISKS = {"Volumes": 3, "mnt": 3, "media": 4, "run": 5}          # 外付けが付く所（/Volumes/名前・/media/人/名前・/run/media/人/名前）。同じディスクは 1 つの置き場
_kept: dict[tuple[str, str], tuple[float, dict[str, Any] | None]] = {}
_stuck: dict[str, tuple[float, threading.Thread]] = {}          # 置き場 → (休ませる期限, 返らなかったスレッド)
_lock = threading.Lock()


def _read(cwd: Path, base: str, until: float) -> dict[str, Any] | None:
    def ask(*args: str) -> str:
        left = min(TIMEOUT_S, until - time.monotonic())
        if left <= 0:
            raise team_git.Unreadable("時間切れです")
        return team_git.read(cwd, *args, timeout=left)

    if not cwd.is_dir():
        return None
    lines = ask("status", "--porcelain=v2", "--branch", "--untracked-files=no").splitlines()
    name = next((line.removeprefix("# branch.head ") for line in lines if line.startswith("# branch.head ")), "")
    if not name or name == "(detached)":
        return None
    common = Path(ask("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n"))
    changes = sum(not line.startswith("#") for line in lines)
    if base and base != name:          # 元の枝から変わった物（まだ commit していない物も）
        changes = len(ask("diff", "--name-only", "--merge-base", base).splitlines())
    return {"repo": common.parent.name if common.name == ".git" else common.stem, "name": name[:120], "base": base[:120] or None, "changes": changes}


def _disk(cwd: Path) -> str:
    """置き場の名前。ディスクへは聞かない（固まっていると返らないため、道の文字だけで決める）。"""
    parts = cwd.parts
    return str(Path(*parts[:_DISKS[parts[1]]])) if len(parts) > 2 and parts[1] in _DISKS else str(cwd)


def _resting(disk: str, now: float) -> bool:
    with _lock:
        for name in [name for name, (until, thread) in _stuck.items() if not thread.is_alive() and now >= until]:
            del _stuck[name]
        return disk in _stuck or sum(thread.is_alive() for _, thread in _stuck.values()) >= MAX_STUCK


class Reader:
    """要約 1 回分の読み手。時間を使い切ったら、残りは前の値（無ければ None）のままにして、次の回に読む。"""

    def __init__(self) -> None:
        self._until = time.monotonic() + BUDGET_S

    def of(self, folder: str, base: str = "") -> dict[str, Any] | None:
        now, key = time.monotonic(), (folder, base)
        at, value = _kept.get(key, (0.0, None))
        if not folder or key in _kept and now - at < KEEP_S:
            return value
        if value is not None:
            value = {**value, "stale": True}          # 読み直せなければ前の値を出すが、古いと分かるようにする
        if now >= self._until:
            return value
        try:
            cwd = Path(folder).expanduser()
        except RuntimeError:          # 「~だれか」の人がいない
            return None
        disk, done = _disk(cwd), []
        if _resting(disk, now):
            return value

        def work() -> None:
            try:
                found, well = _read(cwd, base, time.monotonic() + WORK_S), True
            except (team_git.GitError, OSError, ValueError):
                found, well = None, False
            _keep(key, found)
            done.append(found)
            with _lock:
                if well:          # 遅かっただけ。休ませない
                    _stuck.pop(disk, None)

        thread = threading.Thread(target=work, name="home-branch", daemon=True)
        thread.start()
        thread.join(max(0.0, self._until - time.monotonic()))
        with _lock:
            if not done:
                _stuck[disk] = (time.monotonic() + REST_S, thread)
        return done[0] if done else value


def _keep(key: tuple[str, str], value: dict[str, Any] | None) -> None:
    with _lock:
        while len(_kept) >= MAX_KEPT:
            _kept.pop(next(iter(_kept)))
        _kept[key] = (time.monotonic(), value)


def reset() -> None:
    with _lock:
        _kept.clear()
        _stuck.clear()
