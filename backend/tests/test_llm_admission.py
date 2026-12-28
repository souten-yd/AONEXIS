"""内部の直結・Add-on の生成の「受け入れ」（models_mgmt/llm_admission.py。P4）。

目的: ゲートウェイの HTTP を通らない内部の LLM 呼び出し（アシスタント・ニュース・特許・ナレッジ・Workflow）も、設定
  internal_admission が入のとき、(1) 実行中の数に入り（載せ替え・解放が実行中を切らない）、(2) 載せ替えの順番に並び、
  (3) Add-on への貸し出し中・専有中は待ち（貸し出し中のモデルを勝手に載せ直さない）、(4) 上限時間を超えたら断り、
  (5) 切のときは何も変えず「入なら待ったか」だけ数える、ことを確かめる。
根拠: 設計 docs/design-llm-route-optimization.md の P4。コードの調べで、内部の直結は enter_request を通らず（解放の drain が
  待たない）、swap_scheduler の実行中に入らず（載せ替えが推論中のモデルを降ろしうる）、貸し出し中も module.ensure_ready を直に呼ぶ
  （local_llm.ensure_ready だけが wait_returned する）ことが分かった。本番の記録では 12 日で貸し出し 1 回・内部の直結の chat は
  約 1,000 件（5 日）で、実害は記録に出ていない（摩擦はまれ）。そのため既定は切にし、影で数える。
載せ替えは模擬の調停役（test_swap_scheduler と同じ World）、貸し出しは本物の LocalLlmCapacityProvider で模す。
対象: feature:models, route:llm-direct-local, file:backend/app/models_mgmt/llm_admission.py
"""
from __future__ import annotations

import asyncio

import pytest

from app.models_mgmt import gateway, llm_admission, llm_trace, local_llm, resource_provider
from app.models_mgmt import swap_scheduler as ss
from app.models_mgmt.runtime_policy import RuntimePolicy
from app.models_mgmt.runtime_provider import RuntimeChatRequest, RuntimeProviderError
from app.resources.devices import DeviceCollection, ResourceDevice
from app.resources.telemetry import ResourceTelemetry
from tests.test_swap_scheduler import World

GB = 1024 ** 3


class Rig:
    """入れ物に差し込む部品（調停役・貸し出しの本物の provider・起動の記録）。"""

    def __init__(self, monkeypatch, *, on: bool, loaded=("A",), wait_sec=600):
        self.world = World(loaded=loaded, extra={"V": ss.ModelInfo("V", "radiance", parallel=3, cold_seconds=0.03)})
        self.sched = self.world.scheduler()
        devices = DeviceCollection([ResourceDevice(id="gpu0", name="GPU", total_bytes=32 * GB, observed_used_bytes=0)])
        self.provider = resource_provider.LocalLlmCapacityProvider(devices, ResourceTelemetry())
        self.policy = RuntimePolicy(internal_admission=on, internal_admission_max_wait_sec=wait_sec)
        self.ensure_calls: list[str] = []
        self.target_alias = "A"
        policy_value = self.policy
        monkeypatch.setattr(llm_admission, "_policy", lambda: policy_value)
        monkeypatch.setattr(resource_provider, "get_policy", lambda: policy_value)
        monkeypatch.setattr(llm_admission, "_target", lambda base_url: (self.target_alias, self.target_alias in self.world.loaded))
        monkeypatch.setattr(ss, "acquire", lambda alias, *, request=None, kind="chat": self.sched.acquire(alias, request=request, kind=kind))
        provider = self.provider
        monkeypatch.setattr(resource_provider, "provider", lambda: provider)

        async def lease(alias, request):
            await provider.enter_request()          # 本物の _acquire_gateway_lease と同じく、貸し出し中はここで待つ
            return provider, f"lease-{alias}", asyncio.create_task(asyncio.sleep(3600))

        async def release(adapter, lease_id, renew):
            renew.cancel()
            await adapter.leave_request()

        async def ensure_ready(alias, *, timeout_seconds=240):
            self.ensure_calls.append(alias)
            if alias not in self.world.loaded:
                await self.world.loader(alias)
            return True

        monkeypatch.setattr(gateway, "_acquire_gateway_lease", lease)
        monkeypatch.setattr(gateway, "_release_gateway_lease", release)
        monkeypatch.setattr(local_llm, "ensure_ready", ensure_ready)


