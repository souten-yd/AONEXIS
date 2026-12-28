from __future__ import annotations

import asyncio
import platform
import socket
import time
from datetime import datetime, timedelta, timezone

import psutil
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import get_config
from app.database import SessionLocal, get_db
from app.models import MetricHour, MetricMinute, User
from app.monitoring.collector import collector
from app.platforms import host
from app.platforms.base import processes
from app.security.deps import authenticate_websocket, require_permission

router = APIRouter(prefix="/system", tags=["system"])

# 無出力でもこの間隔で送る。利用者側は 16 秒黙ると回線が死んだと見なすので、
# 収集が詰まっている間も回線を暖めておく。terminals と同じ 5 秒に揃える。
HEARTBEAT_INTERVAL_SECONDS = 5.0


@router.get("/overview")
def overview(user: User = Depends(require_permission("system.view"))):
    latest = collector.latest or {}
    return {
        "metrics": latest,
        "host": {
            "hostname": socket.gethostname(),
            "os": host.os_name(),
            "kernel": platform.release(),
            "boot_time": datetime.fromtimestamp(psutil.boot_time(), tz=timezone.utc).isoformat(),
            "uptime_seconds": time.time() - psutil.boot_time(),
            "time": datetime.now().astimezone().isoformat(),
            "timezone": str(datetime.now().astimezone().tzinfo),
        },
    }


@router.get("/backup")
def download_backup(
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    """DB / 設定 / ユニットを tar.gz にまとめてダウンロードする（管理操作）。"""
    import os
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    from fastapi.responses import FileResponse

    from app.audit import service as audit
    from app.config import REPO_ROOT

    out_dir = Path(tempfile.mkdtemp(prefix="cd-backup-"))
    script = REPO_ROOT / "scripts" / "backup.sh"
    try:
        subprocess.run(["bash", str(script), str(out_dir)], capture_output=True, text=True, timeout=120, check=True,
                       env={**os.environ, "CONTROL_DECK_VENV": sys.prefix})
    except subprocess.CalledProcessError as e:
        reason = (e.stderr or "").strip().splitlines()[-1:] or [f"終了コード {e.returncode}"]
        raise HTTPException(status_code=500, detail=f"バックアップ生成に失敗しました: {reason[0][:300]}")
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=500, detail="バックアップ生成に失敗しました: 120 秒で終わりませんでした")
    archives = sorted(out_dir.glob("*.tar.gz"))
    if not archives:
        raise HTTPException(status_code=500, detail="バックアップファイルが生成されませんでした")
    audit.record(db, "system.backup", user=user, resource_type="system", request=request)
    return FileResponse(archives[-1], filename=archives[-1].name, media_type="application/gzip")


class BackupPhraseBody(BaseModel):
    phrase: str | None = Field(default=None, max_length=200)


def _backup_job(kind: str, title: str, work, user: User):  # noqa: ANN001
    """Job にして流す（動いている event loop の上から呼ぶ）。"""
    from app.database import backup
    from app.jobs import service as jobs

    async def run(job):  # noqa: ANN001
        loop = asyncio.get_running_loop()
        try:
            return await asyncio.to_thread(work, lambda text, done, total: loop.call_soon_threadsafe(job.set_progress, text, done, total))
        except backup.BackupError as exc:
            raise RuntimeError(str(exc)) from exc

    return {"job_id": jobs.create(kind, title, run, user.id).id}


@router.get("/backups")
def backup_status(user: User = Depends(require_permission("settings.manage"))):
    """外付けへの、暗号化したバックアップの様子（database/backup.py）。"""
    from app.database import backup

    return backup.status()


@router.post("/backups/phrase")
def backup_set_phrase(body: BackupPhraseBody, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """合言葉を決めて始める。空なら、こちらで作る。合言葉は、この答えの 1 回だけ返す（保存しない）。"""
    from app.audit import service as audit
    from app.database import backup

    try:
        phrase = backup.set_phrase(body.phrase)
    except backup.BackupError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "system.backup.phrase", user=user, resource_type="system", request=request)
    return {"phrase": phrase, **backup.status()}


