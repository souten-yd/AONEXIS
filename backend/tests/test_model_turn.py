"""同じメモリを分け合う機械（Mac）で、大きなモデルの起動が 1 つずつ行われること（models_mgmt/model_turn）。

目的:
(1) 起動の途中・答えの途中の相手を見落として、2 つ載せたり途中で止めたりしないこと。待っても空かなければ理由を付けて断ること
(2) Splash の状態が読めないときは、空いているとみなさないこと
(3) 載せ替えの相手が起動しなかったら、止めた Splash を戻すこと
(4) 載せ替えで止まった Splash が、用途の割り当て・「自動」の要求でも起動すること
(5) 交互の要求で行き来を続けないこと
(6) GPU 専用のメモリを持つ機械（Linux の PC）では、何も待たず・何も止めないこと
根拠: 2026-12-23 の評価。Splash のある Mac で、起動の途中の Strata と Splash が両方載る・答えの途中の Strata が止まる・
/status の読めない Splash を止める・載せ替えのあと Splash が戻らない、の 4 件が見つかった。
対象: file:backend/app/models_mgmt/model_turn.py, file:backend/app/models_mgmt/splash.py, file:backend/app/models_mgmt/large_model_lifecycle.py, file:backend/app/models_mgmt/node_router.py, file:backend/app/models_mgmt/gateway.py
評価: 常駐の操作・Strata の状態は偽物に差し替え、起きた事（起動・停止の順番）を記録して比べる。モデルは載せない。
"""
from __future__ import annotations

import asyncio
import contextvars
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models_mgmt import (container_runtime, gateway, large_model_lifecycle, live_stats, llama, local_llm, maya_s, model_turn,
                             node_router, nodes, provider_adapters, runtime_policy, runtime_provider, splash, strata, vram_gate)
from app.models_mgmt import strata_gateway as gw
from app.models_mgmt.resource_provider import own_requests, provider
from app.platforms import host as machine
from app.platforms.base import Memory
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture
from tests.test_splash_runtime import ALIAS, engine, host  # noqa: F401 - fixture


class World:
    def __init__(self, splash_host):
        self.events: list[tuple] = []
        self.splash_host = splash_host
        self.strata = "stopped"
        self.status = {"ready": True, "waiting": 0, "active": 0, "released": False}
        self.starts = (True, "")

    def splash_on(self):
        return self.splash_host.state["running"]


@pytest.fixture()
def world(engine, host, monkeypatch):  # noqa: F811
    """Splash（動いている）と、登録済みの Strata のモデル muse（止まっている）がある Mac。"""
    made = World(host)

    async def nothing(*_a, **_k):
        return []

    async def released():
        made.events.append(("llama", False))

    async def status():
        return dict(made.status) if made.splash_on() else {}

    def run(_name, on, real=host.login_service_run):
        made.events.append(("splash", on))
        return real(_name, on)

    def start(alias, *, explicit):
        if made.strata == "ready":
            return True, ""
        made.events.append(("strata", True))
        made.strata = "ready" if made.starts[0] else "stopped"
        return made.starts

    def stop(alias):
        made.events.append(("strata", False))
        made.strata = "stopped"
        return True, ""

    async def health(_alias):
        return {"ok": made.strata == "ready", "status_code": 200}

    monkeypatch.setattr(machine, "unified_memory", True, raising=False)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(large_model_lifecycle, "container_modules", lambda: {})
    monkeypatch.setattr(llama, "release_loaded_llms", released)
    monkeypatch.setattr(maya_s, "installed", lambda: False)
    monkeypatch.setattr(strata, "installed", lambda: True)
    monkeypatch.setattr(splash, "engine_status", status)
    monkeypatch.setattr(splash, "_booting_until", 0.0)
    monkeypatch.setattr(host, "login_service_run", run)
    monkeypatch.setattr(gw, "_read", lambda: {"muse": {"family": "glimmer", "model": "x", "port": 8130, "activated": True}})
    monkeypatch.setattr(gw, "_running", lambda: [] if made.strata == "stopped" else
                        [{"profile": "launch-cd-muse", "port": 8130, "state": made.strata}])
    monkeypatch.setattr(gw, "_start", start)
    monkeypatch.setattr(gw, "stop_instance", stop)
    monkeypatch.setattr(gw, "health", health)
    for name in ("list_instances", "llm_instances"):
        monkeypatch.setattr(local_llm, name, lambda *a, **k: gw.list_instances())
    monkeypatch.setattr(provider(), "_active_requests", 0)
    return made


