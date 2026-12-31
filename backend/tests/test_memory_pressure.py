"""メモリの圧迫の段（余裕・注意・危険）と、段に合わせて手放す順（Mac の常駐を、メモリ不足で落とさない）。

目的:
- OS の知らせ・空き・スワップの増えから段を決める。上がるのはすぐ、余裕へ戻るのは静かな読みが 5 分続いてから（行ったり来たりしない）。
- 入口: 新しく載せてよい量は、空きから「余白と常駐の取り分の大きい方」を引いた量。危険の間は 0。
- 出口: 注意で 使っていない LLM → 本体の空き → GPU の補助、危険で 使用中の LLM → 本体が起こした重い子、の順に 1 つずつ。
  本体が起こした子のうち、端末（tmux）の下は止めない。GPU と RAM が別の機械では、段を出すだけで何も手放さない。
- 圧迫の間は、優先度が負の Job を始めない。余裕へ戻ったら始める。まだ載せていない手元は、ほかの機械の後ろへ回す。
- 使用中の LLM を切った直後だけ、会話は 1 回分をやり直してよい（just_cut）。
評価: 段の移り変わり・手の順・Job の待ちと再開・候補の順が、決めた通りであること。
根拠: 2026-12-28 の実測（docs/design-mac-memory-and-storage.md）。常駐は合わせて 0.53 GB で、メモリ不足の原因は LLM（15 GB 級）と
ほかのアプリの重なり。起動前の確認は「空き ≥ 重み + 1 GiB」だけで、載せた後の圧迫には何もしていなかった。
対象: file:backend/app/resources/pressure.py, file:backend/app/resources/devices.py, file:backend/app/models_mgmt/vram_gate.py,
  file:backend/app/models_mgmt/node_router.py, file:backend/app/jobs/service.py, file:backend/app/platforms/macos.py, file:backend/app/platforms/linux.py
"""
import asyncio
import builtins
import io
import sys

import pytest

from app.models_mgmt import node_router, vram_gate
from app.platforms import linux
from app.platforms.base import Memory
from app.resources import devices, pressure

GIB = pressure.GIB


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    pressure.reset()
    monkeypatch.setattr(pressure, "_addon_share", lambda: 3 * pressure.ADDON_SHARE)
    monkeypatch.setattr(pressure.host, "private_memory", lambda: 300 * 1024 ** 2, raising=False)
    yield
    pressure.reset()


def unified(monkeypatch, value=True):
    monkeypatch.setattr(pressure.host, "unified_memory", value, raising=False)


def reading(at, available_gib=12.0, level=0, swap_gib=1.0):
    return pressure.Reading(level, int(available_gib * GIB), int(swap_gib * GIB), float(at))


def test_stage_rises_at_once_and_returns_only_after_a_quiet_five_minutes(monkeypatch):
    unified(monkeypatch)
    watch = pressure.Watch()
    assert watch.judge(reading(0)) == pressure.EASY
    assert watch.judge(reading(2, available_gib=2.5)) == pressure.CAUTION           # 空きが 3 GiB を切った
    assert "2.5" in watch.reason
    assert watch.judge(reading(4, level=2)) == pressure.DANGER                       # OS の知らせ
    assert watch.judge(reading(6, available_gib=12)) == pressure.DANGER              # 1 回空いただけでは下げない
    assert watch.judge(reading(4 + pressure.SETTLE_SECONDS + 3, available_gib=12)) == pressure.CAUTION
    assert watch.judge(reading(200, available_gib=5)) == pressure.CAUTION            # 空きが取り分 + 2 GiB に届かない間は、静かとは数えない
    assert watch.judge(reading(210, available_gib=12)) == pressure.CAUTION
    assert watch.judge(reading(210 + pressure.CALM_SECONDS - 5, available_gib=12)) == pressure.CAUTION
    assert watch.judge(reading(210 + pressure.CALM_SECONDS + 1, available_gib=12)) == pressure.EASY
    assert watch.reason == ""


def test_swap_growth_twice_in_a_row_is_caution_and_one_burst_is_not(monkeypatch):
    unified(monkeypatch)
    watch = pressure.Watch()
    watch.judge(reading(0, swap_gib=1.0))
    assert watch.judge(reading(10, swap_gib=1.5)) == pressure.EASY                   # 1 回だけ
    assert watch.judge(reading(20, swap_gib=1.5)) == pressure.EASY                   # 止まった
    assert watch.judge(reading(30, swap_gib=2.0)) == pressure.EASY
    assert watch.judge(reading(40, swap_gib=2.5)) == pressure.CAUTION                # 2 回続けて増えた
    assert "スワップ" in watch.reason


