"""AONEXIS の外で動いている仕事の見分け（docs/design-power-and-handover.md 2.3）。

SSH を切った後も続く学習・変換・rsync・取得を、眠らせて止めないため。プロセスの名前や中身は見ず、機械全体の「増えた量」だけを見る:
CPU を使った秒・ディスクの読み書き・通信（どれも OS の累計なので、聞かれた時の差で、間の平均がそのまま出る）と、GPU の使用率。

- 数えるのは「直近 WINDOW_S のうち、重かった時間の合計」。HEAVY_S 以上なら使用中。続いた長さで見ると、学習の合間の谷 1 回で数え直しになり、
  最後の 1 回だけで見ると、一瞬の描画がたまにあるだけの暇な機械がいつまでも眠らない。
- AONEXIS 自身が働いている間（ほかの理由がある間）の分は数えない。終わった後まで「外の仕事」と見えるため。
- 外で開いた AI の CLI は、働いていても量が小さいので、ここでは分からない。terminals/activity.py が、端末の中の CLI と同じ見分けで見る。
- 待っているだけの物（何も使っていない端末・接続）は数えない。それでも起こしておきたい仕事は、OS の印（systemd-inhibit）で頼める。
"""
from __future__ import annotations

import collections
import threading
from typing import NamedTuple

import psutil

WINDOW_S = 15 * 60.0
HEAVY_S = 5 * 60.0
MAX_GAP_S = 120.0          # 聞かれる間がこれより空いた分は、何があったか分からないので数えない
CORES = 0.7                # CPU: 合わせてこのコア数以上（1 コアの変換は入り、画面と常駐だけの機械は入らない）
DISK_BYTES_S = 2e6         # ディスク: 読み書きの合計
NET_BYTES_S = 200e3        # 通信: いちばん多い口（合計にすると、VPN や箱の口で同じ通信を 2 度数える）
GPU_PERCENT = 20


class Totals(NamedTuple):
    """累計の値。"""
    cpu_s: float
    disk: int
    nics: dict[str, int]


def read() -> Totals:
    """この機械の累計（AONEXIS 自身の CPU は引く）。"""
    cpu, own, disk = psutil.cpu_times(), psutil.Process().cpu_times(), psutil.disk_io_counters()
    idle = sum(getattr(cpu, name, 0.0) for name in ("idle", "iowait", "guest", "guest_nice"))       # guest は user に入っている
    nics = {name: row.bytes_sent + row.bytes_recv for name, row in psutil.net_io_counters(pernic=True).items() if not name.startswith("lo")}
    return Totals(sum(cpu) - idle - sum(own), disk.read_bytes + disk.write_bytes if disk else 0, nics)


class Meter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: tuple[float, Totals] | None = None
        self._heavy: dict[str, collections.deque[tuple[float, float]]] = {}      # 種類 → (見た時刻, 重かった秒)

    def add(self, now: float, totals: Totals, gpu_percent: float | None, *, ours: bool) -> list[str]:
        """今の値を 1 つ足し、使用中とみなす種類の名前を返す。now は戻らない時計。ours は、AONEXIS 自身が働いている間か。"""
        with self._lock:
            last, self._last = self._last, (now, totals)
            gap = now - last[0] if last else 0.0
            if last and not ours and 0 < gap <= MAX_GAP_S:
                before = last[1]
                net = max((value - before.nics[name] for name, value in totals.nics.items() if name in before.nics), default=0)
                for name, heavy in (("GPU", (gpu_percent or 0) >= GPU_PERCENT), ("CPU", totals.cpu_s - before.cpu_s >= CORES * gap),
                                    ("ディスク", totals.disk - before.disk >= DISK_BYTES_S * gap), ("通信", net >= NET_BYTES_S * gap)):
                    if heavy:
                        self._heavy.setdefault(name, collections.deque()).append((now, gap))
            found = []
            for name, rows in self._heavy.items():
                while rows and now - rows[0][0] >= WINDOW_S:
                    rows.popleft()
                if sum(seconds for _, seconds in rows) >= HEAVY_S:
                    found.append(name)
            return found