@pytest.fixture(autouse=True)
def _fresh_counters():
    llm_trace.reset()
    yield
    llm_trace.reset()


def test_off_changes_nothing_but_counts_what_would_have_waited(monkeypatch):
    rig = Rig(monkeypatch, on=False)
    rig.provider._lent = [("strata", "A")]                 # Add-on へ貸し出し中
    rig.provider._lent_since = rig.provider._clock()

    async def scenario():
        async with asyncio.timeout(1):                     # 待たない（待つなら timeout で落ちる）
            async with llm_admission.internal("http://127.0.0.1:9/v1"):
                assert rig.provider._active_requests == 0   # 切のときは実行中の数に入れない（今までどおり）
    asyncio.run(scenario())
    out = llm_trace.drain_load_metrics()
    assert out["llm.admit.shadow.total"] == 1 and out["llm.admit.shadow.lending"] == 1
    assert "llm.admit.admitted" not in out and rig.ensure_calls == []


def test_on_counts_the_request_as_running_and_gives_the_slot_back(monkeypatch):
    rig = Rig(monkeypatch, on=True)

    async def scenario():
        async with llm_admission.internal("http://127.0.0.1:9/v1"):
            assert rig.provider._active_requests == 1       # 解放の drain が待つ実行中に入る
            assert rig.sched.running_total() == 1           # 載せ替えの調停役にも実行中として見える
        assert rig.provider._active_requests == 0 and rig.sched.running_total() == 0
    asyncio.run(scenario())
    assert llm_trace.drain_load_metrics()["llm.admit.admitted"] == 1


def test_on_does_not_let_a_swap_cut_a_running_internal_request(monkeypatch):
    """害 (d)/(b): 内部の要求が A を使っている最中に B の要求が来ても、B の載せ替えは A の終わりを待つ。"""
    rig = Rig(monkeypatch, on=True, loaded=("A",))
    order: list[str] = []

    async def internal_job():
        async with llm_admission.internal("http://127.0.0.1:9/v1"):
            order.append("internal-start")
            await asyncio.sleep(0.3)
            order.append("internal-end")

    async def gateway_job():
        await asyncio.sleep(0.05)
        ticket = await rig.sched.acquire("B")               # ゲートウェイの B の要求（別のモデル）
        order.append("B-start")
        ticket.release()

    async def scenario():
        await asyncio.gather(internal_job(), gateway_job())
    asyncio.run(scenario())
    assert order == ["internal-start", "internal-end", "B-start"]
    assert rig.world.violations == []                       # 実行中に載せ替えは起きていない


def test_on_waits_while_gpu_is_lent_and_never_restarts_the_lent_model(monkeypatch):
    """害 (c): Add-on が GPU を借りている間は待つ。待っている間に載せ直さない（起動の確認を呼ばない）。"""
    rig = Rig(monkeypatch, on=True, loaded=())
    rig.provider._lent = [("strata", "A")]
    rig.provider._lent_since = rig.provider._clock()
    events: list[str] = []

    async def internal_job():
        async with llm_admission.internal("http://127.0.0.1:9/v1"):
            events.append("ran")

    async def scenario():
        job = asyncio.create_task(internal_job())
        await asyncio.sleep(0.3)
        assert not job.done() and rig.ensure_calls == [], "貸し出し中は待ち、モデルを起動しない"
        assert rig.provider._held_waiters == 1
        await rig.provider.return_gpu(restore=False)         # Add-on が返した
        await asyncio.wait_for(job, 5)
    asyncio.run(scenario())
    assert events == ["ran"] and rig.ensure_calls == ["A"]
    assert rig.provider._active_requests == 0 and rig.sched.running_total() == 0


def test_on_waits_during_exclusive_but_the_owner_passes(monkeypatch):
    rig = Rig(monkeypatch, on=True, loaded=("R", "V"))
    rig.target_alias = "R"
    provider = rig.provider
    provider._exclusive_token, provider._exclusive_owner = "tok", "reader"
    provider._exclusive_since, provider._exclusive_max = provider._clock(), 3600.0
    ran: list[str] = []

    async def job(name):
        async with llm_admission.internal("http://127.0.0.1:9/v1"):
            ran.append(name)

    async def scenario():
        other = asyncio.create_task(job("other"))
        await asyncio.sleep(0.3)
        assert not other.done()                              # 専有中は他の要求を待たせる
        token = resource_provider.EXCLUSIVE_CALLER.set("tok")
        rig.target_alias = "V"                               # 持ち主が載せた専用のモデル（待っている要求と別のモデル）
        try:
            await asyncio.wait_for(job("owner"), 3)          # 持ち主の流れは通る（降ろした LLM の貸しを待たない）
        finally:
            resource_provider.EXCLUSIVE_CALLER.reset(token)
        provider._exclusive_token = ""
        async with provider._condition:
            provider._condition.notify_all()
        await asyncio.wait_for(other, 5)
    asyncio.run(scenario())
    assert ran == ["owner", "other"]


