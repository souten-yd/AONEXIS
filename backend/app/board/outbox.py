"""板の送り箱（手元の SQLite）。Noesis が止まっている間も書き溜め、届いたら冪等に送る（uid が冪等の鍵・Noesis は同じ uid を 2 回入れない）。

- 保存: data_dir/board/outbox.sqlite3（synchronous=FULL・WAL。電源が落ちても書いた分は残る）。`enqueue` は同じ uid なら何もしない（重複の除去）。
- 送る: `flush` が古い順に最大 50 件を `POST /board/posts`（news/hub_link.call の既定＝書く先の正本）。結果で分ける:
  ok｜duplicate｜quarantined → 済み（隔離は Noesis 側で要確認。ここでは済み）・rejected・stale_token・no_task・no_role → **死んだ手紙**（再送しても通らない。理由を残し、要対応）・
  retry（Noesis の形の版が古い等）と、通信の失敗・正本でない（409）・切り替え中（503）→ 残して間隔をあけて再試行（30 秒から 5 分まで倍々）。
- 順番: 同じ仕事の書き込みは、書いた順に届ける。前の分が間隔をあけて待っている間は、後の分も待つ（仕事の定義より先に checkpoint が届くと「その仕事は無い」と断られる）。
- 片付け: 届いた分は KEEP_SENT_DAYS で消す。残すのは同じ出来事を 2 度入れないため（Noesis も uid で捨てるので、消えた後に入れ直しても 2 件にはならない）。待ちと死んだ手紙は消さない。
- 区分の記録: 仕事ごとの資料の区分（task_class）を持ち、同じ仕事の以降の書き込みは同じ区分を継ぐ（区分は仕事から継ぐ）。
- 心拍は送り箱に入れない（延長は claim の道具が直接 Noesis へ）。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from app.config import data_dir
from app.news import hub_link
from app.sqlite_sync import CHECKPOINT_SYNC

logger = logging.getLogger("control_deck.board.outbox")

BATCH = 50
BACKOFF_MIN, BACKOFF_MAX = 30.0, 300.0
PERMANENT = ("rejected", "stale_token", "no_task", "no_role")
DONE = ("ok", "duplicate", "quarantined")
KEEP_SENT_DAYS = 60            # 出来事を集め直すいちばん長い範囲（つまずきの 35 日 + マージの後の直しの 7 日）より長く
SWEEP_SECONDS = 24 * 3600.0
_swept_at = float("-inf")      # 最後に片付けた時刻（time.monotonic）
_lock = threading.RLock()
_conns: dict[str, sqlite3.Connection] = {}


def path() -> Path:
    return data_dir() / "board" / "outbox.sqlite3"


def _db() -> sqlite3.Connection:
    p = path()
    key = str(p)
    with _lock:
        con = _conns.get(key)
        if con is None:
            p.parent.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(p, timeout=30, check_same_thread=False, isolation_level=None)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("PRAGMA synchronous=FULL")
            con.execute(CHECKPOINT_SYNC)
            con.execute("CREATE TABLE IF NOT EXISTS posts (seq INTEGER PRIMARY KEY AUTOINCREMENT, uid TEXT NOT NULL UNIQUE, body TEXT NOT NULL, task_uid TEXT, created_at REAL NOT NULL, "
                        "state TEXT NOT NULL DEFAULT 'pending', tries INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', server_id INTEGER)")
            con.execute("CREATE TABLE IF NOT EXISTS task_class (task_uid TEXT PRIMARY KEY, material TEXT NOT NULL)")
            _conns[key] = con
        return con


def forget() -> None:
    """試験の後始末: 接続を閉じる。"""
    with _lock:
        for c in _conns.values():
            c.close()
        _conns.clear()


def new_uid(kind: str) -> str:
    return f"{kind}-{uuid.uuid4().hex[:16]}"


def enqueue(post: dict) -> bool:
    """送り箱へ入れる（同じ uid は入れない）。入れたら True。"""
    uid = str(post["uid"])
    with _lock:
        con = _db()
        cur = con.execute("INSERT OR IGNORE INTO posts (uid, body, task_uid, created_at) VALUES (?, ?, ?, ?)",
                          (uid, json.dumps(post, ensure_ascii=False), post.get("task_uid"), time.time()))
        return cur.rowcount > 0


def remember_class(task_uid: str, material: dict) -> None:
    with _lock:
        _db().execute("INSERT OR IGNORE INTO task_class (task_uid, material) VALUES (?, ?)", (task_uid, json.dumps(material)))


def class_of(task_uid: str | None) -> dict | None:
    if not task_uid:
        return None
    row = _db().execute("SELECT material FROM task_class WHERE task_uid = ?", (task_uid,)).fetchone()
    return json.loads(row[0]) if row else None


def adopt(other: Path) -> int:
    """別の送り箱（控えの入れ替えで退けた、この機械の前の箱）に残った**未送信**を、いまの箱へ足す。足した件数を返す。

    同じ uid は足さない（2 度載らない）。仕事ごとの資料の区分も継ぐ。送り済み・死んだ手紙は足さない。other が無い・読めないときは 0。
    """
    if not other.is_file() or other.resolve() == path().resolve():
        return 0
    try:
        old = sqlite3.connect(other, timeout=10)
    except sqlite3.Error:
        return 0
    try:
        rows = old.execute("SELECT uid, body, task_uid, created_at FROM posts WHERE state = 'pending' ORDER BY seq").fetchall()
        classes = old.execute("SELECT task_uid, material FROM task_class").fetchall()
    except sqlite3.Error:
        logger.warning("前の送り箱を読めませんでした（未送信は %s に残っています）", other.parent)
        return 0
    finally:
        old.close()
    n = 0
    with _lock:
        con = _db()
        for row in rows:
            n += con.execute("INSERT OR IGNORE INTO posts (uid, body, task_uid, created_at) VALUES (?, ?, ?, ?)", row).rowcount
        for row in classes:
            con.execute("INSERT OR IGNORE INTO task_class (task_uid, material) VALUES (?, ?)", row)
    return n


def status() -> dict:
    """送り箱の溜まり（診断・道具の返事）。待ち・死んだ手紙・いちばん古い待ちの経過秒。"""
    row = _db().execute("SELECT COALESCE(SUM(state='pending'), 0), COALESCE(SUM(state='dead'), 0), MIN(CASE WHEN state='pending' THEN created_at END) FROM posts").fetchone()
    return {"pending": int(row[0]), "dead": int(row[1]), "oldest_pending_seconds": int(time.time() - row[2]) if row[2] else 0}


STUCK_SECONDS = 600      # これより長く届かない書き込みがあれば、ホームの要対応に出す（短い切れ目は、見回りが自分で送り直す）


def notices() -> list[dict]:
    """ホームの要対応に出す行: 板へ届いていない書き込み（STUCK_SECONDS より古い）と、断られた書き込み。送り箱がまだ無い機械では何も出さず、ファイルも作らない。"""
    if not path().is_file():
        return []
    state = status()
    out: list[dict] = []
    if state["pending"] and state["oldest_pending_seconds"] >= STUCK_SECONDS:
        out.append({"key": "board:pending", "level": "warning", "title": f"掲示板へ届いていない書き込みが {state['pending']} 件あります",
                    "message": f"いちばん古い物は {state['oldest_pending_seconds'] // 60} 分前。Noesis につながると自動で届きます（つなぎ先を確かめてください）",
                    "to": "/settings/news", "at": time.time() - state["oldest_pending_seconds"]})
    if state["dead"]:
        first = dead_letters(1)
        out.append({"key": f"board:dead:{state['dead']}", "level": "warning", "title": f"掲示板に断られた書き込みが {state['dead']} 件あります",
                    "message": str(first[0]["reason"])[:120] if first else "", "to": "/settings/news", "at": time.time()})
    return out


def dead_letters(limit: int = 5) -> list[dict]:
    rows = _db().execute("SELECT uid, note FROM posts WHERE state = 'dead' ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
    return [{"uid": r[0], "reason": r[1]} for r in rows]


def requeue_dead(match: str = "") -> int:
    """死んだ手紙を送り直しに戻す（note に match を含むものだけ。空なら全部）。権限を与えたあとなど、理由が解けたときに使う。戻した件数を返す。"""
    with _lock:
        cur = _db().execute("UPDATE posts SET state = 'pending', next_at = 0 WHERE state = 'dead' AND note LIKE ?", (f"%{match}%",))
        return cur.rowcount


def result_of(uid: str) -> dict:
    r = _db().execute("SELECT state, note, server_id, tries FROM posts WHERE uid = ?", (uid,)).fetchone()
    return {"uid": uid, "state": r[0], "note": r[1], "id": r[2], "tries": r[3]} if r else {"uid": uid, "state": "unknown"}


def _backoff(tries: int) -> float:
    return min(BACKOFF_MAX, BACKOFF_MIN * (2 ** max(0, tries - 1)))


def flush(*, force: bool = False, timeout: float = 8.0) -> dict:
    """送れる分を送る（同期）。force は再試行の間隔を無視する。戻り: {sent, dead, pending, error}。"""
    con = _db()
    rows = _due(con, force)
    out = {"sent": 0, "dead": 0, "error": ""}
    if rows and not hub_link.ready():
        out["error"] = "Noesis とつながっていません"
        rows = []
    for batch in ([rows] if rows else []):
        _send(con, batch, out, timeout)
    return {**out, **{k: v for k, v in status().items() if k in ("pending",)}}


def _due(con: sqlite3.Connection, force: bool) -> list[tuple[str, str]]:
    """今送る分を書いた順に。前の分が待っている仕事（組 = 仕事の uid。定義そのものは自分の uid）は、後の分も出さない。"""
    now, held, rows = time.time(), set(), []
    with _lock:
        for uid, body, group, next_at in con.execute("SELECT uid, body, COALESCE(task_uid, uid), next_at FROM posts WHERE state = 'pending' ORDER BY seq"):
            if group in held:
                continue
            if next_at > now and not force:
                held.add(group)
                continue
            rows.append((uid, body))
            if len(rows) >= BATCH:
                break
    return rows


def _task_waits(con: sqlite3.Connection, uid: str) -> bool:
    """この書き込みの仕事の定義が、まだこの箱で待っているか（一緒に送って、定義だけが後回しにされた）。"""
    return con.execute("SELECT 1 FROM posts p JOIN posts t ON t.uid = p.task_uid AND t.state = 'pending' WHERE p.uid = ?", (uid,)).fetchone() is not None


def sweep() -> int:
    """届いてから日のたった分を消す。消した件数を返す。"""
    with _lock:
        return _db().execute("DELETE FROM posts WHERE state = 'sent' AND created_at < ?", (time.time() - KEEP_SENT_DAYS * 86400,)).rowcount


def _send(con: sqlite3.Connection, rows: list, out: dict, timeout: float) -> None:
    try:
        res = hub_link.call("POST", "/board/posts", json_body={"posts": [json.loads(b) for _, b in rows]}, timeout=timeout)
    except hub_link.HubError as exc:
        if exc.status == 422 and len(rows) > 1:      # 1 件の形の誤りで束ごと止めない: 1 件ずつ送り直す
            for one in rows:
                _send(con, [one], out, timeout)
            return
        with _lock:
            for uid, _ in rows:
                t = con.execute("SELECT tries FROM posts WHERE uid = ?", (uid,)).fetchone()[0] + 1
                if exc.status == 422:      # 形が通らない手紙は何度送っても通らない
                    con.execute("UPDATE posts SET state = 'dead', tries = ?, note = ? WHERE uid = ?", (t, f"rejected: {exc.message[:180]}", uid))
                    out["dead"] += 1
                else:
                    con.execute("UPDATE posts SET tries = ?, next_at = ?, note = ? WHERE uid = ?", (t, time.time() + _backoff(t), exc.message[:200], uid))
        if exc.status != 422:
            out["error"] = exc.message[:200]
        return
    by = {r.get("uid"): r for r in (res.get("results") or []) if isinstance(r, dict)}
    with _lock:
        for uid, _ in rows:
            r = by.get(uid) or {"status": "retry", "reason": "応答に結果がありません"}
            st = str(r.get("status") or "")
            t = con.execute("SELECT tries FROM posts WHERE uid = ?", (uid,)).fetchone()[0] + 1
            reason = str(r.get("reason") or "")[:180]
            if st in DONE:
                con.execute("UPDATE posts SET state = 'sent', tries = ?, server_id = ?, note = ? WHERE uid = ?", (t, r.get("id"), reason if st == "quarantined" else "", uid))
                out["sent"] += 1
            elif st in PERMANENT and not (st == "no_task" and _task_waits(con, uid)):
                con.execute("UPDATE posts SET state = 'dead', tries = ?, note = ? WHERE uid = ?", (t, f"{st}: {reason}", uid))
                out["dead"] += 1
                logger.warning("板への書き込みが断られました（%s）: %s", st, reason[:120])
            else:
                con.execute("UPDATE posts SET tries = ?, next_at = ?, note = ? WHERE uid = ?", (t, time.time() + _backoff(t), f"{st}: {reason}", uid))


async def tick() -> None:
    """配達の見回り（delivery）から 1 分ごと。待ちが無ければ通信しない。1 日に 1 回、届いた古い分を片付ける。"""
    global _swept_at
    import asyncio

    if status()["pending"]:
        await asyncio.to_thread(flush)
    if time.monotonic() - _swept_at >= SWEEP_SECONDS:
        _swept_at = time.monotonic()
        await asyncio.to_thread(sweep)
