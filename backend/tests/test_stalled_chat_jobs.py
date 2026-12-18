"""止まったように見える OpenCode の chat.completion（2026-12-18 の調査）。

目的: (1) 終わりの知らせを取りこぼしても run_turn が serve の状態から終わりを見つけること、
(2) イベントだけが増える Job が DB へも写ること（DB を見て「何時間も動かない」と誤診しない）、
(3) 自動更新の安全網は、serve が動いていないと確かめられた Job・長く無音の Job だけを閉じ、
    利用者の許可待ち・状態不明・プローブ無し・まだ待てる Job は閉じないこと。
根拠: 2026-12-18 08:01〜09:53（JST）の Job eb98c43e3ab5 が 1 時間 52 分 running のまま自動更新を待たせ、
DB の events_json・updated_at が作成時のままで止まって見えた（心拍が set_progress の無い Job を DB へ写していなかった）。
"""
import asyncio
import json
import time
from collections import OrderedDict

import pytest

from app.maintenance import auto_update


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def jobs_env(monkeypatch):
    from app.jobs import service as jobs

    monkeypatch.setattr(jobs, "_jobs", OrderedDict())
    return jobs


def _chat_job(jobs, state="idle", silent=7200.0, probe=True, interrupts=None):
    job = jobs.Job(id=f"j{len(jobs._jobs)}", kind="chat.completion", title="OpenCode: Go", status="running")
    job.created_at = time.time() - silent - 60
    job.events.append({"t": time.time() - silent, "message": "delta", "_seq": 1})
    job.event_sequence = 1

    async def stall_probe():
        return state

    async def stall_interrupt():
        if interrupts is not None:
            interrupts.append(job.id)

    if probe:
        job.stall_probe, job.stall_interrupt = stall_probe, stall_interrupt
    jobs._jobs[job.id] = job
    return job


# ---- 安全網 ----

def test_idle_serve_closes_a_silent_job_but_not_a_recent_one(jobs_env, monkeypatch):
    canceled = []
    monkeypatch.setattr(jobs_env, "cancel", lambda job_id: canceled.append(job_id) or True)
    old = _chat_job(jobs_env, "idle", silent=auto_update.STALLED_IDLE_SECONDS + 60)
    _chat_job(jobs_env, "idle", silent=60)                       # まだ 1 分: 待つ
    assert run(auto_update.reap_stalled_chat_jobs()) == [old.id]
    assert canceled == [old.id]


def test_active_serve_is_interrupted_only_after_the_long_silence(jobs_env, monkeypatch):
    monkeypatch.setattr(jobs_env, "cancel", lambda job_id: True)
    interrupts = []
    _chat_job(jobs_env, "active", silent=auto_update.STALLED_ACTIVE_SECONDS - 60, interrupts=interrupts)
    assert run(auto_update.reap_stalled_chat_jobs()) == [] and interrupts == []     # 59 分: 長い道具かもしれない
    long = _chat_job(jobs_env, "active", silent=auto_update.STALLED_ACTIVE_SECONDS + 60, interrupts=interrupts)
    assert run(auto_update.reap_stalled_chat_jobs()) == [long.id] and interrupts == [long.id]


@pytest.mark.parametrize("state", ["waiting_user", "unknown"])
def test_user_wait_unknown_and_missing_probe_are_never_closed(jobs_env, monkeypatch, state):
    monkeypatch.setattr(jobs_env, "cancel", lambda job_id: pytest.fail("閉じてはいけない"))
    _chat_job(jobs_env, state, silent=86400)
    _chat_job(jobs_env, "idle", silent=86400, probe=False)
    other = jobs_env.Job(id="pdf", kind="knowledge.pdf", title="PDF", status="running")
    other.created_at = time.time() - 86400
    jobs_env._jobs[other.id] = other
    assert run(auto_update.reap_stalled_chat_jobs()) == []


def test_probe_error_waits(jobs_env, monkeypatch):
    monkeypatch.setattr(jobs_env, "cancel", lambda job_id: pytest.fail("閉じてはいけない"))
    job = _chat_job(jobs_env, "idle", silent=86400)

    async def boom():
        raise RuntimeError("serve に届かない")

    job.stall_probe = boom
    assert run(auto_update.reap_stalled_chat_jobs()) == []


