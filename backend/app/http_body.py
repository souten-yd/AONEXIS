"""ほかの機械の答えを、上限まで読む。

httpx の `aread()` と `response.json()` は、終わらない答えも、開くと膨らむ圧縮も、全部メモリに入れる。
答えを信じられない相手（借りている機械・手元の画面で使う機械）には、流したまま受けて、ここで読む。
"""
from __future__ import annotations

import json
import zlib
from typing import Any

import httpx


class TooLarge(Exception):
    """答えが上限を超えた（圧縮を開いた後の大きさも数える）。残りは読んでいない。"""


async def whole(answer: httpx.Response, limit: int) -> httpx.Response:
    """流れのままの答えを limit まで読み、読み終えた答えにして返す。圧縮は gzip だけを、上限までしか開かない。"""
    body = bytearray()
    async for chunk in answer.aiter_raw():
        body += chunk
        if len(body) > limit:
            raise TooLarge
    packed = answer.headers.get("content-encoding", "identity").strip().lower()
    if packed == "gzip":
        opened = zlib.decompressobj(31)
        try:
            body = opened.decompress(body, limit + 1)
        except zlib.error as exc:
            raise httpx.DecodingError("答えの圧縮を開けません", request=answer.request) from exc
        if len(body) > limit:
            raise TooLarge
        if not opened.eof:
            raise httpx.DecodingError("答えの圧縮が途中で終わっています", request=answer.request)
    elif packed != "identity":
        raise httpx.DecodingError(f"頼んでいない圧縮です: {packed[:40]}", request=answer.request)
    headers = [(key, value) for key, value in answer.headers.raw if key.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")]
    return httpx.Response(answer.status_code, headers=headers, content=bytes(body), request=answer.request)


def json_of(data: bytes | bytearray) -> Any:
    """JSON を読む。読めなければ None（深すぎる入れ子は、ValueError ではなく RecursionError になる）。"""
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        return None
