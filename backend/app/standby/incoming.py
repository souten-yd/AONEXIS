"""写しを受ける側。data/standby/incoming で組み立て、全部の SHA-256 と quick_check が合ってから copies/<時刻> へ移す（これが「使える写し」）。

- 目録を受け取ったら、手元にある塊を先に使う: 途中まで受けた物・前の写し・この機械の今のデータ（同じ道の同じ位置）。足りない塊だけを頼む。
- 前の写しと中身が同じファイルは、写し直さず同じ実体を指す（ハードリンク）。だから使える写しの中身は、書き換えない。
- 途中で落ちても、次に始めたときに残っている塊を SHA-256 で見分けて続ける。残すのは 2 世代。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import unicodedata
from collections.abc import AsyncIterator, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

from app.addons.lending import LendError as StandbyError
from app.config import data_dir
from app.jsonfile import write_json
from app.security import keystore
from app.standby import manifest, role
from app.standby.snapshot import BLOCK, MAX_FILES, Item, digest, need_free, unpack

logger = logging.getLogger("control_deck.standby")

GENERATIONS = 2
LINE_LIMIT = 64 * 1024 ** 2                # 1 つのファイルの行。1 TB の DB でも収まる
MANIFEST_LIMIT = 1024 ** 3                 # 目録の全体
_WORK = threading.Lock()                   # incoming のフォルダを触るのは 1 度に 1 つ


def _manifest() -> Path:
    return role.root() / "manifest.part"


def add_manifest(offset: int, data: bytes) -> int:
    """分けて届く目録を、つなげて置く（代理は長さの分からない本文と大きい本文を通さない）。同じ所をもう一度送られたら、そこから書き直す。"""
    with os.fdopen(os.open(_manifest(), os.O_RDWR | os.O_CREAT, 0o600), "r+b") as part:
        if offset > part.seek(0, os.SEEK_END):
            raise StandbyError(409, "manifest_gap", "目録の途中が届いていません")
        if offset + len(data) > MANIFEST_LIMIT:
            raise StandbyError(413, "manifest_too_large", "目録が大きすぎます")
        part.truncate(offset)
        part.seek(offset)
        part.write(data)
        return part.tell()


async def stored_manifest() -> tuple[dict[str, Any], list[Item]]:
    """add_manifest で置いた目録を読む。"""
    async def chunks() -> AsyncIterator[bytes]:
        try:
            with _manifest().open("rb") as part:
                while chunk := await asyncio.to_thread(part.read, BLOCK):
                    yield chunk
        except FileNotFoundError:
            return

    return await read_manifest(chunks())


async def read_manifest(stream: AsyncIterator[bytes]) -> tuple[dict[str, Any], list[Item]]:
    """目録を 1 行ずつ読む（まとめてメモリに入れない）。置いてよい道だけを受ける。"""
    head: dict[str, Any] | None = None
    items: list[Item] = []
    paths: set[str] = set()
    rest = b""
    async for chunk in stream:
        *lines, rest = (rest + chunk).split(b"\n")
        if len(rest) > LINE_LIMIT:
            raise StandbyError(422, "invalid_manifest", "目録の 1 行が長すぎます")
        for line in lines:
            try:
                if head is None:
                    head = dict(json.loads(line))
                    continue
                item = Item.read(line)
            except (ValueError, TypeError) as exc:
                raise StandbyError(422, "invalid_manifest", "目録の形が違います") from exc
            if item.path in paths or not manifest.safe(item.path) or len(items) >= MAX_FILES or not head.get("projects", True) and manifest.of_projects(item.path):
                raise StandbyError(422, "invalid_manifest", "目録に、写す物の一覧に無い道があります")
            paths.add(item.path)
            items.append(item)
    if head is None or rest or head.get("files") != len(items):
        raise StandbyError(422, "invalid_manifest", "目録が途中で切れています")
    return head, items


class Copy:
    """使える写し 1 世代。"""

    def __init__(self, folder: Path) -> None:
        self.folder, self.id = folder, folder.name
        self.head = keystore.read_json(folder / "copy.json")

    def items(self) -> Iterator[Item]:
        with (self.folder / "items").open("rb") as stream:
            yield from map(Item.read, stream)

    def file(self, path: str) -> Path:
        return self.folder / "files" / path

    def view(self) -> dict[str, Any]:
        return {"id": self.id, **{key: self.head.get(key) for key in ("made_at", "received_at", "bytes", "files", "name", "version", "schema", "epoch", "unknown", "skipped", "projects")}}


def copies() -> list[Copy]:
    """使える写し。新しい順。"""
    found = [Copy(folder) for folder in (data_dir() / "standby" / "copies").glob("*") if (folder / "copy.json").is_file()]
    return sorted(found, key=lambda copy: copy.head.get("received_at") or 0, reverse=True)


def _same_name_folds() -> bool:
    """大文字と小文字を区別しないディスクか（Mac）。Linux の Project Lab には、大文字小文字だけが違う名前の組があり得る。"""
    probe = role.root("incoming")
    return (probe.parent / probe.name.upper()).exists()


class Incoming:
    def __init__(self, head: dict[str, Any], items: list[Item]) -> None:
        self.id, self.head, self.items = str(head["id"]), head, items
        self.state, self.error = "preparing", ""
        self.received = 0                                      # 相手から届いた中身の量
        self.left = 0
        self.copy: Copy | None = None
        self.root = data_dir() / "standby" / "incoming"
        self._wanted: dict[bytes, list[tuple[int, int]]] = {}  # 足りない塊 → 書く所
        self._linked: set[int] = set()
        self._stopped = False

    def stop(self) -> None:
        self._stopped = True

    def _step(self) -> None:
        if self._stopped:
            raise StandbyError(409, "copy_canceled", "写しを中断しました")

    def run(self, work: Any) -> None:
        """時間のかかる仕事（plan・check）を、失敗の理由を残して行う。"""
        try:
            with _WORK:
                work()
        except StandbyError as exc:
            self.state, self.error = "failed", str(exc)
        except Exception as exc:  # noqa: BLE001 - 何が起きても「失敗」で終える（待っている相手へ理由を返す）
            logger.exception("写しを受け取れません")
            self.state, self.error = "failed", f"写しを置けません（{type(exc).__name__}）"

    # ---- 1. 手元にある物を使い、足りない塊を数える
    def plan(self) -> None:
        role.root("incoming", "files")
        newest = next(iter(copies()), None)
        before = {item.path: item for item in newest.items()} if newest else {}
        if _same_name_folds():
            self._drop_twins()
        fresh = []
        for number, item in enumerate(self.items):
            self._step()
            old = before.get(item.path)
            target = self.root / "files" / item.path
            (target if item.path.endswith("/") else target.parent).mkdir(parents=True, exist_ok=True, mode=0o700)
            if item.path.endswith("/"):
                self._linked.add(number)
            elif newest and old and (old.size, old.blocks, old.mode) == (item.size, item.blocks, item.mode):
                target.unlink(missing_ok=True)
                os.link(newest.file(item.path), target)
                self._linked.add(number)
            else:
                fresh.append((number, item, target, newest.file(item.path) if newest and old else None))
        need_free(self.root, sum(item.size for _, item, _, _ in fresh) - sum(target.stat().st_size for _, _, target, _ in fresh if target.exists()))
        for number, item, target, old_file in fresh:
            self._step()
            live = self._live(item.path, old_file)
            self._fill(number, item, target, [path for path in (old_file, live) if path is not None])
        self._live_db.unlink(missing_ok=True)
        self._sweep({item.path for item in self.items})
        self.state = "receiving"

    @property
    def _live_db(self) -> Path:
        return self.root / "live.db"

    def _live(self, path: str, old_file: Path | None) -> Path | None:
        """この機械の今のデータの中で、塊を探すファイル。DB は動いているので、直に開かない（閉じたときに本体の錠が外れる。app/sqlite_look.py）。
        前の写しがあればそれで足り、無いときだけ一貫した写しを作って読む。"""
        found = manifest.place(path)
        if manifest.classify(path).kind != "db":               # type: ignore[union-attr] - 目録を読むときに確かめた
            return found
        if old_file is not None or not found.is_file():
            return None
        from app.knowledge.backup import snapshot_sqlite

        self._live_db.unlink(missing_ok=True)
        need_free(self.root, found.stat().st_size)
        try:
            snapshot_sqlite(found, self._live_db, check=False)      # 塊は 1 つずつ SHA-256 で確かめる
        except (sqlite3.Error, OSError) as exc:                # 写せなければ、全部を送ってもらう
            logger.warning("この機械の DB の塊を使えません（%s）: %s", path, exc)
            return None
        return self._live_db

    def _drop_twins(self) -> None:
        seen: set[str] = set()
        kept = []
        for item in self.items:
            name = unicodedata.normalize("NFC", item.path).casefold()
            if name not in seen:
                seen.add(name)
                kept.append(item)
        self.head["skipped"] = int(self.head.get("skipped") or 0) + len(self.items) - len(kept)
        self.items = kept

    def _fill(self, number: int, item: Item, target: Path, sources: list[Path]) -> None:
        if target.exists() and target.stat().st_nlink > 1:     # 前の写しと同じ実体。書き換えずに作り直す
            target.unlink()
        half = target.exists()
        opened = [path.open("rb") for path in sources if path.is_file()]
        try:
            with open(os.open(target, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b") as out:
                for index, block in enumerate(item.hashes()):
                    self._step()
                    at, size = index * BLOCK, min(BLOCK, item.size - index * BLOCK)
                    if half and digest(os.pread(out.fileno(), size, at)) == block:
                        continue
                    for source in opened:
                        data = os.pread(source.fileno(), size, at)
                        if digest(data) == block:
                            os.pwrite(out.fileno(), data, at)
                            break
                    else:
                        if block not in self._wanted:
                            self.left += size
                        self._wanted.setdefault(block, []).append((number, index))
                out.truncate(item.size)
        finally:
            for source in opened:
                source.close()

    def _sweep(self, paths: set[str]) -> None:
        files = self.root / "files"
        for folder, _, names in os.walk(files):
            for name in names:
                if (path := Path(folder, name)).relative_to(files).as_posix() not in paths:
                    path.unlink()

    # ---- 2. 足りない塊を受け取る
    def missing(self, limit: int) -> list[bytes]:
        with _WORK:
            return [block for block, _ in zip(self._wanted, range(limit), strict=False)]

    def put(self, data: bytes) -> int:
        """届いた塊を書く。残りの量を返す。もう持っている塊（送り直し）は捨てる。"""
        with _WORK:
            if self.state != "receiving":
                raise StandbyError(409, "copy_state", "いまは写しの中身を受け取れません")
            self._step()
            for block, body in unpack(data):
                places = self._wanted.get(block)
                if places is None:
                    continue
                for number, index in places:
                    with (self.root / "files" / self.items[number].path).open("r+b") as out:
                        os.pwrite(out.fileno(), body, index * BLOCK)
                del self._wanted[block]
                self.received += len(body)
                self.left -= len(body)
            return self.left

    # ---- 3. 確かめて、使える写しにする
    def check(self) -> None:
        files = self.root / "files"
        for number, item in enumerate(self.items):
            self._step()
            if number in self._linked:
                continue
            path = files / item.path
            verify(path, item)
            if manifest.classify(item.path).kind == "db":      # type: ignore[union-attr] - 目録を読むときに確かめた
                check_db(path)
            os.chmod(path, item.mode)
            os.utime(path, (item.mtime, item.mtime))
        with (self.root / "items").open("wb") as stream:
            stream.writelines(item.line().encode() + b"\n" for item in self.items)
        write_json(self.root / "copy.json", {**self.head, "received_at": time.time()}, indent=None)
        os.sync()
        name = f"{time.strftime('%Y%m%d-%H%M%S')}-{self.id[:8]}"
        os.rename(self.root, role.root("copies") / name)
        for old in copies()[GENERATIONS:]:
            shutil.rmtree(old.folder, ignore_errors=True)
        self.copy, self.state = Copy(role.root("copies") / name), "ready"
        logger.info("写しを受け取りました files=%d bytes=%d received=%d", len(self.items), self.head.get("bytes") or 0, self.received)

    async def settled(self, wait: float) -> None:
        """時間のかかる仕事が終わるか、wait 秒たつまで待つ。"""
        until = time.monotonic() + wait
        while self.state in ("preparing", "checking") and time.monotonic() < until:
            await asyncio.sleep(0.1)

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "state": self.state, "error": self.error, "left": self.left, "received": self.received, "files": len(self.items)}


def verify(path: Path, item: Item) -> None:
    with path.open("rb") as stream:
        ok = all(digest(stream.read(BLOCK)) == block for block in item.hashes()) and not stream.read(1)
    if not ok:
        path.unlink()                                          # 次に始めたとき、この 1 つだけを受け直す
        raise StandbyError(409, "copy_broken", f"写しの中身が合いません（{item.path.rsplit('/', 1)[-1]}）。もう一度写してください")


def check_db(path: Path) -> None:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as db:
        answer = db.execute("PRAGMA quick_check(1)").fetchone()[0]
    if answer != "ok":
        raise StandbyError(409, "copy_broken", f"写しの DB が壊れています（{path.name}）。元の機械の診断を確かめてください")


# ---- いま受けている写し（1 台に 1 つ）
_current: Incoming | None = None


def current(copy_id: str) -> Incoming:
    if _current is None or _current.id != copy_id:
        raise StandbyError(404, "copy_unknown", "この写しは知りません。始めから頼んでください")
    return _current


def busy() -> bool:
    return _current is not None and _current.state in ("preparing", "receiving", "checking")


def receiving() -> dict[str, Any] | None:
    return _current.view() if _current is not None and busy() else None


def begin(head: dict[str, Any], items: list[Item]) -> Incoming:
    """受け取りを始める。同じ写しをもう受けていれば、それを返す（返事だけが失われたとき）。"""
    global _current
    if _current is not None and _current.id == str(head["id"]) and _current.state != "failed":
        return _current
    if _current is not None:
        _current.stop()
    _current = made = Incoming(head, items)
    asyncio.get_running_loop().run_in_executor(None, made.run, made.plan)
    return made


def forget() -> None:
    """受け取った写しと、途中の物を全部消す。"""
    global _current
    if _current is not None:
        _current.stop()
        _current = None
    with _WORK:
        for name in ("incoming", "copies"):
            shutil.rmtree(data_dir() / "standby" / name, ignore_errors=True)


def finish(copy_id: str) -> Incoming:
    made = current(copy_id)
    if made.state == "receiving":
        if made.left:
            raise StandbyError(409, "copy_incomplete", "まだ届いていない中身があります")
        made.state = "checking"
        asyncio.get_running_loop().run_in_executor(None, made.run, made.check)
    return made


def reset_for_tests() -> None:
    global _current
    _current = None