def test_splash_waits_for_strata_to_finish_starting_and_then_replaces_it(world, host, monkeypatch):  # noqa: F811
    """目的: Strata の起動中に Splash 宛ての要求が来ても両方載せない。根拠: 起動中は loaded=False で、見落としていた。"""
    host.state["running"] = False
    world.strata = "starting"

    async def go():
        waiting = asyncio.create_task(splash.ensure_ready(ALIAS))
        await asyncio.sleep(0.2)
        before = list(world.events)
        world.strata = "ready"
        return before, await waiting

    # 起動の操作（別のスレッドが持つロック）の途中: 一覧にまだ出ていなくても待つ
    held, done = threading.Event(), threading.Event()

    def operate():
        with gw._operation_lock:
            held.set()
            done.wait(5)

    thread = threading.Thread(target=operate)
    thread.start()
    held.wait(5)
    try:
        assert gw.operating()
        with pytest.raises(RuntimeError, match="起動が続いています"):
            asyncio.run(splash.ensure_ready(ALIAS))
    finally:
        done.set()
        thread.join()
    assert not gw.operating() and world.events == [] and not world.splash_on()

    before, woke = asyncio.run(go())
    assert before == [] and woke is True
    assert world.events == [("strata", False), ("llama", False), ("splash", True)]


def test_strata_waits_for_splash_to_finish_starting(world, host, monkeypatch):  # noqa: F811
    """目的: 起動の途中の Splash を止めない。待っていた Splash の要求が通ってから載せ替える。"""
    host.state["running"] = False
    world.status["ready"] = False
    monkeypatch.setattr(splash, "START_TIMEOUT_SECONDS", 5.0)

    async def go():
        first = asyncio.create_task(splash.ensure_ready(ALIAS))
        while not world.splash_on():
            await asyncio.sleep(0.01)
        second = asyncio.create_task(gw.ensure_ready("muse"))
        third = asyncio.create_task(splash.ensure_ready(ALIAS))      # 起動の途中に来た要求も、起動し終わるのを待つ
        await asyncio.sleep(0.2)
        assert world.events == [("llama", False), ("splash", True)]
        world.status["ready"] = True
        return await asyncio.gather(first, second, third)

    first, second, third = asyncio.run(go())
    assert first and second and third
    assert world.events[1:5] == [("splash", True), ("splash", False), ("llama", False), ("strata", True)]


@pytest.mark.parametrize("how", ["gateway", "internal"])
def test_a_model_that_is_answering_is_not_stopped(world, host, monkeypatch, how):  # noqa: F811
    """目的: 答えの途中の Strata を、Splash 宛ての要求・画面のロードで止めない。終われば載せ替える。
    根拠: ゲートウェイの要求（_active_requests）のほか、アシスタントなどの内部の直結（live_stats）も答えの途中。"""
    host.state["running"] = False
    world.strata = "ready"
    if how == "gateway":
        monkeypatch.setattr(provider(), "_active_requests", 1)
    else:
        request = live_stats.begin(8130)
    try:
        with pytest.raises(RuntimeError, match="答えている途中"):
            asyncio.run(splash.ensure_ready(ALIAS))
        with pytest.raises(provider_adapters.ProviderError, match="答えている途中"):
            asyncio.run(provider_adapters.load_model("splash", ALIAS))
        assert world.events == [] and world.strata == "ready"
    finally:
        if how == "internal":
            live_stats.end(request)
    monkeypatch.setattr(provider(), "_active_requests", 0)
    assert asyncio.run(splash.ensure_ready(ALIAS)) is True
    assert world.events[0] == ("strata", False)


