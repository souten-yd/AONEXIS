"""Project Labのdurable systemd user run、status、log、artifact差分。"""
from __future__ import annotations

import hashlib
import json
import logging
import mimetypes
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProjectRun, ProjectRunArtifact
from app.models_mgmt.nodes import LOCAL_ID
from app.platforms import host
from app.project_lab import far_runs, live_paths, service
from app.work import uses
from app.work.run import WorkError

logger = logging.getLogger("control_deck.project_lab.runs")

RUNNING_STATES = {"QUEUED", "RUNNING", "CANCELING"}
TERMINAL_STATES = {"SUCCEEDED", "FAILED", "CANCELED", "TIMED_OUT", "INTERRUPTED"}
MAX_CONCURRENT_RUNS = 3
MAX_LOG_BYTES = 1024 * 1024
MAX_CHECKSUM_BYTES = 512 * 1024 * 1024
ALLOWED_EXECUTABLE = re.compile(
    r"^(python(?:3(?:\.\d+)?)?|pytest|uvicorn|gunicorn|flask|streamlit|node|npm|npx|pnpm|yarn|dotnet|cmake|ctest|make|ninja)$", re.I,
)


class ProjectRunError(RuntimeError):
    pass


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _resolve_executable(command: str, cwd: Path, project: Path) -> str:
    normalized = command.replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    if not ALLOWED_EXECUTABLE.fullmatch(basename):
        raise ProjectRunError(f"実行file '{basename}' はProject Labの許可SDKではありません")
    if "/" not in normalized:
        resolved = shutil.which(command)
        if not resolved:
            raise ProjectRunError(f"実行file '{command}' が見つかりません")
        return str(Path(resolved).resolve())
    if normalized.startswith(("/", "~")) or ".." in normalized.split("/"):
        raise ProjectRunError("実行file pathはproject内の相対pathで指定してください")
    candidate = (cwd / normalized).resolve(strict=False)
    if not _inside(candidate, project):
        raise ProjectRunError("実行fileがproject外です")
    try:
        resolved_target = candidate.resolve(strict=True)
    except (FileNotFoundError, OSError) as exc:
        raise ProjectRunError("実行fileが見つかりません") from exc
    if not resolved_target.is_file() or not os.access(candidate, os.X_OK):
        raise ProjectRunError("実行fileに実行権限がありません")
    return str(candidate)


def _artifact_snapshot(project: Path, manifest) -> dict[str, dict[str, int]]:
    snapshot: dict[str, dict[str, int]] = {}
    for path in service._artifact_candidates(project, manifest):
        info = service.artifact_info(project, path)
        if info is None:
            continue
        try:
            stat = path.resolve(strict=True).stat()
        except OSError:
            continue
        snapshot[info["path"]] = {"size": stat.st_size, "mtimeNs": stat.st_mtime_ns}
    return snapshot


def _checksum(path: Path) -> str:
    try:
        if path.stat().st_size > MAX_CHECKSUM_BYTES:
            return ""
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return ""


def _systemd_tools() -> tuple[str, str, str]:
    systemd_run = host.tool("systemd-run")
    systemctl = host.tool("systemctl")
    journalctl = host.tool("journalctl")
    if not systemd_run or not systemctl or not journalctl:
        raise ProjectRunError("systemd user managerの実行toolを利用できません")
    return systemd_run, systemctl, journalctl


def _allocate_web_port(db: Session) -> int:
    """localhostの空きportを候補として割り当てる。proxy時にunit所有も再検証する。"""
    used = set(db.execute(select(ProjectRun.web_port).where(
        ProjectRun.web_port.is_not(None), ProjectRun.status.in_(RUNNING_STATES),
    )).scalars().all())
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as candidate:
            candidate.bind(("127.0.0.1", 0))
            port = int(candidate.getsockname()[1])
        if port not in used:
            return port
    raise ProjectRunError("Web preview用portを割り当てられません")


PREVIEW_BASE_PLACEHOLDER = "{base}"


