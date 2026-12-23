"""常駐プロセスのメモリの肥大を抑える（glibc の arena の絞り・定期の返却）と、落ちた CLI の箱の中継の定期掃除。

目的:
- 起動の最初に arena の数を絞る（server.main が thread を作る前に呼ぶ）。環境変数 MALLOC_ARENA_MAX があればそちらを尊重する。
- trim が空きを OS へ返し、結果（返した量・残りの匿名メモリ）を返す。返す量が大きいとき・残りが大きいときだけ記録する。
- 定期の返却が回り、失敗しても止まらない。
- 落ちた実行の中継（sandbox_gateway）を、箱（コンテナ）が無いものだけ定期に止める。動いている箱のものは触らない。
根拠: 2026-12-06 の実測。本番の RSS が再起動直後 0.4 GB から数時間で伸びる原因は、スレッドごとの glibc arena の積み上がり
（smaps で 12 本の arena が 5 分ごとに 7〜9 MB 増加）。arena を 2 本に絞り malloc_trim すると、同じ負荷の模擬で 243 → 43 MB。
箱を使い終えた後の中継が、サーバー再起動で後片付けされず数時間残っていた（35〜46 MB が 3 本）。
対象: file:backend/app/maintenance/memory_guard.py, file:backend/app/maintenance/cli_box.py, file:backend/app/server.py
"""
import asyncio
import os
import sys
import threading
import time

import pytest

from app.maintenance import cli_box, memory_guard
from app.platforms import linux

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="glibc の malloc の話（Linux だけ）")


def test_limit_arenas_calls_mallopt_unless_env_given(monkeypatch):
    calls = []

    class FakeLibc:
        def mallopt(self, key, value):
            calls.append((key, value))
            return 1

    monkeypatch.setattr(linux, "_libc", lambda: FakeLibc())
    monkeypatch.setattr(memory_guard, "host", linux.LinuxPlatform())
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    assert memory_guard.limit_arenas() is True
    assert calls == [(linux.M_ARENA_MAX, 2)]
    monkeypatch.setenv("MALLOC_ARENA_MAX", "4")
    assert memory_guard.limit_arenas() is False      # 利用者・サーバーモードの指定を上書きしない
    assert len(calls) == 1


def test_limit_arenas_is_noop_without_glibc(monkeypatch):
    monkeypatch.setattr(linux, "_libc", lambda: None)
    monkeypatch.setattr(memory_guard, "host", linux.LinuxPlatform())
    monkeypatch.delenv("MALLOC_ARENA_MAX", raising=False)
    assert memory_guard.limit_arenas() is False
    assert memory_guard.trim() == {"supported": False, "freed_mb": 0.0, "anon_mb": memory_guard.anon_mb()}


@linux_only
def test_server_main_limits_arenas_before_anything_else(monkeypatch):
    from app import server

    order = []
    monkeypatch.setattr(server.memory_guard, "limit_arenas", lambda *a: order.append("arena"))
    monkeypatch.setattr(server.signal_origin, "install", lambda: order.append("signal"))
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **k: order.append("run"))
    server.main()
    assert order == ["arena", "signal", "run"]      # thread を作る前（signal_origin は thread を起こす）


@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="空きを返す仕組みがある OS だけ")
def test_trim_returns_freed_memory_from_other_threads():
    """別の thread の arena に残った空きを返せる（返せた量は 0 以上・anon が数字で返る）。"""
    holder = []

    def churn():
        chunks = [bytearray(1024) for _ in range(40000)]      # 小さい確保を大量に（arena に残りやすい）
        holder.append(len(chunks))
        del chunks

    threads = [threading.Thread(target=churn) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    result = memory_guard.trim()
    assert result["supported"] is True
    assert result["freed_mb"] >= 0
    assert isinstance(result["anon_mb"], float)


def test_report_logs_only_large_events(caplog):
    caplog.set_level("INFO", logger="control_deck.memory_guard")
    memory_guard.report({"freed_mb": 1.0, "anon_mb": 500.0, "supported": True})
    assert not caplog.records
    memory_guard.report({"freed_mb": 80.0, "anon_mb": 500.0, "supported": True})
    assert any("80" in r.getMessage() for r in caplog.records)
    caplog.clear()
    memory_guard.report({"freed_mb": 0.0, "anon_mb": memory_guard.WARN_ANON_MB + 1, "supported": True})
    assert any(r.levelname == "WARNING" for r in caplog.records)      # 返しても残る＝Python 側の保持の疑い


def test_trim_loop_runs_periodically_and_survives_errors(monkeypatch):
    seen = []

    def fake_trim():
        seen.append(time.monotonic())
        if len(seen) == 1:
            raise RuntimeError("boom")
        return {"supported": True, "freed_mb": 0.0, "anon_mb": 1.0}

    monkeypatch.setattr(memory_guard, "trim", fake_trim)

    async def run():
        task = asyncio.create_task(memory_guard.trim_loop(interval=0.01))
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(run())
    assert len(seen) >= 3      # 1 回目の失敗の後も続く


# ---------------------------------------------------------------- 落ちた CLI の箱の中継の定期掃除

def _fake_run(tmp_path, monkeypatch, name, age_seconds):
    root = tmp_path / ".cli"
    (root / name / "sock").mkdir(parents=True)
    stamp = time.time() - age_seconds
    os.utime(root / name, (stamp, stamp))
    monkeypatch.setattr(cli_box, "root", lambda: root)
    monkeypatch.setattr(cli_box, "egress_dir", lambda: tmp_path / "egress")
    return root / name


def test_sweep_stale_stops_relay_of_dead_box_but_not_of_running_box(tmp_path, monkeypatch):
    dead = _fake_run(tmp_path, monkeypatch, "dead01", cli_box.STALE_SECONDS + 60)
    live = tmp_path / ".cli" / "live02"
    (live / "sock").mkdir(parents=True)
    old = time.time() - cli_box.STALE_SECONDS - 60
    os.utime(live, (old, old))
    young = tmp_path / ".cli" / "young3"
    (young / "sock").mkdir(parents=True)
    stopped = []
    monkeypatch.setattr(cli_box, "_stop_unit", lambda unit: stopped.append(unit))

    class Done:
        def __init__(self, out):
            self.returncode, self.stdout = 0, out

    def fake_run(argv, **kw):
        return Done("abc\n" if "name=cd-cli-live02" in argv else "")

    monkeypatch.setattr(cli_box.subprocess, "run", fake_run)
    assert cli_box.sweep_stale() == 1
    assert not dead.exists() and live.exists() and young.exists()      # 動いている箱・できたばかりの箱は触らない
    assert "cd-cli-relay-dead01" in stopped and "cd-cli-relay-live02" not in stopped


def test_stale_window_is_short_and_maintenance_runs_the_sweep():
    from app.maintenance import service

    assert cli_box.STALE_SECONDS <= 3600      # 以前は 6 時間で、次の箱を作るときにしか見なかった
    assert "sweep_cli_boxes" in service.TASKS
