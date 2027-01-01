"""自己メンテナンスループ。

1 時間ごと（起動 5 分後に初回）に以下を実行する:
- OpenCode の箱の /tmp（data/sandboxes/project-tmp）の片付け（maintenance/project_tmp.py の決まり）
- 管理アプリログのローテーション（copytruncate + gzip、世代管理、保持日数）
- 期限切れ・失効セッションの purge
- 監査ログの保持期間超過分の削除
- SQLite WAL checkpoint + PRAGMA optimize
- data_dir ディスク残量の自己点検（少なければ通知し、さらに少なければ「増える仕事」を断る。require_room）
- 途中の物の片付け（LEFTOVERS の表。起動のすぐ後にも 1 回）

すべて失敗しても本体を止めない（ログに記録して継続）。
"""
from __future__ import annotations

import asyncio
import errno
import gzip
import logging
import os
import shutil
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import parts
from app.config import data_dir, get_config

logger = logging.getLogger("control_deck.maintenance")

INITIAL_DELAY = 300
LEFTOVER_DELAY = 30
INTERVAL = 3600

# 直近の実行結果（self-status API 用）
last_run: dict = {"at": None, "results": {}}


def rotate_log_file(path: Path, max_bytes: int, generations: int) -> bool:
    """copytruncate 方式でローテーションする。

    systemd の append: が保持する fd を切らないため、コピー後に元ファイルを truncate する。
    世代: path.1.gz（最新）〜 path.{generations}.gz（最古）。
    """
    if not path.exists() or path.stat().st_size <= max_bytes:
        return False
    # 既存世代を後ろへずらす
    oldest = path.with_name(f"{path.name}.{generations}.gz")
    oldest.unlink(missing_ok=True)
    for i in range(generations - 1, 0, -1):
        src = path.with_name(f"{path.name}.{i}.gz")
        if src.exists():
            src.rename(path.with_name(f"{path.name}.{i + 1}.gz"))
    # copy → gzip → truncate
    with path.open("rb") as f_in, gzip.open(path.with_name(f"{path.name}.1.gz"), "wb") as f_out:
        shutil.copyfileobj(f_in, f_out)
    with path.open("r+b") as f:
        f.truncate(0)
    return True


def _rotate_app_logs() -> dict:
    cfg = get_config().logs
    max_bytes = cfg.rotate_size_mb * 1024 * 1024
    rotated = 0
    removed = 0
    cutoff = time.time() - cfg.retention_days * 86400
    # アプリの出力と、オプション機能の常駐の出力（features/<id>/logs/service.log。常駐は動き続けるので、切らないと育ち続ける）
    for logs_root, pattern in ((data_dir() / "logs", "*/std*.log"), (data_dir() / "features", "*/logs/service.log")):
        if not logs_root.is_dir():
            continue
        for log_file in logs_root.glob(pattern):
            try:
                if rotate_log_file(log_file, max_bytes, cfg.rotate_generations):
                    rotated += 1
            except OSError as e:
                logger.warning("ローテーション失敗 %s: %s", log_file, e)
        for gz in logs_root.glob(pattern + ".*.gz"):
            try:
                if gz.stat().st_mtime < cutoff:
                    gz.unlink()
                    removed += 1
            except OSError:
                pass
    return {"rotated": rotated, "expired_removed": removed}


def _purge_sessions() -> dict:
    from sqlalchemy import delete, or_

    from app.database import SessionLocal
    from app.models import UserSession

    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    db = SessionLocal()
    try:
        result = db.execute(
            delete(UserSession).where(
                or_(UserSession.expires_at < cutoff, UserSession.revoked_at < cutoff)
            )
        )
        db.commit()
        return {"purged": result.rowcount}
    finally:
        db.close()


def _purge_audit_logs() -> dict:
    from sqlalchemy import delete

    from app.database import SessionLocal
    from app.models import AuditLog

    days = get_config().logs.audit_retention_days
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    db = SessionLocal()
    try:
        result = db.execute(delete(AuditLog).where(AuditLog.timestamp < cutoff))
        db.commit()
        return {"purged": result.rowcount, "retention_days": days}
    finally:
        db.close()


