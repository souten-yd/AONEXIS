"""model_share の実効の設定。config.yaml の既定に、画面で変えた data/model-share/settings.json を重ねる。

サーバーは要求のたびに load() を呼ぶ（mtime が同じなら読み直さない）ので、roots・exclude・hidden・allowed_peers は再起動なしで効く。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from app.config import ModelShareConfig, data_dir, get_config

FIELDS = ("enabled", "host", "port", "roots", "exclude", "hidden", "allowed_peers")
_lock = threading.Lock()
_cache: tuple[tuple[int, int] | None, ModelShareConfig] | None = None


def settings_path() -> Path:
    return data_dir() / "model-share" / "settings.json"


def _read_overlay() -> tuple[tuple[int, int] | None, dict]:
    p = settings_path()
    try:
        st = p.stat()
    except OSError:
        return None, {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return (st.st_mtime_ns, st.st_size), {}
    return (st.st_mtime_ns, st.st_size), {k: v for k, v in raw.items() if k in FIELDS} if isinstance(raw, dict) else {}


def load() -> ModelShareConfig:
    global _cache
    key, overlay = _read_overlay()
    with _lock:
        if _cache is not None and _cache[0] == key and key is not None:
            return _cache[1]
        base = get_config().model_share.model_dump()
        base.update(overlay)
        try:
            cfg = ModelShareConfig.model_validate(base)
        except ValueError:
            cfg = get_config().model_share  # 壊れた上書きは使わない（既定へ戻す）
        _cache = (key, cfg)
        return cfg


def save(cfg: ModelShareConfig) -> None:
    """全項目を原子的に書く（0600 ではなく 0644。秘密は入っていない）。"""
    p = settings_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".settings-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(cfg.model_dump(), f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