def test_a_request_does_not_wait_for_itself_or_for_others_waiting_their_turn(world):
    """目的: 自分の要求と、起動の順番を待つ要求を「答えの途中」に数えない。根拠: 数えると、互いの終わりを待って止まる。"""
    adapter = provider()

    async def request():
        await adapter.enter_request()
        assert own_requests() == 1
        try:
            return await gw.ensure_ready("muse")
        finally:
            await asyncio.shield(asyncio.create_task(adapter.leave_request()))      # 片付けは別のタスク（gateway と同じ）
            assert own_requests() == 0

    async def go():
        return await asyncio.gather(request(), request())

    assert asyncio.run(go()) == [True, True]
    assert world.events == [("splash", False), ("llama", False), ("strata", True)]


@pytest.mark.parametrize(("status", "reason"), [
    ({"ready": True, "waiting": 0, "active": 1}, "答えている途中"),          # AONEXIS を通らない要求（decoding など）
    ({"ready": True, "waiting": 1, "active": 0}, "答えている途中"),
    ({}, "読めない"),
])
def test_splash_is_left_alone_when_it_is_answering_or_unreadable(world, monkeypatch, caplog, status, reason):
    """目的: 答えの途中・状態の読めない Splash を止めない。根拠: 読めないときに waiting=0 とみなして止めていた。"""
    world.status = status
    with pytest.raises(RuntimeError, match=reason):
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert asyncio.run(gw.ensure_ready("muse")) is False
    assert reason in caplog.text                                           # 起動できなかった理由を残す
    monkeypatch.setattr(local_llm, "find", lambda _alias: {"alias": "muse", "runtime": "strata", "loaded": False})
    with pytest.raises(HTTPException, match=reason) as refused:            # ゲートウェイの要求は、理由つきの 503
        asyncio.run(gateway._prepare_switch("muse"))
    assert refused.value.status_code == 503 and world.events == [] and world.splash_on()


def test_a_splash_left_booting_is_not_stopped(world, monkeypatch):
    """目的: 起動を待っていた要求が去っても、起動の途中の Splash を止めない。根拠: 途中で止めると、次の要求がまた最初から待つ。"""
    world.status = {"ready": False, "waiting": 0, "active": 0}
    monkeypatch.setattr(splash, "START_TIMEOUT_SECONDS", 0.1)              # 終わるのを待つ上限
    monkeypatch.setattr(splash, "_booting_until", time.monotonic() + 60)
    with pytest.raises(RuntimeError, match=splash.STARTING):
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert world.events == [] and world.splash_on()
    monkeypatch.setattr(splash, "_booting_until", 0.0)                     # 待つ上限を過ぎた物は、止めてよい
    asyncio.run(large_model_lifecycle.release_for("strata"))
    assert not world.splash_on()


def test_a_request_relayed_to_splash_counts_as_answering(world, engine):  # noqa: F811
    """目的: 中継の途中の要求（まだ Splash の数に出ていない）も数える。"""
    nodes.state(engine["id"]).inflight = 1
    try:
        with pytest.raises(RuntimeError, match="答えている途中"):
            asyncio.run(large_model_lifecycle.release_for("strata"))
    finally:
        nodes.state(engine["id"]).inflight = 0
    assert world.splash_on()


def test_splash_comes_back_when_the_other_model_fails_to_start(world):
    """目的: Strata の起動に失敗したら、止めた Splash を戻す。成功したら戻さない。"""
    world.starts = (False, "no memory")
    assert asyncio.run(gw.ensure_ready("muse")) is False
    assert world.events == [("splash", False), ("llama", False), ("strata", True), ("splash", True)] and world.splash_on()
    world.events.clear()
    world.starts = (True, "")
    assert asyncio.run(gw.ensure_ready("muse")) is True
    assert not world.splash_on() and model_turn.give_back() is None


