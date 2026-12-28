"""ローカル LLM の「受け入れ」の入れ物（P4。設計 docs/design-llm-route-optimization.md 段 4）。

gateway_chat が持っていた「載せ替えの調停（swap_scheduler）→ 起動の直列（_model_startup）→ GPU の借り受け
（_acquire_gateway_lease。実行中の数・貸し出し中の待ちを含む）→ 起動の確認（ensure_ready）」を 1 つにまとめた。
中身は gateway_chat から移しただけ（部品は gateway.py に残し、ここから呼ぶ。試験が gateway の部品を差し替えても効く）。

使う側は 3 つ:
  ① ゲートウェイ（gateway._gateway_chat）— 振る舞いは移す前と同じ
  ② Add-on 用 AI ゲートウェイ（addon_runtime/ai.py。設定 internal_admission が入のときだけ）
  ③ 内部の直結（runtime_provider の complete・stream_chat・post_json の chat。HTTP は通さず、入れ物だけ共有する）

内部の直結と Add-on は、設定 RuntimePolicy.internal_admission が切（既定）のあいだは何も変えない。切のときも
「入だったら待った・断ったか」を llm.admit.shadow.* に数える（影。待ちは実際には起こさない）。
入のときは、内部の要求も実行中の数に入り、載せ替えの順番に並び、貸し出し中・専有中・載せ替え中は上限時間まで待つ
（上限を超えたら RuntimeProviderError で断る。呼び出し元の取り消しには応じる）。
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlsplit

from fastapi import HTTPException

from app.models_mgmt import llm_trace, vram_gate

logger = logging.getLogger("control_deck.llm_admission")


class Admission:
    """受け入れ済みの 1 要求。使い終わったら release() を必ず呼ぶ（何度呼んでもよい）。"""

    __slots__ = ("adapter", "lease_id", "renew", "ticket", "swapped")

    def __init__(self, adapter, lease_id: str, renew: asyncio.Task, ticket, swapped: bool) -> None:
        self.adapter, self.lease_id, self.renew, self.ticket, self.swapped = adapter, lease_id, renew, ticket, swapped

    async def release(self) -> None:
        # lease を返してから調停役へ返す（返す前に載せ替えが始まると、使用中の数が残って解放が見送られる）。
        from app.models_mgmt import gateway

        try:
            await gateway._release_gateway_lease(self.adapter, self.lease_id, self.renew)
        finally:
            self.ticket.release()


async def admit(
    alias: str, request: Any, *, loaded: bool = True, ready_timeout: int = 420,
    wait_limit: float | None = None, ready_error: Callable[[], BaseException] | None = None,
) -> Admission:
    """調停 → 起動の直列 → 借り受け → 起動の確認。戻ったら admission.release() を必ず呼ぶ。

    request は is_disconnected() を持つもの（切断で待ちを抜ける）。wait_limit（秒）は調停の順番待ちと借り受けの待ち
    （貸し出し中・専有中を含む）の合計の上限で、超えると TimeoutError。起動の確認（モデルを載せる時間）には掛けない。
    None（ゲートウェイ）は今までどおり上限なし。ready_error は起動できなかったときの例外の作り方（既定は 503）。"""
    from app.models_mgmt import gateway, local_llm, swap_scheduler

    deadline = None if wait_limit is None else time.monotonic() + wait_limit

    def remaining() -> float | None:
        return None if deadline is None else max(0.0, deadline - time.monotonic())

    # 載せ替えは調停役が決める。載っているモデルなら待たずに、別のモデルが載っていれば実行中が終わるまで
    # 待たされる（503 にはしない）。以降の _model_startup・lease・ensure_ready は載ったモデルへの通常の経路。
    with llm_trace.stage("swap"):
        ticket = await asyncio.wait_for(swap_scheduler.acquire(alias, request=request), timeout=remaining())
    swapped = not loaded
    try:
        async with gateway._model_startup(alias, request):
            adapter, lease_id, renew = await asyncio.wait_for(
                gateway._acquire_gateway_lease(alias, request), timeout=remaining())
            try:
                # Same-model callers remeasure only after this startup completes.
                with llm_trace.stage("ready"):
                    ready = await gateway._wait_for_client(
                        asyncio.create_task(local_llm.ensure_ready(alias, timeout_seconds=ready_timeout)), request
                    )
                if not ready:
                    logger.warning("モデルの起動に失敗したため 503 を返します: model=%s", alias)
                    raise (ready_error() if ready_error is not None else HTTPException(
                        status_code=503,
                        detail=vram_gate.why(alias, f"モデル {alias} の起動に失敗しました"),
                        headers={"Retry-After": "5"},
                    ))
            except (Exception, asyncio.CancelledError):
                await gateway._release_gateway_lease(adapter, lease_id, renew)
                raise
    except BaseException:
        ticket.release()
        raise
    return Admission(adapter, lease_id, renew, ticket, swapped)


@asynccontextmanager
async def admitted(alias: str, request: Any, **kwargs) -> AsyncIterator[Admission]:
    """`async with admitted(alias, request) as admission:` の形（Add-on・内部の直結が使う）。"""
    admission = await admit(alias, request, **kwargs)
    try:
        yield admission
    finally:
        await admission.release()


# ---------------------------------------------------------------- 内部の直結・Add-on の入口
def _policy():
    from app.models_mgmt.runtime_policy import get_policy

    return get_policy()


def enabled() -> bool:
    try:
        return bool(_policy().internal_admission)
    except Exception:  # noqa: BLE001 - 設定が読めなければ今までどおり（入れ物を通さない）
        return False


def _target(base_url: str) -> tuple[str, bool] | None:
    """(alias, 載っているか)。この PC の管理下の LLM のインスタンスでなければ None（外部・ゲートウェイ宛・補助・CPU の一時ポート）。"""
    from app.models_mgmt import gateway, local_llm

    parts = urlsplit(base_url)
    if (parts.hostname or "") not in ("127.0.0.1", "localhost", "::1") or not parts.port:
        return None
    if gateway.is_gateway_url(base_url):
        return None
    item = local_llm.instance_for_port(parts.port)
    if item is None or str(item.get("role") or "llm") != "llm":
        return None
    return str(item["alias"]), bool(item.get("loaded"))


def shadow(alias: str) -> dict[str, bool]:
    """切のとき「入なら待った・断ったか」を数える（記録だけ。待たない）。見るのは調停役と貸し出しの状態だけで、軽い。

    lending: Add-on へ貸し出し中・専有中（入なら貸出が返るまで待つ）／hold: 解放・退避の最中（入なら待つ）／
    swap: 別モデルの載せ替え中、または自分の枠が無い（入なら順番を待つ）。"""
    from app.models_mgmt import swap_scheduler
    from app.models_mgmt.resource_provider import provider

    seen: dict[str, bool] = {}
    try:
        adapter = provider()
        seen["lending"] = bool(adapter.lending())
        seen["hold"] = bool(adapter._hold_new or adapter._stopping)
        scheduler = swap_scheduler.get_scheduler()
        swapping = scheduler._swapping
        seen["swap"] = bool(swapping)
        # 入なら実行中の数に入るはずだった要求のうち、降ろされる側の載せ替えが走っている（実行中を切るおそれ）
        seen["cut_risk"] = bool(swapping and swapping != alias)
        llm_trace.count_admit_shadow(seen)
    except Exception:  # noqa: BLE001 - 影の記録の不調で LLM の要求を止めない
        logger.debug("受け入れの影の記録に失敗", exc_info=True)
    return seen


@asynccontextmanager
async def internal(base_url: str, *, pre_admitted: bool = False) -> AsyncIterator[None]:
    """内部の直結（runtime_provider）の 1 回の生成を受け入れる。HTTP は通さない。

    pre_admitted: 呼び出し側（Add-on 用 AI ゲートウェイなど）が自分で受け入れ済みなら True（二重に数えない）。
    切（既定）: 待たせない。使用中の数と、影として待ちの見込みを数えるだけ。入: 調停・借り受け・起動の確認を通す。"""
    from app.models_mgmt import swap_scheduler
    from app.models_mgmt.gateway import _Detached
    from app.models_mgmt.runtime_provider import RuntimeProviderError

    policy = _policy()
    if pre_admitted and policy.internal_admission:
        yield
        return
    target = await asyncio.to_thread(_target, base_url)
    if target is None:
        yield
        return
    alias, loaded = target
    if not policy.internal_admission:
        if not pre_admitted:
            shadow(alias)
        with swap_scheduler.direct(alias):          # 並ばせないが、使用中には数える（「自動」がほかの機械へ回す判断に使う）
            yield
        return
    started = time.monotonic()
    try:
        admission = await admit(
            alias, _Detached(), loaded=loaded, wait_limit=float(policy.internal_admission_max_wait_sec),
            ready_error=lambda: RuntimeProviderError(vram_gate.why(alias, f"モデル {alias} の起動に失敗しました")))
    except TimeoutError:
        llm_trace.count_admit("refused")
        raise RuntimeProviderError(
            f"モデル {alias} は載せ替えか Add-on への GPU の貸し出しの最中で、{policy.internal_admission_max_wait_sec} 秒待っても"
            "使えませんでした。しばらくしてからやり直してください") from None
    except HTTPException as exc:
        llm_trace.count_admit("refused")
        raise RuntimeProviderError(str(exc.detail)) from exc
    waited = (time.monotonic() - started) * 1000
    llm_trace.count_admit("admitted", waited_ms=waited)
    try:
        yield
    finally:
        await admission.release()
