"""決まった時刻の指示書（.timer）が無い OS（macOS）で、本体が端末の予約の時刻を見る。

時刻が来たら Linux と同じ worker の処理（trigger_schedule）を呼ぶ。実行そのものは本体の外で動く。
本体が止まっている間に過ぎた予約は、「逃したら後で実行」（run_if_missed）のときだけ、次に起動したときに動かす。
Mac が眠っていた間に過ぎた予約は、起きたときに動かす（systemd の timer と同じ）。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app.database import SessionLocal
from app.models import TerminalAutomationSchedule

logger = logging.getLogger("control_deck.terminals.clock")
INTERVAL_SECONDS = 1.0


def tick(started: datetime, now: datetime) -> list[int]:
    """時刻の来た予約を動かし、その番号を返す。started は本体が時刻を見始めた時。"""
    from app.terminals import automation, automation_worker

    fired = []
    with SessionLocal() as db:
        rows = db.execute(select(TerminalAutomationSchedule).where(
            TerminalAutomationSchedule.enabled.is_(True), TerminalAutomationSchedule.status == "SCHEDULED",
            TerminalAutomationSchedule.next_run_at <= now,
        )).scalars().all()
        for row in rows:
            due = row.next_run_at if row.next_run_at.tzinfo else row.next_run_at.replace(tzinfo=timezone.utc)
            if due >= started or row.run_if_missed:
                fired.append(row.id)
            else:
                row.last_result = "MISSED"
                automation.advance_schedule(row, now)
        db.commit()
    for schedule_id in fired:
        automation_worker.trigger_schedule(schedule_id)
    return fired


async def schedule_clock_loop() -> None:
    started = datetime.now(timezone.utc)
    while True:
        try:
            await asyncio.to_thread(tick, started, datetime.now(timezone.utc))
        except Exception:  # noqa: BLE001 - 1 回の失敗で時計を止めない
            logger.exception("端末の予約の時刻を確かめられません")
        await asyncio.sleep(INTERVAL_SECONDS)
