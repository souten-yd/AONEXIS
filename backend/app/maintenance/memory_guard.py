"""常駐プロセスのメモリを、glibc の保持から守る（スレッドごとの arena の肥大と、返らない空き領域）。

2026-12-06 の実測（本番 control-deck-web）: 再起動直後 0.4 GB の RSS が数時間で 2 GB 台へ伸びる。伸びは Python の
オブジェクトではなく glibc の malloc が持つ **スレッドごとの arena**（64 MB 境界の匿名メモリ）の積み上がりで、
asyncio.to_thread の worker・SQLite・numpy の一時領域が、解放した後も arena の中に残って OS へ返らなかった
（5 分の同期のたびに各 arena が 7〜9 MB ずつ増え、約 25 分で匿名メモリ +76 MB。smaps の 12 本の arena が増えた）。
同じ負荷を模した試験（20 スレッド・SQLite の読み・JSON の作り直し）で、素のまま 243 MB・arena を 2 本に絞る 209 MB・
さらに定期の malloc_trim で 43 MB。サーバーモードの drop-in（MALLOC_ARENA_MAX=2）は環境変数なので、入れていない本番には効かない。
そのため環境変数に頼らず、起動の最初に mallopt で arena の数を絞り、定期に malloc_trim で空きを返す。OS ごとの呼び方は app/platforms（macOS は arena の指定が無く、
malloc_zone_pressure_relief で空きだけ返す）。
"""
from __future__ import annotations

import asyncio
import logging
import os

from app.platforms import host

logger = logging.getLogger("control_deck.memory_guard")

ARENA_MAX = 2
TRIM_INTERVAL_SECONDS = 300
LOG_FREED_MB = 32          # この大きさ以上を返せたときだけ記録する（普段は静か）
WARN_ANON_MB = 2048        # 返した後でもこれ以上の匿名メモリが残るなら、保持（本物の増え）として警告する


def limit_arenas(count: int = ARENA_MAX) -> bool:
    """スレッドごとの arena の数を絞る。他の thread を作る前（起動の最初）に呼ぶ。環境変数 MALLOC_ARENA_MAX があればそちらを尊重する。"""
    if os.environ.get("MALLOC_ARENA_MAX"):
        return False
    return host.limit_malloc_arenas(count)


def anon_mb() -> float | None:
    """このプロセスだけが使っているメモリ（Linux は RssAnon、macOS は USS）。取れなければ None。"""
    used = host.private_memory()
    return None if used is None else used / 2**20


def trim() -> dict:
    """空きを OS へ返す。{"freed_mb", "anon_mb", "supported"}。"""
    before = anon_mb()
    if not host.release_free_memory():
        return {"supported": False, "freed_mb": 0.0, "anon_mb": before}
    after = anon_mb()
    freed = (before - after) if before is not None and after is not None else 0.0
    return {"supported": True, "freed_mb": round(max(freed, 0.0), 1), "anon_mb": None if after is None else round(after, 1)}


def report(result: dict) -> None:
    """trim の結果を記録する。返せた量が大きいときと、返しても大きいまま残るとき（本物の保持）だけ。"""
    if result["freed_mb"] >= LOG_FREED_MB:
        logger.info("メモリの空きを OS へ返しました: %.0f MB（残り 匿名 %s MB）", result["freed_mb"], result["anon_mb"])
    if result["anon_mb"] is not None and result["anon_mb"] >= WARN_ANON_MB:
        logger.warning("空きを返しても匿名メモリが %.0f MB あります。Python 側の保持（キャッシュ・溜め込み）の疑い", result["anon_mb"])


async def trim_loop(interval: float = TRIM_INTERVAL_SECONDS) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            report(await asyncio.to_thread(trim))
        except Exception:  # noqa: BLE001 - 見張りの不具合で本体を止めない
            logger.exception("メモリの空きを返せませんでした")
