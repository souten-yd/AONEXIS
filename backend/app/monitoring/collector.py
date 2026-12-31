"""メトリクス収集。バックグラウンド asyncio タスクが定期収集し、
最新スナップショット + インメモリ履歴（生データ）+ 1 分／1 時間平均を保持する。
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

import psutil

from app import parts
from app.config import get_config
from app.monitoring.cpu_fan import read_cpu_fan
from app.monitoring.gpu import BaseProvider, detect_provider
from app.platforms import host

logger = logging.getLogger("control_deck.monitoring")
METRIC_FIELDS = (
    "cpu_percent", "memory_percent", "gpu_percent", "vram_percent",
    "disk_read_bps", "disk_write_bps", "net_rx_bps", "net_tx_bps",
)


class Point(NamedTuple):
    """グラフの 1 点。1 日分（4 万件）を溜めるので、測った全部（1 件 9 KB、1 日で約 390 MB）ではなく、グラフが読む値だけを持つ。"""
    timestamp: str
    cpu_percent: float
    memory_percent: float
    gpu_percent: float | None
    vram_percent: float | None
    net_rx_bps: float
    net_tx_bps: float
    disk_bps: float                # 残している 1 分平均には無い 2 つ（ホームの「流れ」が、開いた直後の線に使う）
    power_watts: float | None


def point(s: dict[str, Any]) -> Point:
    gpu, io, power = s.get("gpu") or {}, s["io"], s.get("power") or {}
    used, total = gpu.get("vram_used_bytes"), gpu.get("vram_total_bytes")
    measured = power.get("output_power_w") if power.get("available") else None          # 電源の出力の実測。読めないときは見積り
    return Point(s["timestamp"], s["cpu"]["percent"], s["memory"]["percent"], gpu.get("utilization_percent"),
                 used / total * 100 if used is not None and total else None, io["net_rx_bps"], io["net_tx_bps"],
                 io.get("disk_read_bps", 0) + io.get("disk_write_bps", 0), power.get("total_watts_estimated") if measured is None else measured)


def _pressure() -> dict[str, Any] | None:
    """メモリの段（余裕・注意・危険）と、その理由。読めなくても監視を止めない。"""
    try:
        from app.resources import pressure

        return pressure.status()
    except Exception:  # noqa: BLE001
        return None


def net_memory(mem) -> dict[str, Any]:
    """RAM の正味の利用量（利用者の依頼 2026-11-17）。

    psutil の used / percent は「プログラムが確保した分」だけで、ファイルを読み書きの速さのために置いている
    キャッシュを数えない。DS-XS（Maya）などはモデルのファイルをメモリに映して使う（約 75GiB）ので、RAM を
    ほぼ使い切っていても 15% と出ていた。ここでは、プログラムが確保した分に、プログラムが映して使っている
    ファイル（Mapped）を足し、誰も使っていない（映されていない）キャッシュだけを除く。
    """
    detail = host.memory_breakdown()
    if detail:
        return {"used_by_programs": mem.used, **detail}
    return {"total": mem.total, "used": mem.used, "percent": mem.percent, "used_by_programs": mem.used,
            "mapped_files": None, "idle_cache": None, "reserved": 0}


class MetricsCollector:
    def __init__(self) -> None:
        cfg = get_config().monitoring
        self.interval = max(1.0, float(cfg.interval_seconds))
        # 貸す専用の形には、グラフの画面が無いので溜めない
        maxlen = 1 if parts.lends() else int(cfg.raw_retention_hours * 3600 / self.interval)
        self.history: deque[Point] = deque(maxlen=maxlen)
        self.latest: dict[str, Any] | None = None
        self.gpu: BaseProvider = BaseProvider()
        self._last_disk = psutil.disk_io_counters()
        self._last_net = psutil.net_io_counters()
        self._last_time = time.monotonic()
        self._minute_bucket: list[dict[str, Any]] = []
        self._task: asyncio.Task | None = None
        self._subscribers: set[asyncio.Queue] = set()
        self._dropped = 0
        self._dropped_logged_at = 0.0

    # ---- 収集 ----

    def _collect_once(self) -> dict[str, Any]:  # noqa: C901
        now = time.monotonic()
        dt = max(0.001, now - self._last_time)

        cpu_percent = psutil.cpu_percent(interval=None)
        per_cpu = psutil.cpu_percent(interval=None, percpu=True)
        load1, load5, load15 = psutil.getloadavg()
        mem = psutil.virtual_memory()
        swap = psutil.swap_memory()

        disk_io = psutil.disk_io_counters()
        net_io = psutil.net_io_counters()
        disk_read_bps = (disk_io.read_bytes - self._last_disk.read_bytes) / dt if disk_io and self._last_disk else 0
        disk_write_bps = (disk_io.write_bytes - self._last_disk.write_bytes) / dt if disk_io and self._last_disk else 0
        net_rx_bps = (net_io.bytes_recv - self._last_net.bytes_recv) / dt
        net_tx_bps = (net_io.bytes_sent - self._last_net.bytes_sent) / dt
        self._last_disk, self._last_net, self._last_time = disk_io, net_io, now

        cpu_temp, cpu_fan_rpm, cpu_fan_percent = self._read_cpu_sensors()

        gpu_sample = None
        try:
            gpu_sample = self.gpu.sample()
        except Exception as e:  # GPU 取得失敗で全体を止めない
            logger.debug("GPU sample failed: %s", e)

        cpu_power = self._read_rapl_watts(dt)
        gpu_power = gpu_sample.get("power_watts") if gpu_sample else None
        total_power = None
        if cpu_power is not None or gpu_power is not None:
            total_power = (cpu_power or 0.0) + (gpu_power or 0.0)

        snapshot = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "cpu": {
                "percent": cpu_percent,
                "per_cpu": per_cpu,
                "load": [load1, load5, load15],
                "freq_mhz": host.cpu_mhz(),
                "temperature_c": cpu_temp,
                "fan_rpm": cpu_fan_rpm,
                "fan_percent": cpu_fan_percent,
                "cores": len(per_cpu),
            },
            "memory": {
                **net_memory(mem),
                "available": mem.available,
                "cached": getattr(mem, "cached", 0),
                "swap_total": swap.total,
                "swap_used": swap.used,
                "swap_percent": swap.percent,
                "pressure": _pressure(),
            },
            "gpu": dict(gpu_sample) if gpu_sample else None,
            "io": {
                "disk_read_bps": disk_read_bps,
                "disk_write_bps": disk_write_bps,
                "net_rx_bps": net_rx_bps,
                "net_tx_bps": net_tx_bps,
            },
            "power": self._power_section(cpu_power, gpu_power, total_power),
            "uptime_seconds": time.time() - psutil.boot_time(),
        }
        # 負荷の記録（長く残す集計）。同じ標本に /proc の指標を足して溜める。失敗しても収集は続ける
        from app.diagnostics.load import recorder as load_recorder

        load_recorder.sample(snapshot)
        return snapshot

    @staticmethod
    def _read_cpu_sensors() -> tuple[float | None, int | None, int | None]:
        """CPU の温度・ファンの回転数・ファンの指令値（%）。OS から直に読めなければ hwmon（Linux）。"""
        from_host = host.cpu_sensors()
        if from_host is not None:
            return (*from_host, None)          # 指令値の代わりに macOS が自分で決めている
        cpu_temp = None
        cpu_fan_rpm = None
        try:
            temps = psutil.sensors_temperatures()
            for key in ("k10temp", "coretemp", "zenpower", "cpu_thermal"):
                if key in temps and temps[key]:
                    cpu_temp = temps[key][0].current
                    break
        except Exception:
            pass
        cpu_fan_percent = None
        try:
            cpu_fan_rpm, cpu_fan_percent = read_cpu_fan()
        except Exception:  # noqa: BLE001 - ファンが読めなくても他は出す
            logger.debug("CPU fan read failed", exc_info=True)
        return cpu_temp, cpu_fan_rpm, cpu_fan_percent

    def _power_section(self, cpu_power, gpu_power, total_power) -> dict:
        """ホーム画面の主電力は PSU 総出力（DC）。CPU/GPU 推定は参考値として併記する。"""
        from app.monitoring.electricity import accumulator
        from app.monitoring.psu import read_corsair_psu

        psu = read_corsair_psu()
        section: dict = {
            # 参考: CPU/GPU 推定（GPU 詳細等で使う。ホームの主電力にはしない）
            "cpu_watts_estimated": cpu_power,
            "gpu_watts": gpu_power,
            "total_watts_estimated": total_power,
            "is_estimate": True,
            # PSU 実測（主電力）
            "available": psu["available"],
            "source": psu.get("source"),
            "output_power_w": psu.get("output_power_w"),
            "vrm_temperature_c": psu.get("vrm_temperature_c"),
            "case_temperature_c": psu.get("case_temperature_c"),
            "fan_rpm": psu.get("fan_rpm"),
            "fan_percent": psu.get("fan_percent"),
        }
        output_w = psu.get("output_power_w")
        # 電気代積算（PSU 取得不能時は None を渡して欠測扱い）
        accumulator.update(output_w if psu["available"] else None)
        cfg = get_config().monitoring.electricity
        if psu["available"] and output_w is not None:
            section["estimated_input_power_w"] = round(output_w / cfg.psu_efficiency, 4)
        else:
            section["estimated_input_power_w"] = None
        # 起動中/今日/今月の電力量・電気代 + 設定値
        section.update(accumulator.snapshot())
        return section

    _rapl_last: tuple[float, float] | None = None

    def _read_rapl_watts(self, dt: float) -> float | None:
        try:
            from pathlib import Path

            for zone in sorted(Path("/sys/class/powercap").glob("intel-rapl:*/energy_uj")):
                energy = float(zone.read_text().strip())
                if self._rapl_last is None:
                    self._rapl_last = (energy, time.monotonic())
                    return None
                last_energy, last_t = self._rapl_last
                now = time.monotonic()
                self._rapl_last = (energy, now)
                if energy >= last_energy and now > last_t:
                    return (energy - last_energy) / 1e6 / (now - last_t)
                return None
        except (OSError, ValueError, PermissionError):
            return None
        return None

    # ---- 定期タスク ----

    async def run(self) -> None:
        # psutil の CPU 使用率は「同じ thread の前回」との差なので、毎回同じ thread で取る（thread が変わると 0.0 になる）
        thread = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics")
        try:
            await self._run(thread)
        finally:
            await asyncio.to_thread(thread.shutdown)      # 途中の収集を待つ（待たないと、本体を閉じた後も動く）

    async def _run(self, thread: ThreadPoolExecutor) -> None:
        self.gpu = await asyncio.to_thread(detect_provider)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(thread, psutil.cpu_percent, None)  # 初回サンプル
        await loop.run_in_executor(thread, lambda: psutil.cpu_percent(None, percpu=True))
        from app.diagnostics import load as load_history

        load_history.recorder.enabled = bool(get_config().monitoring.load_history)
        load_history.mark("restart", "本体の起動", pid=__import__("os").getpid())
        last_minute_flush = last_load_flush = time.monotonic()
        while True:
            try:
                snapshot = await loop.run_in_executor(thread, self._collect_once)
                self.latest = snapshot
                self.history.append(point(snapshot))
                self._minute_bucket.append(snapshot)
                self._broadcast(snapshot)
            except Exception as e:
                logger.warning("metrics collection failed: %s", e)
            # 保存の失敗で配信まで止めない。購読者にとって無音は切断と同じで、
            # 収集できているのに画面が「再接続中」になる。
            if time.monotonic() - last_minute_flush >= 60:
                last_minute_flush = time.monotonic()
                try:
                    await asyncio.to_thread(self._flush_minute)
                except Exception as e:
                    logger.warning("metrics persistence failed: %s", e)
            if time.monotonic() - last_load_flush >= 60:
                last_load_flush = time.monotonic()
                try:
                    await asyncio.to_thread(load_history.recorder.flush)
                except Exception as e:
                    logger.warning("load history persistence failed: %s", e)
            from app.maintenance.watchdog import beat

            beat("collector")
            await asyncio.sleep(self.interval)

    def _flush_minute(self) -> None:
        if not self._minute_bucket:
            return
        bucket, self._minute_bucket = self._minute_bucket, []

        def avg(getter) -> float | None:
            vals = [v for v in (getter(s) for s in bucket) if v is not None]
            return sum(vals) / len(vals) if vals else None

        from app.database import SessionLocal
        from app.models import MetricHour, MetricMinute

        gpu_pct = avg(lambda s: (s.get("gpu") or {}).get("utilization_percent"))
        vram_pct = avg(
            lambda s: (
                (s["gpu"]["vram_used_bytes"] / s["gpu"]["vram_total_bytes"] * 100)
                if s.get("gpu") and s["gpu"].get("vram_used_bytes") is not None and s["gpu"].get("vram_total_bytes")
                else None
            )
        )
        db = SessionLocal()
        try:
            timestamp = datetime.now(timezone.utc)
            db.add(
                MetricMinute(
                    timestamp=timestamp,
                    cpu_percent=avg(lambda s: s["cpu"]["percent"]),
                    memory_percent=avg(lambda s: s["memory"]["percent"]),
                    gpu_percent=gpu_pct,
                    vram_percent=vram_pct,
                    disk_read_bps=avg(lambda s: s["io"]["disk_read_bps"]),
                    disk_write_bps=avg(lambda s: s["io"]["disk_write_bps"]),
                    net_rx_bps=avg(lambda s: s["io"]["net_rx_bps"]),
                    net_tx_bps=avg(lambda s: s["io"]["net_tx_bps"]),
                )
            )
            db.flush()
            self._update_hour(db, timestamp)
            # 保持期間を超えた行を削除
            cutoff = datetime.now(timezone.utc) - timedelta(
                days=get_config().monitoring.minute_retention_days
            )
            from sqlalchemy import delete

            # synchronize_session=False は必須。既定（evaluate）だと ORM が同じ条件を
            # Python 側でも session 上の行へ当てにいく。SQLite の DateTime は offset を
            # 落として保存するので、読み直した行は naive、cutoff は aware になり
            # 「can't compare offset-naive and offset-aware datetimes」で毎分落ちていた。
            db.execute(
                delete(MetricMinute)
                .where(MetricMinute.timestamp < cutoff)
                .execution_options(synchronize_session=False)
            )
            hour_cutoff = timestamp - timedelta(days=get_config().monitoring.hour_retention_days)
            db.execute(
                delete(MetricHour)
                .where(MetricHour.timestamp < hour_cutoff)
                .execution_options(synchronize_session=False)
            )
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _update_hour(db, timestamp: datetime) -> None:
        """同じUTC時間のminute行からhour行を再計算し、再起動途中でも冪等にする。"""
        from sqlalchemy import select

        from app.models import MetricHour, MetricMinute

        start = timestamp.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(hours=1)
        minutes = db.execute(
            select(MetricMinute).where(
                MetricMinute.timestamp >= start, MetricMinute.timestamp < end,
            ).order_by(MetricMinute.timestamp)
        ).scalars().all()
        if not minutes:
            return
        hour = db.execute(select(MetricHour).where(MetricHour.timestamp == start)).scalar_one_or_none()
        if hour is None:
            hour = MetricHour(timestamp=start)
            db.add(hour)
        hour.minute_count = len(minutes)
        for field in METRIC_FIELDS:
            values = [value for row in minutes if (value := getattr(row, field)) is not None]
            setattr(hour, field, sum(values) / len(values) if values else None)

    def _broadcast(self, snapshot: dict[str, Any]) -> None:
        """購読者へ最新値を配る。遅れている購読者も切り離さない。

        以前は Queue が埋まった時点で黙って購読を外していた。外された側の
        WebSocket は `queue.get()` で永久に止まり、送信を試みないので相手の
        切断にも気づけない。画面からは無音の回線に見えるだけで、利用者側が
        16 秒黙るまで「再接続中」が居座っていた。
        メトリクスは最新の 1 点だけが要るので、詰まったら古い方を捨てる。
        """
        for q in self._subscribers:
            while True:
                try:
                    q.put_nowait(snapshot)
                    break
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()      # 一番古い 1 件を捨てて最新を入れる
                        self._dropped += 1
                    except asyncio.QueueEmpty:
                        break
        # 遅い購読者は毎回詰まるので、そのたびには出さない。
        now = time.monotonic()
        if self._dropped and now - self._dropped_logged_at >= 30:
            logger.warning(
                "metrics stream: 遅い購読者のため古い %d 件を捨てた（購読者 %d）",
                self._dropped, len(self._subscribers),
            )
            self._dropped = 0
            self._dropped_logged_at = now

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)


collector = MetricsCollector()
