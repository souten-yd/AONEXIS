"""動いている SQLite の写し（knowledge/backup.py の snapshot_sqlite）。

目的: 書き手を止めずに一貫した写しを作り、変わっていない所を内蔵へもう 1 度書かないこと（毎日のバックアップと控えの写しが使う）。
評価: 書き込みを続けている間に何度も写し、どの写しも quick_check に通り、2 つの表の合計がいつも合う（取引の途中が混ざらない）。
  中身を共有できる OS（Mac の APFS）では、書いた量が DB の大きさよりずっと小さい。できない OS・ディスクでも同じ写しになる。
対象: file:backend/app/knowledge/backup.py, file:backend/app/platforms/macos.py
根拠: 2026-12-31 の別の組の評価「変わった DB を毎回丸ごと内蔵へ写す」と、利用者の決まり「内蔵 SSD への書き込みを減らす」。
"""
from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextlib import closing

import pytest

from app.knowledge.backup import snapshot_sqlite
from app.platforms import host
from tests.machine import mac_only


def _make(path, mode: str, rows: int = 400) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA journal_mode={mode}")
        db.execute("CREATE TABLE a (n INTEGER, pad BLOB)")
        db.execute("CREATE TABLE b (n INTEGER, pad BLOB)")
        for table in ("a", "b"):
            db.executemany(f"INSERT INTO {table} VALUES (0, ?)", [(os.urandom(4000),) for _ in range(rows)])
        db.commit()


@pytest.mark.parametrize("shared", [True, False], ids=["共有できる", "できない"])
@pytest.mark.parametrize("mode", ["WAL", "DELETE"])
def test_every_copy_is_consistent_while_someone_writes(tmp_path, monkeypatch, mode, shared):
    if not shared:
        monkeypatch.setattr(type(host), "clone_tree", lambda *_: False)
    source, stop = tmp_path / "live.db", threading.Event()
    _make(source, mode)

    def write():
        with closing(sqlite3.connect(source, timeout=30)) as db:
            db.execute("PRAGMA wal_autocheckpoint=20")                         # 本体への書き戻しと、-wal の使い回しを何度も起こす
            number = 0
            while not stop.is_set():
                number += 1
                for table in ("a", "b"):                                       # 大きさは増やさず、いろいろな所を書き換える
                    db.execute(f"UPDATE {table} SET n = ?, pad = ? WHERE rowid = ?", (number, os.urandom(4000), number % 400 + 1))
                db.commit()
                time.sleep(0.002)

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    try:
        seen = []
        for number in range(25):
            copy = tmp_path / f"copy{number}.db"
            snapshot_sqlite(source, copy)                                      # 中で quick_check
            assert not (tmp_path / f"copy{number}.db-wal").exists()
            with closing(sqlite3.connect(copy)) as db:
                left, right = db.execute("SELECT (SELECT sum(n) FROM a), (SELECT sum(n) FROM b)").fetchone()
            assert left == right
            seen.append(left)
            copy.unlink()
        assert seen == sorted(seen) and seen[-1] > seen[0]
    finally:
        stop.set()
        writer.join(10)


@mac_only("APFS の clonefile")
def test_the_copy_writes_only_what_is_not_shared(tmp_path):
    """60 MB の DB の写しで、このプロセスがディスクへ書く量を OS に聞く（proc_pid_rusage）。書き残しの -wal の分は書いてよい。"""
    import ctypes

    def written() -> int:
        info = (ctypes.c_uint64 * 40)()                                        # rusage_info_v2: 16 バイトの印の後に 8 バイトの値が並び、書いた量は 18 番目
        assert ctypes.CDLL(None).proc_pid_rusage(os.getpid(), 2, ctypes.byref(info)) == 0
        return info[2 + 17]

    source = tmp_path / "live.db"
    _make(source, "WAL", rows=7_000)
    if not host.clone_tree(source, tmp_path / "probe"):
        pytest.skip("この置き場は、中身を共有した写しができない（APFS でない）")
    with closing(sqlite3.connect(source)) as db:
        db.execute("UPDATE a SET n = 1 WHERE rowid = 5")
        db.commit()                                                            # -wal に残したまま写す
        before = written()
        snapshot_sqlite(source, tmp_path / "copy.db")
        used = written() - before
    size = source.stat().st_size
    assert size > 50e6 and used < size / 10, f"{used / 1e6:.1f} MB / {size / 1e6:.1f} MB"
    with closing(sqlite3.connect(tmp_path / "copy.db")) as db:
        assert db.execute("SELECT sum(n) FROM a").fetchone() == (1,)
