"""メモリの圧迫の段（余裕・注意・危険）を決め、段に合わせて手放す（設計 docs/design-mac-memory-and-storage.md 2 節）。

2026-12-28 利用者「Mac mini が常駐。メモリ不足で落とさない」「LLM は常駐させたいが、OOM を起こさない」。
broker は「貸す」、memory_guard は「自分の空きを返す」で、機械全体の圧迫を見て順に手放す所が無かった。ここは段の判定と順だけを持ち、
手放すのは今ある道（LLM の解放・GPU の補助の解放・memory_guard.trim）を呼ぶ。

- 入口: 新しく載せてよい量は `room(空き)` = 空き −（余白と、まだ使っていない常駐の取り分の大きい方）。段とは別に、いつもこの式で決める
  （段で一律に断ると、LLM を降ろして空いた後も 5 分は載せられず、会話が待たされる）。危険の間だけは一律に断る。
- 出口: 2 秒ごとの読み（resources/devices.refresh_loop）で段を決め、1 つずつ手放す。本体・常駐の Add-on・人のアプリは止めない。
  注意: ①しばらく使っていない LLM を降ろす（返事の途中・会話の合間は待たずに見送る） ②本体の空きを返す ③GPU の補助（埋め込みなど）を降ろす。
  危険: 進行中の注意の手を取り消し、①LLM を使用中でも降ろす ②③は注意と同じ ④本体が起こした重い子を止める。危険へ上がるたびに、初めからやり直す。
  段は行ったり来たりしないよう遅れて下がるが、**手放すのは、いまの読みが足りない間だけ**（空いた後に、段が下がるのを待つ間は何も止めない）。
- LLM の常駐と常駐の Add-on の両立: 注意の間は会話の合間（QUIET_SECONDS。降ろすたびに倍）には降ろさず、載せ直しの行き来を抑える。
  その分の危なさは、危険で待たずに切る事で受ける（注意の入口から危険の入口まで 1.5 GiB あり、常駐の Add-on の山より大きい）。
- 優先度が負の Job（導入・一括の処理）: 自動の物は余裕に戻るまで、人が押した物は危険の間だけ待たせる。待つ理由を Job に出す。
- 手放すのは、GPU が本体のメモリを分け合う機械（Mac）だけ。ほかの機械では段を出すだけ（VRAM は別に守っていて、RAM は
  スワップを使う前提で動かしている本番があるため）。
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

from app.platforms import host

logger = logging.getLogger("control_deck.resources.pressure")

GIB = 1024 ** 3
EASY, CAUTION, DANGER = "easy", "caution", "danger"
_RANK = {EASY: 0, CAUTION: 1, DANGER: 2}
LABELS = {EASY: "余裕", CAUTION: "注意", DANGER: "危険"}

BODY_SHARE = int(0.8 * GIB)           # 本体の山（実測 0.5 GB）+ 余裕
HELPER_SHARE = int(1.5 * GIB)         # 埋め込み・中継・アプリ。検索が止まらないよう、LLM より先に取る
ADDON_SHARE = int(0.4 * GIB)          # 山を申告していない常駐の Add-on 1 つの取り分
CAUTION_AVAILABLE = 3 * GIB           # 空きがこれを切ったら注意。載せた直後に注意へ入らないよう、入口の余白（4 GiB）より小さくしてある
DANGER_AVAILABLE = 3 * GIB // 2       # 空きがこれを切ったら危険
CALM_EXTRA = GIB // 2                 # 余裕へ戻るには、注意の入口よりこれだけ多く空いていること。載せる時に残す余白（4 GiB）より小さくないと、LLM が居る間は戻れない
CALM_SECONDS = 300.0                  # 余裕へ戻るまで、静かな読みが続く時間
SETTLE_SECONDS = 60.0                 # 危険から注意へ下がるまで
STEP_SECONDS = 20.0                   # 手放した後、次の手へ進むまで待つ（空きが戻るのを見る）
DANGER_STEP_SECONDS = 4.0             # 危険の間は、急いで次の手へ
SWAP_WINDOW = 10.0                    # スワップの増えを比べる間隔
SWAP_STEP = 128 * 1024 ** 2           # この間隔でこれ以上増えたら「増えた」
CHILD_BYTES = GIB                     # 危険で止める子の大きさ
CUT_WINDOW = 90.0                     # 使用中の LLM を切った後、会話のやり直しを受ける時間
QUIET_SECONDS = 180.0                 # 注意で LLM を降ろすのは、最後の返事からこれだけたってから（会話の合間に降ろして 15 GB を読み直さない）
QUIET_MAX_SECONDS = 1800.0            # 圧迫で降ろすたびに倍にする、その上限
UNLOAD_WINDOW = 3600.0                # 降ろした回数を数える範囲
KEEP_CHILDREN = ("tmux",)             # 端末（人と CLI の作業）の下は止めない

REFUSE_MESSAGE = "この機械のメモリが足りません（段: 危険）。新しいモデルは、空きが戻るまで載せません"


class NotYet(RuntimeError):
    """まだ手放せていない（使用中・止められなかった）。済みにせず、順番が来たらもう一度試す。"""


@dataclass(frozen=True)
class Reading:
    level: int | None        # OS の知らせ: 0 普通・1 注意・2 危険。無ければ None
    available: int
    swap_used: int
    at: float


_share: tuple[float, int] | None = None
SHARE_SECONDS = 30.0


def acts() -> bool:
    """段に合わせて手放す機械か。"""
    return bool(host.unified_memory)


def _addon_share() -> int:
    """常駐の Add-on の取り分: この機械で働いている数 × ADDON_SHARE（山の申告はまだ無い）。読めなければ 3 つ分。"""
    try:
        from app.models_mgmt import node_status

        return len(node_status.resident_addon_names()) * ADDON_SHARE
    except Exception:  # noqa: BLE001 - 取り分が読めなくても、入口の式を止めない
        return 3 * ADDON_SHARE


def resident_share() -> int:
    """まだ使っていない常駐の取り分（本体 + 常駐の Add-on + 補助 − 本体が今使っている量）。"""
    global _share
    if not host.unified_memory:
        return 0
    now = time.monotonic()
    if _share is None or now - _share[0] > SHARE_SECONDS:       # 自分の使用量を読むのは軽くない（2 秒ごとに呼ばれる）
        used = host.private_memory() or 0
        _share = (now, max(GIB, BODY_SHARE + HELPER_SHARE + _addon_share() - used))
    return _share[1]


def reserve() -> int:
    """空きから先に引く量: 余白（HOST_RESERVE_BYTES）と常駐の取り分の大きい方。RAM を貸す所（resources/devices）と、LLM を載せる所（vram_gate）が同じ値を読む。

    足し算にしない: 32 GB の Mac で 15.5 GB のモデルに空き 23.7 GB を求める事になり、人のアプリが開いている間は一度も載らない。
    載せた後の圧迫は、出口（段）が受け持つ。"""
    from app.resources.devices import HOST_RESERVE_BYTES

    return max(HOST_RESERVE_BYTES, resident_share())


def room(available: int) -> int:
    """新しく載せてよい量。危険の間は 0。"""
    if acts() and watch.stage == DANGER:
        return 0
    return max(0, int(available) - reserve())


class Watch:
    """読みから段を決める。上がるのはすぐ、下がるのは静かな時間が続いてから（行ったり来たりしない）。"""

    def __init__(self) -> None:
        self.stage = EASY
        self.raw = EASY          # いまの読みだけで見た段（stage は遅れて下がる）
        self.since = time.time()
        self.reading: Reading | None = None
        self.reason = ""
        self._quiet_since: float | None = None      # 余裕の条件を満たし続けている始まり
        self._below_danger_since: float | None = None
        self._swap_mark: tuple[float, int] | None = None
        self._swap_rises = 0

    def _raw(self, r: Reading) -> tuple[str, str]:
        if r.level == 2:
            return DANGER, "OS が危険を知らせています"
        if r.available < DANGER_AVAILABLE:
            return DANGER, f"空きが {r.available / GIB:.1f} GB です"
        if r.level == 1:
            return CAUTION, "OS が注意を知らせています"
        if r.available < CAUTION_AVAILABLE:
            return CAUTION, f"空きが {r.available / GIB:.1f} GB です"
        if self._swap_rises >= 2:
            return CAUTION, "スワップへの書き出しが続いています"
        return EASY, ""

    def _swap(self, r: Reading) -> None:
        if self._swap_mark is None:
            self._swap_mark = (r.at, r.swap_used)
        elif r.at - self._swap_mark[0] >= SWAP_WINDOW:
            self._swap_rises = self._swap_rises + 1 if r.swap_used - self._swap_mark[1] >= SWAP_STEP else 0
            self._swap_mark = (r.at, r.swap_used)

    def judge(self, r: Reading) -> str:
        """読みを 1 つ入れて、今の段を返す。"""
        self._swap(r)
        self.reading = r
        raw, reason = self._raw(r)
        self.raw = raw
        quiet = raw == EASY and r.available >= CAUTION_AVAILABLE + CALM_EXTRA
        self._quiet_since = (self._quiet_since or r.at) if quiet else None
        self._below_danger_since = (self._below_danger_since or r.at) if raw != DANGER else None
        new = self.stage
        if _RANK[raw] > _RANK[self.stage]:
            new = raw
        elif self.stage != EASY and self._quiet_since is not None and r.at - self._quiet_since >= CALM_SECONDS:
            new = EASY
        elif self.stage == DANGER and self._below_danger_since is not None and r.at - self._below_danger_since >= SETTLE_SECONDS:
            new = CAUTION
        if new != self.stage:
            self.stage, self.since = new, r.at
        if reason:
            self.reason = reason
        elif self.stage == EASY:
            self.reason = ""
        return self.stage


watch = Watch()
_step_at = float("-inf")  # 最後に手放した時刻
_steps_done: list[str] = []   # 今の圧迫の間に済ませた手（失敗した手・使用中で見送った手は入れない）
_tried: dict[str, int] = {}   # 手ごとの、最後に試した順番（大きいほど後）
_said: dict[str, str] = {}    # 手ごとの、最後の結果（同じ結果を何度も書かない）
_unloads: deque[float] = deque(maxlen=8)      # 注意で LLM を降ろした時刻
_cut_at = 0.0             # 使用中の LLM を切った時刻
_told_at = 0.0
_acting: asyncio.Task | None = None
_acting_name = ""


def stage() -> str:
    return watch.stage


def holds_background(*, asked: bool = False) -> bool:
    """裏の仕事（優先度が負の Job）を始めないで待たせるか。asked: 人が押した物。待たせるのは危険の間だけ。"""
    return acts() and (watch.stage == DANGER or (watch.stage == CAUTION and not asked))


def just_cut(now: float | None = None) -> bool:
    """少し前に、使用中の LLM をメモリ不足で切ったか（会話は、この 1 回分だけをほかの機械でやり直す）。"""
    return bool(_cut_at) and (time.time() if now is None else now) - _cut_at <= CUT_WINDOW


def read() -> Reading | None:
    memory = host.memory()
    if memory is None:
        return None
    return Reading(host.memory_pressure(), memory.available, max(0, memory.swap_total - memory.swap_free), time.time())


def status() -> dict[str, Any]:
    """監視の画面と診断へ出す今の姿。"""
    r = watch.reading
    return {"stage": watch.stage, "label": LABELS[watch.stage], "since": watch.since, "reason": watch.reason, "acts": acts(),
            "os_level": None if r is None else r.level, "available_bytes": None if r is None else r.available,
            "swap_used_bytes": None if r is None else r.swap_used, "reserve_bytes": reserve(), "steps": list(_steps_done)}


# ---------------------------------------------------------------- 手放す

async def _unload_idle_llm() -> str:
    from app.models_mgmt.resource_provider import provider

    recent = sum(1 for at in _unloads if time.monotonic() - at <= UNLOAD_WINDOW)
    released, reason, freed = await provider().release_on_request(quiet_seconds=min(QUIET_MAX_SECONDS, QUIET_SECONDS * 2 ** recent))
    if not released:
        raise NotYet(f"LLM は降ろしていません（{reason}）")
    if not freed:
        return "降ろす LLM はありません"
    _unloads.append(time.monotonic())
    return f"使っていない LLM を降ろしました（{freed / GIB:.1f} GB）"


async def _trim_self() -> str:
    from app.maintenance import memory_guard

    result = await asyncio.to_thread(memory_guard.trim)
    return f"本体の空きを返しました（{result['freed_mb']:.0f} MB）"


async def _release_helpers() -> str:
    from app.models_mgmt import large_model_lifecycle

    stopped = await large_model_lifecycle.release_gpu_helpers()
    return "GPU の補助を降ろしました: " + "・".join(stopped) if stopped else "降ろす補助はありません"


def _stop_loaded_llms() -> list[str]:
    from app.models_mgmt import large_model_lifecycle, llama, local_llm, maya_s, strata_gateway

    modules = {large_model_lifecycle.MAYA: maya_s, large_model_lifecycle.STRATA: strata_gateway, **large_model_lifecycle.container_modules()}
    rows = [(runtime, str(item["alias"])) for runtime, item in large_model_lifecycle._loaded_models()]  # noqa: SLF001
    rows += [("llama.cpp", str(item.get("alias") or "llama")) for item in local_llm.list_instances(runtime="llama.cpp")
             if item.get("loaded") and str(item.get("role", "llm")) == "llm"]
    stopped, left = [], []
    for runtime, alias in rows:
        try:
            ok, reason = (llama if runtime == "llama.cpp" else modules[runtime]).stop_instance(alias)
        except Exception as exc:  # noqa: BLE001 - 1 つが止まらなくても、残りを止める
            ok, reason = False, type(exc).__name__
        (stopped if ok else left).append(f"{runtime}:{alias}" + ("" if ok else f"（{reason}）"))
    local_llm.invalidate_instances()
    if left:
        raise NotYet("降ろせなかった LLM があります: " + "・".join(left) + ("／降ろした: " + "・".join(stopped) if stopped else ""))
    return stopped


async def _stop_splash() -> list[str]:
    """Splash も止める。large_model_lifecycle の一覧に無いのは意図（載せ替えは model_turn が別に扱う）なので、ここで足す。

    注意の間は触らない: 使わなければ重みを自分で降ろし（released）、それが済んでいれば止めても空かない。"""
    from app.models_mgmt import splash

    item = await asyncio.to_thread(splash.model)
    if not item or not item["loaded"] or not item["controllable"] or (await splash.engine_status()).get("released"):
        return []
    try:
        await splash.set_running(str(item["alias"]), False)
    except splash.SplashError as exc:
        raise NotYet(f"Splash を止められませんでした（{exc}）") from exc
    return [f"splash:{item['alias']}"]


async def _cut_llm() -> str:
    global _cut_at
    _cut_at = time.time()          # 止める前に印を付ける（切れた会話が、すぐやり直しへ進めるように）
    results = await asyncio.gather(asyncio.to_thread(_stop_loaded_llms), _stop_splash(), return_exceptions=True)
    for result in results:
        if isinstance(result, BaseException):
            raise result
    stopped = [name for names in results for name in names]
    if not stopped:
        _cut_at = 0.0
        return "載っている LLM はありません"
    return "LLM を降ろしました（使用中でも）: " + "・".join(stopped)


def _heavy_children() -> list[tuple[int, int, str]]:
    """本体が起こした子のうち、大きい物（大きい順）。端末（tmux）の下は入れない。"""
    import psutil

    me = psutil.Process(os.getpid())
    found: list[tuple[int, int, str]] = []

    def walk(proc: psutil.Process) -> None:
        for child in proc.children():
            try:
                name = child.name()
                if name in KEEP_CHILDREN:
                    continue
                size = host.rss(child.pid)
            except (psutil.Error, OSError):
                continue
            if size >= CHILD_BYTES:
                found.append((size, child.pid, name))
            walk(child)

    walk(me)
    return sorted(found, reverse=True)


def _stop_child() -> str:
    import psutil

    for size, pid, name in _heavy_children():
        try:
            psutil.Process(pid).terminate()
        except (psutil.Error, OSError):
            continue
        return f"重い子を止めました: {name}（{size / GIB:.1f} GB）"
    return "止める子はありません"


CAUTION_STEPS = (("unload_idle_llm", _unload_idle_llm), ("trim_self", _trim_self), ("release_helpers", _release_helpers))
DANGER_STEPS = (("cut_llm", _cut_llm), ("stop_child", lambda: asyncio.to_thread(_stop_child)))
DANGER_ORDER = ("cut_llm", "trim_self", "release_helpers", "stop_child")      # いちばん空く手が先。人の仕事が消えうる手（子を止める）は最後
REPEAT = ("unload_idle_llm", "cut_llm", "stop_child")     # 済んだ後に、また載る・ほかの子が残っている、がありうるので、1 回で終わりにしない


def _next_step() -> tuple[str, Any] | None:
    """次の手。まだ試していない物を順に、全部試したら、済んでいない物と繰り返す物を、いちばん前に試した物から（順ぐり）。"""
    calls = dict(CAUTION_STEPS + DANGER_STEPS)
    order = DANGER_ORDER if watch.raw == DANGER else tuple(name for name, _call in CAUTION_STEPS)
    left = [name for name in order if name not in _steps_done or name in REPEAT]
    if not left:
        return None
    name = min(left, key=lambda n: _tried.get(n, 0))
    return name, calls[name]


async def _act(name: str, call: Any) -> None:
    from app.diagnostics import store

    try:
        said = await call()
        if name not in _steps_done:
            _steps_done.append(name)
    except NotYet as exc:
        said = str(exc)
    except Exception as exc:  # noqa: BLE001 - 1 つの手の失敗で、次の手を止めない
        logger.exception("メモリの圧迫で手放せませんでした: %s", name)
        said = f"失敗: {type(exc).__name__}"
    if _said.get(name) == said:
        return                    # 順ぐりの同じ結果は書かない
    _said[name] = said
    logger.warning("メモリの圧迫（%s）: %s", LABELS[watch.stage], said)
    store.record("memory.pressure.step", rate_key="memory.pressure.step", step=name, result=said, stage=watch.stage)


def _tell() -> None:
    """危険に入ったら、管理者へ知らせる（同じ圧迫では 1 回。10 分は重ねない）。大きい使用者の上位も付ける。"""
    global _told_at
    if time.time() - _told_at < 600:
        return
    _told_at = time.time()
    try:
        from app.alerts.events import notify_event

        r = watch.reading
        body = f"空き {r.available / GIB:.1f} GB。" if r else ""
        notify_event("alert", title="メモリが足りません（危険）", body=body + "使っていないアプリを閉じてください。AONEXIS は LLM を降ろして空きを作ります",
                     url="/monitoring", tag="memory-pressure", permission="system.manage", urgent=True, cooldown=600)
    except Exception:  # noqa: BLE001 - 通知の失敗で見張りを止めない
        logger.warning("メモリの圧迫を通知できませんでした", exc_info=True)


async def tick(reading: Reading | None = None) -> str:
    """2 秒ごとに呼ばれる。段を決め、変わったら記録し、手放す機械なら次の手を 1 つ進める（前の手が終わっていなければ待つ）。"""
    global _step_at, _acting, _acting_name
    from app.diagnostics import store

    r = reading if reading is not None else await asyncio.to_thread(read)
    if r is None:
        return watch.stage
    before = watch.stage
    now_stage = watch.judge(r)
    if now_stage != before:
        store.record("memory.pressure", stage=now_stage, before=before, reason=watch.reason, os_level=r.level,
                     available_gb=round(r.available / GIB, 2), swap_used_gb=round(r.swap_used / GIB, 2), acts=acts())
        logger.warning("メモリの段: %s → %s（%s）", LABELS[before], LABELS[now_stage], watch.reason or "静かな時間が続いた")
        if now_stage in (EASY, DANGER):
            _forget_steps()       # 危険へ上がるたびに初めから（前の危険の後に、また載せているかもしれない）
        if _RANK[now_stage] > _RANK[before]:
            _step_at = float("-inf")        # 段が上がったら、待たずに次の手へ
            if _acting is not None and (_acting.done() or (now_stage == DANGER and _acting_name not in dict(DANGER_STEPS))):
                _acting = _drop(_acting)    # 注意の手が終わるのを待たない（LLM を切るのが先）
        elif acts():
            from app.jobs import service as jobs

            jobs.kick()       # 待たせていた裏の仕事を始める
    if not acts() or watch.raw == EASY:
        return now_stage      # 段が下がるのを待っているだけ。いま足りているなら、何も手放さない
    if now_stage == DANGER:
        _tell()
    if watch.raw == DANGER and _acting is not None and _acting_name not in DANGER_ORDER:
        _acting = _drop(_acting)      # 段が下がるのを待つ間に始めた、注意だけの手の途中で、また足りなくなった
    if _acting is not None:
        if _acting.done():
            _acting = None    # 手放した後の空きを、次の読みで見てから進む
        return now_stage
    if r.at - _step_at < (DANGER_STEP_SECONDS if now_stage == DANGER else STEP_SECONDS):
        return now_stage
    step = _next_step()
    if step is None:
        return now_stage
    _step_at = r.at
    _tried[step[0]] = max(_tried.values(), default=0) + 1
    _acting_name, _acting = step[0], asyncio.create_task(_act(*step))
    return now_stage


def _drop(task: asyncio.Task) -> None:
    task.cancel()


def _forget_steps() -> None:
    _steps_done.clear()
    _tried.clear()
    _said.clear()


def reset() -> None:
    """試験用: 段と済ませた手を初めへ戻す。"""
    global watch, _step_at, _cut_at, _told_at, _acting, _share
    _share = None
    watch = Watch()
    _forget_steps()
    _unloads.clear()
    _cut_at = _told_at = 0.0
    _step_at = float("-inf")
    _acting = None
