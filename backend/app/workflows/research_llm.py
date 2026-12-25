"""調査の LLM の返事を読む共通部品（JSON の取り出しと、返事の形の書き方）。"""
from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from typing import Any

Complete = Callable[..., Awaitable[str]]


def parse_json(text: str) -> Any:
    decoder = json.JSONDecoder()
    for m in re.finditer(r"[\{\[]", text or ""):
        try:
            return decoder.raw_decode(text[m.start():])[0]
        except json.JSONDecodeError:
            continue
    raise ValueError("JSON がありません")


def obj(props: dict, required: list[str]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": required, "properties": props}
