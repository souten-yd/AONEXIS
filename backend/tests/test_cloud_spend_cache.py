"""今月の費用の集計は、記録が変わらない間は使い回し、記録が増えたら数え直す。

目的: Nexarch の一覧がモデルの表示名ごとに spent_this_month を呼び、そのたびに記録（数万行）を読み直して
開くのに 9 秒かかった（2026-12-20 本番）。使い回しても、記録が増えた分は必ず反映されること。
"""
from __future__ import annotations

import json
import time

from app.models_mgmt import cloud


def _write(path, rows):
    with path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")


def test_spent_is_cached_until_the_usage_file_changes(tmp_path, monkeypatch):
    path = tmp_path / "cloud-usage.jsonl"
    monkeypatch.setattr(cloud, "_usage_path", lambda: path)
    cloud._spent_cache.clear()
    now = time.time()
    _write(path, [{"at": now, "provider": "openrouter", "cost_usd": 0.5},
                  {"at": now, "provider": "openrouter", "cost_usd": 0.25},
                  {"at": now, "provider": "other", "cost_usd": 1.0}])
    calls = {"n": 0}
    real = cloud.usage_rows

    def counting(**kw):
        calls["n"] += 1
        return real(**kw)

    monkeypatch.setattr(cloud, "usage_rows", counting)
    assert cloud.spent_this_month("openrouter") == 0.75
    assert cloud.spent_this_month("other") == 1.0
    assert cloud.spent_this_month("none") == 0.0
    assert calls["n"] == 1                          # 3 回呼んでも記録は 1 回だけ読む

    _write(path, [{"at": now, "provider": "openrouter", "cost_usd": 0.25}])
    assert cloud.spent_this_month("openrouter") == 1.0   # 記録が増えたら数え直す
    assert calls["n"] == 2


def test_spent_ignores_last_month_and_missing_file(tmp_path, monkeypatch):
    path = tmp_path / "cloud-usage.jsonl"
    monkeypatch.setattr(cloud, "_usage_path", lambda: path)
    cloud._spent_cache.clear()
    assert cloud.spent_this_month("openrouter") == 0.0
    old = cloud._month_start() - 86400
    _write(path, [{"at": old, "provider": "openrouter", "cost_usd": 9.0},
                  {"at": time.time(), "provider": "openrouter", "cost_usd": 0.5}])
    assert cloud.spent_this_month("openrouter") == 0.5
