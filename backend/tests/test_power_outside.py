"""AONEXIS の外で動いている仕事の見分け（power/outside.py）。

目的: 人が SSH で始めて置いていった仕事（学習・1 コアの変換・rsync・取得）を眠らせて止めないこと。同時に、暇な機械がいつまでも起きていないこと。
評価: 30 秒ごとに値を渡し、30 分の待ちと合わせて「24 時間のうちに眠るか」を見る。乱数は種を決める。読む所は、この機械の本物の累計で形だけを見る。
対象: feature:inference-nodes, file:backend/app/power/outside.py
根拠: 2026-12-31 の別の組の評価。GPU 20% 以上が 300 秒続くことを求めていたので、標本の 9 割が忙しい学習でも 24 時間のうち 94% で眠らせた。
  CPU は全体の 3 割の負荷だけを見て、1〜数コアの変換・rsync・取得を見なかった。境目の数字は、推論 PC の過去 30 日の 1 分ごとの記録でも確かめた（設計 8.1）。
"""
from __future__ import annotations

import random

import pytest

from app.power import outside

STEP, WAIT = 30.0, 30 * 60.0


class Machine:
    def __init__(self) -> None:
        self.meter, self.now = outside.Meter(), 1000.0
        self.cpu, self.disk, self.net = 0.0, 0, 0

    def step(self, *, cores=0.0, disk=0.0, net=0.0, gpu=0, ours=False, gap=STEP) -> list[str]:
        self.now += gap
        self.cpu, self.disk, self.net = self.cpu + cores * gap, self.disk + int(disk * gap), self.net + int(net * gap)
        return self.meter.add(self.now, outside.Totals(self.cpu, self.disk, {"eth0": self.net, "vpn0": self.net}), gpu, ours=ours)


def _sleeps(work) -> bool:
    """24 時間のうちに、理由の無い時間が 30 分続くか（その前に止まる仕事なら、眠らせて止めたことになる）。"""
    machine, idle = Machine(), 0.0
    for _ in range(int(86400 / STEP)):
        idle = 0.0 if machine.step(**work()) else idle + STEP
        if idle >= WAIT:
            return True
    return False


@pytest.mark.parametrize("share", [0.95, 0.9, 0.7, 0.5])
def test_training_with_gaps_is_never_put_to_sleep(share):
    random.seed(1)
    assert not any(_sleeps(lambda: {"gpu": 80 if random.random() < share else 5}) for _ in range(20))


@pytest.mark.parametrize("work", [{"cores": 1.0}, {"disk": 5e6}, {"net": 500e3}, {"cores": 3.0, "disk": 1e6}],
                         ids=["1 コアの変換", "手元の写し", "遅い取得", "数コアの組み立て"])
def test_small_but_steady_work_is_never_put_to_sleep(work):
    assert not _sleeps(lambda: work)


def test_an_idle_machine_sleeps_even_with_short_bursts():
    """画面の描画・ログ・LAN の雑音・数分おきの手入れがあるだけの機械は、待ち時間どおりに眠れる。"""
    random.seed(1)

    def idle():
        burst = random.random()
        return {"cores": 2.0 if burst < 0.1 else 0.2, "disk": 20e6 if burst > 0.9 else 50e3, "net": 1e6 if 0.4 < burst < 0.5 else 5e3, "gpu": 40 if 0.2 < burst < 0.3 else 1}

    assert all(_sleeps(idle) for _ in range(20))


def test_it_stops_counting_soon_after_the_work_ends():
    machine = Machine()
    for _ in range(60):
        seen = machine.step(cores=1.0, gpu=90)
    assert sorted(seen) == ["CPU", "GPU"]
    minutes = next(i for i in range(60) if not machine.step()) / 2
    assert 8 <= minutes <= 11


def test_our_own_work_and_unseen_time_are_not_counted():
    """AONEXIS 自身が働いていた間と、聞かれなかった間（司令塔が止まっていた）の分は、外の仕事にしない。"""
    machine = Machine()
    assert not any(machine.step(gpu=90, net=1e8, ours=True) for _ in range(60))
    assert not any(machine.step(cores=8.0, gap=600.0) for _ in range(6))
    assert machine.step() == []


def test_the_totals_of_this_machine_can_be_read():
    first, second = outside.read(), outside.read()
    assert second.cpu_s >= 0 and second.disk >= first.disk >= 0 and not any(name.startswith("lo") for name in first.nics)
