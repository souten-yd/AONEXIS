"""仕事 1 つを、箱の中の使い捨ての写しで動かす（貸す側も、司令塔が自分の機械で動かすときも、この run_unit を使う。約束は docs/distributed-work.md の 2 節）。

流れ: コミットの写しを作る → 支度を見せる → 箱の中で動かす → 差分と、頼まれた物を folder へ残す → 写しを消す。
箱が終わった後の写しは信じない: 差分は、箱から見えない所に作った git で取り、拾うファイルはリンクを辿らずに開く。
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shlex
import shutil
import stat
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from app.commander import team_bundle
from app.commander.team_git import GitError
from app.platforms import host
from app.work import container, prepare as supplies
from app.work.container import Refused, surely
from app.work.units import Prepare, Result, Unit, _inside

COLLECT_MAX, COLLECT_FILES = 1024 ** 3, 5_000
PATCH_MAX = 256 * 1024 ** 2
MEMORY_FLOOR_GB = 4                       # needs.memory_gb は見込みなので、止める上限はその 2 倍か、これの大きい方


async def run_unit(source: Path, commit: str, unit: Unit, prepare: list[Prepare], *, folder: Path, local_only: bool = False,
                   on_state: Callable[[str, str], None] | None = None) -> Result:
    """source（bare でもよい）の commit に対して unit を動かし、folder に log.txt・changes.patch・collect/… を残す。

    on_state は (preparing か running, 画面に出す一言) を、呼んだ側の event loop の上で受ける。取り消すと、箱の中の全部を止めてから CancelledError で抜ける。
    local_only（守る資料のプロジェクト）では、部品の配布元へも通信させない。支度は、前に作った覚えがある物だけを使う。
    """
    with container.placed(await surely(asyncio.to_thread(container.drive, local_only))):
        return await _run(source, commit, unit, prepare, folder, local_only, on_state or (lambda _state, _detail: None))


async def _run(source: Path, commit: str, unit: Unit, prepare: list[Prepare], folder: Path, local_only: bool, say: Callable[[str, str], None]) -> Result:
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    log, place, used, code, began = container.Log(folder / "log.txt"), None, [], None, 0.0
    try:
        say("preparing", "")
        await surely(asyncio.to_thread(container.sweep_once))
        tools, reason = await surely(asyncio.to_thread(container.examine))
        if reason:
            raise Refused("work_box", reason)
        if unit.needs.os not in ("", host.node_kind):
            raise Refused("work_needs", "この仕事は、別の OS の機械で動かす物です")
        if missing := [name for name in unit.needs.tools if name not in tools]:
            raise Refused("work_needs", f"この機械の箱に無い道具が要ります: {'・'.join(missing)}")
        if local_only and unit.network != "none":
            raise Refused("work_protected", "守る資料のプロジェクトなので、外への通信が要る仕事は動かしません")
        place = await surely(asyncio.to_thread(container.Place), container.Place.close)
        objects = await surely(asyncio.to_thread(container.objects_of, source))
        await surely(asyncio.to_thread(container.checkout, source, commit, place.tree, objects))
        overlays, path = [], []
        for prep in prepare:
            made = await supplies.ready(prep, place.tree, source=source, commit=commit, objects=objects, log=log, local_only=local_only,
                                        on_wait=lambda text=prep.command: say("preparing", f"支度をしています（{text[:80]}）"))
            used.append(made)
            shown = await surely(asyncio.to_thread(supplies.show, made, prep, place.tree))
            overlays, path = overlays + shown[0], path + shown[1]
        if unit.changes:                  # 変わっていないファイルを読み直さずに差分を取るため（更新時刻の覚え）
            await surely(asyncio.to_thread(shutil.copyfile, place.tree / ".git" / "index", place.side / "index"))
        say("running", "")
        memory, began = max(MEMORY_FLOOR_GB, 2 * unit.needs.memory_gb), time.monotonic()
        code = await container.execute(place, container.Job(
            shlex.split(unit.command), unit.timeout, cwd=unit.cwd, env=unit.env, memory_gb=memory, packages=unit.network == "packages",
            objects=tuple(objects), overlays=tuple(overlays), path=tuple(path)), log)
        seconds = round(time.monotonic() - began, 2)
        if code is None:
            raise Refused("work_timeout", f"{unit.timeout} 秒で終わらなかったので止めました")
        keep = [name for prep in prepare for name in prep.keep]
        files, notes = await surely(asyncio.to_thread(_gather, unit, commit, objects, place, keep, folder))
        if code in (137, 143):
            notes.insert(0, f"外から止められました（メモリの上限 {memory:g} GB を超えたときも、こうなります。要る量は needs.memory_gb で伝えられます）")
        return Result(state="failed" if code else "passed", exit_code=code, seconds=seconds, tail=log.tail(), message="。".join(notes), files=["log.txt", *files])
    except (Refused, GitError, OSError) as exc:
        refused = exc if isinstance(exc, Refused) else Refused("work_source", f"作業場所の写しを作れませんでした: {exc}")
        return Result(state="error", seconds=round(time.monotonic() - began, 2) if began else 0, tail=log.tail() or refused.tail, code=refused.code,
                      message=str(refused), files=["log.txt"])
    finally:
        await surely(asyncio.to_thread(_tidy, place, used, log))


def _tidy(place: container.Place | None, used: list[supplies.Made], log: container.Log) -> None:
    log.close()
    if place is not None:
        place.close()
    for made in used:                     # 箱が消えてから、覚えを手放す
        made.let_go()


# ---------------------------------------------------------------- 終わった後の写しから拾う

def _gather(unit: Unit, commit: str, objects: list[Path], place: container.Place, keep: list[str], folder: Path) -> tuple[list[str], list[str]]:
    """差分と、頼まれた物を folder へ。返すのは (folder の中の道, 画面に出す断り)。"""
    files, notes = [], []
    if unit.collect:
        names, note = _collect(unit.collect, place.tree, keep, folder / "collect")
        files += [f"collect/{name}" for name in names]
        notes += [note] if note else []
    if unit.changes:
        try:
            note = _changes(commit, objects, place, keep, folder / "changes.patch")
        except (GitError, OSError) as exc:
            note = f"変更を取り出せませんでした: {exc}"
        files += [] if note else ["changes.patch"]
        notes += [note] if note else []
    return files, notes


def _changes(commit: str, objects: list[Path], place: container.Place, keep: list[str], out: Path) -> str:
    """元のコミットからの差分。tree の .git は箱の中で書き換えられるので使わず、箱から見えない side に作った物で取る。"""
    for n, name in enumerate(keep):       # 支度は差分に数えない（写した物を、読まずにどける）
        with contextlib.suppress(OSError):
            os.rename(place.tree / name, place.side / f"keep{n}")
    git, index = place.side / "git", place.side / "index"

    def run(*args: str, **options) -> None:
        team_bundle._git(git, *args, bare=True, index=index, **options)  # noqa: SLF001

    git.mkdir(mode=0o700)
    container.empty_repo(git, commit, objects, "--bare")
    run("config", "core.bare", "false")
    run("config", "core.worktree", str(place.tree))
    run("add", "--all")
    if keep:
        run("reset", "--quiet", commit, "--", *keep, ok=(0, 1))
    run("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", f"--output={out}", commit)
    if out.stat().st_size > PATCH_MAX:
        out.unlink()
        return f"変更が {PATCH_MAX // 1024 ** 2} MB を超えたので返しません"
    return ""


def _collect(patterns: list[str], tree: Path, keep: list[str], out: Path) -> tuple[list[str], str]:
    """型に合うファイルだけを写す。リンクは、ファイルもフォルダも辿らない。"""
    wanted, names, total = re.compile("|".join(map(_pattern, patterns))), [], 0
    for name in filter(wanted.fullmatch, _walk(tree, set(keep))):
        if not _usable(name):
            continue
        try:
            fd = os.open(tree / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        except OSError:                   # リンク・読めない物
            continue
        with open(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                continue
            total += info.st_size
            if total > COLLECT_MAX or len(names) >= COLLECT_FILES:
                return names, f"集める物が多すぎるので、途中までを返します（上限 {COLLECT_MAX // 1024 ** 2} MB・{COLLECT_FILES} 件）"
            target = out / name
            try:
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                with open(target, "xb") as copy:
                    shutil.copyfileobj(stream, copy, 1024 ** 2)
            except OSError as exc:
                return names, f"集める物を写しきれませんでした（{exc.strerror}）"
        names.append(name)
    return names, ""


def _usable(name: str) -> bool:
    """受け取る側の確かめ（units の道の決まり）を通る名前か。通らない物が 1 つあると、答えの全部が断られる。"""
    try:
        return name.isprintable() and len(name) < 1000 and _inside(name) == name
    except ValueError:
        return False


def _walk(tree: Path, skip: set[str]) -> Iterator[str]:
    """tree の中のファイルの名前（.git と支度を除く。リンクのフォルダへは入らない）。"""
    for base, folders, files in os.walk(tree):
        inside = "" if Path(base) == tree else f"{Path(base).relative_to(tree).as_posix()}/"
        folders[:] = sorted(name for name in folders if name != ".git" and f"{inside}{name}" not in skip)
        yield from (f"{inside}{name}" for name in sorted(files))


def _pattern(glob: str) -> str:
    """`**` は何段でも、`*`・`?` は 1 段の中。フォルダの名前だけなら、その中の全部。"""
    if glob == ".":
        return ".*"
    out = ""
    for part in glob.split("/"):
        out += "(?:[^/]+/)*" if part == "**" else "".join({"*": "[^/]*", "?": "[^/]"}.get(c, re.escape(c)) for c in part) + "/"
    return out.removesuffix("/") + "(?:[^/]+)?" * out.endswith(")*") + "(?:/.*)?"
