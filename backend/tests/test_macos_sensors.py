"""Mac の温度とファンの読み取り（platforms/macos_smc.py）と、Linux の読み方を変えないこと（monitoring/collector.py）。

目的: Mac では本体のセンサーの値を出し、Linux では今までどおり hwmon の値を出すこと。読めない機械で監視を止めないこと。
評価: センサーの部品の代わりの口を渡し、出る値・送った命令・読めない時の動きを見る。Mac では本物も 1 回読む。
対象: app/platforms/macos_smc.py、app/platforms/macos.py、app/monitoring/collector.py。
根拠: 2026-12-27 利用者「MACの温度取得と、MACのファン速度とか見れないか？」「Linux側の取得を壊さないようにMACだとMAC用の適切な値に修正して」。
"""
from __future__ import annotations

import struct
import sys
from types import SimpleNamespace

import pytest

from app.monitoring import collector
from app.platforms import macos, macos_smc as smc


def number(value: float) -> bytes:
    return struct.pack("<f", value)


class FakePort:
    """値の一覧を持つ、代わりの口。送られた命令を全部覚える。"""

    def __init__(self, values: dict[bytes, tuple[bytes, bytes]]) -> None:
        self.values = {**values, b"#KEY": (b"ui32", (len(values)).to_bytes(4, "big"))}
        self.names, self.commands, self.broken, self.closed = list(values), set(), False, 0

    def ask(self, command, key=b"", *, index=0, size=0):
        self.commands.add(command)
        if self.broken:
            raise OSError("答えません")
        if command == smc._KEY_AT:
            return SimpleNamespace(key=int.from_bytes(self.names[index], "big"))
        kind, raw = self.values[key]
        return SimpleNamespace(info=SimpleNamespace(size=len(raw), type=int.from_bytes(kind, "big")), bytes=raw)

    def close(self):
        self.closed += 1


def mac(**extra) -> FakePort:
    return FakePort({b"FNum": (b"ui8 ", b"\x01"), b"F0Ac": (b"flt ", number(1000.4)), b"F0Mx": (b"flt ", number(4900)),
                     b"Tp01": (b"flt ", number(61.25)), b"Tp02": (b"flt ", number(48)), b"Te01": (b"flt ", number(40)),
                     b"Tg01": (b"flt ", number(52)), b"TPD0": (b"flt ", number(99)), b"Tp09": (b"hex_", b"\xff\xff\xff\xff"),
                     **{key.encode(): value for key, value in extra.items()}})


def test_the_hottest_core_the_gpu_and_the_fan_are_read():
    """CPU は Tp・Te、GPU は Tg の一番熱い所。ほかの場所（TPD0）や、数でない値（Tp09）は混ぜない。書き込みの命令は送らない。"""
    port = mac()
    found = smc.Sensors(lambda: port)
    assert (found.hottest(smc.CPU), found.hottest(smc.GPU), found.fan_rpm()) == (61.2, 52.0, 1000)
    assert port.commands <= {smc._READ, smc._KEY_AT, smc._INFO}


def test_a_sleeping_core_is_not_shown_as_a_temperature():
    """眠っているコアは 0・負の値・決まった大きな値を返すことがある。全部がそうなら、値なし（0 度と出さない）。"""
    port = mac(Tp03=(b"flt ", number(0)), Tp04=(b"flt ", number(-5)), Tp05=(b"flt ", number(255)), Tp06=(b"flt ", number(float("nan"))))
    found = smc.Sensors(lambda: port)
    assert found.hottest(smc.CPU) == 61.2
    for name in (b"Tp01", b"Tp02", b"Te01"):
        port.values[name] = (b"flt ", number(0))
    assert found.hottest(smc.CPU) is None and found.hottest(smc.GPU) == 52.0


@pytest.mark.parametrize("count, speeds, shown", [(0, [], None), (1, [0], 0), (2, [1200, 1350], 1350)])
def test_every_kind_of_mac_fan_is_shown_as_it_is(count, speeds, shown):
    """ファンの無い Mac は値なし、止まっているファンは 0、2 つあれば速い方。"""
    port = mac(FNum=(b"ui8 ", bytes([count])), **{f"F{i}Ac": (b"flt ", number(v)) for i, v in enumerate(speeds)})
    assert smc.Sensors(lambda: port).fan_rpm() == shown


def test_a_silent_controller_gives_no_values_and_is_opened_again():
    """答えない間は値なしで、例外を出さない。次に読む時に開き直して、また出る。開けない機械でも同じ。"""
    ports = []
    found = smc.Sensors(lambda: ports.append(mac()) or ports[-1])
    assert found.fan_rpm() == 1000
    ports[0].broken = True
    assert found.fan_rpm() is None and ports[0].closed == 1
    assert found.hottest(smc.CPU) == 61.2 and len(ports) == 2

    def missing():
        raise OSError("AppleSMC がありません")

    assert smc.Sensors(missing).hottest(smc.CPU) is None and smc.Sensors(missing).fan_rpm() is None


def test_linux_still_reads_its_own_sensors(monkeypatch):
    """OS が値を直に渡さなければ（Linux）、温度は k10temp などの最初の値、ファンは read_cpu_fan の値をそのまま出す。片方が読めなくても、もう片方は出す。"""
    from app.platforms.base import HostPlatform
    from app.platforms.linux import LinuxPlatform

    assert HostPlatform().cpu_sensors() is None and LinuxPlatform().cpu_sensors() is None
    monkeypatch.setattr(collector, "host", LinuxPlatform())
    monkeypatch.setattr(collector, "read_cpu_fan", lambda: (870, 41))
    temps = {"nvme": [SimpleNamespace(current=39.0)], "k10temp": [SimpleNamespace(current=55.5), SimpleNamespace(current=70.0)]}
    monkeypatch.setattr(collector.psutil, "sensors_temperatures", lambda: temps, raising=False)
    read = collector.MetricsCollector._read_cpu_sensors
    assert read() == (55.5, 870, 41)
    monkeypatch.setattr(collector.psutil, "sensors_temperatures", lambda: {}, raising=False)
    assert read() == (None, 870, 41)

    def broken():
        raise OSError("読めません")

    monkeypatch.setattr(collector.psutil, "sensors_temperatures", lambda: temps, raising=False)
    monkeypatch.setattr(collector, "read_cpu_fan", broken)
    assert read() == (55.5, None, None)


def test_a_mac_never_looks_for_the_sensors_of_linux(monkeypatch):
    """Mac では自分の値だけを使う。読めない時も hwmon を探さず、値なしで監視を続ける。"""
    port = mac()
    monkeypatch.setattr(smc, "sensors", smc.Sensors(lambda: port))
    monkeypatch.setattr(collector, "host", macos.MacPlatform())
    monkeypatch.setattr(collector, "read_cpu_fan", lambda: pytest.fail("Mac で hwmon を読んだ"))
    read = collector.MetricsCollector._read_cpu_sensors
    assert read() == (61.2, 1000, None)
    port.broken = True
    monkeypatch.setattr(smc.sensors, "_opener", lambda: port)
    assert read() == (None, None, None)


@pytest.mark.skipif(sys.platform != "darwin", reason="本物の Mac のセンサーを読む")
def test_the_real_mac_answers():
    """この Mac の本物の部品を読む。仮想の Mac にはセンサーが無いので、値なしも認める。"""
    import ctypes

    assert ctypes.sizeof(smc._Request) == 80
    heat, fan = macos.MacPlatform().cpu_sensors()
    assert heat is None or 5 < heat < 130
    assert fan is None or 0 <= fan < 20000
