"""メモリの圧迫の段（余裕・注意・危険）と、段に合わせて手放す順（Mac の常駐を、メモリ不足で落とさない）。

目的:
- OS の知らせ・空き・スワップの増えから段を決める。上がるのはすぐ、余裕へ戻るのは静かな読みが 5 分続いてから（行ったり来たりしない）。
- 入口: 新しく載せてよい量は、空きから「余白と常駐の取り分の大きい方」を引いた量。危険の間は 0。
- 出口: 注意で しばらく使っていない LLM → 本体の空き → GPU の補助。危険で LLM（使用中でも）→ 本体の空き → GPU の補助 → 本体が起こした重い子。1 つずつ。
  危険へ上がったら、進行中の注意の手を取り消して LLM を先に切る。危険へ上がるたびに初めからやり直し、試し直しは順ぐり。空きが足りている間は、段が下がる前でも何も手放さない。
  本体が起こした子のうち、端末（tmux）の下は止めない。GPU と RAM が別の機械では、段を出すだけで何も手放さない。
- 優先度が負の Job は、自動の物を余裕へ戻るまで、人が押した物を危険の間だけ待たせ、理由を出す。待たせた自動の Job は、更新を止める理由に数えない。まだ載せていない手元は、ほかの機械の後ろへ回す。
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
    assert watch.judge(reading(200, available_gib=3.2)) == pressure.CAUTION          # 注意の入口のすぐ上は、静かとは数えない
    assert watch.judge(reading(210, available_gib=4)) == pressure.CAUTION            # LLM を載せた後に残す余白（4 GiB）があれば、静か
    assert watch.judge(reading(210 + pressure.CALM_SECONDS - 5, available_gib=4)) == pressure.CAUTION
    assert watch.judge(reading(210 + pressure.CALM_SECONDS + 1, available_gib=4)) == pressure.EASY
    assert pressure.CAUTION_AVAILABLE + pressure.CALM_EXTRA < devices.HOST_RESERVE_BYTES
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
    run_ticks([0, 2, 4, step + 1, step + 3, 2 * step + 4, 2 * step + 6, 3 * step + 7], available_gib=2.5)
    assert steps == ["unload_idle_llm", "trim_self", "release_helpers", "unload_idle_llm"]     # 使用中で降ろせなかった LLM は、後でもう一度。切る手・子を止める手は出ない
    assert pressure.status()["steps"] == ["unload_idle_llm", "trim_self", "release_helpers"]


def test_danger_goes_on_to_cut_the_model_and_stop_children_then_forgets_after_calm(monkeypatch, steps):
    unified(monkeypatch)
    step = pressure.STEP_SECONDS
    quick = pressure.DANGER_STEP_SECONDS
    run_ticks([0], available_gib=2.5)
    run_ticks([2 + quick * i / 2 for i in range(13)], level=2)      # 危険の間は、20 秒を待たず 4 秒ごとに次の手へ
    assert [s for s in steps if s != "tell"] == ["unload_idle_llm", "cut_llm", "trim_self", "release_helpers", "stop_child", "cut_llm", "stop_child", "cut_llm"]
    assert "tell" in steps                                                           # 危険に入ったら管理者へ知らせる
    calm = 5 * step + pressure.SETTLE_SECONDS + pressure.CALM_SECONDS + 20
    assert run_ticks([5 * step + 10, calm - 5, calm], available_gib=14)[-1] == pressure.EASY
    assert pressure.status()["steps"] == []


def test_danger_does_not_wait_for_a_step_in_progress(monkeypatch, steps):
    """目的: 返事の途中で危険になったとき、注意の手が終わるのを待たずに LLM を切る。
    評価: 終わらない注意の手の途中で危険になると、その読みで手が取り消され、cut_llm が動く。本物の provider に「圧迫から」頼むと、使用中なら待たずに戻る。
    対象: file:backend/app/resources/pressure.py, file:backend/app/models_mgmt/resource_provider.py。根拠: 2026-12-28 の評価（drain の 120 秒、切るのが遅れた）。"""
    from app.models_mgmt import resource_provider

    unified(monkeypatch)
    canceled = []

    async def stuck():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            canceled.append(True)
            raise

    monkeypatch.setattr(pressure, "CAUTION_STEPS", (("unload_idle_llm", stuck), *pressure.CAUTION_STEPS[1:]))

    async def go():
        await pressure.tick(reading(0, available_gib=2.5))
        await asyncio.sleep(0)
        await pressure.tick(reading(2, available_gib=1))
        await asyncio.wait_for(pressure._acting, timeout=2)  # noqa: SLF001
        provider = resource_provider.provider()
        monkeypatch.setattr(provider, "_condition", asyncio.Condition())
        monkeypatch.setattr(provider, "_active_requests", 1)
        return await asyncio.wait_for(provider.release_on_request(quiet_seconds=60), timeout=2)

    assert asyncio.run(go()) == (False, "in_use", 0)
    assert canceled and "cut_llm" in steps


def test_a_caution_step_started_while_settling_is_dropped_when_danger_returns(monkeypatch, steps):
    """目的: 危険の段のまま、いっとき戻った間に始めた注意の手（LLM の様子見）が長引いても、また足りなくなった読みで取り消す。
    評価: 危険 → 空き 2 GB（段は危険のまま）で終わらない手 → 空き 1 GB で、手が残らず次の手が動く。対象: file:backend/app/resources/pressure.py。根拠: 2027-01-01、直しの途中で見つけた。"""
    unified(monkeypatch)
    monkeypatch.setattr(pressure, "CAUTION_STEPS", (("unload_idle_llm", lambda: asyncio.Event().wait()), *pressure.CAUTION_STEPS[1:]))

    async def go():
        for at, gib in ((0, 1), (2, 2), (6, 2), (8, 1), (10, 1), (12, 1)):
            await pressure.tick(reading(at, available_gib=gib))
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert [s for s in steps if s != "tell"] == ["cut_llm", "trim_self"]


def test_every_new_danger_starts_over_and_failed_steps_are_retried_in_turn(monkeypatch, steps):
    """目的: 2 度目の危険でも LLM を切り、子を止める所まで届く。評価: 危険 → 注意 → 危険で、2 度目の最初の手が cut_llm。失敗し続ける手があっても、
    ほかの手が順ぐりに動き、失敗した手は「済み」に出ない。対象: file:backend/app/resources/pressure.py。
    根拠: 2026-12-28 の評価（2 度目の危険の 260 秒、unload_idle_llm だけを繰り返した）。"""
    unified(monkeypatch)
    run_ticks(range(0, 40, 2), available_gib=0.5, level=2)
    steps.clear()
    run_ticks(range(40, 120, 2), available_gib=5)
    assert pressure.stage() == pressure.CAUTION and steps == []          # 空いた後は、段が下がるのを待つ間に何も手放さない

    async def fails():
        steps.append("trim_self")
        raise pressure.NotYet("まだ")

    monkeypatch.setattr(pressure, "CAUTION_STEPS", tuple((n, fails if n == "trim_self" else c) for n, c in pressure.CAUTION_STEPS))
    run_ticks(range(120, 180, 2), available_gib=0.5, level=2)
    did = [s for s in steps if s != "tell"]
    assert did[:7] == ["cut_llm", "trim_self", "release_helpers", "stop_child", "cut_llm", "trim_self", "stop_child"]
    assert pressure.status()["steps"] == ["cut_llm", "release_helpers", "stop_child"]


def test_recovered_memory_stops_the_steps_before_a_child_is_killed(monkeypatch, steps):
    """目的: LLM を切って空いたのに、段が下がるまでの 60 秒の間に、人の仕事（重い子）まで止めない。評価: 切った次の読みから空いていれば、ほかの手は動かない。
    対象: file:backend/app/resources/pressure.py。根拠: 2027-01-01、直しの途中で見つけた（前は 4 秒ごとに最後の手まで進んだ）。"""
    unified(monkeypatch)
    run_ticks([0], available_gib=1)
    run_ticks(range(2, 50, 2), available_gib=16)
    assert pressure.stage() == pressure.DANGER and [s for s in steps if s != "tell"] == ["cut_llm"]


def test_caution_leaves_the_model_between_replies_and_waits_longer_each_time(monkeypatch):
    """目的: 注意の間に、会話の合間で LLM を降ろして読み直す行き来を起こさない。評価: 最後の返事から間が無ければ降ろさず、済みにもしない。
    圧迫で降ろすたびに、待つ長さが倍になり、上限で止まる。間が空いていれば降ろす。対象: file:backend/app/resources/pressure.py, file:backend/app/models_mgmt/resource_provider.py。
    根拠: 2026-12-28 の評価（20 秒おきに試し、返事のたびに約 15 GB を読み直す恐れ）。"""
    from app.models_mgmt import live_stats, llama, large_model_lifecycle, resource_provider

    asked = []

    class Provider:
        async def release_on_request(self, *, quiet_seconds):
            asked.append(quiet_seconds)
            return True, "released", 15 * GIB

    with monkeypatch.context() as patch:
        patch.setattr(resource_provider, "provider", Provider)
        for _ in range(6):
            assert "降ろしました" in asyncio.run(pressure._unload_idle_llm())  # noqa: SLF001
    assert asked == [180, 360, 720, 1440, 1800, 1800]

    async def go():
        provider = resource_provider.provider()
        monkeypatch.setattr(provider, "_condition", asyncio.Condition())
        monkeypatch.setattr(provider, "_active_requests", 0)
        return await provider.release_on_request(quiet_seconds=180)

    async def released(**_kwargs):
        return True, "already_released", 0

    async def none():
        return [], ""

    monkeypatch.setattr(llama, "release_loaded_llms", released)
    monkeypatch.setattr(large_model_lifecycle, "release_for_addon", none)
    monkeypatch.setattr(live_stats, "_last_end", live_stats.time.monotonic())
    assert asyncio.run(go()) == (False, "recently_used", 0)
    with pytest.raises(pressure.NotYet):
        asyncio.run(pressure._unload_idle_llm())  # noqa: SLF001
    monkeypatch.setattr(live_stats, "_last_end", live_stats.time.monotonic() - 181)
    assert asyncio.run(go())[0] is True


@pytest.mark.parametrize("runtime", ["mlx", "llama.cpp"])
def test_caution_leaves_a_model_that_is_still_loading(monkeypatch, runtime):
    """目的: 読み込みの途中と載ったばかりのモデルを、注意の段で「使っていない」と見て降ろさない。危険で切ったときは、理由をそう書く。
    評価: 本物の model_turn.turn の中・載った直後・3 分後の release_on_request。切った直後の起動の失敗の文。
    対象: model_turn.coming_up・resource_provider.release_on_request・container_runtime._last_words。
    根拠: 2027-01-01、会話のために Gemma を読み込んでいる最中に注意になり、降ろされて「起動に失敗しました（INFO: Finished server process）」になった。"""
    from app.models_mgmt import container_runtime, large_model_lifecycle, live_stats, llama, model_turn, resource_provider

    unified(monkeypatch)
    stopped = []

    async def released(**_kwargs):
        stopped.append("llm")
        return True, "released", 15 * GIB

    async def none():
        return [], ""

    async def no_others(*_a):
        return None

    monkeypatch.setattr(llama, "release_loaded_llms", released)
    monkeypatch.setattr(large_model_lifecycle, "release_for_addon", none)
    monkeypatch.setattr(model_turn, "_wait_other_starts", no_others)
    monkeypatch.setattr(large_model_lifecycle, "prepare_switch", no_others)
    monkeypatch.setattr(live_stats, "_last_end", live_stats.time.monotonic() - 9999)
    model_turn.reset()

    async def go():
        provider = resource_provider.provider()
        monkeypatch.setattr(provider, "_condition", asyncio.Condition())
        monkeypatch.setattr(provider, "_active_requests", 0)
        async with model_turn.starting(runtime, keep="gemma") as turn:
            loading = await provider.release_on_request(quiet_seconds=180)
            turn.ready = True
        fresh = await provider.release_on_request(quiet_seconds=180)
        assert stopped == []
        monkeypatch.setattr(model_turn, "_ready_at", model_turn.time.monotonic() - 181)
        return loading[:2], fresh[:2], (await provider.release_on_request(quiet_seconds=180))[0]

    try:
        assert asyncio.run(go()) == ((False, "starting"), (False, "just_loaded"), True) and stopped == ["llm"]
    finally:
        model_turn.reset()
    monkeypatch.setattr(pressure, "_cut_at", pressure.time.time())
    monkeypatch.setattr(pressure, "_cut_names", {"gemma"})
    assert "メモリが足りなくなった" in container_runtime._last_words("mlx", "gemma", None, 0)  # noqa: SLF001
    assert container_runtime._last_words("mlx", "other", None, 0) == ""  # noqa: SLF001 - 切っていないモデルの失敗は、本当の理由のまま


def test_danger_stops_splash_with_the_others(monkeypatch):
    """目的: 危険のとき、Splash もほかのランタイムと同じ一覧で止める。評価: 載っていれば 1 回止め、止まっていれば触らない。
    1 つが止まらなくても、残りは止める。対象: file:backend/app/resources/pressure.py, file:backend/app/models_mgmt/splash.py。
    根拠: 2026-12-28 の評価（一覧に Splash が無く、圧迫では抜けていた）。2027-01-01 に正式なランタイムになり、専用の止め方をやめた。"""
    from app.models_mgmt import large_model_lifecycle, local_llm, maya_s, mlx, splash, strata

    unified(monkeypatch)
    ran, loaded = [], {"splash": True}
    monkeypatch.setattr(maya_s, "installed", lambda: False)
    monkeypatch.setattr(strata, "installed", lambda: False)
    monkeypatch.setattr(local_llm, "list_instances", lambda **_k: [])
    monkeypatch.setattr(large_model_lifecycle, "container_modules", lambda: {"mlx": mlx, "splash": splash})
    monkeypatch.setattr(mlx, "installed", lambda: True)
    monkeypatch.setattr(mlx, "list_instances", lambda: [{"alias": "g", "loaded": True}])
    monkeypatch.setattr(mlx, "stop_instance", lambda alias: (False, "残った"))
    monkeypatch.setattr(splash, "installed", lambda: True)
    monkeypatch.setattr(splash, "list_instances", lambda: [{"alias": "s", "loaded": loaded["splash"]}])
    monkeypatch.setattr(splash, "stop_instance", lambda alias: (ran.append(alias), (True, ""))[1])
    with pytest.raises(pressure.NotYet, match="残った"):
        asyncio.run(pressure._cut_llm())  # noqa: SLF001
    assert ran == ["s"]
    loaded["splash"] = False
    monkeypatch.setattr(mlx, "list_instances", lambda: [])
    assert "ありません" in asyncio.run(pressure._cut_llm()) and ran == ["s"]  # noqa: SLF001


def test_resident_share_counts_the_addons_that_really_work_here(monkeypatch):
    """目的: 常駐の取り分を、決め打ちでなく、この機械で働いている Add-on の数で決める。評価: 借り物・止めた物・頼まれて働く物は数えない。
    対象: file:backend/app/resources/pressure.py, file:backend/app/models_mgmt/node_status.py。根拠: 2026-12-28 の評価（無いモジュールを読み、いつも 3 つ分だった）。"""
    from app.addons import registry

    def addon(name, **more):
        return {"name": name, "enabled": True, "machine": "", "state": "healthy", "host_capabilities": [], **more}

    monkeypatch.undo()          # この組の決め打ちを外す
    monkeypatch.setattr(registry, "list_addons", lambda: [addon("a"), addon("b"), addon("off", enabled=False), addon("far", machine="pc"),
                                                          addon("call", host_capabilities=["resources.acquire"])])
    assert pressure._addon_share() == 2 * pressure.ADDON_SHARE  # noqa: SLF001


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
    from app.maintenance import auto_update

    unified(monkeypatch)
    started = []
    for name, empty in (("_jobs", type(jobs._jobs)()), ("_pending", []), ("_running_count", 0)):      # noqa: SLF001 - ほかの試験が残した Job を数えない（理由に出るのは 3 件まで）
        monkeypatch.setattr(jobs, name, empty)

    async def go():
        async def runner(job):
            started.append(job.kind)

        pressure.watch.stage = pressure.CAUTION
        auto = jobs.create("test.auto", "自動の仕事", runner, priority=-5)
        normal = jobs.create("test.chat", "ふつうの仕事", runner, owner_user_id=1)
        asked = jobs.create("test.install", "人が押した導入", runner, owner_user_id=1, priority=-5)
        await asyncio.sleep(0.05)
        assert started == ["test.chat", "test.install"] and auto.status == "queued" and normal.status != "queued" and asked.wait_reason is None
        assert auto.to_dict()["wait_reason"] == jobs.MEMORY_WAIT
        assert not any("自動の仕事" in reason for reason in auto_update.job_reasons())      # 更新・眠らせる判断を止めない
        pressure.watch.stage = pressure.DANGER
        late = jobs.create("test.late", "危険の間に押した導入", runner, owner_user_id=1, priority=-5)
        await asyncio.sleep(0.05)
        assert late.status == "queued" and any("危険の間に押した導入（メモリの空き待ち）" in reason for reason in auto_update.job_reasons())
        monkeypatch.setattr("app.diagnostics.store.record", lambda *a, **k: {})
        await pressure.tick(reading(10, available_gib=16))
        await pressure.tick(reading(pressure.SETTLE_SECONDS + 11, available_gib=16))          # 注意へ下がっただけで、人が押した物は始まる
        await asyncio.sleep(0.05)
        assert started[2:] == ["test.late"] and late.wait_reason is None and auto.status == "queued"
        pressure.watch.stage = pressure.EASY
        jobs.kick()
        await asyncio.sleep(0.05)
        assert started[3:] == ["test.auto"] and auto.wait_reason is None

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
