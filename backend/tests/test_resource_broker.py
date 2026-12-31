"""目的: 資源 broker（lease の調停）が、待ち・解放・期限・複数デバイス・OOM の扱いで資源を取り違えないこと。
評価: 排他は解放後に許可され、shared-safe は共存。待っている要求は時計で打ち切らず、所有者の取消・max_wait で全状態を回収。固定デバイスを守り、複数デバイスの lease は独立。lease の TTL 失効で待ちを起こし、更新で延びる。OOM は冷却と予約の下限を上げる。解放要求は保持者に印を付けるだけで取り上げない。不可能な容量は即拒否。
対象: feature:ai-resources, file:backend/app/resources/broker.py
"""
from __future__ import annotations

import asyncio

import pytest

from app.resources.broker import ResourceBroker
from app.resources.devices import fake_devices
from app.resources.probes import ProviderRegistry
from app.resources.providers import (
    ProviderReservation,
    ResourceProvider,
    StaticReservationProvider,
)
from app.resources.schema import LeaseState, RequestState, ResourceRequest, WaitReason
from app.resources.telemetry import ResourceTelemetry


def request(
    owner: str,
    job: str,
    required: int,
    *,
    mode: str = "exclusive-required",
    device: str = "auto",
    on_insufficient: str = "queue",
    max_wait: float = 300,
) -> ResourceRequest:
    return ResourceRequest.model_validate({
        "owner": owner,
        "job_id": job,
        "device": device,
        "vram": {
            "resident_bytes": required,
            "execution_peak_bytes": required,
            "cold_load_peak_bytes": required,
            "headroom_bytes": 0,
            "confidence": "measured",
        },
        "compute_mode": mode,
        "priority": 0,
        "class": "interactive",
        "max_wait_sec": max_wait,
        "on_insufficient": on_insufficient,
    })


def run(value):
    return asyncio.run(value)


def test_exclusive_waiter_is_granted_after_release_without_occupying_a_lease():
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        first = await broker.submit(request("addon:a", "a", 60))
        second = await broker.submit(request("addon:b", "b", 40))
        assert first.state == RequestState.GRANTED
        assert second.state == RequestState.WAITING
        assert second.reason == WaitReason.DEVICE_BUSY_EXCLUSIVE
        assert len(broker.leases.current()) == 1
        await broker.release(first.lease_id)
        return await broker.request_status(second.request_id), broker.leases.current()

    second, leases = run(scenario())
    assert second.state == RequestState.GRANTED
    assert len(leases) == 1 and leases[0].job_id == "b"


def test_waiting_cancel_is_immediate_and_never_granted():
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        first = await broker.submit(request("addon:a", "a", 80))
        second = await broker.submit(request("addon:b", "b", 20))
        canceled = await broker.cancel_request(second.request_id)
        await broker.release(first.lease_id)
        return canceled, await broker.request_status(second.request_id)

    canceled, final = run(scenario())
    assert canceled.state == RequestState.CANCELED
    assert final.state == RequestState.CANCELED


def test_lease_ttl_expiry_wakes_waiter_and_renew_extends_deadline():
    now = [100.0]

    async def scenario():
        broker = ResourceBroker(fake_devices(100), lease_ttl_sec=5, clock=lambda: now[0])
        first = await broker.submit(request("addon:a", "a", 100))
        renewed = await broker.renew(first.lease_id)
        second = await broker.submit(request("addon:b", "b", 100))
        now[0] = 106
        expired = await broker.expire_due()
        return renewed, expired, await broker.request_status(second.request_id), broker.leases.all()

    renewed, expired, second, leases = run(scenario())
    assert renewed.expires_at == 105
    assert expired == {"requests": 0, "leases": 1}
    assert second.state == RequestState.GRANTED
    assert any(item.state == LeaseState.EXPIRED for item in leases)


