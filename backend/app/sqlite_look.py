"""動いているかもしれない SQLite のファイルを、錠を壊さずに見分ける。

POSIX のファイルの錠は「プロセスとファイル」に付く。同じプロセスのどこかで、その DB のファイルを普通に開いて閉じると、読んだだけでも、
そのプロセスの SQLite の接続が持つ錠が全部外れる。外れた後は、別のプロセスが割り込んで書けるので、DB が壊れうる
（https://www.sqlite.org/howtocorrupt.html の 2.2）。だから、この本体の中では、次の 2 つを守る。

- data の下の DB（本体・-wal・-shm）を open・copy・hash で直に読まない。中身が要るときは一貫した写し（knowledge/backup.py の snapshot_sqlite）を作り、それを読む。
- DB かどうかは、まず一覧（standby/manifest.py の kind）で決める。一覧で決まらない物だけを is_sqlite で見る。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

PAGE = 512          # SQLite のいちばん小さいページ。DB の大きさは、必ずこの倍数になる


def is_sqlite(path: Path) -> bool:
    """SQLite の DB か。SQLite 自身に開かせる（同じ DB をこのプロセスが使っていれば、閉じるのを錠が外れる時まで待ってくれる）。
    immutable を付けるので、錠を取らず、横に -wal・-shm も作らない。読めないだけの物（権限・途中の書き込み）は、DB とみなす。"""
    try:
        size = path.stat().st_size
    except OSError:
        return False
    if size == 0 or size % PAGE:                              # ほとんどのファイルは、開かずに決まる
        return False
    try:
        connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro&immutable=1", uri=True)
    except (sqlite3.Error, OSError):
        return path.is_file()
    try:
        connection.execute("PRAGMA schema_version").fetchone()
        return True
    except sqlite3.Error as exc:
        return getattr(exc, "sqlite_errorcode", None) != sqlite3.SQLITE_NOTADB and path.is_file()
    finally:
        connection.close()