OPTIMIZE_RETRIES = 3
OPTIMIZE_BUSY_TIMEOUT_MS = 15000
OPTIMIZE_RETRY_SLEEP_SEC = 5.0


def _optimize_db() -> dict:
    """WAL の checkpoint と PRAGMA optimize。他の書き込みと重なって "database is locked" にならないよう、
    busy_timeout を長めに取り、それでも塞がっていたら間を置いてやり直す（最後まで塞がれば skipped で次回へ）。"""
    import time

    from sqlalchemy import text
    from sqlalchemy.exc import OperationalError

    from app.database import engine

    if not engine.url.drivername.startswith("sqlite"):
        return {"skipped": True}
    last: Exception | None = None
    for attempt in range(OPTIMIZE_RETRIES):
        try:
            with engine.connect() as conn:
                conn.execute(text(f"PRAGMA busy_timeout={OPTIMIZE_BUSY_TIMEOUT_MS}"))
                # TRUNCATE は読み手・書き手を待つ。塞がっているときは PASSIVE で足りる分だけ進める
                conn.execute(text("PRAGMA wal_checkpoint(PASSIVE)" if attempt else "PRAGMA wal_checkpoint(TRUNCATE)"))
                conn.execute(text("PRAGMA optimize"))
            return {"ok": True, "attempts": attempt + 1}
        except OperationalError as exc:
            if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                raise
            last = exc
            time.sleep(OPTIMIZE_RETRY_SLEEP_SEC * (attempt + 1))
    logger.info("optimize_db: 書き込みと重なったため今回は見送ります（次回に回す）: %s", last)
    return {"skipped": True, "reason": "database_locked"}


GIB = 1024 ** 3
# 空きの段（docs/design-resilience-and-security.md 1 節の 7）。割合だけで決めると、大きいディスクでは 100 GB 空いていても
# 「少ない」になるので、割合と量の両方を下回ったときだけにする。2 GiB を切ったら、割合に関わらず「増える仕事」を断る。
DISK_LOW = (15.0, 50 * GIB)        # 通知する
DISK_TIGHT = (5.0, 20 * GIB)       # 増える仕事（預かり・受け取り・写し・取得）を断る。DB と常駐の物は続ける
DISK_FLOOR = 2 * GIB
DISK_RECHECK_SECONDS = 30.0
DISK_NOTIFY_SECONDS = 6 * 3600

_disk_lock = threading.Lock()
_disk_seen: dict[int, tuple[float, str, int]] = {}      # 装置 → (見た時刻・段・空き)


class DiskTight(OSError):
    """空きが少なく、増える仕事を始めない。文はそのまま利用者へ見せられる。"""


def disk_level(free: int, total: int) -> str:
    percent = free / total * 100 if total else 0.0
    if free < DISK_FLOOR or (percent < DISK_TIGHT[0] and free < DISK_TIGHT[1]):
        return "tight"
    if percent < DISK_LOW[0] and free < DISK_LOW[1]:
        return "low"
    return "ok"


def disk_state(path: Path | None = None, *, fresh: float | None = None) -> dict:
    """path のある装置の空きの段。同じ装置は fresh 秒まで前の値を使う（預かりの 1 切れごとに OS へ聞かない）。"""
    place = Path(path) if path is not None else data_dir()
    while not place.exists() and place != place.parent:
        place = place.parent
    device, now = place.stat().st_dev, time.monotonic()
    fresh = DISK_RECHECK_SECONDS if fresh is None else fresh
    with _disk_lock:
        seen = _disk_seen.get(device)
        if seen is None or now - seen[0] >= fresh:
            usage = shutil.disk_usage(place)
            seen = (now, disk_level(usage.free, usage.total), usage.free)
            _disk_seen[device] = seen
    return {"level": seen[1], "free": seen[2], "path": str(place)}


def require_room(what: str, path: Path | None = None) -> None:
    """増える仕事を始める前に呼ぶ。空きが「断る段」なら DiskTight。空けば、次の頼みから人の手なしで通る。"""
    state = disk_state(path)
    if state["level"] != "tight":
        return
    _notify_disk(state)
    raise DiskTight(errno.ENOSPC, f"ディスクの空きが少ないため、{what}を始められません（空き {state['free'] / GIB:.1f} GB）。"
                                  "要らないファイルを消すと、そのまま使えます")