def test_on_refuses_after_the_wait_limit_and_leaves_no_residue(monkeypatch):
    rig = Rig(monkeypatch, on=True, wait_sec=10)
    rig.policy.internal_admission_max_wait_sec = 10
    rig.provider._lent = [("strata", "A")]
    rig.provider._lent_since = rig.provider._clock()
    real_limit = 0.3
    original = llm_admission.admit

    async def short(alias, request, **kw):
        return await original(alias, request, **{**kw, "wait_limit": real_limit})
    monkeypatch.setattr(llm_admission, "admit", short)

    async def scenario():
        with pytest.raises(RuntimeProviderError, match="載せ替えか Add-on"):
            async with llm_admission.internal("http://127.0.0.1:9/v1"):
                pytest.fail("貸し出し中に入れてはいけない")
    asyncio.run(scenario())
    assert rig.provider._active_requests == 0 and rig.provider._held_waiters == 0
    assert rig.sched.running_total() == 0 and rig.ensure_calls == []
    assert llm_trace.drain_load_metrics()["llm.admit.refused"] == 1


def test_on_cancel_while_waiting_releases_everything(monkeypatch):
    rig = Rig(monkeypatch, on=True)
    rig.provider._lent = [("strata", "A")]
    rig.provider._lent_since = rig.provider._clock()

    async def scenario():
        async def job():
            async with llm_admission.internal("http://127.0.0.1:9/v1"):
                pass
        task = asyncio.create_task(job())
        await asyncio.sleep(0.2)
        task.cancel()                                        # 呼び出し元の取り消し
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(scenario())
    assert rig.provider._held_waiters == 0 and rig.provider._active_requests == 0
    assert rig.sched.running_total() == 0


def test_skips_pre_admitted_and_non_managed_targets(monkeypatch):
    rig = Rig(monkeypatch, on=True)
    rig.provider._lent = [("strata", "A")]
    rig.provider._lent_since = rig.provider._clock()

    async def scenario():
        async with asyncio.timeout(1):
            async with llm_admission.internal("http://127.0.0.1:9/v1", pre_admitted=True):
                pass                                          # Add-on などが受け入れ済み → 二重に待たない
            monkeypatch.setattr(llm_admission, "_target", lambda base_url: None)
            async with llm_admission.internal("http://example.com/v1"):
                pass                                          # 外部・ゲートウェイ宛・補助・CPU の一時ポートは対象外
    asyncio.run(scenario())


def test_provider_complete_and_stream_go_through_the_admission(monkeypatch):
    """runtime_provider の complete・stream_chat が、1 回の生成ぜんぶを入れ物で包む（起動・準備・推論）。"""
    from app.models_mgmt.runtime_provider import LlmRuntimeProvider, RuntimeChunk

    seen: list[tuple[str, bool]] = []

    class Spy:
        def __init__(self, tag):
            self.tag = tag

        async def __aenter__(self):
            seen.append((self.tag, True))

        async def __aexit__(self, *exc):
            seen.append((self.tag, False))

    monkeypatch.setattr(llm_admission, "internal", lambda base_url, *, pre_admitted=False: Spy(f"{base_url}:{pre_admitted}"))

    class Fake(LlmRuntimeProvider):
        async def _prepare(self, request):
            seen.append(("prepare", True))

        async def _complete_impl(self, request):
            seen.append(("infer", True))
            return "ok"

        async def _stream_impl(self, request, cancel_event):
            yield RuntimeChunk("content", content="x")

    request = RuntimeChatRequest(base_url="http://127.0.0.1:9/v1", model="A", messages=[])
    pre = RuntimeChatRequest(base_url="http://127.0.0.1:9/v1", model="A", messages=[], pre_admitted=True)

    async def scenario():
        assert await Fake().complete(request) == "ok"
        assert [c.content async for c in Fake().stream_chat(pre)] == ["x"]
    asyncio.run(scenario())
    assert seen[:4] == [("http://127.0.0.1:9/v1:False", True), ("prepare", True), ("infer", True),
                        ("http://127.0.0.1:9/v1:False", False)]
    assert ("http://127.0.0.1:9/v1:True", True) in seen      # Add-on が受け入れ済みの印は入れ物へ渡る