def test_multi_device_leases_are_independent_and_fixed_device_is_respected():
    async def scenario():
        broker = ResourceBroker(fake_devices(100, 100))
        first = await broker.submit(request("addon:a", "a", 100, device="gpu0"))
        second = await broker.submit(request("addon:a", "b", 100, device="gpu1"))
        third = await broker.submit(request("addon:b", "c", 1, device="gpu0"))
        return first, second, third, await broker.snapshot()

    first, second, third, snapshot = run(scenario())
    assert (first.device_id, second.device_id) == ("gpu0", "gpu1")
    assert third.state == RequestState.WAITING
    assert [item["lease_reserved_bytes"] for item in snapshot["devices"]] == [100, 100]


def test_shared_safe_leases_coexist_but_exclusive_waits():
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        first = await broker.submit(request("addon:a", "a", 30, mode="shared-safe"))
        second = await broker.submit(request("addon:b", "b", 40, mode="shared-safe"))
        exclusive = await broker.submit(request("addon:c", "c", 20))
        return first, second, exclusive

    first, second, exclusive = run(scenario())
    assert first.state == second.state == RequestState.GRANTED
    assert exclusive.state == RequestState.WAITING
    assert exclusive.reason == WaitReason.DEVICE_BUSY_EXCLUSIVE


def test_level_zero_capacity_impossible_rejects_immediately_even_when_queue_requested():
    reservation = ProviderReservation("llm", "gpu0", "llm:external", 80)
    provider = StaticReservationProvider("llm", [reservation])
    broker = ResourceBroker(fake_devices(100), ProviderRegistry([provider]))
    result = run(broker.submit(request("addon:media", "video", 30)))
    assert result.state == RequestState.REJECTED
    assert result.reason == WaitReason.INSUFFICIENT_CAPACITY
    assert result.actions == []


def test_fail_fast_rejects_temporary_contention_and_fit_scheduling_skips_large_waiter():
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        active = await broker.submit(request("addon:a", "active", 60, mode="shared-safe"))
        large = await broker.submit(request("addon:b", "large", 70, mode="shared-safe"))
        small = await broker.submit(request("addon:c", "small", 40, mode="shared-safe"))
        fast = await broker.submit(request("addon:d", "fast", 1, on_insufficient="fail_fast"))
        return active, large, small, fast

    active, large, small, fast = run(scenario())
    assert active.state == small.state == RequestState.GRANTED
    assert large.state == RequestState.WAITING
    assert fast.state == RequestState.REJECTED
    assert fast.reason == WaitReason.DEVICE_BUSY_EXCLUSIVE


def test_request_max_wait_and_owner_cancel_reclaim_all_state():
    now = [10.0]

    async def scenario():
        broker = ResourceBroker(fake_devices(100), clock=lambda: now[0])
        active = await broker.submit(request("addon:a", "active", 100))
        waiting = await broker.submit(request("addon:b", "waiting", 100, max_wait=2))
        now[0] = 13
        expired = await broker.expire_due()
        canceled = await broker.cancel_owner("addon:a")
        return active, waiting, expired, canceled, await broker.lease_statuses()

    _active, waiting, expired, canceled, leases = run(scenario())
    assert expired["requests"] == 1
    assert canceled == {"requests": 0, "leases": 1}
    assert run(ResourceBroker(fake_devices(1)).request_statuses()) == []
    assert any(item.state == LeaseState.CANCELED for item in leases)


def test_waiting_owner_cancel_preserves_active_lease_for_ttl_fail_safe():
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        active = await broker.submit(request("addon:a", "active", 100))
        waiting = await broker.submit(request("addon:a", "waiting", 100))
        canceled = await broker.cancel_waiting_owner("addon:a")
        return active, await broker.request_status(waiting.request_id), canceled, await broker.lease_status(active.lease_id)

    active, waiting, canceled, lease = run(scenario())
    assert active.state == RequestState.GRANTED
    assert waiting.state == RequestState.CANCELED
    assert canceled == {"requests": 1, "leases": 0}
    assert lease.state == LeaseState.GRANTED



