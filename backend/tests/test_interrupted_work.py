"""目的: 止まった・落ちた後に、途中の仕事が「実行中」や「キャンセル」のまま残らない。
評価: 実行中のまま残った Workflow は、起動のときに失敗（中断）になり、動いていたノードも締まる。待ち（承認・時間）の区切りを持つ実行は残す。
      サーバーの停止で止まった Job は、続きから再開できない種類でも「中断」になり、人の取り消し（キャンセル）と分かれる。
      Linux の更新の仕事が消えていたら、状態を失敗にして、次の更新を断らない。動いている・分からないときは何もしない。
対象: file:backend/app/workflows/engine.py, file:backend/app/jobs/service.py, file:backend/app/platforms/linux.py, file:backend/app/maintenance/self_update.py
根拠: 2026-12-28 の設計（docs/design-resilience-and-security.md 1 節の 4・14・16、2.1）。Workflow は落ちても RUNNING の行が残り、取り消しも効かなかった。
      Linux は `update_job_lost` が空で、更新の途中で電源が落ちると「更新中」のまま自動更新も戻しも止まった（Mac は 2026-12 に直してある）。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import time

from app.database import SessionLocal
from app.jobs import service as jobs
from app.maintenance import self_update
from app.models import Workflow, WorkflowExecution, WorkflowExecutionEvent, WorkflowNodeRun, WorkflowPause, utcnow
from app.platforms.linux import LinuxPlatform
from app.workflows import engine


def _execution(db, status: str, *, pause: str | None = None) -> int:
    workflow = Workflow(name="中断の試験", definition_json="{}")
    db.add(workflow)
    db.flush()
    context = {"a": {"status": "SUCCEEDED", "output": {"n": 1}}, "b": {"status": "RUNNING", "started_at": utcnow().isoformat()}, "__input__": {}}
    row = WorkflowExecution(workflow_id=workflow.id, status=status, context_json=json.dumps(context))
    db.add(row)
    db.flush()
    db.add(WorkflowNodeRun(execution_id=row.id, node_id="a", node_type="core.set", status="SUCCEEDED"))
    db.add(WorkflowNodeRun(execution_id=row.id, node_id="b", node_type="http.request", status="RUNNING"))
    if pause:
        db.add(WorkflowPause(execution_id=row.id, node_id="gate", pause_type="approval", status=pause,
                             token_hash=f"{row.id}-{pause}", expires_at=utcnow()))
    db.commit()
    return row.id


def test_running_workflow_left_by_a_crash_is_settled(client):
    with SessionLocal() as db:
        lost = _execution(db, "RUNNING")
        queued = _execution(db, "QUEUED")
        after_cancelled_pause = _execution(db, "RUNNING", pause="CANCELED")
        waiting = _execution(db, "WAITING", pause="PENDING")
        resolved = _execution(db, "RUNNING", pause="APPROVED")
        done = _execution(db, "SUCCEEDED")
    assert engine.settle_interrupted_executions() >= 3
    with SessionLocal() as db:
        for execution_id in (lost, queued, after_cancelled_pause):
            row = db.get(WorkflowExecution, execution_id)
            assert (row.status, row.error) == ("FAILED", engine.INTERRUPTED_ERROR) and row.finished_at is not None
            context = json.loads(row.context_json)
            assert context["a"]["status"] == "SUCCEEDED" and context["a"]["output"] == {"n": 1}, "済んだノードの結果は残す"
            assert context["b"]["status"] == "FAILED" and context["b"]["error_code"] == "INTERRUPTED"
            runs = {run.node_id: run for run in db.query(WorkflowNodeRun).filter_by(execution_id=execution_id)}
            assert runs["a"].status == "SUCCEEDED" and runs["b"].status == "FAILED"
            assert json.loads(runs["b"].error_json)["code"] == "INTERRUPTED"
            events = db.query(WorkflowExecutionEvent).filter_by(execution_id=execution_id, event_type="execution.finished").all()
            assert len(events) == 1 and json.loads(events[0].payload_json)["status"] == "FAILED"
        assert db.get(WorkflowExecution, waiting).status == "WAITING", "人の答えを待っている実行は残す"
        assert db.get(WorkflowExecution, resolved).status == "RUNNING", "答えが済んだ区切りからは、回復の周期が続ける"
        assert db.get(WorkflowExecution, done).status == "SUCCEEDED"
    assert engine.settle_interrupted_executions() == 0, "2 度流しても、同じ行を 2 度締めない"
    assert engine.cancel_execution(lost) is False
    with SessionLocal() as db:       # 回復の周期に拾わせない（ほかの試験へ残さない）
        db.get(WorkflowExecution, resolved).status = "CANCELED"
        db.get(WorkflowExecution, waiting).status = "CANCELED"
        db.commit()


def test_live_workflow_is_not_settled(client, monkeypatch):
    with SessionLocal() as db:
        alive = _execution(db, "RUNNING")
    monkeypatch.setitem(engine._running, alive, object())
    engine.settle_interrupted_executions()
    with SessionLocal() as db:
        row = db.get(WorkflowExecution, alive)
        assert row.status == "RUNNING"
        row.status = "CANCELED"
        db.commit()


def _stopped_job(monkeypatch, *, shutdown: bool):
    monkeypatch.setattr(jobs, "_shutdown_started", shutdown)

    async def scenario():
        gate, started = asyncio.Event(), asyncio.Event()

        async def run(job):
            started.set()
            await gate.wait()
            return {}

        job = jobs.create("test.plain", "停止の試験", run)
        await asyncio.wait_for(started.wait(), 5)
        job.task.cancel()
        await asyncio.gather(job.task, return_exceptions=True)
        found = job.status, job.error
        await asyncio.sleep(0.2)             # 終わりの書き込みと、枠の返却を待つ（次の試験へ残さない）
        return found

    return asyncio.run(scenario())


def test_job_stopped_by_shutdown_is_interrupted_not_canceled(client, monkeypatch):
    assert _stopped_job(monkeypatch, shutdown=True) == ("interrupted", "サーバーの停止により中断しました")


def test_job_cancelled_by_a_person_stays_canceled(client, monkeypatch):
    assert _stopped_job(monkeypatch, shutdown=False) == ("canceled", "キャンセルされました")


def _units(monkeypatch, *, stdout: str = "", returncode: int = 0, error: Exception | None = None) -> list[tuple]:
    calls: list[tuple] = []

    def service(self, *args, user=True, timeout=30):
        calls.append(args)
        if error is not None:
            raise error
        return subprocess.CompletedProcess(args, returncode, stdout, "")

    monkeypatch.setattr(LinuxPlatform, "service", service)
    return calls


def test_linux_sees_a_lost_update_job(monkeypatch):
    calls = _units(monkeypatch, stdout="")
    assert "途中で止まりました" in LinuxPlatform().update_job_lost()
    assert calls == [("list-units", "--all", "--no-legend", "--plain", "control-deck-update-*", "control-deck-rollback-*")]
    _units(monkeypatch, stdout="control-deck-update-0123456789ab.service loaded failed failed Apply verified update\n")
    assert LinuxPlatform().update_job_lost()


def test_linux_does_not_call_a_live_or_unknown_update_job_lost(monkeypatch):
    for state in ("active", "activating", "deactivating"):
        _units(monkeypatch, stdout=f"control-deck-update-0123456789ab.service loaded {state} running Apply verified update\n")
        assert LinuxPlatform().update_job_lost() == ""
    _units(monkeypatch, stdout="control-deck-rollback-0123456789ab.service loaded active running Rollback\n")
    assert LinuxPlatform().update_job_lost() == ""
    _units(monkeypatch, returncode=1)
    assert LinuxPlatform().update_job_lost() == ""
    _units(monkeypatch, error=subprocess.TimeoutExpired("systemctl", 10))
    assert LinuxPlatform().update_job_lost() == ""
    _units(monkeypatch, error=FileNotFoundError("systemctl"))
    assert LinuxPlatform().update_job_lost() == ""


def test_lost_update_on_linux_unblocks_the_next_update(monkeypatch, tmp_path):
    monkeypatch.setattr(self_update, "host", LinuxPlatform())
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "updates" / "state.json")
    monkeypatch.setattr(self_update, "_record_history", lambda state: None)
    _units(monkeypatch, stdout="")
    self_update._write_state({"phase": "running", "step": "build", "target_sha": "a" * 40, "started_at": int(time.time()) - 600})
    state = self_update._saved_state()
    assert state["phase"] == "failed" and state["interrupted"] is True and "step" not in state
    assert self_update._read_state()["phase"] == "failed"
    # 始めたばかり（仕事が登録される前）は、消えたと決めつけない
    self_update._write_state({"phase": "scheduled", "target_sha": "a" * 40, "started_at": int(time.time())})
    assert self_update._saved_state()["phase"] == "scheduled"


def test_update_state_is_written_whole(monkeypatch, tmp_path):
    """状態は fsync してから置き換える（電源断の後に、空のファイルが残らない書き方）。途中の名前を残さない。"""
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "updates" / "state.json")
    synced: list[int] = []
    real = self_update.jsonfile.os.fsync
    monkeypatch.setattr(self_update.jsonfile.os, "fsync", lambda fd: (synced.append(fd), real(fd))[1])
    self_update._write_state({"phase": "running", "題": "日本語"})
    assert synced and self_update._read_state() == {"phase": "running", "題": "日本語"}
    assert [item.name for item in (tmp_path / "updates").iterdir()] == ["state.json"]
