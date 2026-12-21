"""外部モデルの入出力上限。提供元の一覧を優先し、端末の OpenCode カタログで補う。通信しない。"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path


def positive(value: object) -> int | None:
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


def parse(item: dict) -> tuple[int | None, int | None]:
    top = item.get("top_provider")
    context = (positive(item.get("max_input_tokens")) or positive(item.get("inputTokenLimit"))
               or positive(item.get("context_length")) or positive(item.get("context_window")))
    output = (positive(item.get("outputTokenLimit")) or positive(item.get("max_output_tokens"))
              or (positive(top.get("max_completion_tokens")) if isinstance(top, dict) else None)
              or positive(item.get("max_tokens")))
    return context, output


@lru_cache(maxsize=4)
def _catalog(path: Path, modified: int) -> dict:
    data = json.loads(path.read_bytes())
    return data if isinstance(data, dict) else {}


def local(provider: str, model: str) -> tuple[int | None, int | None]:
    """提供元とモデルが共に一致したときだけ使う。任意の送信先は対象外。"""
    if provider == "custom":
        return None, None
    path = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "opencode/models.json"
    try:
        catalog = _catalog(path, path.stat().st_mtime_ns)
        limit = catalog["google" if provider == "gemini" else provider]["models"][model]["limit"]
        return positive(limit.get("context")), positive(limit.get("output"))
    except (OSError, ValueError, AttributeError, TypeError, KeyError):
        return None, None