def test_room_keeps_the_larger_of_margin_and_resident_share_and_is_zero_in_danger(monkeypatch):
    unified(monkeypatch)
    share = pressure.BODY_SHARE + pressure.HELPER_SHARE + 3 * pressure.ADDON_SHARE - 300 * 1024 ** 2
    assert pressure.resident_share() == share
    assert pressure.reserve() == max(devices.HOST_RESERVE_BYTES, share) == devices.HOST_RESERVE_BYTES
    assert pressure.room(20 * GIB) == 16 * GIB
    assert pressure.room(3 * GIB) == 0
    monkeypatch.setattr(pressure, "_addon_share", lambda: 6 * GIB)                   # 常駐が大きい山を申告した
    pressure.reset()
    assert pressure.room(20 * GIB) == 20 * GIB - pressure.resident_share() < 16 * GIB
    pressure.watch.stage = pressure.DANGER
    assert pressure.room(30 * GIB) == 0
    unified(monkeypatch, False)                                                      # GPU と RAM が別の機械は、今までどおり余白だけ
    pressure.reset()
    pressure.watch.stage = pressure.DANGER
    assert pressure.room(20 * GIB) == 20 * GIB - devices.HOST_RESERVE_BYTES


def test_unified_room_for_a_model_subtracts_the_reserve(monkeypatch):
    unified(monkeypatch)
    monkeypatch.setattr(vram_gate, "card_bytes", lambda: None)
    monkeypatch.setattr(vram_gate.host, "gpu_memory_limit", lambda: 21 * GIB, raising=False)
    monkeypatch.setattr(vram_gate.host, "memory", lambda: Memory(32 * GIB, 18 * GIB), raising=False)
    assert vram_gate.room_bytes() == (14 * GIB, 21 * GIB)                            # 前は 18 GiB と答え、15.5 GiB のモデルを載せて空きがほぼ 0 になった
    monkeypatch.setattr(vram_gate.host, "memory", lambda: Memory(32 * GIB, 30 * GIB), raising=False)
    assert vram_gate.room_bytes() == (21 * GIB, 21 * GIB)


def run_ticks(times, **kwargs):
    async def go():
        stages = []
        for at in times:
            stages.append(await pressure.tick(reading(at, **kwargs)))
            if pressure._acting is not None:  # noqa: SLF001
                await pressure._acting  # noqa: SLF001
        return stages
    return asyncio.run(go())


@pytest.fixture
def steps(monkeypatch):
    done = []

    def fake(name, said="ok"):
        async def call():
            done.append(name)
            return said
        return call

    monkeypatch.setattr(pressure, "CAUTION_STEPS", tuple((n, fake(n)) for n in ("unload_idle_llm", "trim_self", "release_helpers")))
    monkeypatch.setattr(pressure, "DANGER_STEPS", tuple((n, fake(n)) for n in ("cut_llm", "stop_child")))
    monkeypatch.setattr(pressure, "_tell", lambda: done.append("tell"))
    monkeypatch.setattr("app.diagnostics.store.record", lambda *a, **k: {})
    return done


def test_caution_lets_go_one_step_at_a_time_in_order_and_never_cuts(monkeypatch, steps):
    unified(monkeypatch)
    step = pressure.STEP_SECONDS
    run_ticks([0, 2, 4, step + 1, 2 * step + 2, 3 * step + 3], available_gib=2.5)
    assert steps == ["unload_idle_llm", "trim_self", "release_helpers", "unload_idle_llm"]     # 使用中で降ろせなかった LLM は、後でもう一度。切る手・子を止める手は出ない
    assert pressure.status()["steps"] == ["unload_idle_llm", "trim_self", "release_helpers"]


def test_danger_goes_on_to_cut_the_model_and_stop_children_then_forgets_after_calm(monkeypatch, steps):
    unified(monkeypatch)
    step = pressure.STEP_SECONDS
    quick = pressure.DANGER_STEP_SECONDS
    run_ticks([0], available_gib=2.5)
    run_ticks([2, 4, 2 + quick, 3 + 2 * quick, 4 + 3 * quick, 5 + 4 * quick], level=2)      # 危険の間は、20 秒を待たず 4 秒ごとに次の手へ
    assert [s for s in steps if s != "tell"] == ["unload_idle_llm", "trim_self", "release_helpers", "cut_llm", "stop_child", "unload_idle_llm"]
    assert "tell" in steps                                                           # 危険に入ったら管理者へ知らせる
    calm = 5 * step + pressure.SETTLE_SECONDS + pressure.CALM_SECONDS + 20
    assert run_ticks([5 * step + 10, calm - 5, calm], available_gib=14)[-1] == pressure.EASY
    assert pressure.status()["steps"] == []