def test_splash_comes_back_when_the_client_goes_away_before_the_start(world):
    """目的: 載せ替えのあと、起動しないまま要求が終わっても戻す（gateway は give_back を呼ぶ）。"""
    async def go():
        await large_model_lifecycle.release_for("strata", keep="muse")
        assert not world.splash_on()
        await model_turn.give_back()

    asyncio.run(go())
    assert world.splash_on()


@pytest.mark.parametrize("placed", [False, True])
def test_a_request_wakes_splash_with_or_without_a_usage_placement(world, host, engine, monkeypatch, placed):  # noqa: F811
    """目的: 用途の割り当てがこの Mac を指すときも、止まっている Splash を起動する。ほかの機械を指すなら起こさない。"""
    def plan(*_a, **_k):
        if host.state["running"]:
            return ["splash"]
        raise HTTPException(503, "down")

    host.state["running"] = False
    monkeypatch.setattr(node_router, "plan_sync", plan)
    monkeypatch.setattr(node_router, "placed_target", lambda _u, model: [(engine["id"], model)] if placed else [])
    assert asyncio.run(node_router.plan_with_wake(ALIAS, "chat", False, usage="chat")) == ["splash"]
    assert world.events[-1] == ("splash", True)
    host.state["running"] = False
    monkeypatch.setattr(node_router, "placed_target", lambda _u, model: [("another", model)])
    with pytest.raises(HTTPException):
        asyncio.run(node_router.plan_with_wake(ALIAS, "chat", False, usage="chat"))
    assert not host.state["running"]
    # 待っても起動できないときは、理由を返す
    monkeypatch.setattr(node_router, "placed_target", lambda _u, _m: [])
    monkeypatch.setattr(provider(), "_active_requests", 1)
    with pytest.raises(HTTPException, match="答えている途中"):
        asyncio.run(node_router.plan_with_wake(ALIAS, "chat", False))


def test_auto_still_means_splash_while_it_is_stopped(world, host, monkeypatch):  # noqa: F811
    """目的: 既定が Splash なら、載せ替えで止まっている間の「自動」も Splash のモデルになり、要求で起動する。"""
    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="splash"))
    host.state["running"] = False
    monkeypatch.setattr(nodes, "is_available", lambda _n: False)         # 止めたあとの健康確認の結果
    assert gateway.settle_auto("auto") == ALIAS
    from app.models_mgmt import ai_gateway

    assert asyncio.run(ai_gateway.resolve_ai_target("text.generate")).model == ALIAS
    host.state["operable"] = False                                       # ここから起動できないなら、今までどおり
    assert gateway.settle_auto("auto") != ALIAS


def test_loading_splash_from_the_screen_frees_the_others_first(world, host):  # noqa: F811
    """目的: 画面からの Splash のロードでも、Strata と llama.cpp を先に降ろす。"""
    host.state["running"] = False
    world.strata = "ready"
    asyncio.run(provider_adapters.load_model("splash", ALIAS))
    assert world.events == [("strata", False), ("llama", False), ("splash", True)]


def test_only_repeated_alternation_is_slowed_down(world, monkeypatch):
    """目的: 手で 1 往復替える人は待たせない。短い間に 3 回目が来たら、載ったばかりのモデルをしばらく残す。画面の操作は待たない。
    根拠: 交互の要求で載せ替えだけを続けると、どちらの答えも進まない。1 往復まで待たせると、普段の切り替えが 60 秒止まる。"""
    monkeypatch.setattr(model_turn, "MIN_STAY_SECONDS", 1.0)

    def timed(start):
        began = time.monotonic()
        assert asyncio.run(start)
        return time.monotonic() - began

    assert timed(gw.ensure_ready("muse")) < 0.7 and timed(splash.ensure_ready(ALIAS)) < 0.7      # 1 往復
    assert timed(gw.ensure_ready("muse")) >= 0.7                                                # 3 回目
    monkeypatch.setattr(model_turn, "MIN_STAY_SECONDS", 60.0)
    began = time.monotonic()
    asyncio.run(provider_adapters.load_model("splash", ALIAS))
    assert time.monotonic() - began < 5
    monkeypatch.setattr(model_turn, "FREQUENT_SECONDS", 0.0)                                    # 間が空いていれば、待たない
    assert timed(gw.ensure_ready("muse")) < 5


