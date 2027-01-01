"""写しを作る側。SQLite は一貫した写しを作ってから、ほかのファイルは今ある物から、1 MiB ずつの SHA-256 を並べた目録にする。

- 中身は溜めない。目録（道・大きさ・塊の SHA-256）だけを持ち、頼まれた塊をその場で読む。読んだ物が目録と違えば Changed（作り直す）。
- 前に見た大きさ・時刻と同じファイルは、読み直さず前の SHA-256 を使う（data/standby/hashes.json）。変わっていない DB は写しも作らない（書き込みを減らす）。
- 目録の形は 1 行 1 件の JSON: 先頭が頭書き、続きが [道, 大きさ, 権限, 時刻, 塊の SHA-256 をつないだ hex]。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.addons.lending import LendError as StandbyError
from app.config import data_dir
from app.jsonfile import write_json
from app.security import keystore
from app.standby import manifest, role

BLOCK = 1024 * 1024
PACK = 4 * BLOCK                       # 1 回に送る中身の上限（代理は本文をメモリに溜める）
HEAD = 36                              # 1 塊ごとの頭（SHA-256 32 バイト + 長さ 4 バイト）
MAX_FILES = 500_000
FREE_MARGIN = 1024 ** 3                # この機械に残しておく空き


class Changed(Exception):
    """目録を作った後で、元のファイルが変わった。"""


@dataclass(slots=True)
class Item:
    path: str
    size: int
    mode: int
    mtime: int
    blocks: bytes                      # 32 バイトずつ

    def hashes(self) -> Iterator[bytes]:
        return (self.blocks[i:i + 32] for i in range(0, len(self.blocks), 32))

    def line(self) -> str:
        return json.dumps([self.path, self.size, self.mode, self.mtime, self.blocks.hex()], ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def read(cls, line: str | bytes) -> "Item":
        path, size, mode, mtime, blocks = json.loads(line)
        item = cls(str(path), int(size), int(mode), int(mtime), bytes.fromhex(blocks))
        if item.size < 0 or len(item.blocks) != 32 * -(-item.size // BLOCK):
            raise ValueError("塊の数が大きさと合いません")
        return item


def digest(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


def need_free(folder: Path, size: int) -> None:
    free = shutil.disk_usage(folder).free
    if free < size + FREE_MARGIN:
        raise StandbyError(507, "disk_full", f"空き容量が足りません（要る量 {(size + FREE_MARGIN) / 1e9:.1f} GB・空き {free / 1e9:.1f} GB）")


def blocks_of(path: Path) -> bytes:
    result = bytearray()
    with path.open("rb") as stream:
        while data := stream.read(BLOCK):
            result += digest(data)
    return bytes(result)


def _signature(path: Path) -> list[int]:
    """中身が変わったかを、読まずに見分ける値。SQLite は、本体へ戻す前の書き込み（-wal）も見る（空の -wal は、読むために開いただけでも出来る）。"""
    result: list[int] = []
    for name in (path, Path(f"{path}-wal")):
        try:
            info = name.stat()
        except OSError:
            continue
        if info.st_size:
            result += [info.st_ino, info.st_size, info.st_mtime_ns]
    return result


class Snapshot:
    """1 回分の写しの元。使い終わったら close。"""

    def __init__(self, *, projects: bool = True) -> None:
        self.id = uuid.uuid4().hex
        self.projects = projects                           # プロジェクトも入れるか
        self.made_at = time.time()
        self.items: list[Item] = []
        self.skipped: list[str] = []                       # 名前が道に使えず、写せない物
        self.unstable: set[str] = set()                    # 書き換え続けられている物。次は手元へ写してから目録にする
        self._where: dict[bytes, tuple[int, int]] = {}     # 塊 → (何番目のファイル, 何番目の塊)
        self._files: list[Path] = []                       # 読む場所
        self._late: dict[int, Path] = {}                   # まだ写しを作っていない DB（変わっていないので、頼まれるまで作らない）
        self._out: Path | None = None
        self._lock = threading.Lock()
        self._built = False

    def __enter__(self) -> "Snapshot":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._out is not None:
            shutil.rmtree(self._out, ignore_errors=True)
            self._out = None

    def _aside(self, number: int) -> Path:
        assert self._out is not None
        return self._out / str(number)

    def build(self) -> "Snapshot":
        """目録を作る。前の目録があれば捨てて作り直す。"""
        if reason := manifest.problem():
            raise StandbyError(409, "cannot_copy", reason)
        self.close()
        if self._built:                                    # 作り直すたびに変える。同じ番号だと、受ける側は前の目録の続きだと思い、無くなった塊を頼む
            self.id = uuid.uuid4().hex                     # 初めての目録は、作った時の番号のまま（作り始める前に番号を答えた相手が、その番号で取りに来る）
        self._built = True
        self.made_at = time.time()
        self.items, self.skipped, self._files, self._where, self._late = [], [], [], {}, {}
        self._out = role.root("out", uuid.uuid4().hex)
        known = keystore.read_json(_seen_path()).get("files") or {}
        seen: dict[str, Any] = {}
        for path, file, kind in manifest.sources(self.skipped, projects=self.projects):
            if len(self.items) >= MAX_FILES:
                raise StandbyError(409, "too_many_files", f"写すファイルが多すぎます（{MAX_FILES:,} 件まで）")
            number = len(self.items)
            try:
                info, signature = file.stat(), _signature(file)
                held = known.get(path)
                if path.endswith("/"):
                    blocks, size = b"", 0
                elif held and held[0] == signature and path not in self.unstable:
                    blocks, size = bytes.fromhex(held[1]), int(held[2])
                    if kind == "db":
                        self._late[number] = file
                else:
                    if kind == "db":
                        file = self._copy_db(file, number)
                    elif path in self.unstable:
                        need_free(self._out, info.st_size)
                        shutil.copyfile(file, self._aside(number))
                        file = self._aside(number)
                    blocks, size = blocks_of(file), file.stat().st_size
            except FileNotFoundError:                      # 並べている間に消えた
                self._late.pop(number, None)
                continue
            if len(blocks) != 32 * -(-size // BLOCK):      # 読んでいる間に伸び縮みした
                self.unstable.add(path)
                raise Changed(path)
            mode = info.st_mode & 0o755 if path.startswith(manifest.PROJECTS) else 0o600 | info.st_mode & 0o100
            self.items.append(Item(path, size, mode, int(info.st_mtime), blocks))
            self._files.append(file)
            for index, block in enumerate(self.items[-1].hashes()):
                self._where.setdefault(block, (number, index))
            if path not in self.unstable and size:
                seen[path] = [signature, blocks.hex(), size]
        write_json(_seen_path(), {"files": seen}, indent=None)
        return self

    def _copy_db(self, file: Path, number: int) -> Path:
        from app.knowledge.backup import snapshot_sqlite

        need_free(role.root("out"), file.stat().st_size)
        snapshot_sqlite(file, self._aside(number), check=False)      # 中身の確かめは受ける側がする
        os.chmod(self._aside(number), 0o600)
        return self._aside(number)

    @property
    def bytes(self) -> int:
        return sum(item.size for item in self.items)

    def head(self) -> dict[str, Any]:
        from app.standby import facts

        return {**facts(), "id": self.id, "projects": self.projects, "projects_at": role.load()["projects_at"], "made_at": self.made_at, "files": len(self.items), "bytes": self.bytes, "unknown": manifest.unknown()[:20], "skipped": len(self.skipped)}

    def lines(self) -> Iterator[bytes]:
        yield json.dumps(self.head(), ensure_ascii=False).encode() + b"\n"
        for item in self.items:
            yield item.line().encode() + b"\n"

    def read(self, block: bytes) -> bytes:
        """塊 1 つ。目録と違っていたら Changed。"""
        try:
            number, index = self._where[block]
        except KeyError:
            raise StandbyError(404, "block_unknown", "目録に無い塊を頼まれました") from None
        path = self.items[number].path
        with self._lock:
            if (original := self._late.pop(number, None)) is not None:
                self._files[number] = self._copy_db(original, number)
        try:
            with self._files[number].open("rb") as stream:
                stream.seek(index * BLOCK)
                data = stream.read(BLOCK)
        except FileNotFoundError:
            raise Changed(path) from None
        if digest(data) != block:
            if manifest.classify(path).kind != "db":       # type: ignore[union-attr] - 目録に載せた物は一覧にある
                self.unstable.add(path)
            self._forget(path)
            raise Changed(path)
        return data

    def _forget(self, path: str) -> None:
        seen = keystore.read_json(_seen_path()).get("files") or {}
        if seen.pop(path, None) is not None:
            write_json(_seen_path(), {"files": seen}, indent=None)

    def size_of(self, block: bytes) -> int:
        number, index = self._where[block]
        return min(BLOCK, self.items[number].size - index * BLOCK)

    def pack(self, wanted: Iterable[bytes]) -> bytes:
        """頼まれた塊を、[SHA-256 32 バイト・長さ 4 バイト・中身] の並びにする。"""
        result = bytearray()
        for block in wanted:
            data = self.read(block)
            result += block + len(data).to_bytes(4, "big") + data
        return bytes(result)

    def groups(self, wanted: Iterable[bytes]) -> Iterator[list[bytes]]:
        """1 回に送る分ずつに分ける。"""
        group: list[bytes] = []
        size = 0
        for block in wanted:
            more = self.size_of(block) + HEAD
            if group and size + more > PACK + 4 * HEAD:
                yield group
                group, size = [], 0
            group.append(block)
            size += more
        if group:
            yield group


def unpack(data: bytes) -> Iterator[tuple[bytes, bytes]]:
    """pack の逆。SHA-256 が合わない物は断る。"""
    view, at = memoryview(data), 0
    while at < len(view):
        block, size = bytes(view[at:at + 32]), int.from_bytes(view[at + 32:at + HEAD], "big")
        body = bytes(view[at + HEAD:at + HEAD + size])
        if len(block) != 32 or len(body) != size or digest(body) != block:
            raise StandbyError(422, "block_broken", "届いた中身が壊れています")
        yield block, body
        at += HEAD + size


def _seen_path() -> Path:
    return role.root() / "hashes.json"


def sweep() -> None:
    """前の起動で使いかけのまま残った写しの元を消す。"""
    shutil.rmtree(data_dir() / "standby" / "out", ignore_errors=True)
