"""記録した時刻からの経過（app/elapsed.py）。

目的: 機械の時計が戻っても、前の記録のせいで止まったままにならないこと。
評価: 過去・記録なし・読めない値・小さい揺れ・大きい未来の 5 つで、返る秒を見る。
対象: file:backend/app/elapsed.py
根拠: 2026-12-31 の別の組の評価。眠りの回数・電源ボタンの控え・失敗の控え・バックアップの予定が、どれも「今 − 記録」をそのまま比べ、
  時計が戻ると追いつくまで（1 日〜30 日）動かなくなった。同じ観点の試験は無い。
"""
from __future__ import annotations

import math

import pytest

from app.elapsed import SKEW_S, since


@pytest.mark.parametrize(("at", "seconds"), [
    (900.0, 100.0), (1000.0, 0.0), (1000.0 + SKEW_S, 0.0), (1000.0 + SKEW_S + 1, math.inf), (86_400.0 * 30, math.inf),
    (None, math.inf), (0, math.inf), ("", math.inf), ("x", math.inf), (math.nan, math.inf),
])
def test_a_record_from_the_future_counts_as_no_record(at, seconds):
    assert since(at, 1000.0) == seconds