class _Target:
    base_url, model, gateway_managed = "http://127.0.0.1:9/v1", "A", True


class _Http:
    async def is_disconnected(self) -> bool:
        return False


@pytest.mark.parametrize("on", [False, True])
def test_addon_ai_gateway_uses_the_same_container_only_when_enabled(monkeypatch, on):
    """Add-on 用 AI ゲートウェイ（特許・ナレッジも通る）。切は今までの借り受けだけ（調停役の順番には並ばない）、入は入れ物ぜんぶ。"""
    from app.addon_runtime import ai

    rig = Rig(monkeypatch, on=on)
    monkeypatch.setattr(ai, "_is_outside_server", lambda: False)     # サーバーの中の道（機器が空の試験の環境でも）
    seen: dict = {}

    class Fake:
        async def complete(self, request):
            seen["active"] = rig.provider._active_requests
            seen["running"] = rig.sched.running_total()
            seen["pre_admitted"] = request.pre_admitted
            return "ok"

    monkeypatch.setattr(ai, "provider_for_base_url", lambda base_url: Fake())
    request = RuntimeChatRequest(base_url=_Target.base_url, model="A", messages=[])
    content, _ = asyncio.run(ai._complete_with_host_admission(_Target(), request, _Http()))
    assert content == "ok" and seen["pre_admitted"] is True          # 中の provider は二重に受け入れない
    assert seen["active"] == 1                                         # どちらも実行中の数には入る（今までもそう）
    assert seen["running"] == (1 if on else 0)                         # 調停役の順番に並ぶのは入のときだけ
    assert rig.provider._active_requests == 0 and rig.sched.running_total() == 0
    out = llm_trace.drain_load_metrics()
    assert ("llm.admit.shadow.total" in out) is (not on)               # 切のときは「入なら」の影を数える


def test_addon_ai_gateway_refuses_after_the_wait_limit_when_enabled(monkeypatch):
    from fastapi import HTTPException

    from app.addon_runtime import ai

    rig = Rig(monkeypatch, on=True)
    monkeypatch.setattr(ai, "_is_outside_server", lambda: False)
    rig.policy.internal_admission_max_wait_sec = 10
    rig.provider._lent = [("strata", "A")]
    rig.provider._lent_since = rig.provider._clock()
    original = llm_admission.admit

    async def short(alias, request, **kw):
        return await original(alias, request, **{**kw, "wait_limit": 0.3})
    monkeypatch.setattr(llm_admission, "admit", short)
    class Never:
        async def complete(self, request):
            pytest.fail("貸し出し中に生成してはいけない")

    monkeypatch.setattr(ai, "provider_for_base_url", lambda base_url: Never())
    request = RuntimeChatRequest(base_url=_Target.base_url, model="A", messages=[])
    with pytest.raises(HTTPException) as caught:
        asyncio.run(ai._complete_with_host_admission(_Target(), request, _Http()))
    assert caught.value.status_code == 503 and rig.ensure_calls == []
    assert rig.provider._active_requests == 0 and rig.sched.running_total() == 0


def test_a_model_that_could_not_start_says_the_recorded_reason(monkeypatch):
    """目的: 載せ替えの起動が断られたとき、呼んだ側（会話・外からの API）へ、書き留めた理由を返す。
    根拠: 2026-12-28 Mac の予行で、メモリー不足が「起動の操作が通らなかった」としか出なかった。"""
    from app.models_mgmt import vram_gate

    Rig(monkeypatch, on=True)
    monkeypatch.setattr(vram_gate, "_problems", {})

    async def refuse(alias, *, timeout_seconds=240):
        vram_gate.record_problem(alias, "メモリーが足りません（空き 10.7 GiB・必要 15.5 GiB）")
        return False

    monkeypatch.setattr(local_llm, "ensure_ready", refuse)
    monkeypatch.setattr(gateway, "_announce_load_failed", lambda alias: None)
    with pytest.raises(gateway.SwapLoadError, match="メモリーが足りません（空き 10.7 GiB"):
        asyncio.run(gateway._swap_load("A"))
