"""目的: 停電の後も DB が壊れないように、WAL を使う DB は全部、まとめ書きを装置の中まで書き切る設定で開く。本体の DB は同期の段を明記する。
評価: WAL を指定しているソースは、必ず同じファイルで CHECKPOINT_SYNC を流している（新しい DB を足したときの入れ忘れを見つける）。
      本体・知識・記憶・ニュース・送り箱を実際に開き、設定が効いていることを読む。毎回書き切る fullfsync は使っていない。
対象: file:backend/app/sqlite_sync.py, file:backend/app/database/__init__.py, file:backend/app/knowledge/store.py, file:backend/app/memory/store.py, file:backend/app/news/db.py, file:backend/app/board/outbox.py
根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 3.1）と実測（内蔵・1 KB を 3,000 回: この設定は書き込みの量が同じで、
      まとめ書きに当たった 1 回が 8 ms 延びるだけ。fullfsync は 0.1 秒 → 10 秒）。本体の DB は synchronous の指定が無かった。
"""
from __future__ import annotations

import re
from pathlib import Path

from sqlalchemy import text

APP = Path(__file__).resolve().parents[1] / "app"
STANDBY = APP / "standby"          # 写しを作る・確かめるだけで、動かしている DB を開く所ではない


def test_every_wal_database_syncs_its_checkpoints():
    missing, uses_fullfsync = [], []
    for source in APP.rglob("*.py"):
        if STANDBY in source.parents or source.name == "sqlite_sync.py":
            continue
        code = source.read_text(encoding="utf-8")
        if re.search(r"journal_mode\s*=\s*WAL", code) and "CHECKPOINT_SYNC" not in code:
            missing.append(str(source.relative_to(APP)))
        if re.search(r"PRAGMA\s+fullfsync", code):
            uses_fullfsync.append(str(source.relative_to(APP)))
    assert missing == [], f"WAL を使うのに、まとめ書きの同期を入れていません: {missing}"
    assert uses_fullfsync == [], "毎回書き切る設定は使わない（内蔵 SSD への負担と、応答の遅れ）"


def _pragma(connection, name: str) -> int | str:
    return connection.execute(f"PRAGMA {name}").fetchone()[0]


def test_main_database_is_wal_full_and_checkpoint_synced(client):
    from app.database import engine

    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA journal_mode")).scalar() == "wal"
        assert connection.execute(text("PRAGMA synchronous")).scalar() == 2          # FULL
        assert connection.execute(text("PRAGMA checkpoint_fullfsync")).scalar() == 1
        assert connection.execute(text("PRAGMA fullfsync")).scalar() == 0


def test_knowledge_memory_and_outbox_are_checkpoint_synced(client, tmp_path, monkeypatch):
    from app.board import outbox
    from app.knowledge import store as knowledge
    from app.memory import store as memory

    monkeypatch.setattr(knowledge, "shard_path", lambda shard: tmp_path / f"{shard}.sqlite3")
    monkeypatch.setattr(memory, "db_path", lambda: tmp_path / "memory.sqlite3")
    for connection, level in ((knowledge.connect("try"), 1), (memory.connect(), 1)):
        try:
            assert _pragma(connection, "journal_mode") == "wal"
            assert _pragma(connection, "synchronous") == level                           # NORMAL
            assert _pragma(connection, "checkpoint_fullfsync") == 1
        finally:
            connection.close()
    monkeypatch.setattr(outbox, "path", lambda: tmp_path / "outbox.sqlite3")
    monkeypatch.setattr(outbox, "_conns", {})
    connection = outbox._db()
    try:
        assert _pragma(connection, "synchronous") == 2 and _pragma(connection, "checkpoint_fullfsync") == 1
    finally:
        connection.close()


def test_news_database_is_checkpoint_synced(tmp_path):
    from app.news import db as news

    engine = news._open(tmp_path / "news.sqlite3")
    try:
        with engine.connect() as connection:
            assert connection.execute(text("PRAGMA checkpoint_fullfsync")).scalar() == 1
            assert connection.execute(text("PRAGMA synchronous")).scalar() == 1
    finally:
        engine.dispose()