def preview_token(row: ProjectRun) -> str:
    """run ごとの preview の鍵。sandbox の iframe（生まれが null）は Cookie を送れないので、
    URL の中にこの鍵を入れて認証する。run が動いている間だけ有効（proxy が状態を確かめる）。"""
    from app.security.crypto import keyed_digest

    return keyed_digest("project-run-preview", f"{row.id}:{row.unit_name}")


def preview_base(row: ProjectRun) -> str:
    """preview の URL の接頭辞。開発サーバーへ {base} として渡すと、HMR も同じ接頭辞で繋ぎに来る。"""
    return f"/project-view/r/{row.id}/{preview_token(row)}/"


def preview_keeps_base(row: ProjectRun) -> bool:
    """command に {base} を渡した run は、接頭辞を付けたまま上流へ送る（Vite の --base など）。"""
    return PREVIEW_BASE_PLACEHOLDER in (row.command_json or "")


def _command_with_runtime(command: list[str], *, web_port: int | None) -> list[str]:
    if web_port is None:
        return list(command)
    return [item.replace("{port}", str(web_port)).replace("{host}", "127.0.0.1") for item in command]


def _claim(db: Session, project_id: str) -> None:
    """新しい実行を始められるか（全部で 3 つまで・同じ project は 1 つずつ）。"""
    for row in db.execute(select(ProjectRun).where(ProjectRun.status.in_(RUNNING_STATES))).scalars().all():
        refresh_run(db, row)
    active = db.execute(select(ProjectRun).where(ProjectRun.status.in_(RUNNING_STATES))).scalars().all()
    if len(active) >= MAX_CONCURRENT_RUNS:
        raise ProjectRunError("Project Labの同時実行上限に達しています")
    if any(row.project_id == project_id for row in active):
        raise ProjectRunError("同じprojectの実行が既に進行中です")


def _launch_far(
    db: Session, *, project: Path, project_id: str, project_name: str, profile_id: str, profile_type: str,
    command: list[str], cwd: Path, timeout_seconds: int, created_by: int | None, on: str, profile=None,
) -> ProjectRun | None:
    """ほかの機械で始める（far_runs.py）。この機械で動かすなら None。on は動かす機械（空は仕事の配り方のとおり）。"""
    if on in uses.HERE:
        return None
    if reason := far_runs.stays(project, profile):
        if on:
            raise ProjectRunError(reason)
        return None
    if not ALLOWED_EXECUTABLE.fullmatch(command[0]):
        return None                     # この機械の経路が、理由を付けて断る
    _claim(db, project_id)
    try:
        unit_name = far_runs.begin(project, command, cwd, on=on, timeout=timeout_seconds, owner=created_by)
    except WorkError as exc:
        raise ProjectRunError(str(exc)) from exc
    if not unit_name:
        return None
    row = ProjectRun(
        project_id=project_id, project_name=project_name, profile_id=profile_id, profile_type=profile_type, status="RUNNING", unit_name=unit_name,
        command_json=json.dumps(command, ensure_ascii=False), working_directory=str(cwd), timeout_seconds=timeout_seconds, created_by=created_by,
    )
    db.add(row)
    db.commit()
    return row