def test_split_files_and_released_weights_are_counted(world, monkeypatch, tmp_path):
    """目的: llama.cpp と並べてよいかを、分割した GGUF の合計と、アイドルで重みを降ろした Splash が載せ直す量で決める。"""
    for index in (1, 2, 3):
        (tmp_path / f"m-{index:05d}-of-00003.gguf").write_bytes(b"x" * 100)
    item = {"model_path": str(tmp_path / "m-00001-of-00003.gguf")}
    monkeypatch.setattr(machine, "memory", lambda: Memory(total=1000, available=400), raising=False)
    monkeypatch.setattr(splash, "_weights_bytes", 90)
    monkeypatch.setattr(splash, "_status", (0.0, "", {"released": False}))
    assert not large_model_lifecycle._crowds_splash(item)                # 345 <= 400
    monkeypatch.setattr(splash, "_status", (0.0, "", {"released": True}))
    assert large_model_lifecycle._crowds_splash(item)                    # 345 + 90 > 400
    monkeypatch.setattr(machine, "memory", lambda: Memory(total=1000, available=200), raising=False)
    monkeypatch.setattr(splash, "_status", (0.0, "", None))
    assert large_model_lifecycle._crowds_splash(item)                    # 1 つ目の 100 だけでは決めない


@pytest.mark.parametrize(("available", "stops"), [(1 << 40, False), (1, True)])
def test_a_llama_model_joins_the_same_queue(world, monkeypatch, tmp_path, available, stops):
    """目的: llama.cpp のモデルの起動も同じ口を通り、空きに収まらないときだけ Splash を降ろす。起動しなければ戻す。"""
    (tmp_path / "m.gguf").write_bytes(b"x" * 100)
    item = {"alias": "m", "runtime": "llama.cpp", "loaded": False, "role": "llm", "port": 8099, "model_path": str(tmp_path / "m.gguf")}
    seen = []

    async def bring_up(*_a):
        seen.append(world.splash_on())
        return False

    async def health(_alias):
        return {"ok": False}

    monkeypatch.setattr(local_llm, "find", lambda _alias: item)
    monkeypatch.setattr(llama, "get_instance", lambda _alias: item)
    monkeypatch.setattr(llama, "mark_used_by_base_url", lambda _url: None)
    monkeypatch.setattr(llama, "health", health)
    monkeypatch.setattr(llama, "_bring_up", bring_up)
    monkeypatch.setattr(machine, "memory", lambda: Memory(total=1 << 40, available=available), raising=False)
    assert asyncio.run(llama.ensure_ready("m")) is False
    assert seen == [not stops] and world.splash_on()


def test_nothing_waits_or_stops_on_a_machine_with_its_own_gpu_memory(world, monkeypatch):
    """目的: Linux の PC の動きを変えない。順番を取らず、待たず、Splash の処理もしない。"""
    monkeypatch.setattr(machine, "unified_memory", False, raising=False)
    monkeypatch.setattr(splash, "occupancy", lambda: pytest.fail("Splash を見た"))
    monkeypatch.setattr(model_turn, "_others_starting", lambda *_a: pytest.fail("順番を待った"))
    monkeypatch.setattr(provider(), "_active_requests", 1)

    async def go():
        async with model_turn.turn("strata"), model_turn.turn("strata"):
            pass
        return await gw.ensure_ready("muse")

    assert asyncio.run(go()) is True
    assert world.events == [("llama", False), ("strata", True)] and world.splash_on()


def _slow_start(world, monkeypatch, seconds=0.3):
    real = gw._start

    def start(alias, *, explicit):
        time.sleep(seconds)
        return real(alias, explicit=explicit)

    monkeypatch.setattr(gw, "_start", start)


