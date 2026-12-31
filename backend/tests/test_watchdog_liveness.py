"""systemd watchdog は「プロセスが生きているか」を見る。

健全性の確認を既定の executor で回していたため、`asyncio.to_thread` を使う他の
処理（モデルの起動・停止、重みのハッシュ計算）で埋まると確認が順番待ちになり、
その間 ping が出せなかった。プロセスは生きているのに systemd から見ればハングで、
SIGABRT で落とされる。実測で 3 日に 68 回。落ちれば繋いでいる画面は切れ、走って
いた生成も道連れになる。
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.maintenance import watchdog

BACKEND = Path(__file__).resolve().parents[1]


def test_the_health_check_does_not_share_the_default_executor():
    """共有プールが埋まっても確認は動く。"""
    source = inspect.getsource(watchdog.watchdog_loop)
    assert "ThreadPoolExecutor(max_workers=1" in source
    assert "asyncio.to_thread(is_healthy)" not in source


def test_a_slow_check_does_not_kill_the_process(monkeypatch):
    """確認が返らないだけで落とさない。この loop が動けている＝生きている。"""
    sent: list[str] = []
    monkeypatch.setenv("WATCHDOG_USEC", str(4 * 1_000_000))
    monkeypatch.setattr(watchdog, "sd_notify", lambda message: sent.append(message) or True)

    def never_returns() -> bool:
        import time

        time.sleep(30)
        return True

    monkeypatch.setattr(watchdog, "is_healthy", never_returns)

    async def scenario():
        task = asyncio.create_task(watchdog.watchdog_loop())
        await asyncio.sleep(3.0)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    assert "WATCHDOG=1" in sent


def test_an_unhealthy_answer_still_stops_the_ping(monkeypatch):
    """本当に駄目なときは従来どおり黙り、systemd の再起動へ委ねる。"""
    sent: list[str] = []
    monkeypatch.setenv("WATCHDOG_USEC", str(4 * 1_000_000))
    monkeypatch.setattr(watchdog, "sd_notify", lambda message: sent.append(message) or True)
    monkeypatch.setattr(watchdog, "is_healthy", lambda: False)
    monkeypatch.setattr(watchdog, "health_checks", lambda: {"database": {"ok": False, "detail": "x"}})

    async def scenario():
        task = asyncio.create_task(watchdog.watchdog_loop())
        await asyncio.sleep(0.5)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    assert sent == []


HANG = """
import asyncio, ctypes, sys, threading
from app import server
from app.maintenance import watchdog


def held_the_gil():
    print("READY", flush=True)
    ctypes.PyDLL(None).usleep(60_000_000)      # PyDLL は GIL を放さずに C を呼ぶ


async def scenario():
    ticker = asyncio.create_task(watchdog._loop_ticker())
    watchdog._STALL_SECONDS = 0.5
    watchdog.start_stall_watcher()
    threading.Thread(target=threading.Event().wait, name="another", daemon=True).start()
    await asyncio.sleep(0.1)
    held_the_gil()