def test_oom_profile_enforces_cooldown_and_raised_reservation_floor():
    now = [10.0]
    telemetry = ResourceTelemetry(clock=lambda: now[0])
    telemetry.record_oom(
        "model:risky", "gpu0", observed_peak_bytes=90, requested_bytes=80
    )

    async def scenario():
        broker = ResourceBroker(
            fake_devices(100), clock=lambda: now[0], telemetry=telemetry
        )
        value = request("addon:media", "retry", 80, mode="shared-safe").model_copy(
            update={"residency_key": "model:risky"}
        )
        waiting = await broker.submit(value)
        now[0] = 71
        await broker.reschedule()
        granted = await broker.request_status(waiting.request_id)
        return waiting, granted, broker.leases.current()

    waiting, granted, leases = run(scenario())
    assert waiting.state == RequestState.WAITING
    assert waiting.reason == WaitReason.DEPENDENCY_PENDING
    assert granted.state == RequestState.GRANTED
    assert leases[0].reserved_bytes == 99


def test_release_request_marks_the_holder_without_taking_the_device_away():
    """LLM は broker の許可なく載る。抱えている相手へ伝える手段が要る。"""
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        granted = await broker.submit(request("addon:a", "a", 60, device="gpu0"))
        assert granted.state == RequestState.GRANTED
        marked = await broker.request_release("gpu0", reason="llm_load:llama")
        held = broker.leases.current()
        renewed = await broker.renew(granted.lease_id)
        return marked, held, renewed

    marked, held, renewed = run(scenario())
    assert marked == 1
    # 取り上げてはいない。走っている生成を切らないのが step_aside と同じ約束。
    assert len(held) == 1 and held[0].release_requested is True
    # renew でも印は残る。抱えている側は renew の返りでこれを見る。
    assert renewed.release_requested is True


def test_loading_a_model_does_not_wait_for_its_own_request():
    """目的: モデルを起こすきっかけになった依頼が、自分の席を「返して」と待って起動を遅らせない。
    評価: 載せるモデル自身の席だけなら、頼む相手は 0 で待ちも無い。add-on の席があれば、そちらにだけ頼み、返るまで待つ。
    対象: _reclaim_gpu_before_load、ResourceBroker.request_release の keep。
    根拠: 2026-12-28 の実機の試し。モデルを起こすたびに上限の 5 秒を使い切っていた（本番でも 5 日で 12 回）。"""
    from app.models_mgmt import llama

    model = {"alias": "qwen", "model_path": "/m/qwen.gguf"}
    own = llama.residency_key(model)

    async def scenario(monkeypatch):
        broker = ResourceBroker(fake_devices(100))
        monkeypatch.setattr("app.resources.broker.broker", broker)
        mine = request("llm:qwen", "gateway-1", 10, mode="endpoint-managed", device="gpu0").model_copy(update={"residency_key": own})
        assert (await broker.submit(mine)).state == RequestState.GRANTED
        loop = asyncio.get_running_loop()
        began = loop.time()
        await llama._reclaim_gpu_before_load("qwen", own)
        alone = loop.time() - began
        untouched = [item.release_requested for item in broker.leases.current()]
        addon = await broker.submit(request("addon:a", "a", 10, mode="endpoint-managed", device="gpu0"))
        assert addon.state == RequestState.GRANTED
        waiting = asyncio.create_task(llama._reclaim_gpu_before_load("qwen", own))
        await asyncio.sleep(0.25)
        still = not waiting.done()
        asked = {item.owner: item.release_requested for item in broker.leases.current()}
        await broker.release(addon.lease_id)
        async with asyncio.timeout(2):
            await waiting
        return alone, untouched, still, asked

    with pytest.MonkeyPatch.context() as patch:
        alone, untouched, still, asked = run(scenario(patch))
    assert alone < 0.1 and untouched == [False]
    assert still and asked == {"llm:qwen": False, "addon:a": True}


