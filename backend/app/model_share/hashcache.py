"""sha256 の計算済みキャッシュ（data/model-share/sha256.json）。キーは "<根の名前>/<相対パス>"、大きさ＋mtime_ns が一致したときだけ有効。"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading

from app.config import data_dir

_HEX = re.compile(r"^[0-9a-f]{64}$")
_lock = threading.Lock()
_mem: tuple[tuple[int, int], dict] | None = None


def _path():
    return data_dir() / "model-share" / "sha256.json"


def _load() -> dict:
    global _mem
    p = _path()
    try:
        st = p.stat()
    except OSError:
        return {}
    key = (st.st_mtime_ns, st.st_size)
    with _lock:
        if _mem and _mem[0] == key:
            return _mem[1]
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        _mem = (key, data)
        return data


def lookup(key: str, st: os.stat_result) -> str | None:
    e = _load().get(key)
    if isinstance(e, dict) and e.get("size") == st.st_size and e.get("mtime_ns") == st.st_mtime_ns and _HEX.match(str(e.get("sha256", ""))):
        return e["sha256"]
    return None


def store(key: str, st: os.stat_result, digest: str) -> None:
    store_many({key: (st, digest)})


def store_many(items: dict) -> None:
    """{キー: (stat, hex)}。大きさ＋mtime_ns も一緒に記録する（変わったら lookup が無効にする）。"""
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = dict(_load())
    for key, (st, digest) in items.items():
        data[key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha256": digest}
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".sha256-")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def read_sidecar(real: str) -> str | None:
    """<file>.sha256（"<hex>  名前" か hex だけ）。通常ファイルで 1KiB 以下だけ読む。"""
    try:
        fd = os.open(real + ".sha256", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as f:
            raw = f.read(1025)
    except OSError:
        return None
    if len(raw) > 1024:
        return None
    tok = raw.decode("utf-8", "replace").split(None, 1)
    h = tok[0].lower() if tok else ""
    return h if _HEX.match(h) else None
