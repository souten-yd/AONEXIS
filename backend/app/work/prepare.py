"""支度（node_modules・venv など、試験に要る部品）の覚え。1 回作り、同じ物を使い回す。

- 鍵は、コマンド・場所・key のファイルの中身・この機械（OS・CPU・道具の版）と、元のリポジトリから決まる。リポジトリも入れるのは、支度が key のほかのファイルも
  読めるため（別のプロジェクトや別の借りる側が作った物を、同じ鍵だからと混ぜない）。支度どうしは互いを見ない（1 つを直しても、ほかは作り直さない）。
- 見せ方: 中身を共有した写し（macOS の clone）か、読むだけの元に書き込みを重ねた物（Linux の overlay）。どちらも、仕事が書いても覚えは変わらない。
- 覚え 1 つに錠が 1 つ。作る間は独り占めし、使う間は分け合う。だから、同時に来ても作るのは 1 回で、使っている物は消されない（別のプロセスとの間でも）。
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import json
import os
import platform
import random
import shlex
import shutil
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from app.jsonfile import write_json
from app.platforms import host
from app.security import keystore
from app.work import container
from app.work.container import ROOM, Refused, surely
from app.work.units import Prepare

FORMAT = 1                                # 置き方を変えたら増やす（前の覚えは使わず、古い順に消える）
KEEP_BYTES = 20 * 1024 ** 3
KEEP_SECONDS = 30 * 86400
FREE_MARGIN = 5 * 1024 ** 3               # この機械に残しておく空き
MEMORY_GB = 8
BUILDERS = ("python", "node", "npm", "uv", "gcc", "clang", "cargo", "go", "java")        # 版が変わったら作り直す道具
_failed: dict[str, tuple[float, Refused]] = {}         # 直近の失敗。待っていた仕事が、同じ失敗を 1 つずつ繰り返さない


@dataclass
class Made:
    """使っている覚え。使い終わったら let_go。"""
    folder: Path
    lock: int

    def let_go(self) -> None:
        os.close(self.lock)


def _key(prep: Prepare, tree: Path, scope: list[Path]) -> str:
    tools, _reason = container.examine()
    contents = {}
    for name in prep.key:
        path = tree / name
        if path.is_dir():
            raise Refused("work_prepare", f"支度の key には、フォルダでなくファイルを書いてください: {name}")
        contents[name] = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""
    about = [FORMAT, prep.model_dump(exclude={"key", "timeout"}), contents, host.node_kind, platform.machine(), {name: tools.get(name) for name in BUILDERS}, str(scope[0])]
    return hashlib.sha256(json.dumps(about, sort_keys=True).encode()).hexdigest()


async def ready(prep: Prepare, tree: Path, *, source: Path, commit: str, objects: list[Path], log: container.Log, on_wait: Callable[[], None],
                local_only: bool = False) -> Made:
    """この支度の覚え。無ければ作る（on_wait は、作り始めるか、ほかが作るのを待ち始めるときに呼ぶ）。"""
    key = await surely(asyncio.to_thread(_key, prep, tree, objects))
    folder, began, told = container.root("prepare") / key, time.monotonic(), False
    while True:
        held = container.lock(folder.with_suffix(".lock"), fcntl.LOCK_SH)        # 取れたら、作っている物はいない
        try:
            if held is not None and (folder / "about.json").is_file():
                os.utime(folder / "about.json")
                made, held = Made(folder, held), None
                return made
        finally:
            if held is not None:
                os.close(held)
        if local_only and prep.network != "none":
            raise Refused("work_protected", f"守る資料のプロジェクトなので、部品を取りに行く支度（{prep.command[:80]}）はしません。この機械に前に作った支度も、まだありません")
        failed = _failed.get(key)
        if failed and failed[0] > began:
            raise Refused(failed[1].code, str(failed[1]), failed[1].tail)
        if not told:
            told = True
            on_wait()
        making = container.lock(folder.with_suffix(".lock"))
        if making is not None:
            try:
                if not (folder / "about.json").is_file():
                    await _make(prep, folder, source, commit, objects, log)
                continue                  # 錠を外し、使う側として取り直す
            except Refused as exc:
                _failed[key] = (time.monotonic(), exc)
                raise
            finally:
                os.close(making)
        await asyncio.sleep(random.uniform(0.1, 0.4))


async def _make(prep: Prepare, folder: Path, source: Path, commit: str, objects: list[Path], log: container.Log) -> None:
    place = await surely(asyncio.to_thread(container.Place), container.Place.close)
    began = time.monotonic()
    try:
        await surely(asyncio.to_thread(_make_room))
        await surely(asyncio.to_thread(container.checkout, source, commit, place.tree, objects))
        log.add(f"== 支度: {prep.command}\n".encode())
        code = await container.execute(place, container.Job(shlex.split(prep.command), prep.timeout, cwd=prep.cwd, env=prep.env, memory_gb=MEMORY_GB,
                                                             packages=prep.network == "packages", objects=tuple(objects)), log)
        if code != 0:
            why = f"{prep.timeout} 秒で終わりませんでした" if code is None else f"終了コード {code}"
            raise Refused("work_prepare", f"支度（{prep.command[:80]}）に失敗しました（{why}）", log.tail())
        try:
            await surely(asyncio.to_thread(_store, prep, place, folder, time.monotonic() - began))
        except OSError as exc:
            raise Refused("work_prepare", f"支度を置けませんでした（{exc.strerror}）") from exc
    finally:
        await surely(asyncio.to_thread(place.close))
    await surely(asyncio.to_thread(sweep))


def _inside(tree: Path, name: str) -> Path:
    """作業場所の中の道。途中のリンクで外へ出る物は断る。"""
    path = tree / name
    if path == tree or path.parent.resolve() != path.parent:
        raise Refused("work_prepare", f"支度の keep には、作業場所の中のフォルダかファイルを書いてください（途中のリンクは使えません）: {name}")
    return path


def _store(prep: Prepare, place: container.Place, folder: Path, seconds: float) -> None:
    found = [_inside(place.tree, name) for name in prep.keep]
    for path, name in zip(found, prep.keep, strict=True):
        if path.is_symlink() or not path.exists():
            raise Refused("work_prepare", f"支度は終わりましたが、keep の {name} ができていません")
    part = folder.with_suffix(".part")
    container.remove(part)
    part.mkdir(mode=0o700)
    size = 0
    for n, path in enumerate(found):
        os.rename(path, part / str(n))
        size += _size(part / str(n))
    write_json(part / "about.json", {"command": prep.command, "keep": prep.keep, "at": str(place.tree), "size": size, "seconds": round(seconds, 1)}, indent=None)
    container.remove(folder)
    os.rename(part, folder)


def _size(path: Path) -> int:
    total = path.lstat().st_size
    for base, folders, files in os.walk(path):
        for name in [*folders, *files]:
            total += os.lstat(os.path.join(base, name)).st_size
    return total


def show(made: Made, prep: Prepare, tree: Path) -> tuple[list[tuple[Path, Path]], list[str]]:
    """覚えを tree に見せる。返すのは、箱を起こすときに重ねる物（写せたときは空）と、PATH に足す場所。"""
    about, overlays, path = keystore.read_json(made.folder / "about.json"), [], []
    for n, name in enumerate(prep.keep):
        source, target = made.folder / str(n), _inside(tree, name)
        container.remove(target) if target.is_dir() and not target.is_symlink() else target.unlink(missing_ok=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not source.is_dir():
            shutil.copy2(source, target)
            continue
        venv = (source / "pyvenv.cfg").is_file()
        if not host.clone_tree(source, target):
            overlays.append((source, ROOM / name))
        elif venv:
            _move_venv(target, str(about["at"]), str(tree))
        if venv or (source / ".bin").is_dir():                    # 支度で入れた物を、道を書かずに呼べるようにする
            path.append(str(ROOM / name / ("bin" if venv else ".bin")))
    return overlays, path


def _move_venv(venv: Path, old: str, new: str) -> None:
    """venv の中に書かれた作業場所の道を直す（箱の中で名前を変えて見せられる OS では、同じ道に見えるので要らない）。"""
    for path in [venv / "pyvenv.cfg", *venv.glob("bin/*"), *venv.glob("lib/python*/site-packages/*.pth"), *venv.glob("lib/python*/site-packages/__editable__*")]:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size < 1024 ** 2 and old.encode() in (data := path.read_bytes()):
            path.write_bytes(data.replace(old.encode(), new.encode()))


# ---------------------------------------------------------------- 片付け

def _rows() -> list[tuple[float, int, Path]]:
    """(最後に使った時刻, 大きさ, 場所)。古い順。"""
    rows = []
    for about in container.root("prepare").glob("*/about.json"):
        if not about.parent.suffix:       # 作りかけ（.part）は数えない
            rows.append((about.stat().st_mtime, int(keystore.read_json(about).get("size") or 0), about.parent))
    return sorted(rows, key=lambda row: row[0])


def _drop(folder: Path) -> bool:
    held = container.lock(folder.with_suffix(".lock"))
    if held is None:                      # 使っている・作っている
        return False
    try:
        container.remove(folder)
        container.remove(folder.with_suffix(".part"))
    finally:
        os.close(held)
    return True


def _make_room() -> None:
    """空きが少なければ、使っていない覚えを古い順に消す。"""
    for _at, _bytes, folder in _rows():
        if shutil.disk_usage(folder).free > FREE_MARGIN:
            return
        _drop(folder)
    if shutil.disk_usage(container.root("prepare")).free < FREE_MARGIN:
        raise Refused("work_prepare", "この機械の空き容量が足りないので、支度を作れません")


def sweep() -> None:
    """30 日使っていない物と、合計が 20 GB を超えた分を、内蔵と外付けのそれぞれで、古い順に消す。"""
    for on in {None, container.drive(False)}:
        with container.placed(on):
            _sweep()


def _sweep() -> None:
    rows = _rows()
    total = sum(size for _at, size, _folder in rows)
    for at, size, folder in rows:
        if (at < time.time() - KEEP_SECONDS or total > KEEP_BYTES) and _drop(folder):
            total -= size
    for part in container.root("prepare").glob("*.part"):         # 作っている途中で落ちた残り
        if not part.with_suffix("").is_dir():
            _drop(part.with_suffix(""))
