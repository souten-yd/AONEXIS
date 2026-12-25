"""サイトごとの「機械で取ってよいか」の設定（robots.txt が断っているときにどうするか）。

既定は「robots.txt とページの印に従う」＝断っているサイトは取らない。利用者が画面で、サイトごとに変えられる:
  allow … 断っていても取る（巡回の間隔は 10 秒以上）／ deny … いつも取らない。
読み取り・保存・巡回の全部に効く（判定は robots.py）。全部のサイトの**巡回**をまとめて許す設定は作らない（robots.read_disallowed は 1 ページずつの読み取りと保存だけ）。変えられるのは設定の権限を持つ人の画面の操作だけ（AI の道具には出さない）。
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import closing
from pathlib import Path

MODES = ("default", "allow", "deny")
_loaded: tuple[Path, dict[str, dict]] | None = None


def db_path() -> Path:
    from app.config import data_dir

    root = data_dir() / "web_collector"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root / "crawl.sqlite3"


def normal_host(value: str) -> str:
    """ホスト名をそろえる。形がおかしければ ValueError。"""
    host = value.strip().rstrip(".").encode("idna").decode("ascii").lower() if value.strip() else ""
    if not host or len(host) > 253 or any(c in host for c in "/\\@?#% ") or any(ord(c) < 33 for c in host):
        raise ValueError("サイトの名前が正しくありません")
    return host


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("CREATE TABLE IF NOT EXISTS site_rules (host TEXT PRIMARY KEY, mode TEXT NOT NULL, updated_at REAL NOT NULL, by TEXT NOT NULL)")
    return db


def _all() -> dict[str, dict]:
    global _loaded
    path = db_path()
    if _loaded is None or _loaded[0] != path:
        with closing(_connect(path)) as db, db:
            _loaded = (path, {r["host"]: dict(r) for r in db.execute("SELECT * FROM site_rules")})
    return _loaded[1]


def rules() -> list[dict]:
    """既定と違うサイトだけ（新しく変えた順）。"""
    return sorted(_all().values(), key=lambda r: -r["updated_at"])


def mode(host: str) -> str:
    try:
        row = _all().get(normal_host(host))
    except (ValueError, UnicodeError):
        return "default"
    return row["mode"] if row else "default"


async def amode(host: str) -> str:
    """mode と同じ（イベントループの上から。DB を読むのは最初の 1 回だけ）。"""
    return mode(host) if _loaded is not None else await asyncio.to_thread(mode, host)


def set_mode(host: str, value: str, *, by: str) -> str:
    """設定を変える。戻り値は変える前の値。"""
    global _loaded
    if value not in MODES:
        raise ValueError("設定は default・allow・deny のどれかです")
    host = normal_host(host)
    before = mode(host)
    with closing(_connect(db_path())) as db, db:
        if value == "default":
            db.execute("DELETE FROM site_rules WHERE host=?", (host,))
        else:
            db.execute("INSERT OR REPLACE INTO site_rules VALUES (?,?,?,?)", (host, value, time.time(), by[:100]))
    _loaded = None
    return before