@pytest.mark.parametrize("second", ["request", "screen"])
def test_a_second_request_for_the_same_model_joins_the_first(world, monkeypatch, second):
    """目的: 載せている途中に同じモデルへ来た 2 つ目（要求・画面のロード）は、載ったらそのまま使う。
    根拠: 順番が来た後に、1 つ目の答えを「ほかのモデルが答えている途中」と数え、60 秒で断っていた。"""
    _slow_start(world, monkeypatch)
    answered = asyncio.Event()

    async def request(wait):
        await gateway._prepare_switch("muse")
        await provider().enter_request()
        try:
            ready = await gw.ensure_ready("muse")
            await wait.wait()                                            # 答えている途中
            return ready
        finally:
            await provider().leave_request()

    async def go():
        first = asyncio.create_task(request(answered))
        await asyncio.sleep(0.1)
        done = asyncio.Event()
        done.set()
        other = await (request(done) if second == "request" else provider_adapters.load_model("strata", "muse"))
        assert not first.done()
        answered.set()
        return await first, other

    first, other = asyncio.run(go())
    assert first is True and other in (True, {"model": "muse", "loaded": True})
    assert [e for e in world.events if e[0] != "llama"] == [("splash", False), ("strata", True)]


def test_a_screen_load_that_works_does_not_bring_splash_back(world, monkeypatch):
    """目的: 画面のロードが成功したら、止めた Splash を戻そうとしない（llama.cpp のモデルでは、戻すと両方載る）。"""
    monkeypatch.setattr(model_turn, "give_back", lambda **_k: pytest.fail("戻そうとした"))
    async def go():
        await provider_adapters.load_model("strata", "muse")
        await asyncio.sleep(0.2)

    asyncio.run(go())
    assert world.strata == "ready" and not world.splash_on() and model_turn._displaced is None


@pytest.mark.parametrize("activated", [False, True])
def test_requests_are_refused_at_once_while_a_model_is_being_fetched(world, monkeypatch, activated):
    """目的: 初めてのロード（10GB 以上の取得から始まる）の間の要求は、理由を付けてすぐ断る。2 回目からのロードは待つ。"""
    monkeypatch.setattr(model_turn, "START_WAIT_SECONDS", 5.0)
    _slow_start(world, monkeypatch, 0.6)
    monkeypatch.setattr(gw, "_read", lambda: {"muse": {"family": "glimmer", "model": "x", "port": 8130, "activated": activated}})

    async def go():
        loading = asyncio.create_task(provider_adapters.load_model("strata", "muse"))
        await asyncio.sleep(0.2)
        began = time.monotonic()
        try:
            return await splash.ensure_ready(ALIAS), time.monotonic() - began
        except RuntimeError as exc:
            return str(exc), time.monotonic() - began
        finally:
            await loading

    result, took = asyncio.run(go())
    if activated:
        assert result is True and took > 0.2
    else:
        assert "取得しています" in result and took < 0.3 and world.strata == "ready"


def test_splash_comes_back_when_the_client_goes_away_while_it_is_stopping(world, host, monkeypatch):  # noqa: F811
    """目的: Splash を止めている最中に要求が去っても、止め終わってから戻す。"""
    real = host.login_service_run
    stopping = threading.Event()

    def run(name, on):
        if not on:
            stopping.set()
            time.sleep(0.3)
        return real(name, on)

    monkeypatch.setattr(host, "login_service_run", run)

    async def go():
        going = asyncio.create_task(gateway._prepare_switch("muse"))
        await asyncio.to_thread(stopping.wait, 5)
        going.cancel()
        with pytest.raises(asyncio.CancelledError):
            await going
        await asyncio.gather(*model_turn._tasks)

    asyncio.run(go())
    assert world.events == [("splash", False), ("splash", True)] and world.splash_on()