def test_release_request_leaves_other_devices_alone():
    async def scenario():
        broker = ResourceBroker(fake_devices(100, 100))
        await broker.submit(request("addon:a", "a", 60, device="gpu1"))
        marked = await broker.request_release("gpu0", reason="llm_load:llama")
        return marked, broker.leases.current()

    marked, held = run(scenario())
    assert marked == 0
    assert len(held) == 1 and held[0].release_requested is False


def test_a_waiting_request_is_not_cut_off_by_the_clock():
    """待っている要求を時計で打ち切らない。打ち切るのは頼んだ側が居なくなったとき。

    実機 2026-09-08: GPU を空けるのに LLM の drain（上限 120 秒）が要るのに、
    要求の側が先に期限切れになり `resource_unavailable` として 21 件連続で
    落ちた。空くまで待てば通るもので、待てなかったのは時計のせいだけである。
    """
    async def scenario():
        broker = ResourceBroker(fake_devices(100))
        clock = [1000.0]
        broker._clock = lambda: clock[0]
        blocker = await broker.submit(request("addon:a", "a", 80))
        waiter = await broker.submit(request("addon:b", "b", 40, max_wait=30))
        assert blocker.state == RequestState.GRANTED
        assert waiter.state == RequestState.WAITING
        original = waiter.deadline_at

        # 頼んだ側が「まだ待っている」と申告すると、期限は先へ延びる。
        clock[0] += 1
        asked = await broker.keep_waiting(waiter.request_id)

        # 元の期限を過ぎても、申告があるので切られない。塞いでいる側は
        # 生きている（lease を更新している）ので、空きは出ない。
        clock[0] = original + 1
        await broker.renew(blocker.lease_id)
        await broker.expire_due()
        still = await broker.request_status(waiter.request_id)

        # 申告が止まれば、猶予のあとで期限が来る。
        clock[0] = asked.deadline_at + 1
        await broker.renew(blocker.lease_id)
        await broker.expire_due()
        gone = await broker.request_status(waiter.request_id)
        return original, asked, still, gone

    original, asked, still, gone = run(scenario())
    assert asked.deadline_at > original, "申告しても期限が延びていない"
    assert still.state == RequestState.WAITING, "頼んでいるのに時計で切られた"
    assert gone.state == RequestState.EXPIRED, "誰も待っていないのに残り続けた"


def test_oom_floor_above_device_total_is_ignored_and_expires():
    """目的: OOM から学んだ下限が機器の総量を超えたら使わない（重みが載るなら一度は載せる既定の道へ戻す）。期限（6 時間）を過ぎた学びも使わない。
    根拠: 2026-12-05、GPU の取り合いで 1 度落ちた Qwen4 の下限 34.9GiB が下がらず、総量 31.9GiB の GPU で再起動まで断り続けた。"""
    now = [10.0]
    telemetry = ResourceTelemetry(clock=lambda: now[0])
    telemetry.record_oom("model:big", "gpu0", observed_peak_bytes=110, requested_bytes=100)      # 学んだ下限 121 > 総量 100

    async def scenario():
        broker = ResourceBroker(fake_devices(100), clock=lambda: now[0], telemetry=telemetry)
        value = request("llm:big", "load", 70, mode="shared-safe").model_copy(update={"residency_key": "model:big"})
        assert broker._physically_possible(value)          # 総量を超える下限は無視
        assert broker._floor_bytes(value, "gpu0") == value.vram.floor_bytes
        telemetry.record_oom("model:mid", "gpu0", observed_peak_bytes=80, requested_bytes=70)   # 88: 総量の内なら使う
        mid = value.model_copy(update={"residency_key": "model:mid"})
        assert broker._floor_bytes(mid, "gpu0") == 88
        now[0] = 10 + ResourceTelemetry.OOM_PROFILE_TTL_SEC + 1          # 期限を過ぎたら使わない
        assert telemetry.oom_recommendation("model:mid", "gpu0") == 0
        assert broker._floor_bytes(mid, "gpu0") == mid.vram.floor_bytes

    asyncio.run(scenario())

