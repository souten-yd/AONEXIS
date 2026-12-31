"""負荷の記録の置き場（data/diagnostics/load.sqlite3）。

1 分ごとの集計（指標ごとの [平均, 最大]）を 1 行 1 分で残し、1 時間ごとの集計へ畳む。保持は
設定（既定: 1 分粒度 14 日・1 時間粒度 180 日・全体 200MB）。書くのは 1 分に 1 回のまとめ書きだけ
（1 行は zlib で 1KB 前後）。出来事（モデルの起動・停止、長い Job、再起動）は別の表に時刻つきで置く。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from app.config import data_dir
from app.sqlite_sync import CHECKPOINT_SYNC

_ZERO_FILL = ("svc.", "llm.use.", "llm.idle.", "llm.admit.")
MINUTE = 60
HOUR = 3600
_SCHEMA = """
CREATE TABLE IF NOT EXISTS minute (ts INTEGER PRIMARY KEY, n INTEGER NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS hour (ts INTEGER PRIMARY KEY, n INTEGER NOT NULL, data BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, kind TEXT NOT NULL,
                                   label TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS events_ts ON events(ts);
"""


def path() -> Path:
    root = data_dir() / "diagnostics"
    root.mkdir(parents=True, exist_ok=True)
    return root / "load.sqlite3"


_lock = threading.RLock()
_shared: tuple[str, sqlite3.Connection] | None = None


class _Shared:
    """つなぎっぱなしの 1 本（毎分つなぎ直すと、閉じるたびに WAL を本体へ畳み、書き込みが 10 倍に増えた:
    実測 96KB/分 → 下の値）。thread をまたぐので RLock で 1 つずつ使う。"""

    def __enter__(self) -> sqlite3.Connection:
        global _shared
        _lock.acquire()
        try:
            key = str(path())
            if _shared is None or _shared[0] != key:
                if _shared is not None:
                    _shared[1].close()
                conn = sqlite3.connect(key, timeout=10, check_same_thread=False)
                # EXCLUSIVE: この thread 群だけが使う（外から開かない）。WAL の索引を共有メモリのファイルでなく
                # ヒープに置け、毎分 4KB の書き込みが減る。中を見たいときは /diagnostics/load/export を使う
                conn.execute("PRAGMA locking_mode=EXCLUSIVE")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute(CHECKPOINT_SYNC)
                conn.execute("PRAGMA wal_autocheckpoint=2000")   # 約 8MB ためてから 1 度に畳む
                conn.executescript(_SCHEMA)
                _shared = (key, conn)
            return _shared[1]
        except BaseException:
            _lock.release()
            raise

    def __exit__(self, *exc) -> None:
        _lock.release()


def _connect() -> _Shared:
    return _Shared()


def close() -> None:
    """終了のとき（と試験の後始末）。WAL を本体へ畳んで閉じる。"""
    global _shared
    with _lock:
        if _shared is not None:
            try:
                _shared[1].close()
            finally:
                _shared = None


def pack(data: dict) -> bytes:
    return zlib.compress(json.dumps(data, separators=(",", ":")).encode(), 6)


def unpack(blob: bytes) -> dict:
    return json.loads(zlib.decompress(blob))


# ---- 集計 ---------------------------------------------------------------
def merge(rows: list[tuple[float, dict]]) -> dict[str, list[float]]:
    """(重み, {指標: [平均, 最大]}) を 1 つにする。平均は重みつき、最大は最大。
    svc.（サービスごとの内訳）は上位の分しか行に無いので、無かった行は 0 として平均する。
    llm.use. / llm.idle.（1 分ごとの回数・合計）も、無かった行は 0 として平均する（平均 × 行数 = 合計に戻せる）。"""
    total = sum(w for w, _ in rows) or 1.0
    sums: dict[str, list[float]] = {}
    for weight, data in rows:
        for name, (avg, peak) in data.items():
            cur = sums.get(name)
            if cur is None:
                sums[name] = [avg * weight, weight, peak]
            else:
                cur[0] += avg * weight
                cur[1] += weight
                cur[2] = max(cur[2], peak)
    out: dict[str, list[float]] = {}
    for name, (acc, weight, peak) in sums.items():
        denom = total if name.startswith(_ZERO_FILL) else weight
        out[name] = [round(acc / denom, 3), round(peak, 3)]
    return out


def write_minute(ts: int, n: int, data: dict, events: list[dict]) -> int:
    """1 分の行と出来事を 1 回の書き込みで残す。書いた概算バイト数を返す。"""
    blob = pack(data)
    with _connect() as conn, conn:
        conn.execute("INSERT OR REPLACE INTO minute(ts, n, data) VALUES (?,?,?)", (ts, n, blob))
        for event in events:
            conn.execute("INSERT INTO events(ts, kind, label, detail) VALUES (?,?,?,?)",
                         (event["ts"], event["kind"], event["label"][:200],
                          json.dumps(event.get("detail") or {}, ensure_ascii=False, default=str)[:1000]))
        rolled = _rollup_hours(conn, ts)
    return len(blob) + 120 * len(events) + rolled


def _rollup_hours(conn: sqlite3.Connection, now_ts: int) -> int:
    """終わった時間のうち、1 時間の行がまだ無いものを作る（毎分は書かない）。"""
    current = now_ts // HOUR * HOUR
    # 最後の 1 時間の行より後ろだけを見る（毎分、14 日ぶんの行を読み直さない）
    latest = conn.execute("SELECT MAX(ts) FROM hour").fetchone()[0]
    done = {latest} if latest is not None else set()
    pending: dict[int, list] = {}
    for ts, blob in conn.execute("SELECT ts, data FROM minute WHERE ts < ? AND ts >= ? ORDER BY ts",
                                 (current, (latest + HOUR) if latest is not None else 0)):
        if ts // HOUR * HOUR not in done:
            pending.setdefault(ts // HOUR * HOUR, []).append(unpack(blob))
    written = 0
    for hour_ts, rows in pending.items():
        blob = pack(merge([(1.0, r) for r in rows]))
        conn.execute("INSERT OR REPLACE INTO hour(ts, n, data) VALUES (?,?,?)", (hour_ts, len(rows), blob))
        written += len(blob)
    return written


def prune(minute_days: int, hour_days: int, max_mb: int, now: float | None = None) -> dict:
    """保持期間を過ぎた行を消し、大きさの上限を超えたら古い 1 分の行から間引く。"""
    now = now or time.time()
    removed = {"minute": 0, "hour": 0, "events": 0, "trimmed": 0}
    with _connect() as conn, conn:
        # 1 時間の行を先に作ってから 1 分の行を消す（消した分が 1 時間の記録にも残らない事故を防ぐ）
        _rollup_hours(conn, int(now))
        removed["minute"] = conn.execute("DELETE FROM minute WHERE ts < ?", (int(now - minute_days * 86400),)).rowcount
        cutoff = now - hour_days * 86400
        removed["hour"] = conn.execute("DELETE FROM hour WHERE ts < ?", (int(cutoff),)).rowcount
        removed["events"] = conn.execute("DELETE FROM events WHERE ts < ?", (cutoff,)).rowcount
    limit = max_mb * 2**20
    with _connect() as conn:
        for _ in range(8):
            if path().stat().st_size <= limit:
                break
            with conn:
                count = conn.execute("SELECT COUNT(*) FROM minute").fetchone()[0]
                if count < 60:
                    break
                cut = conn.execute("SELECT ts FROM minute ORDER BY ts LIMIT 1 OFFSET ?", (count // 5,)).fetchone()[0]
                _rollup_hours(conn, int(now))
                removed["trimmed"] += conn.execute("DELETE FROM minute WHERE ts < ?", (cut,)).rowcount
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            conn.execute("VACUUM")
    return removed


def size_bytes() -> int:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            total += Path(str(path()) + suffix).stat().st_size
        except OSError:
            pass
    return total


# ---- 読み出し -----------------------------------------------------------
def pick_bucket(seconds: float, points: int = 300) -> int:
    for step in (60, 300, 900, 1800, 3600, 10800, 21600):
        if seconds / step <= points:
            return step
    return 21600


def series(since: float, until: float, bucket: int, prefixes: tuple[str, ...] | None = None) -> list[dict]:
    """bucket 秒ごとに畳んだ時系列 [{ts, v: {指標: [平均, 最大]}}]。
    bucket が 1 時間以上なら 1 時間の行（まだ畳まれていない直近の分は 1 分の行から）を使う。"""
    since_i, until_i = int(since), int(until)
    rows: list[tuple[int, float, dict]] = []
    with _connect() as conn:
        if bucket >= HOUR:
            last = 0
            for ts, n, blob in conn.execute("SELECT ts, n, data FROM hour WHERE ts >= ? AND ts <= ? ORDER BY ts",
                                            (since_i // HOUR * HOUR, until_i)):
                rows.append((ts, float(n), unpack(blob)))
                last = ts
            floor = max(since_i, last + HOUR if last else 0)
            for ts, blob in conn.execute("SELECT ts, data FROM minute WHERE ts >= ? AND ts <= ? ORDER BY ts",
                                         (floor, until_i)):
                rows.append((ts, 1.0, unpack(blob)))
        else:
            for ts, blob in conn.execute("SELECT ts, data FROM minute WHERE ts >= ? AND ts <= ? ORDER BY ts",
                                         (since_i, until_i)):
                rows.append((ts, 1.0, unpack(blob)))
    buckets: dict[int, list[tuple[float, dict]]] = {}
    for ts, weight, data in rows:
        if prefixes:
            data = {k: v for k, v in data.items() if k.startswith(prefixes)}
        buckets.setdefault(ts // bucket * bucket, []).append((weight, data))
    return [{"ts": ts, "v": merge(items)} for ts, items in sorted(buckets.items())]


def events(since: float, until: float | None = None, limit: int = 500) -> list[dict]:
    until = until or time.time() + 60
    with _connect() as conn:
        rows = conn.execute("SELECT ts, kind, label, detail FROM events WHERE ts >= ? AND ts <= ? ORDER BY ts DESC LIMIT ?",
                            (since, until, limit)).fetchall()
    out = []
    for ts, kind, label, detail in reversed(rows):
        try:
            parsed = json.loads(detail)
        except ValueError:
            parsed = {}
        out.append({"ts": ts, "kind": kind, "label": label, "detail": parsed})
    return out


def _pct(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * q))] if ordered else 0.0


def summary(hours: float, now: float | None = None) -> dict:
    """直近 hours 時間の要約: 指標ごとの平均・95 パーセンタイル（1 分平均の）・最大、詰まりの多い時間帯、
    負荷の上位の組、計測自体の負荷。"""
    now = now or time.time()
    since = now - hours * 3600
    rows = series(since, now, MINUTE)
    names: dict[str, list[list[float]]] = {}
    for row in rows:
        for name, pair in row["v"].items():
            names.setdefault(name, []).append(pair)
    metrics: dict[str, dict] = {}
    for name, pairs in names.items():
        if name.startswith(("svc.", "llm.")):
            continue
        avgs = [p[0] for p in pairs]
        metrics[name] = {"avg": round(sum(avgs) / len(avgs), 2), "p95": round(_pct(avgs, 0.95), 2),
                         "max": round(max(p[1] for p in pairs), 2)}
    # 詰まりの多い時間帯: 1 時間ごとの PSI の平均が大きい順
    per_hour: dict[int, list[float]] = {}
    for row in rows:
        v = row["v"]
        psi = max((v[k][0] for k in ("psi.cpu_some", "psi.io_some", "psi.mem_some") if k in v), default=None)
        if psi is not None:
            per_hour.setdefault(row["ts"] // HOUR * HOUR, []).append(psi)
    busy = sorted(({"ts": ts, "psi_avg": round(sum(v) / len(v), 2), "psi_max": round(max(v), 2)} for ts, v in per_hour.items()),
                  key=lambda r: r["psi_avg"], reverse=True)[:3]
    groups = sorted(({"group": k.split(".")[1], "cpu_avg": m["avg"], "cpu_max": m["max"],
                      "rss_gb_avg": metrics.get(f"grp.{k.split('.')[1]}.rss_gb", {}).get("avg"),
                      "wr_bps_avg": metrics.get(f"grp.{k.split('.')[1]}.wr_bps", {}).get("avg")}
                     for k, m in metrics.items() if k.startswith("grp.") and k.endswith(".cpu")),
                    key=lambda r: r["cpu_avg"], reverse=True)[:6]
    services: dict[str, float] = {}
    for name, pairs in names.items():
        if name.startswith("svc.") and name.endswith(".cpu"):
            services[name.split(".")[1]] = sum(p[0] for p in pairs) / max(1, len(rows))
    top_services = [{"service": k, "cpu_avg": round(v, 2)} for k, v in sorted(services.items(), key=lambda kv: kv[1], reverse=True)[:8]]
    return {"hours": hours, "minutes": len(rows), "metrics": metrics, "busy_hours": busy, "groups": groups,
            "top_services": top_services, "db_mb": round(size_bytes() / 2**20, 2)}


def export_rows(since: float, until: float, step: str) -> tuple[list[str], list[list]]:
    """書き出し用の表: ts と、指標ごとの _avg / _max の列。"""
    bucket = MINUTE if step == "minute" else HOUR
    rows = series(since, until, bucket)
    names = sorted({k for r in rows for k in r["v"]})
    header = ["time"] + [f"{n}{s}" for n in names for s in ("_avg", "_max")]
    table = []
    for r in rows:
        line: list = [time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(r["ts"]))]
        for n in names:
            pair = r["v"].get(n)
            line += [pair[0], pair[1]] if pair else ["", ""]
        table.append(line)
    return header, table
