"""RAM の正味の利用量。

目的: Home・履歴・警告の RAM の割合が、プログラムが映して使っているファイル（モデル）を含めた正味の量になること。
根拠: 2026-11-17 DS-XS（Maya）でモデル約 75GiB をメモリに映して RAM をほぼ使い切っていたのに、psutil の
percent（キャッシュを数えない）で 15% と出ていた（利用者「正味の利用量を出して欲しい」）。
"""
import sys
from types import SimpleNamespace

import pytest

MEMINFO = """MemTotal:       96304120 kB
MemFree:          584876 kB
MemAvailable:   81663120 kB
Buffers:           73112 kB
Cached:         81030376 kB
Shmem:             28276 kB
Mapped:         78878600 kB
SReclaimable:     954532 kB
"""


def test_mapped_model_files_count_as_used_but_idle_cache_does_not(monkeypatch, tmp_path):
    from app.monitoring import collector
    from app.platforms import linux

    (tmp_path / "meminfo").write_text(MEMINFO, encoding="ascii")
    monkeypatch.setattr(linux, "MEMINFO", str(tmp_path / "meminfo"))
    monkeypatch.setattr(collector, "host", linux.LinuxPlatform())
    mem = SimpleNamespace(used=14_000_000_000, percent=15.2)
    result = collector.net_memory(mem)
    # 全体は搭載量 96GiB（91.8GiB を 8GiB 単位へ切り上げ）、差の約 4.2GiB は常に使っている分
    assert result["total"] == 96 * 2**30
    assert result["reserved"] == 96 * 2**30 - 96_304_120 * 1024
    # 96304120 - 584876 - 73112 - 954532 - (81030376 - 78878600 - 28276) = 92568100 kB + 予約
    assert result["used"] == 92_568_100 * 1024 + result["reserved"]
    assert result["percent"] == 96.3
    assert result["mapped_files"] == 78_878_600 * 1024
    assert result["used_by_programs"] == 14_000_000_000


def test_falls_back_to_psutil_when_meminfo_is_unreadable(monkeypatch, tmp_path):
    from app.monitoring import collector
    from app.platforms import linux

    monkeypatch.setattr(linux, "MEMINFO", str(tmp_path / "missing"))
    monkeypatch.setattr(collector, "host", linux.LinuxPlatform())
    result = collector.net_memory(SimpleNamespace(total=10, used=5, percent=1.0))
    assert result["used"] == 5 and result["percent"] == 1.0 and result["mapped_files"] is None


def test_mac_amount_and_percent_use_the_same_count(monkeypatch):
    """目的: Mac で、メモリの量と割合が同じ数え方（総量 − 使える残り）になること。
    根拠: 2026-12-26 Mac のホームで「74%」の横に「10 / 32 GB」と出ていた（psutil の used は、Mac では圧縮した分などを含まない）。
    対象: feature:monitoring, file:backend/app/platforms/macos.py。評価: 量 / 総量 が割合と合い、「プログラム」の分も同じ量になる。"""
    import psutil

    from app.monitoring import collector
    from app.platforms import macos

    ram = SimpleNamespace(total=32 * 2**30, available=8 * 2**30, used=10 * 2**30, percent=75.0)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: ram)
    monkeypatch.setattr(collector, "host", macos.MacPlatform())
    monkeypatch.setattr(macos, "_free_and_programs", lambda: None)                                  # 読めなければ psutil
    result = collector.net_memory(ram)
    assert result["used"] == result["used_by_programs"] == 24 * 2**30
    assert result["percent"] == 75.0 == 100 * result["used"] / result["total"]
    monkeypatch.setattr(macos, "_free_and_programs", lambda: (16 * 2**30, 8 * 2**30))                # ファイルの控えは「使用中」にしない
    result = collector.net_memory(ram)
    assert result["used"] == result["used_by_programs"] == 16 * 2**30 and result["percent"] == 50.0


def test_mac_model_gate_counts_what_the_os_can_give_back(monkeypatch):
    """目的: Mac で、OS がすぐ空けられる分（ファイルの控え・使っていないアプリの圧縮）を見込んでモデルを載せる判定をすること。段の判定に使う空きは変えないこと。
    根拠: 2027-01-01 利用者「Gemma が乗らない」。空けられる量 18.1 GiB の所を 15.3 GiB と数え、15.5 GiB のモデルを断っていた。
    対象: feature:models, file:backend/app/platforms/macos.py, file:backend/app/models_mgmt/vram_gate.py。"""
    import psutil

    from app.models_mgmt import vram_gate
    from app.platforms import macos
    from app.resources import pressure

    gib = 2**30
    mac = macos.MacPlatform()
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=32 * gib, available=15 * gib))
    monkeypatch.setattr(psutil, "swap_memory", lambda: SimpleNamespace(total=0, free=0))
    monkeypatch.setattr(type(mac), "gpu_memory_limit", lambda _self: 21 * gib)
    monkeypatch.setattr(vram_gate, "host", mac)
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)
    monkeypatch.setattr(pressure, "reserve", lambda: 4 * gib)
    asked = []
    for free, programs, room in ((18 * gib, 4 * gib, 15), (18 * gib, 8 * gib, 16), (18 * gib, 24 * gib, 16), (9 * gib, 4 * gib, 11)):
        monkeypatch.setattr(macos, "_free_and_programs", lambda free=free, programs=programs: (free, programs))
        assert mac.memory().available == 15 * gib                         # 段（注意・危険）の読みは、今までどおり
        asked.append((vram_gate.room_bytes()[0] // gib, room))
    assert all(got == want for got, want in asked), asked


@pytest.mark.skipif(sys.platform != "darwin", reason="Mac の数を読む")
def test_mac_counts_are_read_from_the_os():
    """目的: 実機の数を、構造体のずれ無しに読めること（空けられる量と確保した分が、全体を超えず、0 でもない）。対象: macos._free_and_programs。"""
    import psutil

    from app.platforms import macos

    free, programs = macos._free_and_programs()
    total = psutil.virtual_memory().total
    assert 0 < free < total and 0 < programs < total and free + programs < total * 1.05
