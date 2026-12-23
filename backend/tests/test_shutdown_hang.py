"""終了処理で本体が落ちない試験（2026-11-29）。

目的: 更新の再起動（SIGTERM）のあと、止まらない thread が残っても本体が watchdog に ABRT されず、上限時間内に記録つきで終わること。
- 終了の印で、ブロックして待つ側（リーダーの MCP wait）が待たずに返る。終了中の通知は何もせず例外を出さない。
- 止まる後始末（to_thread）に上限を付け、その間も event loop が回る。
- 非 daemon の thread が残っても、終了の見張りが上限で stack を記録して落ちる。
- 診断で「上限で強制終了」と ABRT を見分けられる。
根拠: 2026-11-29 本番の診断レポート。再起動 62 回中 18 回が `Failed with result 'watchdog'`（ABRT）。04:01 の記録で、lifespan の終了後に
主 thread が `threading._shutdown` で待ち、anyio の worker thread の `leader_mcp.tool_wait`（最大 600 秒）が残っていた（docs/ISSUES.md）。
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import threading
import time

import pytest

from app.maintenance import shutdown


@pytest.fixture(autouse=True)
def _reset():
    shutdown.reset()
    yield
    shutdown.reset()


def test_sleep_returns_at_once_when_shutting_down():
    started = time.monotonic()
    threading.Timer(0.2, shutdown.begin).start()
    assert shutdown.sleep(30) is True
    assert time.monotonic() - started < 3


def test_blocking_wait_tool_returns_when_shutdown_begins(monkeypatch):
    """リーダーの wait（最大 600 秒）は、終了の印で待たずに返る。"""
    from app.commander import leader_mcp

    task = {"id": 1}
    team = {"leader_run": {"status": "running"}, "git": {}}
    monkeypatch.setattr(leader_mcp, "_read", lambda team_id: team)
    monkeypatch.setattr(leader_mcp, "_find", lambda t, rid: task)
    monkeypatch.setattr(leader_mcp, "task_state", lambda t: "running")
    monkeypatch.setattr(leader_mcp, "_has_unread", lambda t: False)
    monkeypatch.setattr(leader_mcp, "_mark_collected", lambda *a, **k: None)
    monkeypatch.setattr(leader_mcp, "_result", lambda *a, **k: {})
    monkeypatch.setattr(leader_mcp, "_take_notes", lambda team_id: [])
    box: dict = {}

    def run():
        started = time.monotonic()
        box["out"] = leader_mcp.tool_wait("t", {"run_ids": ["1"], "timeout_s": 120})
        box["seconds"] = time.monotonic() - started

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    time.sleep(0.3)
    assert worker.is_alive()
    shutdown.begin()
    worker.join(5)
    assert not worker.is_alive()
    assert box["out"]["timed_out"] is True


def test_notification_while_shutting_down_does_nothing_and_does_not_raise(monkeypatch):
    from app.alerts import notify
    from app.commander import team_watch

    called = []

    async def fake_send(*a, **k):
        called.append(a)

    monkeypatch.setattr(notify, "send_notification", fake_send)
    shutdown.begin()
    asyncio.run(team_watch.send("t", "m"))
    assert called == []


def test_bounded_step_does_not_block_the_loop_and_keeps_going():
    """止まる後始末（to_thread）が上限で外れ、その間も loop は回る。"""
    release = threading.Event()

    async def scenario():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        tick = asyncio.create_task(ticker())
        started = time.monotonic()
        ok = await shutdown.bounded("止まる手", asyncio.to_thread(release.wait, 30), 0.5)
        elapsed = time.monotonic() - started
        tick.cancel()
        return ok, elapsed, ticks

    try:
        ok, elapsed, ticks = asyncio.run(scenario())
    finally:
        release.set()
    assert ok is False
    assert elapsed < 3
    assert ticks >= 5   # 待っている間も loop が動いた


def test_exit_guard_kills_a_process_stuck_in_thread_join():
    """止まらない thread が残っても、上限で stack を記録して落ちる（ABRT を待たない）。"""
    code = textwrap.dedent("""
        import threading, time
        from app.maintenance import shutdown
        threading.Thread(target=time.sleep, args=(120,), name="stuck-worker").start()  # 非 daemon
        shutdown.begin()
        shutdown.start_exit_guard(1.0, force=True)
    """)
    started = time.monotonic()
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, cwd=".")
    assert time.monotonic() - started < 15
    assert proc.returncode == 0
    assert "強制終了する" in proc.stderr
    assert "stuck-worker" in proc.stderr or "time.sleep" in proc.stderr or "Thread" in proc.stderr


def test_exit_guard_is_off_without_systemd_watchdog(monkeypatch):
    monkeypatch.delenv("WATCHDOG_USEC", raising=False)
    assert shutdown.start_exit_guard(0.1) is False


def test_diagnostics_tells_forced_exit_from_watchdog_abort(monkeypatch):
    """直ったかを見分ける: 上限で落ちたものは「終了処理が上限で強制終了」。ABRT は従来の分類のまま。"""
    from app.diagnostics import journal

    t = 1_700_000_000.0
    systemd = [
        {"ts": t, "message": "Stopping control-deck-web.service - Ubuntu Control Deck Web...", "unit": "control-deck-web.service"},
        {"ts": t + 60, "message": "Started control-deck-web.service - Ubuntu Control Deck Web.", "unit": "control-deck-web.service"},
    ]
    forced = [{"ts": t + 55, "message": "終了処理が 25 秒で終わらなかった。残った thread の stack を記録して強制終了する", "unit": ""}]

    def fake(args, since, timeout=30):
        return forced if "-g" in args else systemd

    monkeypatch.setattr(journal, "_journal", fake)
    monkeypatch.setattr(journal.host, "has_systemd", True, raising=False)      # systemd の記録の読み方の試験
    assert [r["cause"] for r in journal.unit_events(t - 1)["restarts"]] == ["終了処理が上限で強制終了"]
