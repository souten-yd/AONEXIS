"""目的: 本体が使っている SQLite の錠を、同じプロセスの別の部品（バックアップ・控え）が、ファイルを直に開いて閉じるだけで外さないこと。
評価: このプロセスで取引を始めた（または WAL の DB を開いた）まま、判定・写しの一覧・控えの受け取りを流し、その後に別のプロセスが割り込めない事を見る。
      比べるため、普通に開いて閉じると本当に割り込める事も見る（この試験が錠を見分けられる証拠）。判定は、DB・DB でない物・空・消えた物で正しい。
      本体が開く DB は全部、一覧で「DB」か「写さない物」に決まっている。
対象: file:backend/app/sqlite_look.py, file:backend/app/database/backup.py, file:backend/app/standby/incoming.py, file:backend/app/standby/manifest.py
根拠: 2027-01-01 の別の組の評価の続き。バックアップは中身の先頭 16 バイトを見るために、控えの受け取りは手元の塊を使うために、動いている DB を直に開いていた。
      https://www.sqlite.org/howtocorrupt.html の 2.2。同じ観点の試験は無い（test_sqlite_snapshot は写しの一貫性、test_sqlite_sync は同期の設定）。
"""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from app import sqlite_look
from app.database import backup
from app.knowledge.backup import snapshot_sqlite
from app.standby import incoming, manifest
from app.standby.snapshot import BLOCK, Item, blocks_of

# SQLite が、使っている間ずっと本体のファイルに持つ「共有」の錠の場所（sqlite の os_unix.c の SHARED_FIRST と SHARED_SIZE）
PROBE = """
import fcntl, sys
with open(sys.argv[1], "r+b") as stream:
    try:
        fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB, 510, 0x40000002)
        print("取れた")
    except OSError:
        print("断られた")
"""
INTRUDER = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0, isolation_level=None)
try:
    print(db.execute(sys.argv[2]).fetchone())
except sqlite3.OperationalError as exc:
    print("断られた", exc)
"""


def _other_process(code: str, *args: str) -> str:
    return subprocess.run([sys.executable, "-I", "-c", code, *args], capture_output=True, text=True, timeout=30, check=True).stdout


@pytest.fixture(params=["取引の途中", "WAL で開いている"])
def held(request, tmp_path, monkeypatch):
    """この本体が使っている DB。割り込めるかを返す関数つき。"""
    data = tmp_path / "data"
    (data / "feature-data").mkdir(parents=True)
    for module in (backup, manifest, incoming):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    monkeypatch.setattr(manifest, "main_db", lambda: data / "control-deck.db")
    wal = request.param != "取引の途中"

    def hold(path: Path):
        connection = sqlite3.connect(path, isolation_level=None)
        connection.execute(f"PRAGMA journal_mode={'WAL' if wal else 'DELETE'}")
        connection.execute("CREATE TABLE t (body BLOB)")
        connection.execute("BEGIN")
        connection.executemany("INSERT INTO t VALUES (?)", [(os.urandom(4000),) for _ in range(800)])
        connection.execute("COMMIT")
        if not wal:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("INSERT INTO t VALUES ('kakikake')")
        request.addfinalizer(connection.close)
        def can_intrude() -> bool:
            if not wal:
                return "断られた" not in _other_process(INTRUDER, str(path), "INSERT INTO t VALUES ('warikomi')")
            return "断られた" not in _other_process(PROBE, str(path))       # 「ほかに使っている者がいる」の印。外れると、WAL をやめる・消すのを止められない

        return can_intrude

    hold.data = data
    return hold


def test_a_plain_open_and_close_really_drops_the_lock(held):
    path = held.data / "control-deck.db"
    can_intrude = held(path)
    assert not can_intrude()
    with path.open("rb") as stream:
        stream.read(16)
    assert can_intrude()


def test_listing_what_to_back_up_keeps_the_lock(held):
    path = held.data / "feature-data" / "library.db"
    can_intrude = held(path)
    found = {name: kind for name, _file, kind in backup.sources([])}
    assert found["feature-data/library.db"] == "db"
    assert sqlite_look.is_sqlite(path) and not can_intrude()


def test_receiving_a_copy_uses_the_blocks_of_the_live_database_and_keeps_the_lock(held):
    path = held.data / "control-deck.db"
    can_intrude = held(path)
    other = held.data.parent / "sent.db"
    snapshot_sqlite(path, other)
    copy = incoming.Incoming({"id": "a" * 32}, [Item("control-deck.db", other.stat().st_size, 0o600, 0, blocks_of(other))])
    copy.run(copy.plan)
    assert copy.state == "receiving" and other.stat().st_size > 3 * BLOCK, copy.error
    assert len(copy.missing(10)) <= 1                                                  # 手元の塊で足りた（写すたびに変わる数字が先頭の塊にある）
    assert not can_intrude() and not list(copy.root.glob("live*"))


def test_only_databases_are_taken_for_databases(tmp_path):
    with closing(sqlite3.connect(tmp_path / "a.db")) as db:
        db.execute("CREATE TABLE t (x)")
        db.commit()
    (tmp_path / "empty").write_bytes(b"")
    (tmp_path / "page").write_bytes(b"x" * 4096)
    (tmp_path / "text").write_bytes(b"SQLite format 3\x00 ni nita bun")
    assert sqlite_look.is_sqlite(tmp_path / "a.db")
    assert not any(sqlite_look.is_sqlite(tmp_path / name) for name in ("empty", "page", "text", "nai"))
    assert sorted(path.name for path in tmp_path.iterdir()) == ["a.db", "empty", "page", "text"]      # 横に何も作らない


def test_every_database_this_program_opens_is_decided_by_the_list(client):
    """本体が開く DB が、一覧で「ただのファイル」になっていると、写しのときに直に開かれる。"""
    from app.board import outbox
    from app.config import data_dir
    from app.diagnostics import loadstore
    from app.knowledge import noesis_replica, search_index, storage, store
    from app.memory import store as memory
    from app.news import db as news
    from app.web_collector import site_policy

    used = [data_dir() / manifest.MAIN_DB, news.path(), memory.db_path(), outbox.path(), site_policy.db_path(), loadstore.path(), search_index._path(),
            storage.graphs_dir() / "x.sqlite3", noesis_replica._dir("general") / "replica.sqlite3", *(store.shard_path(shard) for shard in storage.SHARDS)]
    for path in used:
        rule = manifest.classify(path.relative_to(data_dir()).as_posix())
        assert rule is not None and (rule.kind == "db" or rule.kind == "own" and rule.path not in backup.BACKUP_OWN), path