def _notify_disk(state: dict) -> None:
    try:
        from app.alerts.events import notify_event

        tight = state["level"] == "tight"
        notify_event("disk_low", title="ディスクの空きが少ない" if not tight else "ディスクの空きが少なく、増える仕事を止めています",
                     body=f"空き {state['free'] / GIB:.1f} GB（{state['path']}）", url="/settings", tag=f"disk-{state['level']}",
                     permission="settings.manage", cooldown=DISK_NOTIFY_SECONDS, urgent=tight)
    except Exception:  # noqa: BLE001 - 通知できなくても、手入れと断りは続ける
        logger.warning("ディスクの空きの通知を出せません", exc_info=True)


def _check_disk() -> dict:
    usage = shutil.disk_usage(data_dir())
    percent_free = usage.free / usage.total * 100
    state = disk_state(fresh=0)
    if state["level"] != "ok":
        logger.warning("data_dir のディスク残量が少なくなっています: 残り %.1f%%・%.1f GB（%s）", percent_free, usage.free / GIB, data_dir())
        _notify_disk(state)
    return {"free_percent": round(percent_free, 1), "free_gb": round(usage.free / GIB, 1), "level": state["level"]}


# ---- 途中の物の片付け（docs/design-resilience-and-security.md 2.2）
# 落ちた・切れた・やめた後に残る物を、物ごとの決まりで消す。足すときは LEFTOVERS に 1 行。
# 受け取り箱・貸し出しの渡す箱・写しの広げかけ・CLI の箱は、持ち主の部品が自分の決まりで消している（上の TASKS と各部品）。
LEFTOVER_SECONDS = 24 * 3600        # 途中の預かり。続きを送れば時刻が新しくなるので、動いている物は消えない
KEEP_BACKUPS = 3                    # 更新の前の控え・移行の前の写しを残す数


def _sweep_file_uploads() -> int:
    from app.files.service import sweep_uploads

    return sweep_uploads(LEFTOVER_SECONDS)


def _sweep_knowledge_uploads() -> int:
    from app.knowledge import upload

    return upload.sweep()


def _newest_kept(items: list[Path], keep: int) -> list[Path]:
    """古い順に並べた、消してよい物（新しい keep 個は残す）。"""
    def changed(item: Path) -> float:
        try:
            return item.stat().st_mtime
        except OSError:
            return 0.0

    return sorted(items, key=changed, reverse=True)[keep:]


def _prune_update_backups() -> int:
    """更新のたびに作る控え（data/updates/backup-<時刻>）。更新が動いている間は触らない。"""
    from app.maintenance import self_update

    if self_update._read_state().get("phase") in ("scheduled", "running"):  # noqa: SLF001
        return 0
    folder = data_dir() / "updates"
    removed = 0
    for old in _newest_kept([item for item in folder.glob("backup-*") if item.is_dir() and not item.is_symlink()], KEEP_BACKUPS):
        shutil.rmtree(old, ignore_errors=True)
        removed += not old.exists()
    return removed


def _prune_migration_backups() -> int:
    """DB の移行の前に作る写し（data/migration-backups/*.db と、その添え書き）。"""
    folder = data_dir() / "migration-backups"
    removed = 0
    for old in _newest_kept([item for item in folder.glob("*.db") if item.is_file() and not item.is_symlink()], KEEP_BACKUPS):
        old.with_suffix(".manifest.json").unlink(missing_ok=True)
        old.unlink(missing_ok=True)
        removed += 1
    return removed


def _sweep_backup_work() -> int:
    from app.database import backup

    return backup.sweep_work()


LEFTOVERS = {
    "file_uploads": _sweep_file_uploads,
    "knowledge_uploads": _sweep_knowledge_uploads,
    "update_backups": _prune_update_backups,
    "migration_backups": _prune_migration_backups,
    "backup_work": _sweep_backup_work,
}


def held_for_people() -> dict:
    """自動では消さない物の数（人が中を確かめてから消す）: 戻す前の退避・交代で退けたデータ。"""
    root = data_dir()
    kept = root / "standby" / "kept"
    return {"pre_restore": len(list(root.glob("pre-restore-*"))), "standby_kept": len(list(kept.iterdir())) if kept.is_dir() else 0}


