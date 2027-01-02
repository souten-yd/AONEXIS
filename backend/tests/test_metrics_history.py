"""目的: メトリクスの履歴（分・時の集計）を、期間に応じた粒度で返し、再計算が冪等なこと。
評価: 1 日分は生の粒度、期間に応じて分・時の粒度を選ぶ。時間集計の再計算を繰り返しても同じ結果。
対象: feature:system, file:backend/app/monitoring
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, select

from app.database import SessionLocal
from app.models import MetricHour, MetricMinute
from app.monitoring.collector import MetricsCollector


def _clean_metrics() -> None:
    db = SessionLocal()
    try:
        db.execute(delete(MetricHour))
        db.execute(delete(MetricMinute))
        db.commit()
    finally:
        db.close()


def test_hourly_metrics_are_recomputed_idempotently(client):
    _clean_metrics()
    start = datetime(2026, 1, 2, 3, tzinfo=timezone.utc)
    db = SessionLocal()
    try:
        db.add_all(
            [
                MetricMinute(
                    timestamp=start + timedelta(minutes=2),
                    cpu_percent=10,
                    memory_percent=40,
                    gpu_percent=None,
                    net_rx_bps=100,
                ),
                MetricMinute(
                    timestamp=start + timedelta(minutes=48),
                    cpu_percent=30,
                    memory_percent=60,
                    gpu_percent=80,
                    net_rx_bps=300,
                ),
            ]
        )
        db.flush()
        MetricsCollector._update_hour(db, start + timedelta(minutes=48))
        db.flush()

        hour = db.execute(select(MetricHour)).scalar_one()
        assert hour.timestamp.replace(tzinfo=timezone.utc) == start
        assert hour.minute_count == 2
        assert hour.cpu_percent == pytest.approx(20)
        assert hour.memory_percent == pytest.approx(50)
        assert hour.gpu_percent == pytest.approx(80)
        assert hour.net_rx_bps == pytest.approx(200)

        db.add(MetricMinute(timestamp=start + timedelta(minutes=55), cpu_percent=50))
        db.flush()
        MetricsCollector._update_hour(db, start + timedelta(minutes=55))
        db.commit()

        hours = db.execute(select(MetricHour)).scalars().all()
        assert len(hours) == 1
        assert hours[0].minute_count == 3
        assert hours[0].cpu_percent == pytest.approx(30)
    finally:
        db.close()
        _clean_metrics()


def test_metrics_history_selects_minute_and_hour_resolution(admin_client):
    _clean_metrics()
    now = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        db.add(MetricMinute(timestamp=now - timedelta(hours=30), cpu_percent=21))
        db.add(MetricHour(timestamp=now - timedelta(days=35), minute_count=60, cpu_percent=42))
        db.commit()
    finally:
        db.close()

    try:
        minute = admin_client.get("/api/v1/system/metrics/history?minutes=2880")
        assert minute.status_code == 200
        assert minute.json()["resolution"] == "minute"
        assert [sample["cpu_percent"] for sample in minute.json()["samples"]] == [21]

        hour = admin_client.get("/api/v1/system/metrics/history?minutes=51840")
        assert hour.status_code == 200
        assert hour.json()["resolution"] == "hour"
        assert [sample["cpu_percent"] for sample in hour.json()["samples"]] == [42]

        too_long = admin_client.get("/api/v1/system/metrics/history?minutes=525601")
        assert too_long.status_code == 422
    finally:
        _clean_metrics()


def test_metrics_history_keeps_raw_resolution_for_full_day(admin_client, monkeypatch):
    from app.monitoring import router
    from app.monitoring.collector import point

    now = datetime.now(timezone.utc)
    sample = {
        "timestamp": (now - timedelta(hours=23)).isoformat(),
        "cpu": {"percent": 12},
        "memory": {"percent": 34},
        "gpu": None,
        "io": {"net_rx_bps": 56, "net_tx_bps": 78, "disk_read_bps": 9, "disk_write_bps": 1},
        "power": {"available": True, "output_power_w": 61.5, "total_watts_estimated": 80},
    }
    monkeypatch.setattr(router.collector, "history", [point(sample)])

    response = admin_client.get("/api/v1/system/metrics/history?minutes=1440")
    assert response.status_code == 200
    assert response.json() == {
        "resolution": "raw",
        "samples": [
            {
                "timestamp": sample["timestamp"],
                "cpu_percent": 12,
                "memory_percent": 34,
                "gpu_percent": None,
                "vram_percent": None,
                "net_rx_bps": 56,
                "net_tx_bps": 78,
                "disk_bps": 10,
                "power_watts": 61.5,
            }
        ],
    }
    # 電源の実測が読めない機械では見積り、それも無ければ空（0 W とは言わない）
    router.collector.history[:] = [point({**sample, "power": {"available": False, "output_power_w": None, "total_watts_estimated": 80}})]
    assert admin_client.get("/api/v1/system/metrics/history?minutes=1440").json()["samples"][0]["power_watts"] == 80
    router.collector.history[:] = [point({**sample, "power": None})]
    assert admin_client.get("/api/v1/system/metrics/history?minutes=1440").json()["samples"][0]["power_watts"] is None


def test_metrics_history_fills_the_part_before_a_restart_with_minutes(admin_client, monkeypatch):
    """目的: 本体を起動し直した直後も、ホームの線が前の時間を含むこと。
    根拠: 2026-12-26 利用者「ホームの波形のリソース波形がおかしい」。生の値は本体の中だけにあり、起動し直すと線が数点だけになっていた。
    対象: feature:system, file:backend/app/monitoring/router.py。評価: 生より前は 1 分平均が入り、重ならず、時刻の順で、どれも UTC の印を持つ。"""
    from app.monitoring import router
    from app.monitoring.collector import point

    _clean_metrics()
    now = datetime.now(timezone.utc)
    raw = [
        point({
            "timestamp": (now - timedelta(seconds=s)).isoformat(),
            "cpu": {"percent": 50}, "memory": {"percent": 34}, "gpu": None, "io": {"net_rx_bps": 0, "net_tx_bps": 0},
        })
        for s in (120, 60, 2)
    ]
    monkeypatch.setattr(router.collector, "history", raw)
    db = SessionLocal()
    try:
        db.add_all([MetricMinute(timestamp=now - timedelta(minutes=m), cpu_percent=m) for m in (40, 16, 14, 5, 1)])
        db.commit()
    finally:
        db.close()
    try:
        body = admin_client.get("/api/v1/system/metrics/history?minutes=15").json()
        assert body["resolution"] == "raw"
        # 40 分前は期間の外、1 分前は生の値があるので使わない。16 分前は、線が左の端まで届くための 1 点
        # （試験の間もアプリの収集は動いていて、いまの値を足すことがある。用意した時刻までを見る）
        samples = [s for s in body["samples"] if datetime.fromisoformat(s["timestamp"]) <= now]
        assert [s["cpu_percent"] for s in samples] == [16, 14, 5, 50, 50, 50]
        times = [datetime.fromisoformat(s["timestamp"]) for s in samples]
        assert all(t.tzinfo for t in times) and times == sorted(times)
    finally:
        _clean_metrics()


def test_a_day_of_raw_points_stays_small():
    """目的: 2 秒ごとの値を 1 日分溜めても、本体のメモリが太らないこと。
    根拠: 2026-12-28 の実測。測った全部を溜めていて 1 件 9 KB、1 日で約 390 MB 増えていた（docs/design-one-code.md）。
    対象: feature:system, file:backend/app/monitoring/collector.py。評価: 本物の測定を 1 日分の件数に延ばした大きさが 40 MB に収まる。"""
    import sys

    from app.monitoring.collector import collector, point

    kept = point(collector._collect_once())
    each = sys.getsizeof(kept) + sum(sys.getsizeof(value) for value in kept)
    assert not any(isinstance(value, (dict, list)) for value in kept)          # 測った物の入れ子を抱えたままにしない
    assert each * 24 * 3600 / 2 < 40 * 1024 * 1024