def _launch(
    db: Session, *, project: Path, project_id: str, project_name: str, profile_id: str,
    profile_type: str, command: list[str], executable: str, cwd: Path, environment: dict[str, str],
    timeout_seconds: int, web_port: int | None, created_by: int | None, manifest,
    watch=None, build: list[str] | None = None,
) -> ProjectRun:
    """隔離済みsystemd user transient unitでcommandを起動し、実行記録を残す。

    watch（ProjectWatch）があり mode が native 以外のときは、command の代わりに見張り役
    （`app.project_lab.live`）を起こし、見張り役が build → command を回す。"""
    from app.maintenance.cli_box import protected_paths

    systemd_run, _, _ = _systemd_tools()
    _claim(db, project_id)
    snapshot = _artifact_snapshot(project, manifest)
    row = ProjectRun(
        project_id=project_id, project_name=project_name, profile_id=profile_id,
        profile_type=profile_type, status="QUEUED", command_json=json.dumps(command, ensure_ascii=False),
        environment_names_json=json.dumps(sorted(environment), ensure_ascii=False),
        working_directory=str(cwd), timeout_seconds=timeout_seconds, web_port=web_port,
        initial_artifacts_json=json.dumps(snapshot, ensure_ascii=False), created_by=created_by,
    )
    db.add(row)
    db.commit()
    row.unit_name = f"control-deck-project-run-{row.id}"
    db.commit()

    memory_mb = service.get_settings()["run_memory_max_mb"]
    argv = [
        systemd_run, "--user", "--quiet", f"--unit={row.unit_name}",
        "--property=Type=exec", f"--property=WorkingDirectory={cwd}",
        "--property=RemainAfterExit=yes",
        f"--property=RuntimeMaxSec={timeout_seconds}s", "--property=TimeoutStopSec=10s",
        "--property=NoNewPrivileges=yes", "--property=PrivateTmp=yes", "--property=ProtectSystem=strict",
        "--property=ProtectHome=read-only", f"--property=ReadWritePaths={project}",
        f"--property=MemoryMax={memory_mb}M", "--property=TasksMax=128", "--property=CPUQuota=200%",
        "--property=UMask=0077",
        *host.unit_hides(protected_paths(), keep=live_paths.spec_path(row.id)),
    ]
    for key, value in sorted(environment.items()):
        argv.append(f"--setenv={key}={value}")
    if web_port is not None:
        base = preview_base(row)
        argv.extend([
            f"--setenv=CONTROL_DECK_PREVIEW_BASE={base}",
            "--setenv=HOST=127.0.0.1", f"--setenv=PORT={web_port}",
            "--setenv=FLASK_RUN_HOST=127.0.0.1", f"--setenv=FLASK_RUN_PORT={web_port}",
            "--setenv=STREAMLIT_SERVER_ADDRESS=127.0.0.1", f"--setenv=STREAMLIT_SERVER_PORT={web_port}",
        ])
    # {base} は run の番号が決まってから埋める。記録（command_json）には鍵を残さない。
    tail = [item.replace(PREVIEW_BASE_PLACEHOLDER, preview_base(row)) for item in command[1:]] if web_port is not None else command[1:]
    if watch is not None and watch.mode != "native":
        spec_file = live_paths.write_spec(row.id, {
            "run_id": row.id, "project": str(project), "cwd": str(cwd),
            "command": [executable, *tail], "build": list(build or []), "mode": watch.mode,
            "paths": watch.paths, "ignore": watch.ignore, "debounce_ms": watch.debounce_ms,
            "state_file": str(live_paths.state_file(project, row.id)),
            # 見張り役のために入れる PYTHONPATH を、子へは渡さない（利用者の app パッケージと衝突する）
            "child_pythonpath": environment.get("PYTHONPATH"),
        })
        backend_dir = str(Path(__file__).resolve().parents[2])
        argv.append(f"--setenv=PYTHONPATH={backend_dir}")
        # -P: 作業フォルダ（プロジェクト）を import の探し先に入れない。入れると利用者の app.py が
        # ControlDeck の app より先に読まれ、見張り役が起動しない（2026-11-21 実機: ValueError in app.py）
        argv.extend([sys.executable, "-P", "-m", "app.project_lab.live", "--spec", str(spec_file)])
    else:
        argv.extend([executable, *tail])
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    if result.returncode != 0:
        row.status = "FAILED"
        row.result = "START_FAILED"
        row.error_redacted = service.redact_text((result.stderr or result.stdout or "systemd-run failed")[:4000])
        row.finished_at = datetime.now(timezone.utc)
        db.commit()
        live_paths.remove_spec(row.id)
        raise ProjectRunError(row.error_redacted)
    row.status = "RUNNING"
    db.commit()
    return row