def sweep_leftovers() -> dict:
    removed: dict = {}
    for name, sweep in LEFTOVERS.items():
        try:
            removed[name] = int(sweep())
        except Exception as exc:  # noqa: BLE001 - 1 つ消せなくても、ほかは続ける
            logger.warning("途中の物を片付けられません（%s）: %s", name, exc)
            removed[name] = -1
    if any(count > 0 for count in removed.values()):
        logger.info("途中の物を片付けました: %s", {name: count for name, count in removed.items() if count > 0})
    return {"removed": removed, "held": held_for_people()}


def _purge_file_trash() -> dict:
    from app.files.service import enforce_trash_limits, purge_expired_trash

    removed = purge_expired_trash()
    enforce_trash_limits()
    return {"purged": removed, "retention_days": get_config().files.trash_retention_days}


def _clean_project_tmp() -> dict:
    from app.maintenance import project_tmp

    return project_tmp.run()


def _sweep_cli_boxes() -> dict:
    """落ちた CLI の箱の残り（中継 sandbox_gateway・proxy・HOME）を定期に片付ける。以前は次の箱を作るときだけ見ていた。"""
    from app.maintenance import cli_box

    return {"swept": cli_box.sweep_stale()}


def _sweep_opencode_configs() -> dict:
    """使い終わった Nexarch の OpenCode 設定フォルダ（期限の短い MCP の鍵が入る）を片付ける。動いている実行の物は残す。"""
    from app.integrations.opencode import provider

    result = provider.sweep_team_configs()
    return {"removed": result["removed"], "kept": result["kept"]}


def _sweep_addon_inbox() -> dict:
    from app.addons import inbox

    return inbox.sweep()


TASKS = {
    "rotate_app_logs": _rotate_app_logs,
    "purge_sessions": _purge_sessions,
    "purge_audit_logs": _purge_audit_logs,
    "purge_file_trash": _purge_file_trash,
    "clean_project_tmp": _clean_project_tmp,
    "optimize_db": _optimize_db,
    "check_disk": _check_disk,
    "sweep_cli_boxes": _sweep_cli_boxes,
    "sweep_opencode_configs": _sweep_opencode_configs,
    "sweep_addon_inbox": _sweep_addon_inbox,
    "sweep_leftovers": sweep_leftovers,
}


def run_maintenance() -> dict:
    results: dict = {}
    for name, fn in TASKS.items():
        try:
            results[name] = {"ok": True, **fn()}
        except Exception as e:
            logger.exception("メンテナンスタスク %s 失敗", name)
            results[name] = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    last_run["at"] = datetime.now(timezone.utc).isoformat()
    last_run["results"] = results
    logger.info("自己メンテナンス完了: %s", {k: v.get("ok") for k, v in results.items()})
    return results


async def maintenance_loop() -> None:
    from app.maintenance.watchdog import beat

    # 落ちた直後がいちばん残っているので、片付けだけは起動のすぐ後にも流す（重い手入れは今までどおり 5 分後）
    await asyncio.sleep(LEFTOVER_DELAY)
    try:
        await asyncio.to_thread(sweep_leftovers)
    except Exception:
        logger.exception("startup leftover sweep error")
    await asyncio.sleep(INITIAL_DELAY - LEFTOVER_DELAY)
    while True:
        try:
            await asyncio.to_thread(run_maintenance)
        except Exception:
            logger.exception("maintenance loop error")
        try:
            # 外付けへのバックアップと、戻す練習（合言葉を決めた機械だけ。時刻が来ていれば流す）
            from app.database import backup

            await asyncio.to_thread(backup.tick)
        except Exception:
            logger.exception("backup tick error")
        if not parts.lends():
            try:
                # 特許ウォッチ（期限の来たものを Jobs へ）と期限の通知（1 日 1 回）。常駐を増やさずここから起こす
                from app.patents import watch

                await watch.tick()
            except Exception:
                logger.exception("patent watch tick error")
            try:
                # くり返しの時刻が来たサイトの巡回（Knowledge › Web から集める）
                from app.web_collector import crawl_run

                await crawl_run.tick()
            except Exception:
                logger.exception("web crawl tick error")
        beat("maintenance")
        await asyncio.sleep(INTERVAL)
