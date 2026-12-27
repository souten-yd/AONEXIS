from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Callable

from app.config import data_dir
from app.resources.devices import DeviceCollection, ResourceDevice
from app.resources.leases import LeaseError, LeaseTable
from app.resources.probes import ProviderRegistry
from app.resources.providers import ProviderReservation
from app.resources.scheduler import Candidate, order_candidates
from app.resources.schema import (
    HOST_DEVICE_ID,
    BlockingResource,
    ComputeMode,
    LeaseState,
    LeaseStatus,
    RequestState,
    RequestStatus,
    ResourceRequest,
    WaitReason,
)
from app.resources.telemetry import ResourceTelemetry


# 「置き場所が無い」と読める理由。ここに当たるときだけ provider へ退去を頼む。
# 排他の衝突や依存待ちは、場所を空けても解けない。
logger = logging.getLogger("control_deck.resources")

# 「置けない」と判じたら provider へ退去を頼む理由。
#
# DEVICE_BUSY_EXCLUSIVE を外していたため、device を占有したい要求は LLM が
# 載っているだけで待ち続け、退いてくれと言うことすらできなかった。空きバイトは
# 足りているのに通らないので、利用者側は exclusive を諦めて shared-safe に
# 落とすしかなく、結果として LLM と場所を奪い合って OOM で落ちていた
# （音楽生成が実際にこれで落ちていた）。
#
# 退くかどうかを決めるのは provider である。使用中の LLM は step_aside を断るので、
# 同居して構わない要求（shared-safe）の扱いは何も変わらない。
_NO_ROOM = frozenset({
    WaitReason.INSUFFICIENT_VRAM,
    WaitReason.HELD_BY_OTHER_OWNER,
    WaitReason.DEVICE_BUSY_EXCLUSIVE,
})


class BrokerError(RuntimeError):
    pass


@dataclass
class _RequestRecord:
    request: ResourceRequest
    status: RequestStatus
    sequence: int
    completed: asyncio.Event
    # GPU を借りられないか、一度だけ試したか。RAM や小さい枠で受ける前に試す。
    lend_tried: bool = False


@dataclass(frozen=True)
class _Fit:
    device_id: str | None
    reason: WaitReason | None
    blocking: tuple[BlockingResource, ...] = ()
    # 実際に貸す枠。全常駐が入らなくても下限を満たせるなら、空きぶんを貸す。
    granted_bytes: int = 0


