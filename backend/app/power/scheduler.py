"""Webプロセスから独立して電源予約を実行する（systemd ユーザーtimer。systemd が無い OS は、その OS の予約）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.applications.systemd import _escape_exec_arg
from app.config import REPO_ROOT, data_dir
from app.platforms import host

SERVICE = "control-deck-power-schedule.service"
TIMER = "control-deck-power-schedule.timer"
NAME = "control-deck-power-schedule"
LATE_LIMIT = timedelta(minutes=5)


def unit_dir() -> Path:
    path = Path.home() / ".config" / "systemd" / "user"
    path.mkdir(parents=True, exist_ok=True)
    return path


def state_path() -> Path:
    return data_dir() / "power-schedule.json"


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return host.service(*args)


def _write_state(state: dict) -> None:
    target = state_path()
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, target)


def read_state() -> dict | None:
    try:
        state = json.loads(state_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if state.get("action") not in ("reboot", "shutdown") or not isinstance(state.get("at"), str):
        return None
    return state


def install(action: str, at: datetime, username: str) -> dict:
    if action not in ("reboot", "shutdown") or at.tzinfo is None:
        raise ValueError("不正な電源予約です")
    cancel(ignore_errors=True)
    if not host.has_systemd:
        return _install_own(action, at, username)
    python = (REPO_ROOT / ".venv" / "bin" / "python").resolve()
    working = (REPO_ROOT / "backend").resolve()
    service = "\n".join([
        "[Unit]",
        "Description=Control Deck scheduled power action",
        "After=network-online.target",
        "",
        "[Service]",
        "Type=oneshot",
        f"WorkingDirectory={working}",
        f"ExecStart={_escape_exec_arg(str(python))} -m app.power.worker",
        "",
    ])
    calendar = at.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    timer = "\n".join([
        "[Unit]",
        "Description=Control Deck durable power schedule",
        "",
        "[Timer]",
        f"OnCalendar={calendar}",
        "AccuracySec=1s",
        # 期限中のWeb再起動には耐える一方、PC停止中に過ぎた予約を次回起動時に実行しない。
        "Persistent=false",
        f"Unit={SERVICE}",
        "",
        "[Install]",
        "WantedBy=timers.target",
        "",
    ])
    state = {"action": action, "at": at.isoformat(), "by": username, "status": "scheduled"}
    root = unit_dir()
    root.mkdir(parents=True, exist_ok=True)
    (root / SERVICE).write_text(service, encoding="utf-8")
    (root / TIMER).write_text(timer, encoding="utf-8")
    _write_state(state)
    reload_result = _systemctl("daemon-reload")
    enable_result = _systemctl("enable", "--now", TIMER)
    if reload_result.returncode != 0 or enable_result.returncode != 0:
        cancel(ignore_errors=True)
        error = enable_result.stderr.strip() or reload_result.stderr.strip() or "systemd timer setup failed"
        raise RuntimeError(error)
    return state


def _install_own(action: str, at: datetime, username: str) -> dict:
    if at.second or at.microsecond:
        at = at.replace(second=0, microsecond=0) + timedelta(minutes=1)      # 分までしか指定できないので、早めずに切り上げる
    state = {"action": action, "at": at.isoformat(), "by": username, "status": "scheduled"}
    _write_state(state)
    ok, error = host.timer(NAME, [sys.executable, "-m", "app.power.worker"], str(REPO_ROOT / "backend"), at)
    if not ok:
        cancel(ignore_errors=True)
        raise RuntimeError(error)
    return state


def expired(state: dict) -> bool:
    """眠っている間に過ぎた予約か（起きたときに遅れて動くことがある OS で、不意に電源を切らない）。"""
    return not host.has_systemd and abs(datetime.now(timezone.utc) - datetime.fromisoformat(state["at"])) > LATE_LIMIT


def cancel(*, ignore_errors: bool = False, keep_state: bool = False) -> None:
    if not host.has_systemd:
        if not keep_state:
            state_path().unlink(missing_ok=True)
        host.timer_cancel(NAME)
        return
    result = _systemctl("disable", "--now", TIMER)
    root = unit_dir()
    (root / TIMER).unlink(missing_ok=True)
    (root / SERVICE).unlink(missing_ok=True)
    if not keep_state:
        state_path().unlink(missing_ok=True)
    _systemctl("daemon-reload")
    if result.returncode != 0 and not ignore_errors and "not loaded" not in result.stderr.lower():
        raise RuntimeError(result.stderr.strip() or "timer cancellation failed")


def update_status(status: str, error: str = "") -> None:
    state = read_state()
    if state is None:
        return
    state["status"] = status
    if error:
        state["error"] = error[:300]
    _write_state(state)
