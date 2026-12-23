"""固定の取得先からファイルを置く部品（上限つきの同期・大きさと SHA-256 を照合する非同期）。

目的: 配布物・モデルの取得で「流して書く・大きすぎたら止める・照合してから置く」を機能ごとに書き写さない。
宛先の検査は web_collector/egress（https・許可ホスト・リダイレクトの各段・検査済みの IP）のまま。ここは検査を足しも減らしもしない。
使う所: features の android_sdk・lean_toolchain・playwright_browsers・release_bundle、companion/apps（同期）／
workflows の asr・cpu_reranker、speech/supertonic（非同期）。形の違う物（続きから取る hf・cpu_llm、大きさが分からない release_assets）は対象外。
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Callable, Iterable

import httpx

from app.web_collector import egress

CHUNK = 1024 * 1024
USER_AGENT = {"User-Agent": "ControlDeck"}


class TooLarge(egress.EgressRejected):
    """取得が上限を超えたので止めた。"""


class Mismatch(RuntimeError):
    """置く前の照合（大きさ・SHA-256）が合わなかった。"""


def pinned_download_sync(url: str, destination: Path, *, hosts: Iterable[str], limit: int, timeout: float = 60,
                         headers: dict | None = None, overwrite: bool = False) -> int:
    """固定ホストの 1 ファイルを destination へ流して書く（メモリに載せない）。書いた大きさを返す。上限を超えたら TooLarge。
    中身の照合・途中の物の片付けは呼び出し側（置き場ごとに決まりが違う）。overwrite=False は、既にあれば FileExistsError。"""
    with egress.pinned_stream_sync(url, hosts=hosts, headers=headers or USER_AGENT, timeout=timeout) as response:
        if int(response.headers.get("content-length") or 0) > limit:
            raise TooLarge(f"取得が上限（{limit} バイト）を超えました")
        written = 0
        with destination.open("wb" if overwrite else "xb") as stream:
            for chunk in response.iter_bytes(CHUNK):
                written += len(chunk)
                if written > limit:
                    raise TooLarge(f"取得が上限（{limit} バイト）を超えました")
                stream.write(chunk)
        return written


async def pinned_download(client: httpx.AsyncClient, url: str, target: Path, part: Path, *, size: int, sha256: str,
                          on_chunk: Callable[[int], None]) -> str:
    """1 ファイルを part へ取り、大きさと SHA-256 を照合してから target へ置く。計算した SHA-256 を返す。合わなければ Mismatch。
    client は egress.pinned_client で作った物を渡す（宛先の検査はその中）。part は呼び出し側が置き場の中と確かめた道。
    sha256 が空なら大きさだけ照合する（上流に値が無いとき。計算値は呼び出し側が記録する）。失敗・取り消しでは part を残さない。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    part.unlink(missing_ok=True)
    digest = hashlib.sha256()
    received = 0
    try:
        async with client.stream("GET", url) as response:
            response.raise_for_status()
            with part.open("wb") as stream:
                def store(data: bytes) -> None:
                    stream.write(data)
                    digest.update(data)

                async for chunk in response.aiter_bytes(CHUNK):
                    await asyncio.to_thread(store, chunk)
                    received += len(chunk)
                    on_chunk(len(chunk))
        if received != size or (sha256 and digest.hexdigest() != sha256):
            raise Mismatch(f"{target.name} のサイズまたは SHA-256 が一致しません")
        part.replace(target)
        return digest.hexdigest()
    except BaseException:
        part.unlink(missing_ok=True)
        raise