def test_a_machine_with_separate_vram_only_reports_the_stage(monkeypatch, steps):
    unified(monkeypatch, False)
    assert run_ticks([0, 30, 60, 90], level=2) == [pressure.DANGER] * 4
    assert steps == [] and not pressure.holds_background()


def test_heavy_children_skip_the_terminal_tree(monkeypatch):
    class Proc:
        def __init__(self, pid, name, kids=()):
            self.pid, self._name, self._kids = pid, name, list(kids)

        def name(self):
            return self._name

        def children(self):
            return self._kids

    tree = Proc(1, "python", [Proc(2, "tmux", [Proc(3, "claude")]), Proc(4, "node", [Proc(5, "chrome")]), Proc(6, "pdftoppm")])
    import psutil

    monkeypatch.setattr(psutil, "Process", lambda pid=None: tree)
    monkeypatch.setattr(pressure.host, "rss", lambda pid: {3: 5 * GIB, 4: 2 * GIB, 5: 3 * GIB, 6: 10}[pid], raising=False)
    assert [(pid, name) for _size, pid, name in pressure._heavy_children()] == [(5, "chrome"), (4, "node")]  # noqa: SLF001


def test_cut_marks_the_moment_only_when_a_model_was_stopped(monkeypatch):
    monkeypatch.setattr(pressure, "_stop_loaded_llms", lambda: [])
    assert "ありません" in asyncio.run(pressure._cut_llm()) and not pressure.just_cut()  # noqa: SLF001
    monkeypatch.setattr(pressure, "_stop_loaded_llms", lambda: ["mlx:small"])
    assert "mlx:small" in asyncio.run(pressure._cut_llm())  # noqa: SLF001
    assert pressure.just_cut() and not pressure.just_cut(now=pressure._cut_at + pressure.CUT_WINDOW + 1)  # noqa: SLF001


def test_background_jobs_wait_during_pressure_and_start_when_calm(monkeypatch):
    from app.jobs import service as jobs

    unified(monkeypatch)
    started = []

    async def go():
        async def runner(job):
            started.append(job.kind)

        pressure.watch.stage = pressure.CAUTION
        low = jobs.create("test.install", "裏の仕事", runner, owner_user_id=1, priority=-5)
        normal = jobs.create("test.chat", "ふつうの仕事", runner, owner_user_id=1)
        await asyncio.sleep(0.05)
        assert started == ["test.chat"] and low.status == "queued" and normal.status != "queued"
        pressure.watch.stage = pressure.EASY
        jobs.kick()
        await asyncio.sleep(0.05)
        assert started == ["test.chat", "test.install"]

    asyncio.run(go())


def test_unloaded_local_candidate_goes_behind_other_machines_during_pressure(monkeypatch):
    unified(monkeypatch)
    local = node_router.Candidate("local", None, False, 1, 0.0, False, 0.0, True)
    loaded_local = node_router.Candidate("local", None, True, 1, 0.0, False, 0.0, True)
    remote = node_router.Candidate("pc", {"id": "pc"}, False, 1, 50.0, False, 1000.0, True)
    assert node_router._spare_this_machine([local, remote]) == [local, remote]  # noqa: SLF001 - 余裕なら変えない
    pressure.watch.stage = pressure.CAUTION
    assert node_router._spare_this_machine([local, remote]) == [remote, local]  # noqa: SLF001
    assert node_router._spare_this_machine([loaded_local, remote]) == [loaded_local, remote]  # noqa: SLF001 - 載っているなら、そのまま答える
    assert node_router._spare_this_machine([local]) == [local]  # noqa: SLF001 - ほかに候補が無い


def test_linux_reads_psi_and_mac_maps_the_dispatch_levels(monkeypatch):
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if path == "/proc/pressure/memory":
            return io.StringIO(fake_open.text)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)
    host = linux.LinuxPlatform()
    fake_open.text = "some avg10=0.00 avg60=0.00 avg300=0.00 total=1\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=1\n"
    assert host.memory_pressure() == 0
    fake_open.text = "some avg10=12.50 avg60=0.00 avg300=0.00 total=1\nfull avg10=1.00 avg60=0.00 avg300=0.00 total=1\n"
    assert host.memory_pressure() == 1
    fake_open.text = "some avg10=40.00 avg60=0.00 avg300=0.00 total=1\nfull avg10=11.00 avg60=0.00 avg300=0.00 total=1\n"
    assert host.memory_pressure() == 2
    fake_open.text = "garbage"
    assert host.memory_pressure() == 0 or host.memory_pressure() is None


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS の sysctl")
def test_mac_reads_the_pressure_level_without_a_child_process(monkeypatch):
    import subprocess

    from app.platforms import macos

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("子プロセスを起こした")))
    assert macos.MacPlatform().memory_pressure() in (0, 1, 2)
