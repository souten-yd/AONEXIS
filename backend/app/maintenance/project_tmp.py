"""OpenCode の箱の /tmp（data/sandboxes/project-tmp/<名前>-<hash>）の自動の片付け。

箱の /tmp はプロジェクトごと・箱の外に残る（provider.project_tmp_dir）。プロジェクトを消す経路（delete_project）以外では消えず、
チームの作業場所（.nexarch-wt/N）や使わなくなったプロジェクトの下書きが溜まる（2026-11-29 本番: 67 個・12.9 GiB。
うち大半は pytest の一時ディレクトリ `pytest-of-*`）。下書きは再生成できる物だけなので、次の決まりで消す。

1. 動いている箱が使っているもの（プロセスの引数にその置き場がある）は触らない。
2. 最後に使われた時刻 = max(置き場の .last-used・置き場自身・直下の項目の更新時刻)。IDLE_MIN_DAYS（1 日）より新しいものは触らない。
3. 置き場を作ったプロジェクトの場所（.origin）が分かり、そのフォルダがもう無い（プロジェクト・チームの作業場所が消えた）→ 置き場ごと消す。
4. 使われないまま STALE_DAYS（7 日）たった → 置き場ごと消す（.origin の無い古い置き場もここで消える）。
5. 置き場ごとは消さないが 1 日以上使われていないものの `pytest-of-*`（試験の一時ディレクトリ。1 つ 1 GiB 超えもある）は消す。
Project Lab の実行が書いた、ホームの道具の控え（data/sandboxes/project-cache。project_lab/run_box.py）も、同じ決まりで片付ける。
プロジェクトの中身（CodeDEV・作業場所）には触らない。置き場の外は消さない（root の直下の通常ディレクトリだけ。リンクは辿らない）。
"""
from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from app.platforms import host

logger = logging.getLogger("control_deck.maintenance.project_tmp")

IDLE_MIN_DAYS = 1.0
STALE_DAYS = 7.0
ORIGIN_FILE = ".origin"
USED_FILE = ".last-used"
TRIM_PREFIXES = ("pytest-of-",)


def root() -> Path:
    from app.config import data_dir

    return data_dir() / "sandboxes" / "project-tmp"


def mark_used(folder: Path, project: Path) -> None:
    """箱を起こすたびに呼ぶ。作ったプロジェクトの場所を一度だけ残し、使った時刻を更新する。"""
    try:
        origin = folder / ORIGIN_FILE
        if not origin.exists():
            origin.write_text(str(project), encoding="utf-8")
        (folder / USED_FILE).touch()
    except OSError:
        pass


def cache_of(folder: Path, project: Path) -> Path:
    """/tmp の置き場 folder と対の、ホームの控えへ書いた物の置き場（箱の /tmp からは見えない所）。"""
    keep = folder.parent.with_name("project-cache") / folder.name
    keep.mkdir(parents=True, exist_ok=True)
    mark_used(keep, project)
    return keep


def drop(folder: Path) -> None:
    """置き場ごと消す。書き込みを重ねる仕組みは、だれも開けないフォルダ（権限 000）を残すので、開けるようにしてから。
    古い podman では、そのフォルダの持ち主が箱の中の番号（subuid）になり、本人では開けない。箱の uid の名前空間で消す。"""
    for inner in folder.glob("*/work/work"):
        with contextlib.suppress(OSError):
            inner.chmod(0o700)
    shutil.rmtree(folder, ignore_errors=True)
    podman = host.tool("podman") if folder.exists() else None
    if podman:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run([podman, "unshare", "rm", "-rf", str(folder)], capture_output=True, timeout=60, check=False)


def last_used(folder: Path) -> float:
    times = [folder.stat().st_mtime]
    marker = folder / USED_FILE
    if marker.is_file():
        times.append(marker.stat().st_mtime)
    try:
        for child in list(os.scandir(folder))[:200]:
            if child.name != ORIGIN_FILE:
                times.append(child.stat(follow_symlinks=False).st_mtime)
    except OSError:
        pass
    return max(times)


def in_use() -> set[str]:
    """動いているプロセスの引数に出てくる置き場の名前（箱の podman run が -v で渡している）。"""
    names: set[str] = set()
    prefix = str(root()) + os.sep
    for text in host.command_lines():
        start = text.find(prefix)
        while start >= 0:
            tail = text[start + len(prefix):]
            names.add(tail.replace("\0", "/").replace(":", "/").split("/", 1)[0])
            start = text.find(prefix, start + len(prefix))
    return names


def plan(base: Path | None = None, *, now: float | None = None, busy: set[str] | None = None) -> list[dict]:
    """置き場ごとの判断 [{name, action: keep|delete|trim, reason, size, trim}]。消さない（読むだけ）。"""
    base = base or root()
    now = time.time() if now is None else now
    busy = in_use() if busy is None else busy
    out: list[dict] = []
    if not base.is_dir():
        return out
    for folder in sorted(base.iterdir()):
        if folder.is_symlink() or not folder.is_dir():
            continue
        idle = (now - last_used(folder)) / 86400
        origin_gone = False
        try:
            text = (folder / ORIGIN_FILE).read_text(encoding="utf-8").strip()
            origin_gone = bool(text) and not Path(text).exists()
        except OSError:
            pass
        trim = [c.name for c in folder.iterdir() if c.is_dir() and not c.is_symlink() and c.name.startswith(TRIM_PREFIXES)]
        if folder.name in busy:
            action, reason = "keep", "動いている箱が使っている"
        elif idle < IDLE_MIN_DAYS:
            action, reason = "keep", f"最近使われた（{idle:.1f} 日前）"
        elif origin_gone:
            action, reason = "delete", "プロジェクト・作業場所のフォルダが消えた"
        elif idle >= STALE_DAYS:
            action, reason = "delete", f"{idle:.0f} 日使われていない"
        elif trim:
            action, reason = "trim", "試験の一時ディレクトリだけ消す"
        else:
            action, reason = "keep", f"使われて {idle:.1f} 日"
        out.append({"name": folder.name, "action": action, "reason": reason, "idle_days": round(idle, 1), "trim": trim})
    return out


def _size(path: Path) -> int:
    total = 0
    for dirpath, _dirs, files in os.walk(path, followlinks=False):
        for name in files:
            try:
                total += os.lstat(os.path.join(dirpath, name)).st_size
            except OSError:
                pass
    return total


def run(base: Path | None = None, *, now: float | None = None, busy: set[str] | None = None) -> dict:
    if base is None:                                    # 名前は対なので、動いている箱の一覧は 1 回で両方に使える
        busy = in_use() if busy is None else busy
        pair = [run(place, now=now, busy=busy) for place in (root(), root().with_name("project-cache"))]
        return {key: sum(item[key] for item in pair) for key in pair[0]}
    freed = deleted = trimmed = 0
    for item in plan(base, now=now, busy=busy):
        folder = base / item["name"]
        if item["action"] == "delete":
            freed += _size(folder)
            drop(folder)
            deleted += 1
        elif item["action"] == "trim":
            for name in item["trim"]:
                freed += _size(folder / name)
                shutil.rmtree(folder / name, ignore_errors=True)
            trimmed += 1
    if deleted or trimmed:
        logger.info("箱の /tmp を片付けました: 消した %d 個・試験の一時だけ消した %d 個・%.2f GiB", deleted, trimmed, freed / 2**30)
    return {"deleted": deleted, "trimmed": trimmed, "freed_mb": round(freed / 2**20)}