@pytest.mark.parametrize("when", ["refused", "left"])
def test_the_gateway_brings_splash_back_when_the_model_was_never_started(world, monkeypatch, when):
    """目的: 載せ替えのあと、借り受けを断られた・借り受けた直後に要求が去ったときも Splash を戻す。
    ほかの要求の後始末では戻さない（載せ替えてから起動するまでの間に割り込む）。"""
    async def submit(_requirement):
        raise RuntimeError("no room")

    async def nothing(_lease):
        return None

    from app.resources.broker import broker

    async def another():
        await provider().enter_request()
        await gateway._release_gateway_lease_now(provider(), "other", asyncio.create_task(asyncio.sleep(9)))

    async def go():
        monkeypatch.setattr(broker, "release", nothing)
        if when == "refused":
            monkeypatch.setattr(broker, "submit", submit)
            with pytest.raises(RuntimeError, match="no room"):
                await gateway._acquire_gateway_lease("muse", None)
        else:
            await gateway._prepare_switch("muse")
            await provider().enter_request()
            await asyncio.create_task(another(), context=contextvars.Context())
            assert not model_turn._tasks and not world.splash_on()
            await gateway._release_gateway_lease(provider(), "mine", asyncio.create_task(asyncio.sleep(9)))
        await asyncio.gather(*model_turn._tasks)

    asyncio.run(go())
    assert world.events == [("splash", False), ("llama", False), ("splash", True)]


def test_splash_does_not_come_back_onto_another_loaded_model(world):
    """目的: 戻す番が来たとき、ほかの大きなモデルが載っていれば Splash を戻さない。"""
    async def go():
        await large_model_lifecycle.release_for("strata", keep="muse")
        world.strata = "ready"
        await model_turn.give_back()

    asyncio.run(go())
    assert not world.splash_on() and ("splash", True) not in world.events


def test_container_runtimes_take_the_same_turn(world, monkeypatch):
    """目的: container_runtime.ensure_ready を通るランタイム（MLX など）も順番に並び、断られた理由を残し、失敗したら Splash を戻す。"""
    problems = {}
    monkeypatch.setattr(vram_gate, "record_problem", problems.__setitem__)
    monkeypatch.setattr(vram_gate, "wait_for_room", lambda *_a: asyncio.sleep(0, SimpleNamespace(ok=True, detail="")))

    async def health(_alias):
        return {"ok": False}

    def ensure():
        return container_runtime.ensure_ready("mlx", "m", config=lambda _a: {"alias": "m"}, health=health, running=lambda _a: False,
                                              start=lambda _a: (world.events.append(("m", True)), (False, "x"))[1])

    async def while_another_starts():
        async with model_turn.turn("strata"):
            return await asyncio.create_task(ensure(), context=contextvars.Context())

    monkeypatch.setattr(model_turn, "START_WAIT_SECONDS", 0.2)
    assert asyncio.run(while_another_starts()) is False
    assert "起動が続いています" in problems.pop("m") and world.events == []
    world.status = {}                                                        # 順番の中で断られた（状態の読めない Splash）
    assert asyncio.run(ensure()) is False
    assert problems["m"] == splash.UNREADABLE and world.events == []
    world.status = {"ready": True, "waiting": 0}
    assert asyncio.run(ensure()) is False
    assert world.events == [("splash", False), ("m", True), ("splash", True)]


def test_a_direct_llama_call_reports_why_it_was_refused(world, monkeypatch):
    """目的: 内部の直結（runtime_provider）でも、順番を断られた理由が呼び手に届く。"""
    item = {"alias": "m", "runtime": "llama.cpp", "loaded": False, "role": "llm", "port": 8099, "model_path": ""}
    monkeypatch.setattr(local_llm, "find", lambda _alias: item)
    monkeypatch.setattr(local_llm, "instance_for_port", lambda _port: item)
    monkeypatch.setattr(machine, "memory", lambda: None, raising=False)
    world.status = {}
    made = runtime_provider.LlamaCppRuntimeProvider()
    request = runtime_provider.RuntimeChatRequest(base_url="http://127.0.0.1:8099/v1", model="m", messages=[])
    with pytest.raises(runtime_provider.RuntimeProviderError, match="読めない"):
        asyncio.run(made._prepare(request))
    assert world.splash_on()