server.uvicorn.run = lambda *a, **k: asyncio.run(scenario())
server.main()
"""


def test_a_process_stuck_with_the_gil_leaves_its_stack_when_it_is_aborted(tmp_path):
    """目的: C の処理が GIL を握ったまま止まっても、止まった場所が残る（2026-12-18 の 2 回は、stack なしで落とされた）。
    評価: 本体と同じ入口（server.main）で起こしたプロセスを、GIL を握ったまま止め、systemd（WatchdogSec）・番人と同じ SIGABRT を送る。
      Python の見張りの記録は出ない（GIL が取れない）まま、標準エラーに全 thread の stack と、塞いだ関数の名前が出て、SIGABRT で落ちる。
    対象: file:backend/app/maintenance/watchdog.py（dump_on_abort）, file:backend/app/server.py。根拠: docs/ISSUES.md「本体が GIL を握ったまま止まり」。"""
    (tmp_path / "config.yaml").write_text(f"data_dir: {tmp_path}/data\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "CONTROL_DECK_CONFIG": str(tmp_path / "config.yaml"), "CONTROL_DECK_ISOLATED": "1", "PYTHONPATH": str(BACKEND)}
    for name in ("PYTHONFAULTHANDLER", "NOTIFY_SOCKET", "CONTROL_DECK_DB_URL"):
        env.pop(name, None)
    with subprocess.Popen([sys.executable, "-c", HANG], cwd=BACKEND, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as hung:
        try:
            assert hung.stdout.readline().strip() == "READY", hung.stderr.read()[-2000:]
            time.sleep(1.5)
            hung.send_signal(signal.SIGABRT)
            _, said = hung.communicate(timeout=20)
        finally:
            hung.kill()
    assert hung.returncode == -signal.SIGABRT
    assert "Fatal Python error: Aborted" in said and "in held_the_gil" in said and said.count("Thread 0x") >= 2
    assert "event loop が" not in said


def test_nothing_reads_the_stacks_on_a_timer():
    """目的: 時限の書き出し（faulthandler.dump_traceback_later）を、本体に戻さない。GIL を取らずに動いている thread を読むので、まれに
      読み終わらず、かけ直し・外す処理ごと本体が固まる（2027-01-01 に実測）か、Python ごと落ちる（2026-12-26〜27 の CI）。
    評価: 本体のコードに、その呼び出しが無い。対象: file:backend/app/maintenance/watchdog.py。"""
    used = [str(path.relative_to(BACKEND)) for path in (BACKEND / "app").rglob("*.py")
            if any(isinstance(node, ast.Attribute) and node.attr in ("dump_traceback_later", "register") and getattr(node.value, "id", "") == "faulthandler"
                   for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))))]
    assert used == []


def test_the_stall_watcher_records_a_blocked_loop_and_ends_when_told(monkeypatch, capfd):
    """目的: 塞がった loop の記録は残り、loop が終わったら見張りも終わる（残ると、終わった loop を「止まった」と書き続ける）。
    評価: 印を古くして 1 回だけ記録が出ること、止めると thread が消えることを見る。対象: file:backend/app/maintenance/watchdog.py（_stall_watcher）。"""
    monkeypatch.setattr(watchdog, "_loop_tick", time.monotonic() - 60)
    monkeypatch.setattr(watchdog, "_STALL_SECONDS", -1e9)      # 同じプロセスで動く本物の拍が、印を新しくしても数える
    before = set(threading.enumerate())
    stop = watchdog.start_stall_watcher()
    [watcher] = set(threading.enumerate()) - before
    said, end = "", time.monotonic() + 10
    while "most recent call first" not in said and time.monotonic() < end:
        time.sleep(0.1)
        said += capfd.readouterr().err
    stop.set()
    watcher.join(5)
    assert "most recent call first" in said and not watcher.is_alive()


def test_work_that_rests_while_standby_is_not_counted_as_stopped(monkeypatch):
    """目的: 控えになった機械が、休んでいる仕事のせいで落とされない。
    評価: 表の間は心拍があり、控えになると心拍が消えて「起動待ち」（健全）になる。
    対象: file:backend/app/parts.py, file:backend/app/maintenance/watchdog.py
    根拠: 2027-01-01 司令塔を移した直後、控えになった機械が「アラート評価が 135 秒停止」で systemd に落とされ、起動し直した。"""
    from app import parts
    from app.standby import role

    active = [True]
    monkeypatch.setattr(role, "is_active", lambda: active[0])
    monkeypatch.setattr(role, "frozen", lambda: False)

    async def work() -> None:
        watchdog.beat("alerts")
        await asyncio.Event().wait()

    async def scene() -> None:
        task = asyncio.create_task(parts._pulsed("alerts")(work))
        async with asyncio.timeout(5):
            while watchdog.heartbeat_age("alerts") is None:
                await asyncio.sleep(0.01)
            active[0] = False
            for _loop, event in list(role._waiting):
                event.set()
            while watchdog.heartbeat_age("alerts") is not None:
                await asyncio.sleep(0.01)
        assert watchdog._check_alerts() == (True, "起動待ち")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    watchdog.rest("alerts")
    asyncio.run(scene())
    made = {row.where: row.make for row in parts.LOOPS}
    for where in ("app.alerts.engine:alert_loop", "app.workflows.engine:scheduler_loop"):
        assert "_pulsed" in made[where].__qualname__