def start_run(
    db: Session, *, project_id: str, profile_id: str, timeout_seconds: int, created_by: int | None, on: str = LOCAL_ID,
) -> ProjectRun:
    project = service.resolve_project(project_id)
    manifest = service.load_manifest(project)
    profile = next((item for item in manifest.profiles if item.id == profile_id), None)
    if profile is None:
        raise ProjectRunError("実行profileが見つかりません")
    if profile.type not in {"cli", "test", "web"}:
        raise ProjectRunError("実行できるprofileはcli/test/webです")
    if not profile.command:
        raise ProjectRunError("profile commandが空です")
    if profile.secret_refs:
        raise ProjectRunError("Secret注入はcredential分離Phaseまで利用できません")
    cwd = (project / profile.cwd).resolve()
    if not cwd.is_dir() or not _inside(cwd, project):
        raise ProjectRunError("profile cwdがproject外か、存在しません")
    if far := _launch_far(
        db, project=project, project_id=project_id, project_name=manifest.name, profile_id=profile.id, profile_type=profile.type,
        command=profile.command, cwd=cwd, timeout_seconds=timeout_seconds, created_by=created_by, on=on, profile=profile,
    ):
        return far
    web_port = _allocate_web_port(db) if profile.type == "web" else None
    command = _command_with_runtime(profile.command, web_port=web_port)
    executable = _resolve_executable(command[0], cwd, project)
    watch = profile.watch if profile.watch and profile.watch.mode != "native" else None
    build: list[str] = []
    if watch is not None and watch.build:
        build_command = _command_with_runtime(watch.build, web_port=web_port)
        build = [_resolve_executable(build_command[0], cwd, project), *build_command[1:]]
    return _launch(
        db, project=project, project_id=project_id, project_name=manifest.name,
        profile_id=profile.id, profile_type=profile.type, command=command, executable=executable,
        cwd=cwd, environment=profile.environment, timeout_seconds=timeout_seconds,
        web_port=web_port, created_by=created_by, manifest=manifest, watch=watch, build=build,
    )


def start_file_run(
    db: Session, *, project_id: str, artifact_path: str, timeout_seconds: int, created_by: int | None, on: str = LOCAL_ID,
) -> ProjectRun:
    """manifestなしでも、project内のPython／JavaScript fileを1本だけ隔離実行する。"""
    project = service.resolve_project(project_id)
    path = service.resolve_artifact(project, artifact_path)
    runtime = service.FILE_RUNTIMES.get(path.suffix.lower())
    if runtime is None:
        raise ProjectRunError("このfileは単体実行に対応していません（Python／JavaScriptのみ）")
    cwd = path.parent
    if not _inside(cwd, project):
        raise ProjectRunError("実行fileがproject外です")
    manifest, _ = service._read_manifest(project)
    command = [runtime, f"./{path.name}"]
    common: dict[str, Any] = {
        "project": project, "project_id": project_id, "project_name": manifest.name if manifest else project.name,
        "profile_id": f"file:{path.name}"[:64], "profile_type": "file", "command": command, "cwd": cwd,
        "timeout_seconds": timeout_seconds, "created_by": created_by,
    }
    if far := _launch_far(db, **common, on=on):
        return far
    return _launch(db, **common, executable=_resolve_executable(runtime, cwd, project), environment={}, web_port=None, manifest=manifest)


def _show(unit_name: str) -> dict[str, str] | None:
    _, systemctl, _ = _systemd_tools()
    result = subprocess.run(
        [systemctl, "--user", "show", f"{unit_name}.service", "--no-pager",
         "--property=LoadState", "--property=ActiveState", "--property=SubState",
         "--property=Result", "--property=ExecMainStatus", "--property=MainPID"],
        capture_output=True, text=True, timeout=5, check=False,
    )
    if result.returncode != 0:
        return None
    return {key: value for line in result.stdout.splitlines() if "=" in line for key, value in [line.split("=", 1)]}


def web_preview_ready(row: ProjectRun) -> bool:
    """割当portをrun unitのmain processか子processが実際にLISTEN中か検査する。"""
    if row.profile_type != "web" or not row.web_port or row.status not in RUNNING_STATES:
        return False
    state = _show(row.unit_name)
    if not state or state.get("ActiveState") != "active":
        return False
    try:
        pid = int(state.get("MainPID", "0"))
        root = psutil.Process(pid)
        for process in [root, *root.children(recursive=True)]:
            connections = (getattr(process, "net_connections", None) or process.connections)(kind="tcp")
            if any(connection.status == psutil.CONN_LISTEN and connection.laddr
                   and connection.laddr.port == row.web_port for connection in connections):
                return True
    except (ValueError, psutil.Error, OSError):
        return False
    return False


