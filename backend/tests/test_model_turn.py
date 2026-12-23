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
import threading
import time

import pytest
from fastapi import HTTPException

from app.models_mgmt import (gateway, large_model_lifecycle, live_stats, llama, local_llm, maya_s, model_turn, node_router, nodes, provider_adapters,
                             runtime_policy, splash, strata)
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

    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: gw.list_instances())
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
def test_splash_is_left_alone_when_it_is_answering_or_unreadable(world, monkeypatch, status, reason):
    """目的: 答えの途中・状態の読めない Splash を止めない。根拠: 読めないときに waiting=0 とみなして止めていた。"""
    world.status = status
    with pytest.raises(RuntimeError, match=reason):
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert asyncio.run(gw.ensure_ready("muse")) is False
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


def test_alternating_requests_do_not_swap_back_at_once(world, monkeypatch):
    """目的: 載せ替えた直後は、要求では載せ替えない（最短の在席時間）。画面の操作は待たない。"""
    monkeypatch.setattr(model_turn, "MIN_STAY_SECONDS", 0.6)
    assert asyncio.run(gw.ensure_ready("muse"))
    began = time.monotonic()
    assert asyncio.run(splash.ensure_ready(ALIAS))
    assert time.monotonic() - began >= 0.4
    monkeypatch.setattr(model_turn, "MIN_STAY_SECONDS", 60.0)
    world.strata = "ready"
    began = time.monotonic()
    asyncio.run(provider_adapters.load_model("splash", ALIAS))
    assert time.monotonic() - began < 5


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