def test_reasons_name_the_job_and_elapsed_time(jobs_env):
    _chat_job(jobs_env, "idle", silent=7260)
    [reason] = auto_update.job_reasons()
    assert "OpenCode: Go" in reason and "2 時間" in reason and "最後の動き" in reason
    assert auto_update.stalled_chat_jobs(min_silent=auto_update.STALLED_ACTIVE_SECONDS)[0][1] == "OpenCode: Go"


def test_tick_closes_a_stalled_job_then_updates(jobs_env, monkeypatch, tmp_path):
    from app.maintenance import self_update

    started = []
    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(self_update, "status", lambda **_: {"update_available": True, "remote_sha": "a" * 40,
                                                            "release_tag": "v1", "error": "", "job": {}})
    monkeypatch.setattr(self_update, "start", lambda sha, **kw: started.append(sha) or {})

    async def notify(*a, **k):
        return None

    monkeypatch.setattr(auto_update, "notify", notify)
    auto_update.save_settings({"force": True})
    job = _chat_job(jobs_env, "idle", silent=7200)

    def cancel(job_id):
        job.status = "canceled"
        return True

    monkeypatch.setattr(jobs_env, "cancel", cancel)
    run(auto_update.tick(None, 0.0))
    assert len(started) == 1                                      # 閉じた同じ回で更新が始まる


# ---- DB への写し ----

def test_heartbeat_writes_events_for_a_job_that_only_logs(jobs_env, monkeypatch):
    written = []
    monkeypatch.setattr(jobs_env, "_db_write", lambda job, finished=False: written.append(job.event_sequence))
    monkeypatch.setattr(jobs_env, "_db_touch_control", lambda job: written.append("touch"))
    real_sleep = asyncio.sleep

    async def fast_sleep(_):
        await real_sleep(0)

    monkeypatch.setattr(jobs_env.asyncio, "sleep", fast_sleep)
    job = jobs_env.Job(id="hb", kind="chat.completion", title="OpenCode", status="running")

    async def go():
        task = asyncio.create_task(jobs_env._heartbeat(job))
        await real_sleep(0.01)
        job.log("delta", delta="x")
        await real_sleep(0.02)
        job.status = "succeeded"
        await task

    run(go())
    assert 1 in written and "touch" in written          # イベントが増えた回は DB へ全部写し、増えない回は心拍だけ


# ---- run_turn: 終わりの知らせを取りこぼしても閉じる ----

def _turn(monkeypatch, tmp_path, active):
    from app.integrations.opencode import chat_server

    monkeypatch.setattr(chat_server, "SILENT_RECONCILE_SECONDS", 0.05)
    monkeypatch.setattr(chat_server, "TOUCH_SECONDS", 0.05)
    calls = []

    async def fake_events(server):
        yield {"type": "server.connected", "data": {}}
        while not calls:
            await asyncio.sleep(0.01)
        await asyncio.sleep(30)           # 終わりの知らせが来ない（接続は生きたまま）

    async def fake_call(server, method, path, body=None):
        calls.append((method, path))
        return ["ses_1"] if path == "/api/session/active" and active else {}

    monkeypatch.setattr(chat_server, "events", fake_events)
    monkeypatch.setattr(chat_server, "_call", fake_call)
    monkeypatch.setattr(chat_server, "touch", lambda server: None)
    server = chat_server.Server(key="abc", port=1, password="p", unit="u", config=str(tmp_path), project=str(tmp_path),
                                permission_file=str(tmp_path / "p.json"), started_at=0, last_used=0)
    noop = lambda *_: asyncio.sleep(0)  # noqa: E731
    return chat_server.run_turn(server, "ses_1", "x", on_text=noop, on_reasoning=noop, on_tool=noop, on_permission=noop)


def test_run_turn_ends_when_serve_says_the_session_is_not_running(monkeypatch, tmp_path):
    result = run(asyncio.wait_for(_turn(monkeypatch, tmp_path, active=False), 5))
    assert result["status"] == "succeeded"


def test_run_turn_keeps_waiting_while_serve_says_it_is_running(monkeypatch, tmp_path):
    with pytest.raises(asyncio.TimeoutError):
        run(asyncio.wait_for(_turn(monkeypatch, tmp_path, active=True), 1.0))
