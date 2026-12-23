"""Synthetic chat admission and detached updater coverage; no real service actions."""
import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from app.config import data_dir
from app.jobs import service as jobs
from app.maintenance import self_update, shutdown, update_gate
from app.platforms.linux import LinuxPlatform
from tests.conftest import CSRF_HEADERS


def test_two_readers_exclude_a_different_process_until_both_finish(tmp_path):
    cmd = [sys.executable, "-c", """
import sys
from pathlib import Path
from app.maintenance.update_gate import try_acquire
handle = try_acquire(Path(sys.argv[1]), update=True)
raise SystemExit(0 if handle is not None else 3)
""", str(tmp_path)]
    with update_gate.try_acquire(tmp_path):
        with update_gate.try_acquire(tmp_path):
            assert subprocess.run(cmd, cwd=Path(__file__).resolve().parents[1], timeout=5).returncode == 3
        assert subprocess.run(cmd, cwd=Path(__file__).resolve().parents[1], timeout=5).returncode == 3
    assert subprocess.run(cmd, cwd=Path(__file__).resolve().parents[1], timeout=5).returncode == 0


@pytest.mark.parametrize("action,automatic", [("apply", False), ("apply", True), ("rollback", False)])
def test_busy_update_never_changes_checkout_or_restarts(monkeypatch, tmp_path, action, automatic):
    old, new = "a" * 40, "b" * 40
    monkeypatch.setattr(self_update, "CHAT_DRAIN_TIMEOUT", 0)
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(self_update, "_saved_state", lambda: {"automatic": automatic})
    monkeypatch.setattr(self_update, "_preflight", lambda: old)
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v0.1", new))
    states = []
    monkeypatch.setattr(self_update, "_write_state", states.append)
    monkeypatch.setattr(self_update, "_record_history", lambda _: None)
    monkeypatch.setattr(self_update, "_git", lambda *a, **k: {
        "rev-parse": new, "cat-file": "commit", "merge-base": "", "fetch": ""}[a[0]])
    monkeypatch.setattr(self_update, "_cmd", lambda *a, **k: pytest.fail("backup/build/restart during an active turn"))
    with update_gate.try_acquire(tmp_path):
        with pytest.raises(self_update.SelfUpdateError, match="作業が続いている"):
            getattr(self_update, action)(new)
    assert states[-2]["step"] == "waiting_for_chat"
    assert states[-1]["phase"] == "failed"
    assert not list(tmp_path.glob("backup-*"))


def test_update_rejects_send_before_writing_and_preserves_queued_draft(admin_client):
    api = "/api/v1/chat/conversations"
    conv = admin_client.post(api, headers=CSRF_HEADERS).json()["id"]
    message = {"content": "synthetic only", "mode": "chat",
               "base_url": "http://127.0.0.1:9/v1", "model": "fixture"}
    with update_gate.try_acquire(data_dir() / "updates", update=True):
        assert admin_client.post(f"{api}/{conv}/send", headers=CSRF_HEADERS, json=message).status_code == 503
        assert admin_client.get(f"{api}/{conv}/messages").json()["messages"] == []
        queued = admin_client.post(f"{api}/{conv}/queue", headers=CSRF_HEADERS, json=message)
        assert queued.is_success, queued.text
        response = admin_client.post(f"{api}/{conv}/queue/dispatch", headers=CSRF_HEADERS)
        assert response.status_code == 503
        payload = admin_client.get(f"{api}/{conv}/queue").json()
        assert any(row["status"] == "queued" for row in payload["items"]), payload


def test_shutdown_and_explicit_stop_have_different_messages(monkeypatch):
    job = jobs.Job("fixture", "chat.completion", "synthetic")
    monkeypatch.setattr(shutdown, "is_shutting_down", lambda: True)
    assert jobs.chat_cancel_outcome(job) == ("interrupted", "AONEXISの停止または再起動により中断しました")
    job.cancel_requested = True
    assert jobs.chat_cancel_outcome(job) == ("canceled", "キャンセルされました")


def test_workers_forward_the_service_config(monkeypatch, tmp_path):
    path = tmp_path / "config with spaces.yaml"
    monkeypatch.setenv("CONTROL_DECK_CONFIG", str(path))
    assert self_update._worker_config_args() == [f"--setenv=CONTROL_DECK_CONFIG={path}"]


def test_accepted_chat_keeps_updater_out_until_job_finishes(admin_client, monkeypatch):
    from app.workflows import chat_persist

    started, finish = threading.Event(), threading.Event()

    async def fake_run(*args):
        started.set()
        await asyncio.to_thread(finish.wait, 5)
        return {}

    monkeypatch.setattr(chat_persist, "_run_chat_job", fake_run)
    api = "/api/v1/chat/conversations"
    conv = admin_client.post(api, headers=CSRF_HEADERS).json()["id"]
    message = {"content": "synthetic only", "mode": "chat",
               "base_url": "http://127.0.0.1:9/v1", "model": "fixture"}
    try:
        sent = admin_client.post(f"{api}/{conv}/send", headers=CSRF_HEADERS, json=message)
        assert sent.status_code == 201 and started.wait(3)
        assert update_gate.try_acquire(data_dir() / "updates", update=True) is None
    finally:
        finish.set()
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        handle = update_gate.try_acquire(data_dir() / "updates", update=True)
        if handle is not None:
            handle.close()
            return
        time.sleep(0.01)
    pytest.fail("completed chat kept the update lock")


@pytest.mark.parametrize("action", ["apply", "rollback"])
@pytest.mark.parametrize("after_backup", [False, True])
def test_update_rechecks_checkout_after_wait_and_before_switch(monkeypatch, tmp_path, action, after_backup):
    old, new = "a" * 40, "b" * 40
    states = []
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(self_update, "_write_state", states.append)
    monkeypatch.setattr(self_update, "_record_history", lambda _: None)
    revisions = iter([old, old, new] if after_backup else [old, new])
    monkeypatch.setattr(self_update, "_preflight", lambda: next(revisions))
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v0.1", new))
    monkeypatch.setattr(self_update, "_git", lambda *a, **k: {
        "rev-parse": new, "cat-file": "commit", "merge-base": "", "fetch": ""}[a[0]])
    commands = []
    monkeypatch.setattr(self_update, "host", LinuxPlatform())
    monkeypatch.setattr(self_update, "_cmd", lambda a, **k: commands.append(a[2]))
    with pytest.raises(self_update.SelfUpdateError, match="コミットが変わった"):
        getattr(self_update, action)(new)
    assert commands == (["backup"] if after_backup else [])
    assert states[-1]["phase"] == "failed"
    if action == "apply":
        assert states[-1]["postponed"] is True      # 版の失敗ではないので、自動更新の回数に数えない
