"""端末の予約の時計（app/terminals/automation_clock）。

目的: 決まった時刻の指示書（.timer）が無い OS（macOS）でも、端末の予約が時刻どおりに 1 回だけ動くこと。
根拠: 2026-12-22、Mac では systemd の timer を登録できず、予約を作れなかった。
対象: 時刻の来た予約だけを動かす・止めた予約は動かさない・本体が止まっていた間に過ぎた予約の扱い（run_if_missed）・Linux の指示。
評価: 実行の開始は記録だけに置き換え、データベースの予約を本物の時計の処理へ通す。
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.database import SessionLocal
from app.models import TerminalAutomationSchedule, User
from app.platforms import host
from app.terminals import automation_clock, automation_systemd, automation_worker

NOW = datetime(2026, 12, 23, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def schedule(admin_client, monkeypatch):
    started: list[int] = []
    monkeypatch.setattr(host, "unit_timers", False, raising=False)      # 時計を使う OS として試す（Linux で本物の timer を登録しない）
    monkeypatch.setattr(automation_worker, "trigger_schedule", lambda i: started.append(i))
    made: list[int] = []

    def make(minutes: float, **over) -> int:
        with SessionLocal() as db:
            row = TerminalAutomationSchedule(**{
                "name": f"clock-{len(made)}-{minutes}", "snippet_ids_json": "[]", "mode": "detached", "working_directory": "/tmp", "recurrence": "daily",
                "next_run_at": NOW + timedelta(minutes=minutes), "timezone": "UTC", "run_if_missed": True, "timeout_seconds": 60, "enabled": True,
                "status": "SCHEDULED", "created_by": db.query(User).first().id, **over})
            db.add(row)
            db.commit()
            made.append(row.id)
            return row.id

    yield make, started
    with SessionLocal() as db:
        db.query(TerminalAutomationSchedule).filter(TerminalAutomationSchedule.id.in_(made)).delete()
        db.commit()


def test_only_due_and_enabled_schedules_run(schedule):
    make, started = schedule
    due = make(-0.01)
    make(5)
    make(-0.01, enabled=False, status="PAUSED")
    assert automation_clock.tick(NOW - timedelta(minutes=1), NOW) == [due] == started


def test_schedules_missed_while_stopped_follow_their_setting(schedule):
    """本体が止まっていた間に過ぎた予約: run_if_missed なら今動かし、そうでなければ「逃した」と記録して次の回へ進む。"""
    make, started = schedule
    late, skipped = make(-30), make(-30, run_if_missed=False)
    automation_clock.tick(NOW, NOW)
    assert started == [late]
    with SessionLocal() as db:
        row = db.get(TerminalAutomationSchedule, skipped)
        assert row.last_result == "MISSED" and row.next_run_at.replace(tzinfo=timezone.utc) > NOW


@pytest.mark.parametrize(("timers", "first"), [(True, "systemd-run"), (False, "/tools/systemd-run")])
def test_the_detached_run_keeps_the_linux_command(monkeypatch, timers, first):
    """Linux の argv の先頭は今までどおり名前のまま。timer の無い OS だけ、同じ指定を読む道具へ渡す。"""
    seen: list[list[str]] = []
    monkeypatch.setattr(host, "unit_timers", timers, raising=False)
    monkeypatch.setattr(host, "tool", lambda name: f"/tools/{name}", raising=False)
    monkeypatch.setattr(automation_systemd, "_venv_python", lambda: "/venv/python")
    monkeypatch.setattr(automation_systemd.subprocess, "run", lambda argv, **_: seen.append(argv) or type("R", (), {"returncode": 0, "stderr": "", "stdout": ""}))
    run = type("Run", (), {"id": 7, "unit_name": "control-deck-terminal-automation-run-7", "timeout_seconds": 60})()
    automation_systemd.launch_run(run)
    assert seen[0][:3] == [first, "--user", "--quiet"]
