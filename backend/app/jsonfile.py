"""JSON を壊さずに書く共通の関数（重複の整理・2026-12-01）。

一時ファイルを最初から決めた権限（既定 0600）で O_EXCL・O_NOFOLLOW で作り、fsync してから置き換える。
途中で止まっても半端なファイルを残さず、書いている間も他の利用者に読める瞬間を作らない。
読んで書き換える間を、ほかのプロセスとも重ねないための錠（locked）もここに置く。
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path

logger = logging.getLogger(__name__)

LOCK_WAIT_S = 1.0              # 錠を待つ上限。持つのは読んで置き直す間（数ミリ秒）だけなので、これを越えるのは、持ったまま固まったプロセスがいる時


def write_json(path: Path, value: object, *, mode: int = 0o600, indent: int | None = 2,
               make_parents: bool = False) -> None:
    """value を path へ原子的に書く。indent=None のときは詰めて書く。"""
    path = Path(path)
    if make_parents:
        path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            if indent is None:
                json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            else:
                json.dump(value, stream, ensure_ascii=False, indent=indent)
                stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@contextlib.contextmanager
def locked(path: Path) -> Iterator[None]:
    """path を読んで書き換える間、ほかのプロセスを待たせる（錠は隣の「名前.lock」。中身の方は置き換わるので、錠に使えない）。同じスレッドで重ねて取らない。
    錠を持つプロセスが落ちれば、OS が外す。上限まで待っても空かない・錠を作れない時は、記録を残して錠なしで進む（固まった 1 つのために、全部の書き込みを止めない）。"""
    path = Path(path)
    lock = path.with_name(f"{path.name}.lock")
    try:
        lock.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    except OSError as exc:
        logger.warning("錠を作れないので、錠なしで書きます file=%s reason=%s", lock.name, exc.__class__.__name__)
        yield
        return
    try:
        deadline = time.monotonic() + LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    logger.warning("ほかのプロセスが錠を持ったままなので、錠なしで書きます file=%s", lock.name)
                    break
                time.sleep(0.002)
        yield
    finally:
        os.close(descriptor)           # 閉じると、錠も外れる