@router.delete("/backups")
def backup_disable(request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    from app.audit import service as audit
    from app.database import backup

    backup.disable()
    audit.record(db, "system.backup.disable", user=user, resource_type="system", request=request)
    return backup.status()


@router.post("/backups/run", status_code=202)
async def backup_run(request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    from app.audit import service as audit
    from app.database import backup

    if not backup.settings()["key"]:
        raise HTTPException(status_code=409, detail="バックアップの合言葉が決まっていません")
    audit.record(db, "system.backup.run", user=user, resource_type="system", request=request)
    return _backup_job("system.backup", "外付けへのバックアップ", backup.run, user)


@router.post("/backups/drill", status_code=202)
async def backup_drill(request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    from app.audit import service as audit
    from app.database import backup

    if not backup.settings()["key"]:
        raise HTTPException(status_code=409, detail="バックアップの合言葉が決まっていません")
    audit.record(db, "system.backup.drill", user=user, resource_type="system", request=request)
    return _backup_job("system.backup.drill", "バックアップの戻す練習", backup.drill, user)


@router.get("/self-status")
def self_status(user: User = Depends(require_permission("system.view"))):
    """Control Deck 自身の健全性（ウォッチドッグ・内部チェック・自己メンテナンス）。"""
    from app.maintenance.service import INTERVAL, last_run
    from app.maintenance.watchdog import health_checks, watchdog_enabled

    return {
        "watchdog_enabled": watchdog_enabled(),
        "checks": health_checks(),
        "maintenance": {
            "interval_seconds": INTERVAL,
            "last_run_at": last_run["at"],
            "last_results": last_run["results"],
        },
    }


# Explicit ControlDeck source updates; never run on boot.
# The worker is detached into an independent job because it must
# restart this web server after the frontend/backend have been rebuilt.
@router.get("/control-deck-update")
def control_deck_update_status(user: User = Depends(require_permission("settings.manage"))):
    from app.maintenance import self_update
    return self_update.status()


@router.get("/control-deck-update/history")
def control_deck_update_history(user: User = Depends(require_permission("settings.manage"))):
    """終わった本体の更新（新しい順）。設定画面の履歴と、自動で更新した後の一度だけの知らせに使う。"""
    from app.maintenance import self_update
    return {"items": self_update.history()}


@router.post("/control-deck-update", status_code=202)
def control_deck_update_start(
    body: dict, request: Request,
    user: User = Depends(require_permission("settings.manage")), db=Depends(get_db),
):
    from app.audit import service as audit
    from app.maintenance import self_update

    expected_sha = body.get("expected_sha")
    if set(body) != {"expected_sha"} or not isinstance(expected_sha, str):
        raise HTTPException(status_code=422, detail="expected_shaのみ指定できます")
    try:
        result = self_update.start(expected_sha)
    except self_update.SelfUpdateError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "system.control_deck_update", user=user, resource_type="system",
                 request=request, metadata={"target_sha": expected_sha})
    return result


@router.get("/control-deck-update/auto")
def control_deck_auto_update(user: User = Depends(require_permission("settings.manage"))):
    """自動適用の設定と、いま待っている理由（使用中なら何で使われているか）。"""
    from app.maintenance import auto_update

    return {**auto_update.get_settings(), "busy": auto_update.busy_reasons(), "hold": auto_update.get_hold(),
            "gave_up": auto_update.gave_up(), "stopped": auto_update.stopped(), "last_check": auto_update.last_check or None}


@router.put("/control-deck-update/auto")
def control_deck_auto_update_save(
    body: dict, request: Request,
    user: User = Depends(require_permission("settings.manage")), db=Depends(get_db),
):
    from app.audit import service as audit
    from app.maintenance import auto_update

    allowed = set(auto_update.DEFAULTS)
    if not body or set(body) - allowed:
        raise HTTPException(status_code=422, detail="enabled / idle_minutes / check_interval_minutes / force / hold_on_rollback だけ指定できます")
    for key in ("enabled", "force", "hold_on_rollback"):
        if key in body and not isinstance(body[key], bool):
            raise HTTPException(status_code=422, detail=f"{key} は true / false です")
    for key in ("idle_minutes", "check_interval_minutes"):
        if key in body and (not isinstance(body[key], int) or isinstance(body[key], bool)):
            raise HTTPException(status_code=422, detail=f"{key} は整数です")
    result = auto_update.save_settings(body)
    audit.record(db, "system.control_deck_auto_update", user=user, resource_type="system",
                 request=request, metadata={key: result[key] for key in allowed})
    return {**result, "busy": auto_update.busy_reasons()}


@router.get("/cpu-fan")
def cpu_fan_settings(user: User = Depends(require_permission("system.view"))):
    """CPU ファンの選び方。candidates は回転している板のファン（回転数 0 は除く）。"""
    from app.monitoring import cpu_fan

    rpm, pwm = cpu_fan.read_cpu_fan()
    return {"index": cpu_fan.configured_index(), "candidates": cpu_fan.list_fans(),
            "current": {"rpm": rpm, "pwm_percent": pwm}}


@router.put("/cpu-fan")
def cpu_fan_save(
    body: dict, request: Request,
    user: User = Depends(require_permission("settings.manage")), db=Depends(get_db),
):
    from app.audit import service as audit
    from app.monitoring import cpu_fan

    try:
        index = cpu_fan.save_index(body.get("index"))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "system.cpu_fan_index", user=user, resource_type="system", request=request, metadata={"index": index})
    return {"index": index}


# L2 の承認（docs/POLICY-autonomous-development.md）。依頼は CLI（./deck.sh approval request）から作る。
@router.get("/approvals")
def approvals_list(include_done: bool = False, user: User = Depends(require_permission("settings.manage"))):
    from app.maintenance import approvals

    return {"approvals": approvals.list_all(include_done=include_done)}


@router.post("/approvals/{approval_id}/{action}")
def approvals_decide(
    approval_id: str, action: str, request: Request, body: dict | None = None,
    user: User = Depends(require_permission("settings.manage")), db=Depends(get_db),
):
    from app.audit import service as audit
    from app.maintenance import approvals

    if action not in ("approve", "reject"):
        raise HTTPException(status_code=404, detail="操作が不正です")
    try:
        if action == "approve":
            record = approvals.approve(approval_id, user=user.username)
        else:
            record = approvals.reject(approval_id, user=user.username, reason=str((body or {}).get("reason") or ""))
    except approvals.ApprovalError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(db, f"system.approval.{action}", user=user, resource_type="approval", resource_id=approval_id,
                 request=request, metadata={"repo": record["repo"], "pr": record["pr"], "status": record["status"]})
    return record


@router.get("/disk")
def disk(user: User = Depends(require_permission("system.view"))):
    from app.monitoring.disks import disk_telemetry

    partitions = [
        p for p in psutil.disk_partitions(all=False)
        if p.fstype not in ("squashfs", "tmpfs", "devtmpfs", "overlay") and host.disk_shown(p.mountpoint)
    ]
    telemetry = disk_telemetry.snapshot([p.device for p in partitions])
    cpu_times = psutil.cpu_times_percent(interval=None)
    io_wait = getattr(cpu_times, "iowait", None)
    parts = []
    for p in partitions:
        try:
            total, used, percent = host.disk_usage(p.mountpoint)
        except OSError:
            continue
        parts.append(
            {
                "device": p.device,
                "mountpoint": p.mountpoint,
                "fstype": p.fstype,
                "total": total,
                "used": used,
                "percent": percent,
                "io_wait_percent": io_wait,
                **telemetry.get(p.device, {}),
            }
        )
    return parts


@router.get("/network")
def network(user: User = Depends(require_permission("system.view"))):
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    counters = psutil.net_io_counters(pernic=True)
    result = []
    for name, addr_list in addrs.items():
        ips = [a.address for a in addr_list if a.family == socket.AF_INET]
        if not host.network_shown(name, ips):
            continue
        st = stats.get(name)
        io = counters.get(name)
        result.append(
            {
                "interface": name,
                "ips": ips,
                "is_up": st.isup if st else False,
                "speed_mbps": st.speed if st else None,
                "bytes_recv": io.bytes_recv if io else 0,
                "bytes_sent": io.bytes_sent if io else 0,
            }
        )
    return result


@router.get("/processes")
def top_processes(
    limit: int = Query(default=15, le=50),
    user: User = Depends(require_permission("system.view")),
):
    procs = []
    for p in processes("pid", "name", "username", "cpu_percent", "memory_info"):
        try:
            info = p.info
            procs.append(
                {
                    "pid": info["pid"],
                    "name": info["name"],
                    "username": info["username"],
                    "cpu_percent": info["cpu_percent"] or 0.0,
                    "memory_bytes": info["memory_info"].rss if info["memory_info"] else 0,
                }
            )
        except psutil.Error:
            continue
    procs.sort(key=lambda x: x["cpu_percent"], reverse=True)
    return procs[:limit]


@router.get("/metrics/history")
def metrics_history(
    minutes: int = Query(default=15, ge=1, le=60 * 24 * 365),
    user: User = Depends(require_permission("system.view")),
    db=Depends(get_db),
):
    """生24時間、1分平均30日、1時間平均1年を期間に応じて返す。

    生の値は本体の中だけにあり、起動し直すと消える。生より前の部分は、残っている 1 分平均で埋める。"""
    cfg = get_config().monitoring
    cutoff_dt = datetime.now(timezone.utc) - timedelta(minutes=minutes)
    if minutes <= cfg.raw_retention_hours * 60:
        cutoff = cutoff_dt.timestamp()
        samples = []
        # 先に写しを取る（測定の側が同時に足すので、そのまま回すと「deque mutated」で落ちることがある）。新しい方から見て、期間を出たら止める。
        for s in reversed(list(collector.history)):
            if datetime.fromisoformat(s["timestamp"]).timestamp() < cutoff:
                break
            samples.append(
                {
                    "timestamp": s["timestamp"],
                    "cpu_percent": s["cpu"]["percent"],
                    "memory_percent": s["memory"]["percent"],
                    "gpu_percent": (s.get("gpu") or {}).get("utilization_percent"),
                    "vram_percent": _vram_pct(s),
                    "net_rx_bps": s["io"]["net_rx_bps"],
                    "net_tx_bps": s["io"]["net_tx_bps"],
                    # 残している平均には無い 2 つ（ホームの「流れ」が、開いた直後の線に使う）
                    "disk_bps": s["io"].get("disk_read_bps", 0) + s["io"].get("disk_write_bps", 0),
                    "power_watts": _power_watts(s),
                }
            )
        samples.reverse()
        # モバイル向けに最大 600 点へ間引き
        step = max(1, (len(samples) + 599) // 600)
        first = datetime.fromisoformat(samples[0]["timestamp"]) if samples else datetime.now(timezone.utc)
        # 期間の少し前から読む（1 分平均の点でも、線が左の端まで届く）
        older = _stored(db, MetricMinute, cutoff_dt - timedelta(seconds=90), first)
        return {"resolution": "raw", "samples": _thin(older, 600) + samples[::step]}

    model = MetricMinute if minutes <= cfg.minute_retention_days * 24 * 60 else MetricHour
    return {
        "resolution": "minute" if model is MetricMinute else "hour",
        "samples": _thin(_stored(db, model, cutoff_dt), 2000),
    }


def _thin(rows: list[dict], limit: int) -> list[dict]:
    return rows[:: max(1, (len(rows) + limit - 1) // limit)]


def _stored(db, model, since: datetime, until: datetime | None = None) -> list[dict]:
    """DB に残した平均。時刻は UTC と分かる形で返す（SQLite は時差の印を落とすので、付け直さないと画面が 9 時間ずれて読む）。"""
    query = select(model).where(model.timestamp >= since).order_by(model.timestamp)
    if until is not None:
        query = query.where(model.timestamp < until)
    return [
        {
            "timestamp": (r.timestamp if r.timestamp.tzinfo else r.timestamp.replace(tzinfo=timezone.utc)).isoformat(),
            "cpu_percent": r.cpu_percent,
            "memory_percent": r.memory_percent,
            "gpu_percent": r.gpu_percent,
            "vram_percent": r.vram_percent,
            "net_rx_bps": r.net_rx_bps,
            "net_tx_bps": r.net_tx_bps,
        }
        for r in db.execute(query).scalars()
    ]


def _power_watts(s: dict) -> float | None:
    """電源の出力の実測。読めないときは見積り。"""
    power = s.get("power") or {}
    if power.get("available") and power.get("output_power_w") is not None:
        return power["output_power_w"]
    return power.get("total_watts_estimated")


def _vram_pct(s: dict) -> float | None:
    gpu = s.get("gpu")
    if gpu and gpu.get("vram_used_bytes") is not None and gpu.get("vram_total_bytes"):
        return gpu["vram_used_bytes"] / gpu["vram_total_bytes"] * 100
    return None


@router.websocket("/metrics/stream")
async def metrics_stream(websocket: WebSocket):
    db = SessionLocal()
    try:
        user = await authenticate_websocket(websocket, db, "system.view")
        if user is None:
            return
    finally:
        db.close()
    await websocket.accept()
    if collector.latest:
        await websocket.send_json(collector.latest)
    queue = collector.subscribe()
    try:
        while True:
            try:
                snapshot = await asyncio.wait_for(queue.get(), HEARTBEAT_INTERVAL_SECONDS)
            except asyncio.TimeoutError:
                # 新しい値が来ない。最後の値に印を付けて送る。相手が居なければ
                # ここで送信が失敗するので、切断にも気づける。
                if collector.latest is None:
                    continue
                snapshot = {**collector.latest, "stale": True}
            await websocket.send_json(snapshot)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        collector.unsubscribe(queue)
