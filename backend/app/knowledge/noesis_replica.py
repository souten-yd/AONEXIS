"""Noesis の知識の「PC の写し」（計画 N3。docs/PLAN-integrated-knowledge.md 1.6.2）。

利用者の決定（2026-11-30）: データは QNAP（Noesis）に置き、推論 PC はメモリ・SSD を LLM に使う。二重管理のため、PC にも保管する選択肢を
ON/OFF で持ち、よく使う分野だけ選んで置く。正本は常に Noesis。

- **既定は切**。切のあいだは何も写さず、このモジュールは Noesis へ問い合わせもしない（tick は即戻る）。
- **入のとき、写す分野を選ぶ**。選んだ分野ごとに Noesis の `GET /changes?shard=<分野>&cursor=`（N2 の口）で追いつく。通信は news/hub_link.call の 1 本だけ
  （新しい通信の道を作らない。ルートマップ ext-news-hub-link）。reset（Noesis が作り直された）は写しを空にして取り直す。削除は墓標で消す。
- **置き場**: data/noesis-replica/<分野>/replica.sqlite3（文書 1 件 = 1 行）。設定は config.json、分野ごとの状態は state.json（どちらも 0600）。
  ControlDeck の知識の DB（knowledge/store）には書かない（写しは読み出し用の複製で、書き込みの入口 intake を通る資料ではない）。
- **上限**: 大きさ（GB）を超えたら、使っていない分野（最後に読まれた・選ばれた時刻が古い順）から外す（LRU）。N 日使わない分野も外す。外した分野は選択からも消え、
  画面に「外した理由」を残す（選び直せば取り直す）。
- **守る資料（金庫の分野）**: 選ぶときに確認が要り、Noesis の連携の鍵に vault が無いと選べない。写しの本文は **1 行ずつ暗号化**（security/crypto の Fernet）して置き、
  読む関数は **ローカル LLM の接続先を名乗ったときだけ**返す（knowledge/access_gate.require_local_endpoint。名乗らない・クラウドなら ProtectedLocalOnly）。
- **読み出しへのつなぎ口（N7 が使う）**: `readable_shards()`・`get_document()`・`list_documents()`。ここでは ControlDeck の読み出しを切り替えない。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

from app.config import data_dir
from app.jsonfile import write_json
from app.knowledge import protection
from app.knowledge import access_gate
from app.news import hub_link
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger("control_deck.knowledge.noesis_replica")

SHARD_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
LIMIT = 200              # 1 ページの件数（本文つきなので news より小さい）
MAX_PAGES = 20           # 1 回の同期で読むページ数（続きは次の見張りで）
GB = 1024 ** 3
DEFAULT_CONFIG: dict = {"enabled": False, "shards": [], "max_gb": 5.0, "evict_days": 30, "sync_minutes": 10}
MAX_SHARDS = 64
_lock = threading.RLock()
_sync_lock = threading.Lock()
_last_try = {"sync": 0.0}
VAULT_HELP = ("守る資料（金庫）の写しは、Noesis の連携の鍵に vault が要ります。Noesis の「ControlDeck とつなぐ」で守る資料を許してから、つなぎ直してください")
VAULT_CONFIRM = "守る資料です。ローカル LLM だけで使い、暗号化して置くことを確認してください"


class ReplicaError(Exception):
    """利用者に見せてよい理由つきの失敗（status は API で返す HTTP の状態）。"""

    def __init__(self, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


# ---- 置き場・設定・状態 ----

def _root():
    return data_dir() / "noesis-replica"


def _write_json(path, value) -> None:
    write_json(path, value, indent=1, make_parents=True)


def _read_json(path, default):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def load_config() -> dict:
    raw = _read_json(_root() / "config.json", {})
    conf = dict(DEFAULT_CONFIG)
    conf["enabled"] = raw.get("enabled") is True
    conf["shards"] = [s for s in dict.fromkeys(raw.get("shards") or []) if isinstance(s, str) and SHARD_ID.match(s)][:MAX_SHARDS]
    for key, lo, hi, kind in (("max_gb", 0.1, 4000.0, float), ("evict_days", 0, 3650, int), ("sync_minutes", 1, 1440, int)):
        try:
            value = kind(raw.get(key, DEFAULT_CONFIG[key]))
        except (TypeError, ValueError):
            value = DEFAULT_CONFIG[key]
        conf[key] = min(max(value, lo), hi)
    return conf


def _save_config(conf: dict) -> None:
    _write_json(_root() / "config.json", conf)


def _empty_state() -> dict:
    return {"shards": {}, "evicted": [], "hub": {"reachable": None, "last_error": "", "last_at": ""}}


def load_state() -> dict:
    raw = _read_json(_root() / "state.json", {})
    state = _empty_state()
    if isinstance(raw.get("shards"), dict):
        state["shards"] = {k: v for k, v in raw["shards"].items() if SHARD_ID.match(str(k)) and isinstance(v, dict)}
    if isinstance(raw.get("evicted"), list):
        state["evicted"] = raw["evicted"][-20:]
    if isinstance(raw.get("hub"), dict):
        state["hub"].update(raw["hub"])
    return state


def _update_state(fn) -> dict:  # noqa: ANN001
    with _lock:
        state = load_state()
        fn(state)
        _write_json(_root() / "state.json", state)
        return state


def _now() -> str:
    return hub_link.now_iso()


def _age_days(stamp: str) -> float:
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return 0.0
    return (datetime.now(timezone.utc) - then) / timedelta(days=1)


def _shard_state(shard: str) -> dict:
    return {"label": shard, "vault": access_gate.is_noesis_vault_shard(shard), "cursor": 0, "latest": 0, "docs": 0, "bytes": 0, "selected_at": _now(),
            "last_used_at": "", "last_sync_at": "", "last_ok_at": "", "error": "", "over_limit": False}


# ---- 写しの本体（分野ごとの SQLite。金庫は 1 行ずつ暗号化） ----

def _dir(shard: str):
    if not SHARD_ID.match(shard or ""):
        raise ReplicaError("分野の名前が正しくありません")
    return _root() / shard


def _connect(shard: str) -> sqlite3.Connection:
    folder = _dir(shard)
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / "replica.sqlite3")
    conn.execute("CREATE TABLE IF NOT EXISTS docs (id INTEGER PRIMARY KEY, seq INTEGER NOT NULL, payload TEXT NOT NULL)")
    return conn


def _is_vault(shard: str, state: dict | None = None) -> bool:
    """金庫か。Noesis の印・保存した印・名前の決まりのどれかが金庫なら金庫（下げない。fail-closed）。"""
    st = (state or load_state())["shards"].get(shard) or {}
    return bool(st.get("vault")) or access_gate.is_noesis_vault_shard(shard)


def _encode(vault: bool, data: dict) -> str:
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return encrypt_text(text) if vault else text


def _decode(vault: bool, payload: str) -> dict:
    text = decrypt_text(payload) if vault else payload
    value = json.loads(text)
    return value if isinstance(value, dict) else {}


def _bytes(shard: str) -> int:
    folder = _dir(shard)
    return sum(p.stat().st_size for p in folder.glob("replica.sqlite3*") if p.is_file()) if folder.is_dir() else 0


def _docs(shard: str) -> int:
    if not (_dir(shard) / "replica.sqlite3").exists():
        return 0
    conn = _connect(shard)
    try:
        return conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0]
    finally:
        conn.close()


def _wipe(shard: str) -> None:
    shutil.rmtree(_dir(shard), ignore_errors=True)


def _apply(shard: str, vault: bool, changes: list) -> dict:
    """1 ページ分を入れる（同じ id は置き換え・delete は消す。冪等）。"""
    up = dele = 0
    conn = _connect(shard)
    try:
        for row in changes:
            if not isinstance(row, dict) or not isinstance(row.get("id"), int) or not isinstance(row.get("seq"), int):
                continue
            if row.get("op") == "delete":
                conn.execute("DELETE FROM docs WHERE id = ?", (row["id"],))
                dele += 1
            elif row.get("op") == "upsert" and isinstance(row.get("data"), dict):
                conn.execute("INSERT OR REPLACE INTO docs (id, seq, payload) VALUES (?, ?, ?)", (row["id"], row["seq"], _encode(vault, row["data"])))
                up += 1
        conn.commit()
    finally:
        conn.close()
    return {"upserts": up, "deletes": dele}


# ---- Noesis の分野の一覧（選ぶ画面用） ----

def available() -> dict:
    """Noesis の分野の一覧（件数・大きさ・金庫の印）。金庫は連携の鍵に vault があるときだけ見える。届かなければ HubError。"""
    base = hub_link.call("GET", "/knowledge/shards", params={"detail": "true"})
    if not isinstance(base, dict) or not isinstance(base.get("shards"), list):
        raise hub_link.HubError("Noesis の分野の一覧の形が正しくありません")
    permitted = bool(base.get("vault_permitted"))
    rows = base["shards"]
    if permitted:
        try:
            full = hub_link.call("GET", "/knowledge/shards", params={"detail": "true", "include_vault": "true"})
            if isinstance(full, dict) and isinstance(full.get("shards"), list):
                rows = full["shards"]
        except hub_link.HubError:
            permitted = False
    out = []
    for r in rows:
        if not isinstance(r, dict) or not SHARD_ID.match(str(r.get("id") or "")):
            continue
        size = None
        if isinstance(r.get("index_bytes"), int) and isinstance(r.get("body_bytes"), int):
            size = r["index_bytes"] + r["body_bytes"]
        out.append({"id": r["id"], "label": str(r.get("label") or r["id"]), "vault": bool(r.get("vault")) or access_gate.is_noesis_vault_shard(r["id"]),
                    "state": str(r.get("state") or ""), "docs": r.get("docs"), "latest_seq": r.get("latest_seq"), "size_bytes": size})
    return {"vault_permitted": permitted, "shards": out}


# ---- 設定を変える ----

def status() -> dict:
    conf, state = load_config(), load_state()
    rows = []
    for shard in conf["shards"]:
        st = {**_shard_state(shard), **(state["shards"].get(shard) or {})}
        docs = _docs(shard) if conf["enabled"] else st["docs"]
        rows.append({"id": shard, "label": st["label"], "vault": _is_vault(shard, state), "docs": docs, "bytes": _bytes(shard), "cursor": st["cursor"], "latest": st["latest"],
                     "lag": max(0, int(st["latest"] or 0) - int(st["cursor"] or 0)), "last_sync_at": st["last_sync_at"], "last_ok_at": st["last_ok_at"], "last_used_at": st["last_used_at"],
                     "error": st["error"], "over_limit": bool(st["over_limit"]), "readable": docs > 0})
    total = sum(r["bytes"] for r in rows)
    return {"config": conf, "shards": rows, "total_bytes": total, "max_bytes": int(conf["max_gb"] * GB), "evicted": state["evicted"], "hub": state["hub"],
            "offline_readable": [r["id"] for r in rows if r["readable"]], "has_data": any(_bytes(s) for s in _all_dirs())}


def _all_dirs() -> list[str]:
    root = _root()
    return [p.name for p in root.iterdir() if p.is_dir() and SHARD_ID.match(p.name)] if root.is_dir() else []


def configure(patch: dict, *, confirm_vault: list[str] | None = None, confirm_delete: bool = False) -> dict:
    """設定を変える。新しく選ぶ分野は Noesis の一覧で確かめる（無い分野・金庫で vault の鍵が無い・確認なしの金庫は断る）。
    切にするときは写しを全部消す（消すものがあるときは confirm_delete が要る）。外した分野の写しも消す。"""
    conf = load_config()
    new = dict(conf)
    for key in ("enabled", "max_gb", "evict_days", "sync_minutes"):
        if patch.get(key) is not None:
            new[key] = patch[key]
    if patch.get("shards") is not None:
        new["shards"] = list(dict.fromkeys(str(s) for s in patch["shards"]))
        if len(new["shards"]) > MAX_SHARDS or any(not SHARD_ID.match(s) for s in new["shards"]):
            raise ReplicaError("分野の指定が正しくありません")
    if new["enabled"] is not True and new["enabled"] is not False:
        raise ReplicaError("enabled は true か false です")
    if not new["enabled"]:
        if conf["enabled"] or _all_dirs():
            if any(_bytes(s) for s in _all_dirs()) and not confirm_delete:
                raise ReplicaError("切ると、この PC の写しをすべて消します。確認してください", 409)
        with _lock:
            for shard in _all_dirs():
                _wipe(shard)
            _save_config({**load_config(), **{k: new[k] for k in ("max_gb", "evict_days", "sync_minutes")}, "enabled": False, "shards": []})
            _update_state(lambda s: s.update(_empty_state()))
        return status()
    added = [s for s in new["shards"] if s not in conf["shards"] or not conf["enabled"]]
    info: dict = {}
    if added:
        try:
            listing = available()
        except hub_link.HubError as exc:
            raise ReplicaError(f"Noesis の分野の一覧を取れないため、分野を選べません（{exc.message}）", 502 if exc.status == 0 else 422) from None
        info = {r["id"]: r for r in listing["shards"]}
        for shard in added:
            row = info.get(shard)
            vault = access_gate.is_noesis_vault_shard(shard) or bool(row and row["vault"])
            if row is None:
                if vault:
                    raise ReplicaError(VAULT_HELP, 403)
                raise ReplicaError(f"Noesis に分野 {shard} はありません")
            if vault:
                if not listing["vault_permitted"]:
                    raise ReplicaError(VAULT_HELP, 403)
                if shard not in (confirm_vault or []):
                    raise ReplicaError(f"{VAULT_CONFIRM}（分野: {shard}）", 409)
    removed = [s for s in conf["shards"] if s not in new["shards"]]
    with _lock:
        for shard in removed:
            _wipe(shard)

        def apply(state: dict) -> None:
            for shard in removed:
                state["shards"].pop(shard, None)
            for shard in new["shards"]:
                if shard in info or shard not in state["shards"]:
                    fresh = state["shards"].get(shard) or _shard_state(shard)
                    row = info.get(shard)
                    if row:
                        fresh.update(label=row["label"], vault=bool(fresh.get("vault")) or row["vault"])
                    state["shards"][shard] = fresh
        _update_state(apply)
        _save_config({**new, "shards": new["shards"]})
    _last_try["sync"] = 0.0
    return status()


# ---- 追いつく ----

def _hub_down(error: str) -> None:
    _update_state(lambda s: s["hub"].update(reachable=False, last_error=error[:300], last_at=_now()))


def _record(shard: str, **fields) -> None:
    def apply(state: dict) -> None:
        if shard in state["shards"]:
            state["shards"][shard].update(fields)
    _update_state(apply)


def sync_shard(shard: str, *, reset: bool = False) -> dict:
    """1 分野を Noesis の続きまで取る（同期）。1 ページ入れるたびに cursor を保存する（途中で止まっても同じ分をもう一度入れるだけ）。"""
    conf = load_config()
    if shard not in conf["shards"]:
        return {"ok": False, "shard": shard, "skipped": "not_selected"}
    state = load_state()
    st = {**_shard_state(shard), **(state["shards"].get(shard) or {})}
    vault = _is_vault(shard, state)
    if reset:
        _wipe(shard)
        st["cursor"] = 0
    cursor, restarted, pages, counts = int(st["cursor"] or 0), False, 0, {"upserts": 0, "deletes": 0}
    cap = int(conf["max_gb"] * GB)
    try:
        while pages < MAX_PAGES:
            params = {"shard": shard, "cursor": cursor, "limit": LIMIT}
            if vault:
                params["include_vault"] = "true"
            data = hub_link.call("GET", "/changes", params=params)
            if not isinstance(data, dict) or not isinstance(data.get("changes"), list) or not isinstance(data.get("cursor"), int):
                raise hub_link.HubError("Noesis の差分の応答の形が正しくありません")
            if data.get("reset") and not restarted:     # Noesis の分野が作り直された: 古い写しを捨てて最初から
                restarted, cursor = True, 0
                _wipe(shard)
                continue
            pages += 1
            got = _apply(shard, vault, data["changes"])
            counts["upserts"] += got["upserts"]
            counts["deletes"] += got["deletes"]
            cursor = int(data["cursor"])
            latest = int(data.get("latest") or cursor)
            _record(shard, cursor=cursor, latest=latest, docs=_docs(shard), bytes=_bytes(shard))
            if _bytes(shard) > cap:
                break
            if not data.get("has_more"):
                break
    except hub_link.HubError as exc:
        _record(shard, error=exc.message[:300], last_sync_at=_now())
        _update_state(lambda s: s["hub"].update(reachable=False if exc.status == 0 else s["hub"].get("reachable"), last_error=exc.message[:300], last_at=_now()))
        return {"ok": False, "shard": shard, "error": exc.message, "unreachable": exc.status == 0, "pages": pages, "counts": counts}
    _record(shard, error="", last_sync_at=_now(), last_ok_at=_now(), docs=_docs(shard), bytes=_bytes(shard))
    _update_state(lambda s: s["hub"].update(reachable=True, last_error="", last_at=_now()))
    return {"ok": True, "shard": shard, "pages": pages, "counts": counts, "error": ""}


def evict(shard: str, reason: str) -> None:
    """分野を選択から外し、写しを消す（理由を画面に残す）。"""
    with _lock:
        _wipe(shard)
        conf = load_config()
        _save_config({**conf, "shards": [s for s in conf["shards"] if s != shard]})

        def apply(state: dict) -> None:
            state["shards"].pop(shard, None)
            state["evicted"] = (state["evicted"] + [{"shard": shard, "at": _now(), "reason": reason}])[-20:]
        _update_state(apply)
    logger.info("Noesis の写しから分野 %s を外しました（%s）", shard, reason)


def enforce_limits() -> list[str]:
    """使っていない分野を外す（N 日使っていない・大きさの上限を超える）。外した分野の一覧を返す。"""
    conf, out = load_config(), []
    if not conf["enabled"]:
        return out

    def last_used(shard: str, state: dict) -> str:
        st = state["shards"].get(shard) or {}
        return str(st.get("last_used_at") or st.get("selected_at") or "")

    state = load_state()
    if conf["evict_days"] > 0:
        for shard in list(conf["shards"]):
            idle = _age_days(last_used(shard, state))
            if idle > conf["evict_days"]:
                evict(shard, f"{conf['evict_days']} 日使っていないため")
                out.append(shard)
    cap = int(conf["max_gb"] * GB)
    while True:
        conf, state = load_config(), load_state()
        sizes = {s: _bytes(s) for s in conf["shards"]}
        total = sum(sizes.values())
        if total <= cap or not sizes:
            break
        victim = min(sizes, key=lambda s: (last_used(s, state), -sizes[s]))
        evict(victim, f"大きさの上限（{conf['max_gb']:g} GB）を超えたため（使っていない順）")
        out.append(victim)
    return out


def sync_all(*, reset: bool = False, shard: str = "") -> dict:
    """選んだ分野すべてを追いつく。Noesis に届かなければそこで止める（写しはそのまま読める）。最後に上限を適用する。"""
    conf = load_config()
    if not conf["enabled"]:
        return {"ok": False, "skipped": "disabled", "results": [], "evicted": []}
    if not hub_link.ready():
        return {"ok": False, "skipped": "not_ready", "results": [], "evicted": []}
    results = []
    for name in conf["shards"]:
        if shard and name != shard:
            continue
        got = sync_shard(name, reset=reset)
        results.append(got)
        if got.get("unreachable"):
            break
    evicted = enforce_limits()
    return {"ok": all(r.get("ok") for r in results), "skipped": "", "results": results, "evicted": evicted}


async def sync(*, reset: bool = False, shard: str = "") -> dict:
    if not _sync_lock.acquire(blocking=False):
        return {"ok": False, "skipped": "running", "results": [], "evicted": []}
    try:
        return await asyncio.to_thread(sync_all, reset=reset, shard=shard)
    finally:
        _sync_lock.release()


async def tick() -> None:
    """見張り（news/hub_sync.tick が呼ぶ）。切・分野なしなら何もしない。間隔が来ていれば追いつく。失敗は握る。"""
    conf = load_config()
    if not conf["enabled"] or not conf["shards"]:
        return
    now = time.monotonic()
    if now - _last_try["sync"] < conf["sync_minutes"] * 60:
        return
    _last_try["sync"] = now
    try:
        result = await sync()
        if result.get("evicted"):
            logger.info("Noesis の写しから外した分野: %s", result["evicted"])
    except Exception:  # noqa: BLE001 - 1 回の失敗で見張りを止めない
        logger.exception("Noesis の写しの同期に失敗しました")


# ---- 読み出しへのつなぎ口（N7 が使う。ここでは ControlDeck の読み出しを切り替えない） ----

def readable_shards() -> list[str]:
    """いま写しから読める分野（選んでいて、1 件以上ある）。Noesis が止まっていても読める。"""
    conf = load_config()
    return [s for s in conf["shards"] if conf["enabled"] and _docs(s) > 0]


def _gate(shard: str, llm_target: tuple[str, str] | None) -> bool:
    conf = load_config()
    if not conf["enabled"] or shard not in conf["shards"]:
        raise ReplicaError(f"分野 {shard} は PC に写していません", 404)
    vault = _is_vault(shard)
    if vault:
        if llm_target is None:
            raise access_gate.ProtectedLocalOnly(access_gate.REFUSAL)
        access_gate.require_local_endpoint(*llm_target)
    return vault


def _touch(shard: str) -> None:
    _record(shard, last_used_at=_now())


def get_document(shard: str, doc_id: int, *, llm_target: tuple[str, str] | None = None) -> dict | None:
    """写しの文書 1 件（無ければ None）。金庫の分野は llm_target=(接続先 URL, モデル) がローカル LLM のときだけ返す。"""
    vault = _gate(shard, llm_target)
    conn = _connect(shard)
    try:
        row = conn.execute("SELECT payload FROM docs WHERE id = ?", (int(doc_id),)).fetchone()
    finally:
        conn.close()
    _touch(shard)
    return _decode(vault, row[0]) if row else None


def list_documents(shard: str, *, limit: int = 50, after_id: int = 0, llm_target: tuple[str, str] | None = None) -> list[dict]:
    """写しの文書を id 順に（after_id より後 limit 件）。金庫の分野の条件は get_document と同じ。"""
    vault = _gate(shard, llm_target)
    conn = _connect(shard)
    try:
        rows = conn.execute("SELECT payload FROM docs WHERE id > ? ORDER BY id LIMIT ?", (int(after_id), max(1, min(int(limit), 500)))).fetchall()
    finally:
        conn.close()
    _touch(shard)
    return [_decode(vault, r[0]) for r in rows]


# ---- 診断（selftest）。読むだけ・軽い ----

def diagnose() -> tuple[object, str]:
    """(ok か "warn" か False, 説明)。金庫の写しが平文で置かれていないか・同期の失敗・遅れ・上限を見る。"""
    conf = load_config()
    if not conf["enabled"]:
        return True, "PC の写しは切（既定）。何も写していません"
    st = status()
    problems, warns = [], []
    for row in st["shards"]:
        if row["vault"] and row["docs"]:
            conn = _connect(row["id"])
            try:
                sample = conn.execute("SELECT payload FROM docs LIMIT 1").fetchone()
            finally:
                conn.close()
            if sample and sample[0].lstrip().startswith("{"):
                problems.append(f"{row['id']}: 守る資料の写しが暗号化されていません")
        if row["error"]:
            warns.append(f"{row['id']}: {row['error'][:80]}")
        elif row["lag"] > 1000:
            warns.append(f"{row['id']}: 遅れ {row['lag']} 件")
    if st["total_bytes"] > st["max_bytes"]:
        warns.append("大きさが上限を超えています")
    text = f"写す分野 {len(st['shards'])}・{st['total_bytes'] / 2**20:.1f} MiB / 上限 {conf['max_gb']:g} GB"
    if problems:
        return False, text + "。" + "; ".join(problems)
    if warns:
        return "warn", text + "。" + "; ".join(warns)
    return True, text