class ResourceBroker:
    def __init__(
        self,
        devices: DeviceCollection,
        providers: ProviderRegistry | None = None,
        *,
        lease_ttl_sec: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        telemetry: ResourceTelemetry | None = None,
    ):
        self.devices = devices
        self.providers = providers or ProviderRegistry()
        self.leases = LeaseTable(ttl_sec=lease_ttl_sec)
        self._clock = clock
        self.telemetry = telemetry or ResourceTelemetry()
        self._lock = asyncio.Lock()
        self._room_task: asyncio.Task[None] | None = None
        # device ごとの「返してほしい」と言った時刻。lease を持たずに場所を
        # 抱えている相手（生成後も model を載せたままの add-on）へも届ける。
        self._release_wanted: dict[str, float] = {}
        self._requests: dict[str, _RequestRecord] = {}
        self._sequence = 0
        self._revision = 0
        self._changed = asyncio.Condition()

    @property
    def revision(self) -> int:
        return self._revision

    async def submit(self, request: ResourceRequest) -> RequestStatus:
        now = self._clock()
        async with self._lock:
            self._sequence += 1
            request_id = str(uuid.uuid4())
            status = RequestStatus(
                request_id=request_id,
                state=RequestState.WAITING,
                owner=request.owner,
                job_id=request.job_id,
                reason=WaitReason.QUEUE_POSITION,
                queue_position=1,
                actions=["cancel", "lower_priority"],
                requested_at=now,
                deadline_at=now + request.max_wait_sec,
            )
            record = _RequestRecord(request, status, self._sequence, asyncio.Event())
            self._requests[request_id] = record
            if not self._physically_possible(request):
                self._finish_rejected(record, WaitReason.INSUFFICIENT_CAPACITY)
            else:
                await self._schedule_locked(now)
            room = self._room_task

        # queue は受付IDを先に返し、退去中も呼出側がpoll/cancelできるようにする。
        # max_wait_secまでHTTPを保持すると、clientのtimeoutでIDが未受信になる。
        # fail_fastだけは既存どおり退去結果を見てから判定する。待ちはlockの外。
        if (
            request.on_insufficient == "fail_fast"
            and room is not None
            and record.status.state == RequestState.WAITING
        ):
            await asyncio.wait({room}, timeout=request.max_wait_sec)

        async with self._lock:
            if request.on_insufficient == "fail_fast" and record.status.state == RequestState.WAITING:
                self._finish_rejected(record, record.status.reason or WaitReason.INSUFFICIENT_VRAM)
            if record.status.state == RequestState.WAITING:
                self.telemetry.record(
                    "request.waiting",
                    request_id=request_id,
                    reason=(record.status.reason or WaitReason.QUEUE_POSITION).value,
                )
            await self._bump()
            return self._copy_status(record.status)

    async def acquire(self, request: ResourceRequest) -> RequestStatus:
        status = await self.submit(request)
        if status.state != RequestState.WAITING:
            return status
        return await self.wait(status.request_id)

    async def wait(self, request_id: str) -> RequestStatus:
        async with self._lock:
            record = self._required_request(request_id)
            if record.status.state != RequestState.WAITING:
                return self._copy_status(record.status)
            event = record.completed
            timeout = max(0.0, record.status.deadline_at - self._clock())
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
        except TimeoutError:
            await self.expire_due()
        return await self.request_status(request_id)

    # 頼んでいる側が生きている限り、待っている要求を時計で切らない。
    #
    # 切っていたときに何が起きたか（実機、2026-09-08）: GPU を空けるのに LLM の
    # drain（上限 120 秒）が要るのに、要求の側が 300 秒で期限切れになり、
    # `resource_unavailable` として 21 件連続で落ちた。空くまで待てば通るもので、
    # 待てなかったのは時計のせいだけである。
    #
    # 打ち切る条件は「頼んだ側が応答しなくなったとき」にする。job が死ねば poll も
    # 止まり、そこから RECLAIM_GRACE_SEC で期限が来る。生きている限りは待つ——
    # 待ち時間の上限を決めるのは、資源を要る側とその job であって broker ではない。
    RECLAIM_GRACE_SEC = 60.0

    async def request_status(self, request_id: str) -> RequestStatus:
        async with self._lock:
            return self._copy_status(self._required_request(request_id).status)

    async def keep_waiting(self, request_id: str) -> RequestStatus:
        """頼んだ側がまだ待っていることを申告する。待っている限り期限を延ばす。

        `request_status` と分けてあるのは、状態を読むのが頼んだ側だけではない
        からである（画面も broker 自身も読む）。読まれたことではなく、要る側が
        まだ生きていることだけを期限の根拠にする。
        """
        async with self._lock:
            record = self._required_request(request_id)
            if record.status.state == RequestState.WAITING:
                # 縮めない。最初に約束した max_wait_sec より短くはしない。
                record.status.deadline_at = max(
                    record.status.deadline_at, self._clock() + self.RECLAIM_GRACE_SEC,
                )
            return self._copy_status(record.status)

    async def request_statuses(self) -> list[RequestStatus]:
        async with self._lock:
            return [self._copy_status(self._requests[key].status) for key in sorted(self._requests)]

    async def lease_statuses(self) -> list[LeaseStatus]:
        async with self._lock:
            return self.leases.all()

    async def lease_status(self, lease_id: str) -> LeaseStatus:
        async with self._lock:
            result = next((item for item in self.leases.all() if item.lease_id == lease_id), None)
            if result is None:
                raise BrokerError("leaseが見つかりません")
            return result

    async def cancel_request(self, request_id: str) -> RequestStatus:
        async with self._lock:
            record = self._required_request(request_id)
            if record.status.state == RequestState.WAITING:
                record.status.state = RequestState.CANCELED
                record.status.reason = None
                record.status.queue_position = None
                record.status.actions = []
                record.completed.set()
                self.telemetry.record("request.canceled", request_id=request_id)
                await self._schedule_locked(self._clock())
                await self._bump()
            return self._copy_status(record.status)

    async def activate(self, lease_id: str) -> LeaseStatus:
        async with self._lock:
            result = self.leases.activate(lease_id, self._clock())
            self.telemetry.record("lease.active", request_id=result.request_id, lease_id=lease_id, device_id=result.device_id)
            await self._bump()
            return result

    async def renew(self, lease_id: str) -> LeaseStatus:
        async with self._lock:
            result = self.leases.renew(lease_id, self._clock())
            self.telemetry.record("lease.renewed", request_id=result.request_id, lease_id=lease_id, device_id=result.device_id)
            await self._bump()
            return result

    async def release(self, lease_id: str) -> LeaseStatus:
        async with self._lock:
            result = self.leases.release(lease_id)
            self.telemetry.record("lease.released", request_id=result.request_id, lease_id=lease_id, device_id=result.device_id)
            await self._schedule_locked(self._clock())
            await self._bump()
            return result

    async def request_release(self, device_id: str, *, reason: str, keep: str | None = None) -> int:
        """その device を他が要ることを、lease を持っている側へ伝える。

        provider の step_aside と対になる。step_aside は「broker が持ち主でない
        常駐物を退かす」もので、こちらは「lease を持っている相手に、区切りで
        返してほしいと言う」もの。どちらも走っている処理は切らない。

        LLM は ensure_ready で必要になった時点で自分から載る。broker に許可を
        求めないので、add-on が仕事を終えた後も場所を抱えていると、そこへ
        重ねて載ることになる。抱えている側にそれを伝える手段が要る。

        `keep` は、頼む側が載せるモデルの residency_key。その席には頼まない。
        返り値は印を付けた lease の数。
        """
        async with self._lock:
            self._release_wanted[device_id] = self._clock()
            marked = self.leases.request_release(device_id, keep=keep)
            for lease in marked:
                self.telemetry.record(
                    "lease.release_requested",
                    request_id=lease.request_id,
                    lease_id=lease.lease_id,
                    device_id=device_id,
                    reason=reason,
                )
            if marked:
                await self._bump()
            return len(marked)

    def now(self) -> float:
        """broker が使っている時計。抱える側が同じ物差しで比べられるようにする。"""
        return self._clock()

    def release_wanted_at(self, device_id: str) -> float:
        """その device を最後に「返してほしい」と言った時刻。まだなら 0。

        lease を持たずに場所を抱えている相手にも届ける必要がある。生成を終えた
        add-on が、次の依頼に備えて model を載せたまま待つのは、載せ直しの
        10 数秒を省くためであって、場所を占め続けるためではない。抱えたままで
        よいかどうかは、他が要るかどうかで決まる。
        """
        return self._release_wanted.get(device_id, 0.0)

    async def cancel_owner(self, owner: str) -> dict[str, int]:
        async with self._lock:
            requests = 0
            for record in self._requests.values():
                if record.request.owner == owner and record.status.state == RequestState.WAITING:
                    record.status.state = RequestState.CANCELED
                    record.status.reason = None
                    record.status.queue_position = None
                    record.status.actions = []
                    record.completed.set()
                    self.telemetry.record("request.canceled", request_id=record.status.request_id)
                    requests += 1
            canceled_leases = self.leases.cancel_owner(owner)
            leases = len(canceled_leases)
            for lease in canceled_leases:
                self.telemetry.record("lease.canceled", request_id=lease.request_id, lease_id=lease.lease_id, device_id=lease.device_id)
            await self._schedule_locked(self._clock())
            if requests or leases:
                await self._bump()
            return {"requests": requests, "leases": leases}

    async def cancel_waiting_owner(self, owner: str) -> dict[str, int]:
        """Stop queued work without pretending an active worker released its device."""
        async with self._lock:
            requests = 0
            for record in self._requests.values():
                if record.request.owner == owner and record.status.state == RequestState.WAITING:
                    record.status.state = RequestState.CANCELED
                    record.status.reason = None
                    record.status.queue_position = None
                    record.status.actions = []
                    record.completed.set()
                    self.telemetry.record("request.canceled", request_id=record.status.request_id)
                    requests += 1
            if requests:
                await self._schedule_locked(self._clock())
                await self._bump()
            return {"requests": requests, "leases": 0}

    async def expire_due(self) -> dict[str, int]:
        now = self._clock()
        async with self._lock:
            requests = 0
            for record in self._requests.values():
                if record.status.state == RequestState.WAITING and record.status.deadline_at <= now:
                    record.status.state = RequestState.EXPIRED
                    record.status.reason = None
                    record.status.queue_position = None
                    record.status.actions = []
                    record.completed.set()
                    self.telemetry.record("request.expired", request_id=record.status.request_id)
                    requests += 1
            expired_leases = self.leases.expire_due(now)
            leases = len(expired_leases)
            for lease in expired_leases:
                self.telemetry.record("lease.expired", request_id=lease.request_id, lease_id=lease.lease_id, device_id=lease.device_id)
            if requests or leases:
                await self._schedule_locked(now)
                await self._bump()
            return {"requests": requests, "leases": leases}

    async def owner_active(self, prefix: str, device_id: str) -> bool:
        """その device を、owner が prefix で始まる誰かが使っているか待っているか。"""
        async with self._lock:
            if any(item.owner.startswith(prefix) and item.device_id == device_id
                   for item in self.leases.current()):
                return True
            return any(record.status.state == RequestState.WAITING
                       and record.request.owner.startswith(prefix)
                       for record in self._requests.values())

    async def snapshot(self) -> dict:
        async with self._lock:
            # provider の reservations は LLM の一覧（ディスク・subprocess）を読む。loop の外で
            provider_values = await asyncio.to_thread(self.providers.reservations)
            fixed = self._reservation_totals(provider_values)
            return {
                "revision": self._revision,
                # granted_at / expires_at は monotonic。壁時計と引き算されると
                # 56 年経過のような値になる（実際に表示された）。どの時計かを
                # 呼び出し側に推測させず、同じ時計の現在値を一緒に返す。
                "now": self._clock(),
                "devices": [item.model_dump(mode="json") for item in self.devices.snapshots(
                    fixed_reservations=fixed,
                    lease_reservations=self.leases.reservations(),
                )],
                "requests": [self._copy_status(item.status).model_dump(mode="json") for item in self._requests.values()],
                "leases": [item.model_dump(mode="json") for item in self.leases.all()],
                "telemetry": self.telemetry.snapshot(),
            }

    async def wait_for_revision(self, previous: int, timeout: float = 30.0) -> int:
        async with self._changed:
            if self._revision == previous:
                try:
                    await asyncio.wait_for(self._changed.wait(), timeout=max(0.0, min(timeout, 60.0)))
                except TimeoutError:
                    pass
            return self._revision

    async def reaper_loop(self) -> None:
        while True:
            await asyncio.sleep(1)
            await self.expire_due()
            await self.reschedule()

    async def reschedule(self) -> None:
        async with self._lock:
            before = len(self.leases.current())
            await self._schedule_locked(self._clock())
            if len(self.leases.current()) != before:
                await self._bump()

    async def reset(self) -> None:
        async with self._lock:
            for record in self._requests.values():
                record.completed.set()
            self._requests.clear()
            self.leases.reset()
            self.telemetry.reset()
            self._sequence = 0
            await self._bump()

    async def _schedule_locked(self, now: float) -> None:
        while True:
            waiting = [record for record in self._requests.values() if record.status.state == RequestState.WAITING]
            if not waiting:
                return
            provider_values = self.providers.reservations()
            resident = {
                key for item in provider_values for key in [item.residency_key] if key is not None
            } | {
                key for item in self.leases.current() for key in [item.residency_key] if key is not None
            }
            ordered = order_candidates(
                [Candidate(
                    record.status.request_id,
                    record.request.owner,
                    record.request.priority,
                    record.request.workload_class,
                    record.status.requested_at,
                    record.sequence,
                    record.request.residency_key,
                ) for record in waiting],
                now=now,
                owner_grants=self.leases.owner_grants(),
                resident_keys=resident,
            )
            granted = False
            for position, candidate in enumerate(ordered, start=1):
                record = self._requests[candidate.request_id]
                fit = await self._fit(record.request, provider_values)
                if fit.device_id is None and fit.reason in _NO_ROOM:
                    # どこにも置けない。使っていない provider が居るなら退いて
                    # もらう。使用中なら断られ、この要求は待ち続ける。実行中の
                    # 処理を切らないのは provider 側の責任である。
                    #
                    # 頼むのは lock の外で行う。ここで待つと、退く側が抱えている
                    # 推論の後始末（lease の更新と解放）も同じ lock を要るため
                    # 進めなくなり、drain が終わらないまま期限切れになる。実際
                    # broker ごと固まり、/resources すら返らなくなった。
                    self._want_room(record.request, record.status.request_id)
                if fit.device_id is not None and self._try_lending_first(record, fit):
                    record.status.reason = WaitReason.PROVIDER_DRAINING
                    record.status.queue_position = position
                    record.status.actions = ["cancel"]
                    continue
                if fit.device_id is not None:
                    lease = self.leases.grant(
                        candidate.request_id,
                        record.request,
                        fit.device_id,
                        now,
                        reserved_bytes=fit.granted_bytes or self._required_bytes(
                            record.request, fit.device_id
                        ),
                    )
                    record.status.state = RequestState.GRANTED
                    record.status.device_id = fit.device_id
                    record.status.lease_id = lease.lease_id
                    record.status.granted_bytes = lease.reserved_bytes
                    record.status.reason = None
                    record.status.queue_position = None
                    record.status.blocking = []
                    record.status.actions = []
                    record.completed.set()
                    self.telemetry.record(
                        "lease.granted",
                        request_id=candidate.request_id,
                        lease_id=lease.lease_id,
                        device_id=fit.device_id,
                    )
                    granted = True
                    break
                record.status.reason = fit.reason or WaitReason.QUEUE_POSITION
                record.status.queue_position = position
                record.status.blocking = list(fit.blocking)
                record.status.actions = ["cancel", "lower_priority"]
            if not granted:
                return

    async def _fit(self, request: ResourceRequest, provider_values: list[ProviderReservation]) -> _Fit:
        current_leases = self.leases.current()
        fixed = self._reservation_totals(provider_values)
        snapshots = {item.id: item for item in self.devices.snapshots(
            fixed_reservations=fixed,
            lease_reservations=self.leases.reservations(),
        )}
        candidates: list[tuple[int, int, int, str]] = []
        last_reason = WaitReason.INSUFFICIENT_VRAM
        last_blocking: tuple[BlockingResource, ...] = ()
        for device in self._eligible_devices(request):
            snapshot = snapshots[device.id]
            if request.residency_key and self.telemetry.oom_retry_after(
                request.residency_key, device.id
            ) > 0:
                last_reason = WaitReason.DEPENDENCY_PENDING
                continue
            leases = [item for item in current_leases if item.device_id == device.id]
            providers = [item for item in provider_values if item.device_id == device.id and item.reserved_bytes > 0]
            existing_exclusive = any(item.compute_mode in {ComputeMode.EXCLUSIVE_REQUIRED, ComputeMode.EXCLUSIVE_PREFERRED} for item in leases)
            occupied = bool(leases or providers)
            # preferred は required ではない。
            #
            # ここは両方を同じに扱っていたので、「占有できるなら占有したいが、
            # 無理なら小さい枠でも動ける」と申告した要求が、device に誰か居る
            # だけで下限の判定に進めなかった。minimum_bytes は exclusive-preferred
            # からは到達できない死んだ枝になっていた。
            #
            # 実測 2026-09-15: LLM が 22.9GiB を持った状態で音楽生成を頼むと、
            # device_busy_exclusive のまま 5 分 35 秒待ち、LLM が退いてから
            # ようやく動き出した。空きは 9.9GiB あり、この要求は 8.47GiB で
            # 動ける（int8 + offload）と申告していた。待つ必要は無かった。
            #
            # 下限を言っていない exclusive-preferred は、これまでどおり占有しか
            # 受けない——小さい枠で動けるとは言っていないので、同居させると
            # その要求が OOM で落ちる。
            shareable = (
                request.compute_mode is ComputeMode.EXCLUSIVE_PREFERRED
                and request.vram.minimum_bytes is not None
            )
            blocked_by_exclusive = existing_exclusive or (
                request.compute_mode is ComputeMode.EXCLUSIVE_REQUIRED and occupied
            ) or (
                request.compute_mode is ComputeMode.EXCLUSIVE_PREFERRED
                and occupied
                and not shareable
            )
            if blocked_by_exclusive:
                last_reason = WaitReason.DEVICE_BUSY_EXCLUSIVE
                last_blocking = self._blocking(leases, providers)
                continue
            wanted = self._required_bytes(request, device.id)
            # 全部載らなくても、下限を満たせるなら空きぶんを貸す。利用者は枠の中で
            # 動く形（重みをRAMに置き、実行するモジュールだけをVRAMへ送る）へ
            # 切り替える。枠を割れば利用者の process だけが OOM で落ちる。
            floor = self._floor_bytes(request, device.id)
            budget = min(wanted, snapshot.admitted_free_bytes)
            if budget < floor:
                last_blocking = self._blocking(leases, providers)
                last_reason = WaitReason.HELD_BY_OTHER_OWNER if providers else WaitReason.INSUFFICIENT_VRAM
                continue
            probe = await self.providers.check(request, device.id)
            if not probe.accepting:
                last_reason = probe.reason or WaitReason.DEPENDENCY_PENDING
                continue
            # preferred_devices は順序を持つ。["gpu0", "host"] は「空いていればVRAM、
            # 無ければRAM」を表す。順序を無視して空き容量で選ぶと、RAMの方が空きが
            # 大きいだけでVRAMが空いていてもRAMへ流れてしまう。
            try:
                rank = request.preferred_devices.index(device.id)
            except ValueError:
                rank = len(request.preferred_devices)
            resident = 1 if request.residency_key and request.residency_key in device.resident_keys else 0
            candidates.append((rank, resident, snapshot.admitted_free_bytes, device.id, budget))
        if not candidates:
            return _Fit(None, last_reason, last_blocking)
        candidates.sort(key=lambda item: (item[0], -item[1], -item[2], item[3]))
        best = candidates[0]
        return _Fit(best[3], None, granted_bytes=best[4])

    def _try_lending_first(self, record: _RequestRecord, fit: _Fit) -> bool:
        """RAM や小さい枠で受ける前に、GPU を丸ごと借りられないか一度だけ試す。

        置き場所が「どこにも無い」ときしか退去を頼んでいなかったので、RAM を挙げた
        Add-on は LLM が暇でも RAM へ流れていた。実測 2026-11-15: Strata 常駐中の
        画像生成が cpu_offload で 235 秒（GPU なら約 3 秒）。貸すかどうかは provider
        が利用者の方針（Models の「Add-on への GPU の譲り方」）で決める。
        """
        if record.lend_tried:
            return False
        gpus = [item for item in self._eligible_devices(record.request) if item.kind == "gpu"]
        if not gpus:
            return False
        gpu = gpus[0]
        short = fit.device_id != gpu.id or fit.granted_bytes < self._required_bytes(record.request, gpu.id)
        if not short or not self.providers.would_lend(gpu.id, record.request):
            return False
        if not self._want_room(record.request, record.status.request_id):
            return False
        record.lend_tried = True
        return True

    def _want_room(self, request: ResourceRequest, request_id: str) -> bool:
        """退去要求を lock の外で走らせる。同時に何本も走らせない。走らせたら True。"""
        task = self._room_task
        if task is not None and not task.done():
            return False
        self._room_task = asyncio.create_task(self._make_room(request, request_id))
        return True

    async def _make_room(self, request: ResourceRequest, request_id: str) -> None:
        """置き場所が無い要求のために、使っていない provider へ退去を頼む。

        1 度で通らなくても、この要求は待ち続ける。頼み直す引き金は device の
        再走査（2 秒ごと）が引く `_schedule_locked` で、そこから改めてここへ
        来る。断られる理由のほとんどは「いま使用中」であり、待てば変わる。
        """
        try:
            made = await self._ask_for_room(request)
        except Exception:  # noqa: BLE001 - 退去の失敗で admission を止めない
            logger.exception("step aside failed for %s", request.job_id)
            made = False
        record = self._requests.get(request_id)
        # 貸してもらえなかった要求は、待たせずに RAM / 小さい枠で受ける。
        if not made and not (record is not None and record.lend_tried):
            return
        async with self._lock:
            await self._schedule_locked(self._clock())

    async def _ask_for_room(self, request: ResourceRequest) -> bool:
        """置き場所が無い要求のために、使っていない provider へ退去を頼む。

        頼むのは gpu0 に予約を持つ provider だけで、判断は provider が下す。
        broker は「他に置けない」ことだけを知っていて、誰が使用中かは知らない。
        """
        for device in self._eligible_devices(request):
            if device.kind != "gpu":
                continue
            needed = self._floor_bytes(request, device.id)
            released, reason, freed = await self.providers.step_aside(device.id, needed, request=request)
            self.telemetry.record(
                "provider.step_aside",
                device_id=device.id,
                reason=f"{reason} freed={freed}",
            )
            if released:
                return True
        return False

    def _eligible_devices(self, request: ResourceRequest) -> list[ResourceDevice]:
        values = [item for item in self.devices.list() if item.compatible]
        if request.device != "auto":
            return [item for item in values if item.id == request.device]
        forbidden = set(request.forbidden_devices)
        wanted = set(request.preferred_devices)
        # GPU以外の配置（host = システムRAM）は opt-in。CPUオフロードに対応した
        # 利用者が preferred_devices へ挙げたときだけ候補にする。知らない利用者へ
        # 黙って割り当てると、GPUを使うつもりのまま二重にVRAMを取りにいく。
        return [item for item in values
                if item.id not in forbidden and (item.kind == "gpu" or item.id in wanted)]

    def _physically_possible(self, request: ResourceRequest) -> bool:
        """そもそも置ける見込みがあるか。無いなら待たせずに断る。

        退ける provider の予約は動かせない量として数えない。使っていない LLM は
        退けるようになったので（step_aside）、ここで数えると「退けば入ったのに
        断られる」ことになる。実際に退くかは provider が決める。
        """
        immovable: dict[str, int] = {}
        for item in self.providers.immovable_reservations():
            immovable[item.device_id] = immovable.get(item.device_id, 0) + item.reserved_bytes
        return any(
            self._floor_bytes(request, item.id)
            <= max(0, item.total_bytes - immovable.get(item.id, 0))
            for item in self._eligible_devices(request)
        )

    def _oom_floor(self, request: ResourceRequest, device_id: str) -> int:
        """OOM から学んだ下限。機器の総量を超える値は使わない（総量を超えては永久に置けない。
        取り合いで落ちたときの値を学んだもので、重みが載るなら一度は載せてみる既定の道へ戻す）。"""
        if not request.residency_key:
            return 0
        recommendation = self.telemetry.oom_recommendation(request.residency_key, device_id)
        if recommendation <= 0:
            return 0
        total = next((item.total_bytes for item in self.devices.list() if item.id == device_id), 0)
        if total and recommendation > total:
            return 0
        return recommendation

    def _required_bytes(self, request: ResourceRequest, device_id: str) -> int:
        recommendation = self._oom_floor(request, device_id)
        # 同じモデルでも置き場所で必要量が違う。vram の見積りは device_map で
        # 段階的に載せるときのGPU側ピークで、RAM配置の実態とは別物である。
        # 実測: FLUX.2 Klein 4B は VRAM 31.1GB の申告に対しCPU実行のRSSが16.3GB。
        # VRAMの数字をRAMに当てると、30GBの機械では host が永久に grant されない。
        if device_id == HOST_DEVICE_ID and request.host_bytes is not None:
            return max(request.host_bytes, recommendation)
        return max(request.vram.required_bytes, recommendation)

    def _floor_bytes(self, request: ResourceRequest, device_id: str) -> int:
        """この device で受理してよい最小の枠。

        host（システムRAM）は分割して載せる先ではない。RAM 側は全部を置く前提
        なので、下限は required と同じにする。
        """
        if device_id == HOST_DEVICE_ID:
            return self._required_bytes(request, device_id)
        return max(request.vram.floor_bytes, self._oom_floor(request, device_id))

    @staticmethod
    def _reservation_totals(values: list[ProviderReservation]) -> dict[str, int]:
        result: dict[str, int] = {}
        for item in values:
            result[item.device_id] = result.get(item.device_id, 0) + item.reserved_bytes
        return result

    @staticmethod
    def _blocking(leases: list[LeaseStatus], providers: list[ProviderReservation]) -> tuple[BlockingResource, ...]:
        values = [BlockingResource(owner=item.owner, bytes=item.reserved_bytes) for item in leases]
        values.extend(BlockingResource(
            owner=item.owner,
            bytes=item.reserved_bytes,
        ) for item in providers)
        return tuple(values)

    def _finish_rejected(self, record: _RequestRecord, reason: WaitReason) -> None:
        record.status.state = RequestState.REJECTED
        record.status.reason = reason
        record.status.queue_position = None
        record.status.actions = []
        record.completed.set()
        self.telemetry.record("request.rejected", request_id=record.status.request_id, reason=reason.value)

    def _required_request(self, request_id: str) -> _RequestRecord:
        try:
            return self._requests[request_id]
        except KeyError as exc:
            raise BrokerError("resource requestが見つかりません") from exc

    @staticmethod
    def _copy_status(value: RequestStatus) -> RequestStatus:
        return RequestStatus.model_validate(value.model_dump())

    async def _bump(self) -> None:
        self._revision += 1
        async with self._changed:
            self._changed.notify_all()


def empty_broker() -> ResourceBroker:
    return ResourceBroker(DeviceCollection())


broker = ResourceBroker(
    DeviceCollection(),
    telemetry=ResourceTelemetry(profile_path=data_dir() / "resource-load-profiles.json"),
)


__all__ = ["BrokerError", "LeaseError", "ResourceBroker", "broker"]