_finalize_locks: dict[int, threading.Lock] = {}


def _finalize_artifacts(db: Session, row: ProjectRun) -> None:
    """成果物を記録して確定する。画面の読み取りと見張りが同じ終わりを同時に見つけても、2 重に記録しない。"""
    run_id = row.id
    with _finalize_locks.setdefault(run_id, threading.Lock()):      # 大きい成果物の計算で、ほかの実行を待たせない
        _record_artifacts(db, row)
        db.commit()
    _finalize_locks.pop(run_id, None)


def _record_artifacts(db: Session, row: ProjectRun) -> None:
    if db.execute(select(ProjectRunArtifact).where(ProjectRunArtifact.run_id == row.id)).first():
        return
    try:
        project = service.resolve_project(row.project_id)
        manifest, _ = service._read_manifest(project)
        initial = json.loads(row.initial_artifacts_json or "{}")
    except (ValueError, json.JSONDecodeError):
        return
    current = _artifact_snapshot(project, manifest)
    for relative, state in current.items():
        old = initial.get(relative)
        if old == state:
            continue
        try:
            path = service.resolve_artifact(project, relative)
        except service.ProjectLabError:
            continue
        db.add(ProjectRunArtifact(
            run_id=row.id, path=relative, kind=service.ARTIFACT_KINDS.get(path.suffix.lower(), "file"),
            mime_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            size=state["size"], checksum=_checksum(path), change_type="created" if old is None else "modified",
        ))


def refresh_run(db: Session, row: ProjectRun) -> ProjectRun:
    if row.status in TERMINAL_STATES:
        return row
    if far_runs.is_far(row):
        if far_runs.settle(row):
            row.error_redacted = service.redact_text(row.error_redacted)
            row.finished_at = datetime.now(timezone.utc)
            db.commit()
            _announce_finished(row)
        return row
    state = _show(row.unit_name)
    if state is None or state.get("LoadState") == "not-found":
        row.status = "INTERRUPTED"
        row.result = "UNIT_NOT_FOUND"
        row.error_redacted = "systemd unitの状態を取得できません"
    elif state.get("ActiveState") in {"active", "activating", "reloading"} and state.get("SubState") != "exited":
        row.status = "RUNNING"
        db.commit()
        return row
    else:
        result = state.get("Result", "")
        try:
            row.exit_code = int(state.get("ExecMainStatus", "0"))
        except ValueError:
            row.exit_code = None
        if result == "timeout":
            row.status = "TIMED_OUT"
        elif result in {"success", ""} and (row.exit_code in {0, None}):
            row.status = "SUCCEEDED"
        else:
            row.status = "FAILED"
        row.result = result or row.status.lower()
    row.finished_at = datetime.now(timezone.utc)
    _finalize_artifacts(db, row)
    live_paths.remove_spec(row.id)
    _announce_finished(row)
    return row


_announced: set[int] = set()
_announced_lock = threading.Lock()
_FINISHED_LABELS = {
    "SUCCEEDED": "完了しました", "FAILED": "失敗しました", "TIMED_OUT": "時間切れで止まりました",
    "INTERRUPTED": "途中で止まりました",
}


def _announce_finished(row: ProjectRun) -> None:
    """実行が終わったことを、起動した人の端末へ Web Push で知らせる（取り消したときは知らせない）。

    通知をタップすると、その project の実行結果を開く。"""
    label = _FINISHED_LABELS.get(row.status)
    if label is None or not row.created_by:
        return
    # 画面の読み取りと見張りが同じ終わりを同時に見つけることがある。1 回だけ知らせる。
    with _announced_lock:
        if row.id in _announced:
            return
        _announced.add(row.id)
    from urllib.parse import quote

    from app.alerts.events import notify_event

    detail = f"終了コード {row.exit_code}" if row.status == "FAILED" and row.exit_code is not None else ""
    notify_event(
        "project_run", title=f"{row.project_name}: {row.profile_id} が{label}",
        body=detail or f"実行 #{row.id}",
        url=f"/project-lab?project={quote(row.project_id)}&run={row.id}",
        tag=f"project-run-{row.id}", user_ids=[row.created_by],
    )


