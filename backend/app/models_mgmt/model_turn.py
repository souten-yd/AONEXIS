"""同じメモリを分け合う機械（Mac）で、大きなモデルの起動を 1 つずつ行う決まり。ここだけに置く。

GPU 専用のメモリを持つ機械（Linux の PC）では何もしない（broker と swap_scheduler が今までどおり決める）。
分け合う機械では、Splash と Strata・MLX・llama.cpp が同じ RAM に載る。起動の口がランタイムごとに
分かれていると、起動の途中・答えの途中の相手を見落として両方載せたり、途中で止めたりする。そこで

  起動してよいか  `turn()`      順番は 1 つ。ほかの起動が終わるまで待つ（上限つき。過ぎたら理由を付けて断る）
  誰を降ろすか    `make_room()` と large_model_lifecycle.release_for（順番の中でだけ動く）
  答え中か        `make_room()` 答え終わるまで待つ。状態が読めない Splash は止めずに断る。自分の要求は数えない
  失敗したら      `starting()`・`give_back()`  載せ替えで止めた物（Splash と、既定のランタイムのモデル）を戻す。
                  しばらくは、同じモデルの要求のためにほかを降ろさない（`refuse_after_failure()`）

順番を待つ間に、頼まれたモデルをほかの要求が載せ終えていることがある。降ろす前に見直すのは、頼まれたモデルを知っている
呼び手（`loaded_meanwhile()`。large_model_lifecycle._clear_for と provider_adapters._load）。

使い方: 要求による起動（各ランタイムの ensure_ready）と画面の操作（provider_adapters.load_model）を `starting()` で包む。
container_runtime.ensure_ready を通るランタイム（MLX・Splash など）は、何も足さなくてよい。
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from app.platforms import host

logger = logging.getLogger("control_deck.model_turn")

START_WAIT_SECONDS = 300.0        # ほかのモデルの起動が終わるのを待つ上限
ANSWER_WAIT_SECONDS = 60.0        # 答えの途中が終わるのを待つ上限（large_model_lifecycle._wait_idle_requests と同じ）
UNREADABLE_WAIT_SECONDS = 10.0    # Splash の状態が読めないとき、読み直す上限
MIN_STAY_SECONDS = 60.0           # 行き来が続いているとき、載り終わってから次に載せ替えるまでの最短
FREQUENT_SECONDS = 600.0          # この間に要求による載せ替えが 2 回あり、3 回目が来たら「行き来が続いている」とみなす
FAILURE_SECONDS = 300.0           # 起動に失敗したモデルのために、ほかのモデルを降ろさない時間（要求のたびに 15 GB を読み直さない）
POLL_SECONDS = 0.5
OTHERS_ANSWERING = "ほかのモデルが答えている途中です。終わってからやり直してください"


class TurnRefused(RuntimeError):
    """待っても順番・空きが取れない。文は利用者にそのまま見せる。"""


@dataclass
class Turn:
    on_demand: bool
    ready: bool = False           # 起動できたら、使う側が True にする
    open: bool = False            # 順番の中か（中で作ったタスクは文脈の写しを持ち続けるので、終わった印を物の側に持つ）
    busy: str = ""                # 長くかかる仕事（モデルの取得）の途中なら、その説明。待つ側は待たずに、この文で断る


@dataclass(eq=False)
class _Displaced:
    """載せ替えで止めたモデル。止めた流れと同じ物かを見分けるため、名前でなく物で持つ。"""
    runtime: str
    alias: str


_current: ContextVar[Turn | None] = ContextVar("model_turn", default=None)
_took: ContextVar[_Displaced | None] = ContextVar("model_turn_took", default=None)      # この流れが止めたモデル
_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()
_inside = 0                       # 順番の中・順番待ちの流れが持つ要求の数（答えの途中ではないので数えない）
_holder: Turn | None = None       # いま順番を持っている起動
_displaced: _Displaced | None = None      # 載せ替えで止めて、まだ戻しても載せ替え終えてもいないモデル
_settled_at = 0.0                 # 最後に載せ替えが終わった時刻
_ready_at = 0.0                   # 最後にモデルが載った時刻（載せ替えを伴わない llama.cpp も含む）
_swaps: deque[float] = deque(maxlen=2)    # 要求による載せ替え（Splash とほかの間）の、最近 2 回の時刻
_tasks: set[asyncio.Task] = set()
_failures: dict[str, tuple[float, str]] = {}      # 起動に失敗したモデル → (時刻, 理由)


def reset() -> None:
    """覚えていることを捨てる（試験用）。"""
    global _inside, _holder, _displaced, _settled_at, _ready_at
    _inside, _holder, _displaced, _settled_at, _ready_at = 0, None, None, 0.0, 0.0
    _swaps.clear()
    _failures.clear()


def note_failure(alias: str, reason: str) -> None:
    """分け合う機械で、起動に失敗した理由を残す（画面・会話の文に出る）。しばらく refuse_after_failure が断る。"""
    from app.models_mgmt import vram_gate

    if not host.unified_memory:
        return
    _failures[alias] = (time.monotonic(), reason or "個別設定の「ログ」を見てください")
    if reason and vram_gate.why(alias, "") != reason:
        vram_gate.record_problem(alias, reason)


def forget_failure(alias: str) -> None:
    _failures.pop(alias, None)


async def refuse_after_failure(alias: str) -> None:
    """要求による起動の前（順番の中）に呼ぶ。さっき起動に失敗したモデルのために、載っているほかのモデルを降ろさない。
    何も載っていなければ通す。画面の「ロード」と、設定を直した後は断らない。"""
    from app.models_mgmt import local_llm

    at, reason = _failures.get(alias, (0.0, ""))
    if not reason or time.monotonic() - at >= FAILURE_SECONDS:
        return
    local_llm.invalidate_instances()
    if any(item.get("loaded") and item.get("alias") != alias for item in await asyncio.to_thread(lambda: local_llm.list_instances(role="llm"))):
        raise TurnRefused(f"さっき起動に失敗したので、いま動いているモデルを止めませんでした。Models の「ロード」でやり直すか、5 分ほど待ってください。理由: {reason}")


def coming_up(seconds: float) -> str:
    """モデルの起動の途中（"starting"）か、載ってから seconds 秒たっていない（"just_loaded"）か。どちらでもなければ空。

    起動の途中は、待っている要求が「答えの途中」に数えられない。メモリの圧迫で、使っていないモデルと見て降ろさないため。"""
    if _holder is not None:
        return "starting"
    return "just_loaded" if _ready_at and time.monotonic() - _ready_at < seconds else ""


def _held() -> Turn | None:
    mine = _current.get()
    return mine if mine is not None and mine.open else None


def _answering() -> bool:
    """この機械のモデルが答えている途中か。自分の要求と、起動の順番を待つ要求は数えない。"""
    from app.models_mgmt import live_stats
    from app.models_mgmt.resource_provider import provider

    return provider()._active_requests > _inside or live_stats.local_active() > 0  # noqa: SLF001 - 後ろは内部の直結の分


async def _take(lock: asyncio.Lock) -> None:
    """順番を取る。前の起動が取得の途中と分かったら、待たずに断る。"""
    deadline = time.monotonic() + START_WAIT_SECONDS
    taking = asyncio.create_task(lock.acquire())
    try:
        while not taking.done():
            if _holder is not None and _holder.busy:
                raise TurnRefused(_holder.busy)
            if time.monotonic() >= deadline:
                raise TurnRefused("別のモデルの起動が続いています。終わってからやり直してください")
            await asyncio.wait({taking}, timeout=POLL_SECONDS)
    except BaseException:
        if not taking.cancel():           # 取れた直後に去る
            lock.release()
        raise


@asynccontextmanager
async def turn(runtime: str, *, keep: str = "", on_demand: bool = True) -> AsyncIterator[Turn]:
    """起動・載せ替えの順番。同じ流れの中で重ねて呼んでもよい。"""
    global _inside, _holder
    held = _held()
    if held is not None or not host.unified_memory:
        yield held or Turn(on_demand)
        return
    from app.models_mgmt.resource_provider import own_requests

    lock = _locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())
    own = own_requests()
    _inside += own
    try:
        await _take(lock)
        mine = _holder = Turn(on_demand, open=True)
        token = _current.set(mine)
        try:
            await _wait_other_starts(runtime, keep)
            yield mine
        finally:
            mine.open, _holder = False, None
            _current.reset(token)
            lock.release()
    finally:
        _inside -= own


@asynccontextmanager
async def starting(runtime: str, *, keep: str = "", on_demand: bool = True) -> AsyncIterator[Turn]:
    """1 つのモデルの起動を包む。使う側は、起動できたら `turn.ready = True` にする。できなければ、止めたモデルを戻す。"""
    global _displaced, _settled_at, _ready_at
    from app.models_mgmt import large_model_lifecycle

    nested = _held() is not None or not host.unified_memory
    mine, cancelled = Turn(on_demand), False
    try:
        async with turn(runtime, keep=keep, on_demand=on_demand) as mine:
            if runtime == "llama.cpp" and host.unified_memory:
                # 小さなモデルは並べて載るので、空きが足りないときだけ降ろす（ほかは起動の側が release_for を呼ぶ）
                await large_model_lifecycle.prepare_switch(keep)
            yield mine
            if mine.ready and not nested:
                _ready_at = time.monotonic()
                if runtime != "llama.cpp" or _displaced:
                    _settled_at = time.monotonic()
                _displaced = None
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        if not mine.ready and not nested:
            task = give_back()
            if task is not None and not cancelled:
                await asyncio.wait({task}, timeout=5)       # 起動の合図まで。載り終わるのは待たせない


def give_back(*, only_mine: bool = False) -> asyncio.Task | None:
    """載せ替えの相手が載らなかったとき、止めたモデルを戻す（ほかの大きなモデルが載っていれば戻さない）。

    only_mine: この流れが止めた物だけ。要求の後始末から呼ぶとき（別の要求が、止めてから起動するまでの間かもしれない）。"""
    if _displaced is None or (only_mine and _took.get() is not _displaced):
        return None
    task = asyncio.get_running_loop().create_task(_give_back(_displaced))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task


async def _give_back(target: _Displaced) -> None:
    global _displaced
    from app.models_mgmt import large_model_lifecycle, local_llm, vram_gate
    from app.models_mgmt.container_runtime import LABELS

    label = LABELS[target.runtime]
    try:
        async with turn(target.runtime, on_demand=False):
            if _displaced is not target:
                return                      # 待つ間に、相手が載ったか、もう戻した
            _displaced = None
            if not await asyncio.to_thread(large_model_lifecycle._loaded_models):  # noqa: SLF001
                logger.info("載せ替えの相手が起動しなかったので、%s を戻します", label)
                if not await local_llm.module_for(target.runtime).ensure_ready(target.alias, start=True):
                    logger.warning("止めた %s を戻せませんでした: %s", label, vram_gate.why(target.alias, "起動しませんでした"))
    except RuntimeError as exc:
        logger.warning("止めた %s を戻せませんでした: %s", label, exc)


def comes_back(runtime: str) -> bool:
    """載せ替えの相手が載らなかったら戻す、既定のランタイムか（Splash は make_room が、既定でなくても戻す）。"""
    from app.models_mgmt.runtime_policy import get_policy

    return bool(host.unified_memory) and get_policy().selected_runtime == runtime


async def displace(runtime: str, alias: str) -> tuple[bool, str]:
    """載せ替えのために、戻せるように覚えてから止める。"""
    global _displaced
    from app.models_mgmt import local_llm

    _displaced = _Displaced(runtime, alias)         # 止める前に覚える（止めている最中に要求が去っても戻せる）
    _took.set(_displaced)
    stopping = asyncio.create_task(asyncio.to_thread(local_llm.module_for(runtime).stop_instance, alias))
    try:
        ok, reason = await asyncio.shield(stopping)
    except asyncio.CancelledError:
        await asyncio.wait({stopping})              # 止め終わるまで順番を渡さない
        raise
    if not ok:
        _displaced = None
    return ok, reason


async def loaded_meanwhile(alias: str) -> bool:
    """順番を待つ間に、頼まれたモデルをほかの要求が載せ終えたか（分け合う機械だけ）。載っていれば、何も降ろさずに使う。

    降ろしに行くと、先の要求の答えを「ほかのモデルの答えの途中」と数えて断ってしまう。"""
    from app.models_mgmt import local_llm

    if not host.unified_memory:
        return False
    local_llm.invalidate_instances()            # 使い回しの一覧は、載る前の物かもしれない
    return bool((await asyncio.to_thread(local_llm.find, alias) or {}).get("loaded"))


def _others_starting(runtime: str, keep: str) -> str:
    """起動・停止の途中の、ほかのモデル。同期の I/O を含む。"""
    from app.models_mgmt import provider_adapters, strata_gateway

    names = [alias for _kind, alias in provider_adapters._other_starting(runtime, keep)]  # noqa: SLF001 - 判定は 1 か所
    return ", ".join(names) or ("Strata のモデル" if strata_gateway.operating() else "")


async def _wait_other_starts(runtime: str, keep: str) -> None:
    deadline = time.monotonic() + START_WAIT_SECONDS
    while names := await asyncio.to_thread(_others_starting, runtime, keep):
        if time.monotonic() >= deadline:
            raise TurnRefused(f"{names} の起動が続いています。終わってからやり直してください")
        await asyncio.sleep(POLL_SECONDS)


async def make_room(runtime: str) -> None:
    """ほかを降ろす直前に呼ぶ（release_for から）。答えの途中が終わるのを待ち、Splash を止める。"""
    if not host.unified_memory:
        return
    from app.models_mgmt import large_model_lifecycle, splash

    limits = {OTHERS_ANSWERING: ANSWER_WAIT_SECONDS, splash.ANSWERING: ANSWER_WAIT_SECONDS,
              splash.UNREADABLE: UNREADABLE_WAIT_SECONDS}
    seen, since = "", time.monotonic()
    while True:
        state = await splash.occupancy()
        blocked = state if state in limits else OTHERS_ANSWERING if await asyncio.to_thread(_answering) else ""
        if blocked != seen:
            seen, since = blocked, time.monotonic()
        if blocked and time.monotonic() - since >= limits[blocked]:
            raise TurnRefused(blocked)
        if not blocked and not await _should_stay(runtime, state):
            break
        await asyncio.sleep(POLL_SECONDS)
    held = _held()
    if held is not None and held.on_demand and (
            state or (runtime == splash.RUNTIME and await asyncio.to_thread(large_model_lifecycle._loaded_models))):  # noqa: SLF001
        _swaps.append(time.monotonic())
    current = await asyncio.to_thread(splash.running) if state else None
    if current is not None:
        alias = str(current["alias"])
        if current.get("idle_exclude"):
            raise TurnRefused(f"Splash のモデル {alias} が「アイドルで止めない」の設定で動いています。止めるか、設定を変えてからやり直してください")
        ok, reason = await displace(splash.RUNTIME, alias)
        if not ok:
            raise TurnRefused(reason or "Splash を止められませんでした")


async def _should_stay(runtime: str, splash_state: str) -> bool:
    """要求による行き来が続いていて、いま載っているモデルが載ったばかりか。1 往復（2 回）までは待たせない。
    Splash とほかの間だけ（Strata 同士は swap_scheduler が決める）。"""
    from app.models_mgmt import large_model_lifecycle, splash

    held = _held()
    now = time.monotonic()
    if held is None or not held.on_demand or now - _settled_at >= MIN_STAY_SECONDS:
        return False
    if len(_swaps) < 2 or now - _swaps[0] >= FREQUENT_SECONDS:
        return False
    if runtime != splash.RUNTIME:
        return bool(splash_state)
    return bool(await asyncio.to_thread(large_model_lifecycle._loaded_models))  # noqa: SLF001
