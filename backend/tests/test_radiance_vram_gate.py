"""Radiance・Sly-Radiance の起動前の空き VRAM の確認・待ち・OOM のやり直しの試験。

目的: ほかの常駐が GPU を持っている間に起動して VRAM 不足（OOM）で落ちないこと。足りなければ空けて待ち、
上限で足りなければ起動せず理由（何が GPU を持っているか）を残し、OOM で落ちたときだけ 1 回やり直すこと。
unit の SuccessExitStatus=143（SIGTERM の停止を異常に数えない）と、async の中で同期の I/O をしないこと。
根拠: 2026-11-29 の本番の診断（Radiance・Sly-Radiance の起動時 torch.OutOfMemoryError・docs/ISSUES.md）。
GPU・podman・本番のモデルには触れない（空きも常駐も偽物）。
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from app.models_mgmt import container_runtime as cr
from app.models_mgmt import large_model_lifecycle, vram_gate

GIB = 1024 ** 3


class World:
    """偽物の GPU とモデルの小屋。free は空き、released でほかの常駐を降ろすと増える。"""

    def __init__(self, free_gib, need_gib=10, total_gib=32):
        self.free = int(free_gib * GIB)
        self.total = total_gib * GIB
        self.need = int(need_gib * GIB)
        self.running = False
        self.starts = 0
        self.stops = 0
        self.released = 0
        self.helpers = 0
        self.release_gives = 0          # release_for のあとに増える空き
        self.log = ""
        self.oom_first = False
        self.start_oom_times = 0
        self.main = threading.get_ident()
        self.healthy = False

    def card(self):
        assert threading.get_ident() != self.main, "event loop のスレッドで GPU を読んだ"
        return self.free, self.total


@pytest.fixture
def world(monkeypatch, tmp_path):
    w = World(free_gib=4)
    w.logfile = tmp_path / "x.log"
    w.logfile.write_text("OutOfMemoryError from an older run\n")
    monkeypatch.setattr(vram_gate, "card_bytes", w.card)
    monkeypatch.setattr(vram_gate, "required_bytes", lambda runtime, cfg, total: w.need)
    monkeypatch.setattr(vram_gate, "holders", lambda: ["strata:flash"])
    monkeypatch.setattr(vram_gate, "POLL_SECONDS", 0.01)
    vram_gate._waiting.clear()
    vram_gate._problems.clear()

    async def release_for(runtime, keep=""):
        w.released += 1
        if w.released >= 2:             # 最初は従来の release_for（効かなかった）。空けるのは足りないと分かった後
            w.free += w.release_gives

    async def helpers():
        w.helpers += 1
        return []

    monkeypatch.setattr(large_model_lifecycle, "release_for", release_for)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", helpers)
    monkeypatch.setattr(large_model_lifecycle, "mark_used", lambda *a, **k: None)
    return w


def _run(w, **kw):
    async def health(alias):
        return {"ok": w.healthy}

    def running(alias):
        return w.running

    def start(alias):
        w.starts += 1
        w.running = True
        if w.oom_first and w.starts <= w.start_oom_times:
            w.logfile.write_text(w.logfile.read_text() + "torch.OutOfMemoryError: HIP out of memory\n")
            w.running = False           # すぐ落ちる
            return True, ""
        w.healthy = True
        return True, ""

    def stop(alias):
        w.stops += 1
        return True, ""

    return asyncio.run(cr.ensure_ready("radiance", "q", config=lambda a: {"model_path": "x"}, health=health,
                                       running=running, start=start, timeout_seconds=1,
                                       log_path=lambda a: w.logfile, stop=stop, **kw))


def test_enough_room_starts_at_once_without_releasing(world):
    world.free = 20 * GIB
    assert _run(world) is True
    assert (world.starts, world.released, world.helpers) == (1, 1, 0)   # release_for は従来どおり 1 回だけ


def test_short_of_room_frees_then_starts(world, monkeypatch):
    world.release_gives = 8 * GIB       # 4 + 8 = 12 ≥ 10
    assert _run(world) is True
    assert world.helpers == 1 and world.released == 2 and world.starts == 1


def test_waits_until_vram_returns_and_shows_it_while_waiting(world):
    seen = []
    original = vram_gate.card_bytes

    def lagging():
        seen.append(vram_gate.status("q").get("vram_wait"))
        if len(seen) > 3:
            world.free = 16 * GIB       # 止めた直後は戻らず、少し後に戻る
        return original()

    vram_gate.card_bytes = lagging
    try:
        assert _run(world) is True
    finally:
        vram_gate.card_bytes = original
    waits = [s for s in seen if s]
    assert waits and waits[0]["message"] == "VRAM の空きを待っています"
    assert vram_gate.status("q") == {}          # 終われば出さない


def test_times_out_without_starting_and_names_the_holder(world, monkeypatch):
    monkeypatch.setattr(vram_gate, "WAIT_SECONDS", 0.1)
    assert _run(world) is False
    assert world.starts == 0
    note = vram_gate.status("q")["vram_problem"]
    assert "strata:flash" in note and "VRAM が足りません" in note


def test_the_shortage_is_the_reason_until_there_is_room(world, monkeypatch):
    """目的: 起動できなかった理由に、書き留めたメモリー不足を出す。空きができた後の別の失敗には、前の理由を出さない。
    根拠: 2026-12-28 Mac の予行で、メモリー不足なのに会話へ「未登録・未起動、または読み込みに失敗しました」と出た。"""
    monkeypatch.setattr(vram_gate, "WAIT_SECONDS", 0.05)
    assert _run(world) is False
    assert "VRAM が足りません" in vram_gate.why("q", "ほか") and vram_gate.why("別のモデル", "ほか") == "ほか"
    world.free, world.running = 20 * GIB, False
    monkeypatch.setattr(cr, "wait_ready", _never_ready)
    assert _run(world) is False and world.starts == 1
    assert vram_gate.why("q", "ほか") == "ほか"


async def _never_ready(*_args, **_kwargs):
    return False


def test_oom_on_start_retries_once_then_succeeds(world):
    world.free = 20 * GIB
    world.oom_first, world.start_oom_times = True, 1
    assert _run(world) is True
    assert (world.starts, world.stops) == (2, 1)
    assert vram_gate.status("q") == {}


def test_oom_twice_gives_up_after_one_retry_and_records_it(world):
    world.free = 20 * GIB
    world.oom_first, world.start_oom_times = True, 5
    assert _run(world) is False
    assert world.starts == 2                       # やり直しは 1 回だけ
    assert "やり直しても" in vram_gate.status("q")["vram_problem"]


def test_old_oom_in_the_log_is_not_a_reason_to_retry(world):
    world.free = 20 * GIB

    def not_oom_start(alias):
        world.starts += 1
        return True, ""

    async def health(alias):
        return {"ok": False}

    ok = asyncio.run(cr.ensure_ready("radiance", "q", config=lambda a: {"x": 1}, health=health, running=lambda a: False,
                                     start=not_oom_start, timeout_seconds=1, log_path=lambda a: world.logfile,
                                     stop=lambda a: (True, "")))
    assert ok is False and world.starts == 1       # 前回の OOM の行は数えない


@pytest.mark.parametrize("runtime", ["radiance", "sly-radiance"])
def test_a_slow_start_is_left_running_on_linux(world, monkeypatch, runtime):
    """目的: Linux では、起動が時間切れになってもサーバーを止めず、呼び手の上限どおりに返すこと（Mac の MLX だけが止める）。
    対象: container_runtime.ensure_ready。評価: False が返り、止める命令は 0 回、起動は 1 回。"""
    monkeypatch.setattr(cr.host, "unified_memory", False, raising=False)
    monkeypatch.setattr(cr, "START_LIMIT_SECONDS", 30)
    world.free = 20 * GIB

    async def health(alias):
        return {"ok": False}

    def start(alias):
        world.starts += 1
        world.running = True
        return True, ""

    def stop(alias):
        world.stops += 1
        return True, ""

    async def go():
        return await asyncio.wait_for(cr.ensure_ready(
            runtime, "q", config=lambda a: {"model_path": "x"}, health=health, running=lambda a: world.running, start=start,
            timeout_seconds=1, log_path=lambda a: world.logfile, stop=stop), 10)

    assert asyncio.run(go()) is False
    assert (world.starts, world.stops, world.running) == (1, 0, True)


def test_unreadable_gpu_does_not_block(world, monkeypatch):
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)
    monkeypatch.setattr(vram_gate.host, "gpu_memory_limit", lambda: None, raising=False)      # 専用の VRAM も、共有のメモリーの上限も読めない
    assert _run(world) is True


def test_unit_treats_sigterm_exit_as_success(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cr.subprocess, "run", lambda argv, **kw: seen.append(argv) or type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})())
    assert cr.start_unit("u", tmp_path / "l.log", ["podman", "run"], "Radiance") == (True, "")
    assert "--property=SuccessExitStatus=143" in seen[0]


def test_required_bytes_per_runtime(monkeypatch, tmp_path):
    from app.models_mgmt import runtime_policy, sly_radiance

    model = tmp_path / "m.rad"
    model.write_bytes(b"0" * 1000)
    monkeypatch.setattr(runtime_policy, "vram_margin_mib", lambda: 2)
    assert vram_gate.required_bytes("radiance", {"model_path": str(model), "gpu_headroom_mib": 1}, 32 * GIB) == 1000 + 2 * 1024 * 1024
    monkeypatch.setattr(sly_radiance, "gpu_utilization", lambda requested: 0.9)
    assert vram_gate.required_bytes("sly-radiance", {"gpu_memory_utilization": 0.98}, 100) == 90


def test_real_card_reader_picks_the_biggest_card(monkeypatch, tmp_path):
    for name, total, used in (("card0", 100, 10), ("card1", 1000, 300)):
        d = tmp_path / name / "device"
        d.mkdir(parents=True)
        (d / "mem_info_vram_total").write_text(str(total))
        (d / "mem_info_vram_used").write_text(str(used))
    monkeypatch.setattr(vram_gate, "Path", lambda p: tmp_path if p == "/sys/class/drm" else __import__("pathlib").Path(p))
    assert vram_gate.card_bytes() == (700, 1000)
