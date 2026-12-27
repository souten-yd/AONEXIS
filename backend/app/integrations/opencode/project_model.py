"""プロジェクトごとに、最後に使ったモデル（会話のモデルの id）。次にそのプロジェクトで会話を始めるときの、初めの値にする。

利用者が選んで頼んだ回だけを覚える。置き場は、プロジェクトのある機械の data（integration の project-models.json）。どの端末・
どの機械の画面から開いても同じになる。プロジェクトの中には置かない: 箱の中の AI はプロジェクトに書けるので、外部のモデルへ
自分で切り替えられてしまうため（usb.py と同じ考え方）。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

MAX_ROWS = 500
_lock = threading.Lock()


def _store() -> Path:
    from app.integrations.opencode import provider

    return provider._integration_dir() / "project-models.json"  # noqa: SLF001


def load() -> dict[str, str]:
    """{プロジェクトのパス: モデルの id}。読めなければ空。"""
    try:
        raw = json.loads(_store().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, str)} if isinstance(raw, dict) else {}


def remember(project: Path, model: str) -> None:
    key, model = str(project.resolve()), str(model or "").strip()[:200]
    if not model:
        return
    with _lock:
        rows = load()
        if rows.get(key) == model:
            return
        rows.pop(key, None)
        rows[key] = model                                     # 新しい物ほど後ろ
        rows = {k: v for k, v in rows.items() if k == key or Path(k).is_dir()}
        path = _store()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(list(rows.items())[-MAX_ROWS:]), ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
