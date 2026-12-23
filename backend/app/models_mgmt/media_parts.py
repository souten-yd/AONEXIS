"""LLM へ渡す会話の部品（文章・画像）を、許す形だけに揃える。

推論サーバーには、本文に書かれた場所を自分で読みに行く物がある。断る形を数え上げると漏れるので、許す形だけを決める:
文章と、要求の中に入った画像（data:image/…;base64）。ほかの種類は断り、余分な欄は落とす。
通す所: Add-on の AI（全ランタイム）と、MLX へ送る全部の出口（ゲートウェイ・runtime_provider）。
"""
from __future__ import annotations

import base64
import binascii
import re
from typing import Any

_TEXT = ("text", "input_text", "output_text")
_IMAGE = ("image_url", "input_image")
_DATA_IMAGE = re.compile(r"data:image/[a-z0-9.+-]+;base64,")


def _part(part: Any) -> dict[str, Any]:
    kind = part.get("type") if isinstance(part, dict) else None
    if kind in _TEXT and isinstance(part.get("text"), str):
        return {"type": "text", "text": part["text"]}
    if kind in _IMAGE:
        value = part.get("image_url")
        url = value.get("url") if isinstance(value, dict) else value
        head = _DATA_IMAGE.match(url) if isinstance(url, str) else None
        if head is None:
            raise ValueError("画像は、要求の中に入れたもの（data:image/…;base64）だけを使えます")
        try:
            raw = base64.b64decode(url[head.end():], validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("画像の base64 が不正です") from exc
        if not raw:
            raise ValueError("画像が空です")
        return {"type": "image_url", "image_url": {"url": url}}
    raise ValueError("使えるのは文章と画像だけです")


def only_text_and_own_images(messages: Any) -> list[dict[str, Any]]:
    """許す形だけの会話を新しく作って返す。1 つでも外れたら、理由つきの ValueError。"""
    if not isinstance(messages, list) or not all(isinstance(item, dict) for item in messages):
        raise ValueError("messages の形が不正です")
    out = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            message = {**message, "content": [_part(part) for part in content]}
        elif content is not None and not isinstance(content, str):
            raise ValueError("content は文章か、部品の一覧にしてください")
        out.append(message)
    return out
