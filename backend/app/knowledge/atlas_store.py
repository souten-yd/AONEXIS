"""Atlas の台帳・測る口・LLM の返事の保存（ControlDeck 側。計画 §11.1・§11.3・§8 の評価 E1）。

台帳の形は translate_queue と同じ（状態・再開・前景への道譲り・data/knowledge/ の JSON を原子書き込み）。1 冊 = 1 項目（key）。
- key: 手元の本は文書の参照 `<分野>:<id>`（例 general:12）。
- 状態: queued・running・paused・yielded・stopped・done・failed（手元の本の台帳の係が回す。Noesis の本は借りた仕事の結果を記録するだけで、状態は done か failed）。
- stages: 済んだ段 → 版（triage・p2・p3。版が同じなら飛ばし、違う段だけ作り直す。doc_stages と同じ考え方で、段の版は stages.ATLAS_VER が正）。
- metrics: 段ごとの時間（sec）・LLM の呼び出し数（calls）・文字数（chars_in・chars_out。トークンは文字数からの概算 tokens_est）、
  項目の数（claims）・A（引用の一字一句の照合）で落ちた数（a_failed）・B（規則）で印が付いた数（b_flagged）。`./deck.sh atlas status` と評価 E1 が読む。
- 区分（sensitivity・ai_use・local_only）は項目に写し、**手元の本の結果は Noesis へ送らない**（atlas_worker が見る）。
- LLM の返事（生のまま）は replies/ へ 1 行 1 返事で保存し、版を変えたときに同じ返事を各版の解析へ通せる（AGENTS「LLM の返事は保存して再解析できるように」）。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from contextlib import contextmanager
from pathlib import Path

STATES = ("queued", "running", "paused", "yielded", "stopped", "done", "failed")
ACTIVE = ("queued", "running", "paused", "yielded")
_lock = threading.RLock()
_cache: tuple[str, int, dict] | None = None      # (パス, ファイルの更新時刻, 中身)。CLI（別のプロセス）が積んだ分は更新時刻の変化で読み直す


def _root() -> Path:
    from app.config import data_dir

    root = data_dir() / "knowledge" / "atlas"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _path() -> Path:
    return _root() / "ledger.json"


def _load() -> dict:
    global _cache
    path = _path()
    with _lock:
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            mtime = 0
        if _cache is not None and _cache[0] == str(path) and _cache[1] == mtime:
            return _cache[2]
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault("items", {})
        data.setdefault("seq", 0)
        _cache = (str(path), mtime, data)
        return data


def _save() -> None:
    from app.jsonfile import write_json

    with _lock:
        global _cache
        data = _load()
        write_json(_path(), data, indent=None)
        _cache = (str(_path()), _path().stat().st_mtime_ns, data)


def reset_memory() -> None:
    """メモリの写しを捨てる（試験で「再起動」を模す。台帳のファイルは残る）。"""
    global _cache
    with _lock:
        _cache = None


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def get(key: str) -> dict | None:
    with _lock:
        item = _load()["items"].get(key)
        return json.loads(json.dumps(item)) if item else None


def upsert(key: str, **fields) -> dict:
    """項目を作る・更新する（metrics と stages は上書きでなく足し合わせる）。"""
    with _lock:
        items = _load()["items"]
        item = items.get(key)
        if item is None:
            data = _load()
            data["seq"] = int(data.get("seq", 0)) + 1
            item = {"key": key, "seq": data["seq"], "source": fields.get("source", "local"), "title": "", "state": "done", "stages": {}, "metrics": {}, "error": "",
                    "sensitivity": "public", "ai_use": "allowed", "created_at": now(), "updated_at": ""}
            items[key] = item
        for name, value in fields.items():
            if name == "stages":
                item["stages"].update(value)
            elif name == "metrics":
                _merge_metrics(item["metrics"], value)
            else:
                item[name] = value
        item["updated_at"] = now()
        _save()
        return json.loads(json.dumps(item))


def _merge_metrics(dst: dict, src: dict) -> None:
    """metrics の足し込み。stage は段ごとに上書き（作り直しの数字が最新になる）、claims 系は最新の値に置く。"""
    for name, value in src.items():
        if name == "stage":
            for st, row in value.items():
                dst.setdefault("stage", {})[st] = row
        else:
            dst[name] = value


def items(*, source: str = "", states: tuple[str, ...] = ()) -> list[dict]:
    with _lock:
        rows = [json.loads(json.dumps(i)) for i in _load()["items"].values()]
    return [r for r in rows if (not source or r["source"] == source) and (not states or r["state"] in states)]


def remove(key: str) -> None:
    with _lock:
        _load()["items"].pop(key, None)
        _save()


# ---- 測る口 ----

class Meter:
    """1 冊の 1 段の測定。with meter.stage("p3"): ... の中で LLM を呼ぶと calls・chars が数えられる。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict] = {}
        self.extra: dict = {}
        self._cur: str | None = None

    @contextmanager
    def stage(self, name: str):
        row = self.rows.setdefault(name, {"sec": 0.0, "calls": 0, "chars_in": 0, "chars_out": 0})
        prev, self._cur = self._cur, name
        began = time.monotonic()
        try:
            yield row
        finally:
            row["sec"] = round(row["sec"] + time.monotonic() - began, 2)
            self._cur = prev

    def llm(self, chars_in: int, chars_out: int) -> None:
        if self._cur is None:
            return
        row = self.rows[self._cur]
        row["calls"] += 1
        row["chars_in"] += int(chars_in)
        row["chars_out"] += int(chars_out)

    def result(self) -> dict:
        stage = {}
        for name, row in self.rows.items():
            stage[name] = {**row, "tokens_est": int((row["chars_in"] + row["chars_out"]) / 1.6)}
        return {"stage": stage, **self.extra}


# ---- LLM の返事の保存 ----

def _replies_path(key: str) -> Path:
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()
    d = _root() / "replies" / h[:2]
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.jsonl"


def save_reply(key: str, stage: str, version: str, model: str, raw: str, *, ctx: str = "") -> None:
    """LLM の返事を生のまま 1 行で追記する（ctx は章の番号など）。"""
    line = json.dumps({"at": now(), "key": key, "stage": stage, "ver": version, "model": model, "ctx": ctx, "raw": raw}, ensure_ascii=False)
    with _lock, _replies_path(key).open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def replies(key: str, stage: str = "") -> list[dict]:
    path = _replies_path(key)
    if not path.exists():
        return []
    out = []
    for line in path.read_text("utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not stage or row.get("stage") == stage:
            out.append(row)
    return out


# ---- P2 の作業の写し（P3 が同じチャンクを使う。取り直さない） ----

def _work_path(key: str) -> Path:
    d = _root() / "work"
    d.mkdir(parents=True, exist_ok=True)
    return d / (hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json")


def save_work(key: str, payload: dict) -> None:
    from app.jsonfile import write_json

    write_json(_work_path(key), payload, indent=None)


def load_work(key: str) -> dict | None:
    try:
        data = json.loads(_work_path(key).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def drop_work(key: str) -> None:
    _work_path(key).unlink(missing_ok=True)
