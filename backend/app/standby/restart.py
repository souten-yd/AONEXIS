"""入れ替えの支度 → 会話が終わるのを待つ → 起動し直す。交代（控え）と、戻す（司令塔）の両方が使う。"""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

from app.addons.lending import LendError as StandbyError
from app.config import data_dir
from app.standby import swap

logger = logging.getLogger("control_deck.standby")
CHAT_WAIT_SECONDS = 120
_LOCK = threading.Lock()
_held: Any = None


def begin(work: dict[str, Any], prepare: Callable[[Callable[[str], None]], None], commit: Callable[[], None] = lambda: None) -> threading.Thread:
    """裏で始める。work に様子（state・message）を書く。commit は、支度と会話の待ちが終わり、入れ替えを決める直前に 1 回呼ぶ。"""
    if not _LOCK.acquire(blocking=False):
        raise StandbyError(409, "switching", "もう入れ替えの途中です")

    def say(message: str) -> None:
        work.update(state="running", message=message)

    def run() -> None:
        try:
            say("始めています")
            prepare(say)
            say("動いている会話が終わるのを待っています")
            gate = _gate()
            try:
                commit()
                swap.arm()
                say("起動し直しています")
                if not _restart():
                    work.update(state="restart", message="支度ができました。AONEXIS を起動し直すと、入れ替わります")
            except BaseException:
                gate.close()
                raise
            global _held
            _held = gate                                   # 起動し直すまで、新しい会話を始めさせない
        except StandbyError as exc:
            _failed(work, str(exc))
        except Exception as exc:  # noqa: BLE001 - 理由を画面へ出し、いまのデータのまま動き続ける
            logger.exception("入れ替えの支度に失敗しました")
            _failed(work, f"入れ替えの支度に失敗しました（{type(exc).__name__}）")
        finally:
            _LOCK.release()

    work.clear()
    say("始めています")
    thread = threading.Thread(target=run, daemon=True, name="standby-swap")
    thread.start()
    return thread


def _failed(work: dict[str, Any], reason: str) -> None:
    if swap.state().get("step") == "ready":
        swap.discard()
    work.update(state="failed", message=reason)


def _gate() -> Any:
    from app.maintenance import update_gate

    until = time.monotonic() + CHAT_WAIT_SECONDS
    while (handle := update_gate.try_acquire(data_dir().resolve() / "updates", update=True)) is None:
        if time.monotonic() > until:
            raise StandbyError(409, "chat_running", "会話か更新が続いているので、いったんやめました。終わってから、もう一度押してください")
        time.sleep(0.5)
    return handle


def _restart() -> bool:
    """自分で起動し直す。常駐していない起動（検証用など）では False。"""
    from app.config import updates_itself
    from app.maintenance.self_update import _cmd
    from app.platforms import host

    if not updates_itself() or not host.web_active(_cmd):
        return False
    threading.Thread(target=lambda: host.restart_web(_cmd, confirm=False), daemon=True, name="standby-restart").start()
    return True


def reset_for_tests() -> None:
    global _held
    if _held is not None:
        _held.close()
    _held = None
