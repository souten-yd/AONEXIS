"""Radiance・Sly-Radiance を起動する前に空き VRAM を見て、足りなければ空ける・待つ。

目的: ほかの常駐（GPU 上の埋め込み・reranker・llama.cpp・Add-on など）が GPU を持っている間に起動して、
`torch.OutOfMemoryError`（startup failed with out of memory）で落ちるのを防ぐ。
根拠: 2026-11-29 の本番の診断（docs/ISSUES.md）。既存の `release_for` は大きなモデルと llama.cpp の LLM だけを降ろし、
GPU の補助（埋め込み・reranker）と、止めた直後に VRAM が戻るまでの時間は見ていなかった。

方針（呼ばれたらロードする方式は変えない）:
  1. 起動の前に、要る量（`required_bytes`）と sysfs の空きを比べる。読めなければ確かめずに起動する（今までどおり）。
  2. 足りなければ、既存の仕組み（`release_gpu_helpers`・`release_for`）で空け、戻るまで上限つきで待つ。
     待つ間は `status(alias)` が「VRAM の空きを待っています」を返す（モデルの一覧が見せる）。
  3. 上限まで足りなければ起動しない。何が GPU を持っているかを 1 行で残す。
  4. 起動したのに OOM で落ちたら、1 回だけ空けてやり直す（`ensure_ready` 側）。
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from app.models_mgmt.container_runtime import PROCESS_RUNTIMES
from app.platforms import host

logger = logging.getLogger("control_deck.models_mgmt.vram_gate")

WAIT_SECONDS = 120.0
POLL_SECONDS = 2.0
WAIT_MESSAGE = "{}の空きを待っています"
OOM_MARKERS = ("out of memory", "outofmemoryerror", "out_of_memory", "hip out of memory")
GIB = 1024 ** 3

_waiting: dict[str, dict] = {}
_problems: dict[str, dict] = {}
_PROBLEM_TTL_S = 1800.0


@dataclass
class Room:
    ok: bool
    detail: str = ""
    free: int | None = None
    need: int = 0


def card_bytes() -> tuple[int, int] | None:
    """(空き, 全体)。VRAM が一番大きい GPU。読めなければ None。同期の I/O なので to_thread から呼ぶ。"""
    best = None
    for device in Path("/sys/class/drm").glob("card[0-9]*/device"):
        try:
            total = int((device / "mem_info_vram_total").read_text())
            used = int((device / "mem_info_vram_used").read_text())
        except (OSError, ValueError):
            continue
        if best is None or total > best[1]:
            best = (max(0, total - used), total)
    return best


def room_bytes() -> tuple[int, int] | None:
    """モデルを載せられる（空き, 全体）。専用の VRAM があればそれ。本体のメモリーを GPU と分け合う機械（Mac）は、
    GPU が使える上限と、いま空けられる分から余白と常駐の取り分を引いた量（resources/pressure.room）の小さい方。読めなければ None。"""
    card = card_bytes()
    if card is not None:
        return card
    limit, memory = host.gpu_memory_limit(), host.memory()
    if not limit or memory is None:
        return None
    from app.resources import pressure

    return min(limit, pressure.room(memory.loadable or memory.available)), limit


def shortfall(instance: dict) -> Room | None:
    """まだ載っていないこのモデルを今起こすと、空きが足りないと分かっているか（待たない・何も止めない。量は wait_for_room と同じ）。
    足りる・もう載っている・空きを読めない・この検査を通らないランタイムは None。同期の I/O なので to_thread から呼ぶ。"""
    runtime = str(instance.get("runtime") or "")
    if instance.get("loaded") or runtime not in (*PROCESS_RUNTIMES, "radiance", "sly-radiance"):
        return None
    card = room_bytes()
    if card is None:
        return None
    need = required_bytes(runtime, instance, card[1])
    if card[0] >= need:
        return None
    # 載せ替えで空く分: いま載っている、ControlDeck が管理するほかのモデル（起動のときに release_for が降ろす相手）。
    # それを足せば入るなら「足りない」と言い切らず、今までの載せ替えの道へ任せる。数えられないときも同じ
    try:
        from app.models_mgmt import llm_adapters, local_llm

        freed = sum(llm_adapters.gpu_footprint(item) for item in local_llm.list_instances()
                    if item.get("loaded") and str(item.get("alias") or "") != str(instance.get("alias") or ""))
    except Exception:  # noqa: BLE001 - 数えられなければ、足りないとは言わない
        return None
    return Room(False, free=card[0], need=need) if card[0] + freed < need else None


def _path_bytes(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    except OSError:
        return 0


def required_bytes(runtime: str, cfg: dict, total: int | None) -> int:
    """起動に要る VRAM（登録からの見積り）。同期の I/O（ファイルの大きさ）を含むので to_thread から呼ぶ。

    Radiance: 重み（.rad）＋ 余白（登録値と共通の余白の大きい方）。
    Sly-Radiance: vLLM は起動時に「空き ≥ 使用率 × 全体」を求める。
    """
    from app.models_mgmt.runtime_policy import vram_margin_mib

    if runtime == "sly-radiance":
        from app.models_mgmt import sly_radiance

        if not total:
            return 0
        return int(sly_radiance.gpu_utilization(float(cfg.get("gpu_memory_utilization") or 0.98)) * total)
    if runtime in PROCESS_RUNTIMES:
        from app.models_mgmt import local_llm

        return local_llm.module_for(runtime).start_bytes(cfg)
    headroom = max(int(cfg.get("gpu_headroom_mib") or 0), vram_margin_mib()) * 1024 * 1024
    return _path_bytes(Path(str(cfg.get("model_path") or ""))) + headroom


def status(alias: str) -> dict:
    """画面向けの注記。待っている間は wait、直近の起動の失敗は problem。"""
    out: dict = {}
    if alias in _waiting:
        out["vram_wait"] = dict(_waiting[alias])
    problem = _problems.get(alias)
    if problem and time.time() - problem["at"] < _PROBLEM_TTL_S:
        out["vram_problem"] = problem["message"]
    return out


def why(alias: str, otherwise: str) -> str:
    """起動できなかった理由。メモリー不足などを書き留めてあればそれを、無ければ otherwise を返す（会話・API・通知の文に使う）。"""
    return status(alias).get("vram_problem") or otherwise


def clear_problem(alias: str) -> None:
    _problems.pop(alias, None)


def record_problem(alias: str, message: str) -> None:
    _problems[alias] = {"at": time.time(), "message": message}
    logger.warning("%s", message)


def holders() -> list[str]:
    """GPU を持っていそうなもの（ControlDeck の管理下で動いているモデル）。同期の I/O を含むので to_thread から呼ぶ。"""
    from app.models_mgmt import large_model_lifecycle, llama

    names: list[str] = []
    try:
        names += [f"{runtime}:{item['alias']}" for runtime, item in large_model_lifecycle._loaded_models()]
    except Exception:  # noqa: BLE001 - 説明のための調べものが起動の判断を止めない
        logger.debug("常駐の一覧を読めません", exc_info=True)
    try:
        names += [f"llama.cpp:{item['alias']}" for item in llama.list_instances()
                  if item.get("loaded") and int(item.get("n_gpu_layers", 999)) != 0]
    except Exception:  # noqa: BLE001
        logger.debug("llama.cpp の一覧を読めません", exc_info=True)
    return names


async def _free_others(runtime: str, alias: str) -> None:
    from app.models_mgmt import large_model_lifecycle

    try:
        await large_model_lifecycle.release_gpu_helpers()
    except Exception:  # noqa: BLE001 - 補助が止まらなくても、あとの待ちと判定で扱う
        logger.warning("GPU の補助を止められませんでした", exc_info=True)
    try:
        await large_model_lifecycle.release_for(runtime, keep=alias)
    except RuntimeError as exc:
        logger.info("%s を起動するための解放を見送りました: %s", alias, exc)


async def wait_for_room(runtime: str, alias: str, cfg: dict, *, timeout: float | None = None) -> Room:
    """足りていれば即返す。足りなければ空けて、上限まで待つ。"""
    limit = WAIT_SECONDS if timeout is None else timeout
    card = await asyncio.to_thread(room_bytes)
    if card is None:
        return Room(True)  # 読めない環境は確かめずに起動する（今までどおり）
    need = await asyncio.to_thread(required_bytes, runtime, cfg, card[1])
    if card[0] >= need:
        return Room(True, free=card[0], need=need)
    started = time.monotonic()
    shared = await asyncio.to_thread(card_bytes) is None      # GPU が本体のメモリーを使う機械（Mac）。ほかのアプリも同じメモリーを使っている
    _waiting[alias] = {"since": time.time(), "need_bytes": need, "free_bytes": card[0],
                       "message": WAIT_MESSAGE.format("メモリー" if shared else "VRAM ")}
    try:
        await _free_others(runtime, alias)
        while True:
            card = await asyncio.to_thread(room_bytes)
            if card is None or card[0] >= need:
                return Room(True, free=card[0] if card else None, need=need)
            _waiting[alias]["free_bytes"] = card[0]
            if time.monotonic() - started >= limit:
                names = await asyncio.to_thread(holders)
                who = "・".join(names) or "管理外のプロセス（Add-on など）"
                numbers = f"空き {card[0] / GIB:.1f} GiB・必要 {need / GIB:.1f} GiB"
                if shared:
                    from app.resources import pressure

                    if pressure.stage() == pressure.DANGER:
                        return Room(False, pressure.REFUSE_MESSAGE, card[0], need)
                    return Room(False, f"メモリーが足りません（{numbers}。常駐のための取り分を除いた量）。ほかのアプリを閉じるか、動いているモデルを止めてください"
                                       + (f": {'・'.join(names)}" if names else ""), card[0], need)
                return Room(False, f"VRAM が足りません（{numbers}）。GPU を持っているもの: {who}", card[0], need)
            await asyncio.sleep(POLL_SECONDS)
    finally:
        _waiting.pop(alias, None)


def log_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def failed_with_oom(path: Path, offset: int) -> bool:
    """起動の前の位置（offset）から後ろのログに OOM があるか。同期の I/O。"""
    try:
        with path.open("rb") as handle:
            handle.seek(offset)
            text = handle.read(262144).decode("utf-8", errors="replace").lower()
    except OSError:
        return False
    return any(marker in text for marker in OOM_MARKERS)
