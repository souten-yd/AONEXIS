"""本体の終了（停止の合図の後）を、止まらずに終わらせる仕組み。

実測（2026-11-29 本番・72 時間で 18 回）: systemd の SIGTERM の後、lifespan の終了は済むのに、
プロセスが落ちない。主 thread が `threading._shutdown`（止まらない thread の join）で待ち、
その間 event loop も ping も無く、`WatchdogSec=30` に ABRT された。待たせていたのは
anyio の worker thread で走る同期の API（リーダーの MCP `wait` は最大 600 秒ブロックする）。

直し方は 3 つ。
- 終了の印（このモジュールの Event）を持ち、ブロックして待つ側（`wait` の道具など）がそれを見て早く戻る。
- 終了中は新しい to_thread・通知を始めない（`is_shutting_down()` を見る）。
- それでも残る thread のために、終了の見張り（`start_exit_guard`）が上限時間だけ watchdog へ ping を
  送り続け、超えたら全 thread の stack を記録して強制終了する（本当に固まったら落ちる。ただし systemd の
  ABRT ではなく、こちらの記録つきで。stop の TimeoutStopSec の手前）。
"""
from __future__ import annotations

import asyncio
import faulthandler
import logging
import os
import sys
import threading
import time

logger = logging.getLogger("control_deck.shutdown")

# 終了の印を立ててから、残りの thread を待つ上限（秒）。uvicorn の timeout_graceful_shutdown（30 秒）の後なので、
# systemd の既定 TimeoutStopSec（90 秒）に対し 30 + この値 < 90 とする。
EXIT_GUARD_SECONDS = 25.0

_event = threading.Event()
_signaled = threading.Event()
_generation = 0


def signaled() -> None:
    """停止の合図（SIGTERM など）が届いた印を立てる（signal_origin の見張り）。終了の印（begin）は、uvicorn が接続を閉じ終えた後の
    lifespan の後始末で立つので、それまでの間に失敗した仕事を「停止のため」と見分けるために、先にこれを立てる。"""
    _signaled.set()


def is_stopping() -> bool:
    """停止の合図が届いたか、終了を始めたか。この間の失敗は、仕事そのものの失敗でなく、止まるための中断として扱う。"""
    return _signaled.is_set() or _event.is_set()


def begin() -> None:
    """終了を始めた印を立てる（lifespan の後始末の先頭）。"""
    _event.set()


def reset() -> None:
    """同じプロセスで lifespan を繰り返す試験のために戻す。"""
    global _generation
    _generation += 1   # 前の見張りを無効にする
    _event.clear()
    _signaled.clear()


def is_shutting_down() -> bool:
    return _event.is_set()


def sleep(seconds: float) -> bool:
    """seconds 待つ。終了の印が立ったらすぐ戻って True を返す（ブロックする同期処理の待ちに使う）。"""
    return _event.wait(seconds)


def _guard(limit: float, generation: int) -> None:
    from app.maintenance.watchdog import sd_notify

    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        time.sleep(0.5)
        if generation != _generation:
            return
        sd_notify("WATCHDOG=1")   # 終了を待っている間は、固まったのではないので落とさない
    if generation != _generation:
        return
    logger.error("終了処理が %.0f 秒で終わらなかった。残った thread の stack を記録して強制終了する", limit)
    faulthandler.dump_traceback(file=sys.stderr, all_threads=True)
    sys.stderr.flush()
    os._exit(0)   # 更新・再起動の停止なので正常終了の扱い（Restart=on-failure の対象にしない）


def start_exit_guard(limit: float = EXIT_GUARD_SECONDS, *, force: bool = False) -> bool:
    """終了の見張りを始める。systemd の watchdog が有効なとき（本番）だけ。試験・開発では強制終了しない。"""
    from app.maintenance.watchdog import watchdog_enabled

    if not (force or watchdog_enabled()):
        return False
    threading.Thread(target=_guard, args=(limit, _generation), name="exit-guard", daemon=True).start()
    return True


async def bounded(name: str, awaitable, limit: float) -> bool:
    """後始末の 1 手に上限を付ける。止まっても例外でも次の手へ進む（終了を止めない）。終われば True。

    to_thread の中身は止められないが、await は limit で外れるので event loop は塞がれない。"""
    try:
        await asyncio.wait_for(awaitable, timeout=limit)
    except (TimeoutError, asyncio.TimeoutError):
        logger.warning("終了処理「%s」が %.0f 秒で終わらなかった。先へ進む", name, limit)
        return False
    except Exception:  # noqa: BLE001 - 終了を止めない
        logger.exception("終了処理「%s」に失敗しました", name)
        return False
    return True