WATCH_INTERVAL_SECONDS = 5


async def watch_runs_loop() -> None:
    """動いている実行の終わりを見つける。画面を閉じていても、終わったら通知を出すため
    （前は誰かが画面で状態を読むまで、終わったことに気づかなかった）。"""
    import asyncio

    from app.database import SessionLocal

    def tick() -> None:
        with SessionLocal() as db:
            rows = db.execute(select(ProjectRun).where(ProjectRun.status.in_(RUNNING_STATES))).scalars().all()
            for row in rows:
                try:
                    refresh_run(db, row)
                except Exception:  # noqa: BLE001 - 1 件の失敗で見張りを止めない
                    logger.exception("実行 #%s の状態を確かめられません", row.id)

    while True:
        await asyncio.sleep(WATCH_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001
            logger.exception("Project Run の見張りが失敗しました")


def cancel_run(db: Session, row: ProjectRun) -> ProjectRun:
    refresh_run(db, row)
    if row.status not in RUNNING_STATES:
        raise ProjectRunError("この実行は既に終了しています")
    if far_runs.is_far(row):
        far_runs.stop(row)
        row.status, row.result, row.finished_at = "CANCELED", "canceled", datetime.now(timezone.utc)
        db.commit()
        return row
    _, systemctl, _ = _systemd_tools()
    result = subprocess.run(
        [systemctl, "--user", "stop", f"{row.unit_name}.service"],
        capture_output=True, text=True, timeout=15, check=False,
    )
    if result.returncode != 0:
        raise ProjectRunError("systemd unitを停止できません")
    row.status = "CANCELED"
    row.result = "canceled"
    row.finished_at = datetime.now(timezone.utc)
    _finalize_artifacts(db, row)
    live_paths.remove_spec(row.id)
    return row


def run_logs(row: ProjectRun) -> str:
    if far_runs.is_far(row):
        return service.redact_text(far_runs.logs(row))
    _, _, journalctl = _systemd_tools()
    result = subprocess.run(
        [journalctl, "--user", "--unit", f"{row.unit_name}.service", "--output=cat", "--no-pager", "--lines=2000"],
        capture_output=True, timeout=10, check=False,
    )
    raw = result.stdout[-MAX_LOG_BYTES:].decode("utf-8", errors="replace")
    return service.redact_text(raw)


def run_out(db: Session, row: ProjectRun, *, include_logs: bool = False) -> dict[str, Any]:
    refresh_run(db, row)
    artifacts = db.execute(select(ProjectRunArtifact).where(ProjectRunArtifact.run_id == row.id).order_by(ProjectRunArtifact.id)).scalars().all()
    elapsed_ms = None
    if row.finished_at:
        started_at = row.started_at if row.started_at.tzinfo else row.started_at.replace(tzinfo=timezone.utc)
        finished_at = row.finished_at if row.finished_at.tzinfo else row.finished_at.replace(tzinfo=timezone.utc)
        elapsed_ms = max(0, int((finished_at - started_at).total_seconds() * 1000))
    return {
        "id": row.id, "projectId": row.project_id, "projectName": row.project_name,
        "profileId": row.profile_id, "profileType": row.profile_type, "status": row.status,
        "command": json.loads(row.command_json or "[]"), "environmentNames": json.loads(row.environment_names_json or "[]"),
        "workingDirectory": row.working_directory, "machine": far_runs.machine(row), "timeoutSeconds": row.timeout_seconds,
        "previewUrl": preview_base(row) if row.profile_type == "web" else None,
        "previewReady": web_preview_ready(row) if row.profile_type == "web" else False,
        "result": row.result, "exitCode": row.exit_code, "error": row.error_redacted,
        "startedAt": row.started_at.isoformat(), "finishedAt": row.finished_at.isoformat() if row.finished_at else None,
        "elapsedMs": elapsed_ms,
        "artifacts": [{
            "id": item.id, "path": item.path, "kind": item.kind, "mimeType": item.mime_type,
            "size": item.size, "checksum": item.checksum, "changeType": item.change_type,
        } for item in artifacts],
        **({"logs": run_logs(row)} if include_logs else {}),
    }
