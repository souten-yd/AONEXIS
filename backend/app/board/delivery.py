"""板の配達の見回り: 送り箱の送信と、取得中の仕事の期限の延長。**表・控えのどちらの機械でも動く**（docs/design-board-and-cli.md 2.2）。

- 前は news_loop（表の機械だけ）の中にあった。控えの機械で書いた分は、書いた直後の 1 回が届かないと、次に誰かが書くまで貯まったままだった。
- 出来事を**作る**側（events・pitfalls_tick）は news_loop に残す（2 台が同じ出来事を作らない）。ここは、既に箱にある物を運ぶだけなので、何台で動いても 2 度載らない（uid が鍵）。
- 起動の少し後に 1 回、実行の無くなった受け持ちを手放す（再起動で実行は中断になる。持ったままだと、期限の 15 分が切れるまで同じ仕事を配り直せない）。
- 待ちも取得も無ければ通信しない。試験では動かさない（CONTROL_DECK_NEWS_AUTO=0）。検証用の実体（CONTROL_DECK_ISOLATED=1）でも動かさない（main.py）。
"""
from __future__ import annotations

import asyncio
import logging
import os

from app.board import heartbeat, outbox

logger = logging.getLogger("control_deck.board.delivery")

FIRST_DELAY_SECONDS = 20.0
TICK_SECONDS = 60.0


def _on() -> bool:
    """CONTROL_DECK_BOARD_AUTO が 1 なら動かす・0 なら止める。決めていなければ、ニュースの見回りと同じ（試験の CONTROL_DECK_NEWS_AUTO=0 で止まる）。"""
    own = os.environ.get("CONTROL_DECK_BOARD_AUTO")
    return own == "1" if own in ("0", "1") else os.environ.get("CONTROL_DECK_NEWS_AUTO") != "0"


async def tick() -> None:
    try:
        await outbox.tick()
    except Exception:  # noqa: BLE001
        logger.exception("掲示板の送り箱の送信に失敗しました")
    try:
        await heartbeat.tick()
    except Exception:  # noqa: BLE001
        logger.exception("掲示板の期限の延長に失敗しました")


async def loop() -> None:
    await asyncio.sleep(FIRST_DELAY_SECONDS)
    first = True
    while True:
        if _on():
            if first:
                first = False
                try:
                    from app.board import swarm_claim

                    await asyncio.to_thread(swarm_claim.release_orphans)
                except Exception:  # noqa: BLE001
                    logger.exception("実行の無い受け持ちを手放せませんでした")
            await tick()
        await asyncio.sleep(TICK_SECONDS)
