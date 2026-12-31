"""使っていない機械を、いつ休ませてよいかの決まり（power/policy.py）の試験。

目的: 機械を頻繁に入り切りしないこと。起こしてすぐ眠らせない・回数が増えるほど長く待つ・1 日の上限で自動は止める・
  人が起こした機械（使用中かを知らせてこない機械）には触らない、を数字で守る。
評価: 時刻と記録を渡すだけの関数なので、表（docs/design-power-and-handover.md 2.2）の行を 1 つずつ確かめる。通信・時計・電源には触れない。
根拠: 2026-12-28 利用者「頻繁につけたり落としたりするんではなくて、ある一定の期間使わなくなったら落とすように」「パソコンの寿命を縮めるような操作はあんまりしたくない」。
  それまでは「20 分使われなければ止める」だけで、回数を数えていなかった。同じ観点の試験は無い（test_node_ops は、見張りが聞いて止める流れ）。
対象: feature:inference-nodes, file:backend/app/power/policy.py
"""
from __future__ import annotations

import pytest

from app.power import policy

NOW = 1_000_000.0
LONG = 10 * 3600.0


def _log(*rows: tuple[float, str, str]) -> list[dict]:
    return [{"at": NOW - ago, "what": what, "by": by} for ago, what, by in rows]


def _sleeps(count: int) -> list[dict]:
    """count 回、自動で休ませて、そのたびに 2 時間後に司令塔が起こした記録。"""
    rows = []
    for index in range(count, 0, -1):
        rows += [(index * 7000.0, "sleep", "auto"), (index * 7000.0 - 3600.0, "wake", "here")]
    return _log(*rows)


def _decide(log, *, idle_s=LONG, up_s=LONG, reports_use=True, base_min=30):
    return policy.decide(NOW, base_min=base_min, log=log, idle_s=idle_s, up_s=up_s, reports_use=reports_use)


def test_a_machine_that_was_just_woken_is_not_put_back_to_sleep():
    """待ち時間を 1 分にしてあっても、起きてから 20 分は休ませない。"""
    early = _decide([], up_s=19 * 60, base_min=1)
    assert not early.sleep and early.left_s == 60
    assert _decide([], up_s=20 * 60, base_min=1).sleep


def test_it_waits_the_set_time_after_the_last_use():
    assert not _decide([], idle_s=29 * 60).sleep and _decide([], idle_s=29 * 60).left_s == 60
    rest = _decide([], idle_s=30 * 60)
    assert rest.sleep and rest.wait_min == 30 and rest.reason == ""


@pytest.mark.parametrize(("slept", "wait"), [(0, 30), (2, 30), (3, 60), (4, 120), (5, 240), (9, 240)])
def test_the_wait_doubles_from_the_fourth_sleep_of_the_day(slept, wait):
    rest = _decide(_sleeps(slept), idle_s=wait * 60 - 1)
    assert (rest.count, rest.wait_min, rest.sleep) == (slept, wait, False)
    assert _decide(_sleeps(slept), idle_s=wait * 60).sleep
    assert ("延ばしています" in rest.reason) is (wait != 30)


def test_after_twelve_sleeps_in_a_day_it_is_left_running_and_says_why():
    rest = _decide(_sleeps(12))
    assert not rest.sleep and rest.left_s == 0 and "12 回" in rest.reason
    assert _decide(_sleeps(11)).sleep


def test_sleeps_older_than_a_day_and_sleeps_by_hand_do_not_count():
    old = _log((policy.DAY_S + 10, "sleep", "auto"), (policy.DAY_S, "wake", "here"), (5000, "sleep", "hand"), (4000, "wake", "here"))
    assert _decide(old, idle_s=30 * 60).count == 0


def test_being_woken_right_after_a_sleep_doubles_the_wait():
    """止めて 10 分のうちに起こされたら、使い方に合っていない。その日は長く待つ。"""
    log = _log((5000, "sleep", "auto"), (5000 - 9 * 60, "wake", "here"))
    rest = _decide(log, idle_s=59 * 60)
    assert rest.wait_min == 60 and not rest.sleep and "すぐ起こされた" in rest.reason
    assert _decide(_log((5000, "sleep", "auto"), (5000 - 11 * 60, "wake", "here")), idle_s=30 * 60).sleep


def test_a_long_wait_chosen_by_the_owner_is_never_shortened():
    assert _decide(_sleeps(9), base_min=600).wait_min == 600


def test_a_machine_that_cannot_tell_its_use_is_only_stopped_when_this_machine_woke_it():
    """ゲーム用 PC は、人が画面の前にいるかを知らせてこない。人が電源を入れた回は触らない。"""
    by_person = _log((9000, "sleep", "auto"), (8000, "up", "other"))
    assert not _decide(by_person, reports_use=False).sleep and "人が起こした" in _decide(by_person, reports_use=False).reason
    assert not _decide([], reports_use=False).sleep
    assert _decide(_log((9000, "sleep", "auto"), (8000, "wake", "here")), reports_use=False).sleep
    assert _decide(by_person, reports_use=True).sleep


def test_the_log_keeps_only_the_latest_rows_and_ignores_broken_ones():
    log = [{"what": "sleep"}, "x", {"at": "1", "what": "sleep"}]
    for index in range(40):
        log = policy.note(log, NOW + index, "sleep", "auto")
    assert len(log) == policy.LOG_KEEP and log[-1] == {"at": NOW + 39, "what": "sleep", "by": "auto"}
    assert policy.auto_sleeps([{"what": "sleep"}, None, {"at": NOW, "what": "sleep", "by": "auto"}], NOW) == 1


def test_records_from_the_future_do_not_hold_the_machine_awake():
    """目的: 時計が進んでいた間の記録で、機械が何日も眠れなくならない。
    評価: 30 日先の「止めた」を 12 件並べて、回数に入らず、決めた待ち時間で止まる事を見る。数分の揺れなら、今までどおり数える。
    対象: file:backend/app/power/policy.py, file:backend/app/elapsed.py。根拠: 2026-12-31 の別の組の評価（時計が戻ると、追いつくまで上限のまま）。"""
    ahead = [{"at": NOW + 30 * 86400 + i, "what": "sleep", "by": "auto"} for i in range(12)]
    rest = _decide(ahead)
    assert rest.sleep and rest.count == 0 and rest.wait_min == 30
    assert _decide([{"at": NOW + 60 + i, "what": "sleep", "by": "auto"} for i in range(12)]).count == 12
    back = [{"at": NOW + 5000, "what": "sleep", "by": "auto"}, {"at": NOW - 100, "what": "wake", "by": "here"}]       # 眠っている間に時計が戻った
    assert policy.early_wakes(back, NOW) == 0
