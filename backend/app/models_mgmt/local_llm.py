"""ControlDeck が管理するローカルランタイム（llama.cpp・Strata・Maya-S・Radiance・Sly-Radiance・MLX・Splash）の共通の入口。

同名の関数を持つ各ランタイムのモジュールへ委譲する。Strata は任意の Terminal Add-on で、
ControlDeck のローカル LLM ゲートウェイを暗黙に置き換えたり変更したりしない。
"""
from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

from app.models_mgmt import llm_trace

LLAMA = "llama.cpp"
STRATA = "strata"
MAYA_S = "maya-s"
RADIANCE = "radiance"
SLY_RADIANCE = "sly-radiance"
MLX = "mlx"
SPLASH = "splash"
RUNTIMES = (LLAMA, STRATA, MAYA_S, RADIANCE, SLY_RADIANCE, MLX, SPLASH)


def module_for(runtime: str):
    from app.models_mgmt import llama, strata_gateway, maya_s, mlx, radiance, sly_radiance, splash
    if runtime == MLX:
        return mlx
    if runtime == SPLASH:
        return splash
    if runtime == RADIANCE:
        return radiance
    if runtime == SLY_RADIANCE:
        return sly_radiance
    if runtime == MAYA_S:
        return maya_s
    if runtime == STRATA:
        return strata_gateway
    if runtime == LLAMA:
        return llama
    raise KeyError(f"未知のローカルランタイムです: {runtime}")


def _llama_instances() -> list[dict]:
    from app.models_mgmt import llama

    try:
        return [{**item, "runtime": LLAMA} for item in llama.list_instances()]
    except Exception:  # noqa: BLE001 - 片方の設定破損で全体を落とさない
        return []


def _strata_instances() -> list[dict]:
    from app.models_mgmt import strata, strata_gateway
    # Removed optional runtime must not leave selectable ghost gateway models.
    return strata_gateway.list_instances() if strata.installed() else []


def _maya_s_instances() -> list[dict]:
    from app.models_mgmt import maya_s
    # Never advertise a ghost model when code or GGUF is not prepared.
    return maya_s.list_instances() if maya_s.installed() else []


def _container_instances(runtime: str) -> list[dict]:
    # A removed engine must not leave selectable ghost models.
    module = module_for(runtime)
    return module.list_instances() if module.installed() else []


REUSE_TTL_SECONDS = 1.0     # 調停役の見取り図（swap_scheduler.SNAPSHOT_TTL_SECONDS）と同じ
_reuse_lock = threading.Lock()
_reuse_cache: dict[tuple[str, str, bool], tuple[float, list[dict]]] = {}


def invalidate_instances() -> None:
    """使い回している一覧を捨てる。起動・停止・載せ替え・アイドル解放・接続の失敗のたびに呼ぶ。"""
    with _reuse_lock:
        _reuse_cache.clear()


def _reuse_enabled() -> bool:
    try:
        from app.models_mgmt.runtime_policy import get_policy

        return bool(get_policy().gateway_reuse_instances)
    except Exception:  # noqa: BLE001 - 設定が読めなければ今のまま（毎回引く）
        return False


def list_instances(*, runtime: str = "", role: str = "", without_llama: bool = False) -> list[dict]:
    """全ローカルランタイムのモデル設定を優先度順で返す。

    without_llama: llama.cpp の分を除く（llama.cpp はモデルごとに systemctl を起動する。呼び出し側がすでに持っているときに二重に問わない）。

    回数と時間を記録する（llm_trace。ゲートウェイの 1 要求の中で何回引き直しているかを数で見るため）。
    設定 gateway_reuse_instances が入のときだけ、1 秒間は同じ引数の結果を使い回す（P1。list_n は実際に引いた回数だけ数える）。
    """
    reuse = _reuse_enabled()
    key = (runtime, role, without_llama)
    if reuse:
        with _reuse_lock:
            hit = _reuse_cache.get(key)
        if hit and time.monotonic() - hit[0] < REUSE_TTL_SECONDS:
            return [dict(item) for item in hit[1]]
    started = time.perf_counter()
    try:
        items = _list_instances(runtime=runtime, role=role, without_llama=without_llama)
    finally:
        llm_trace.note_list_instances((time.perf_counter() - started) * 1000)
    if reuse:
        with _reuse_lock:
            _reuse_cache[key] = (time.monotonic(), [dict(item) for item in items])
    return items


def _list_instances(*, runtime: str = "", role: str = "", without_llama: bool = False) -> list[dict]:
    items: list[dict] = []
    if runtime in ("", LLAMA) and not without_llama:
        items += _llama_instances()
    if runtime in ("", STRATA):
        items += _strata_instances()
    if runtime in ("", MAYA_S):
        items += _maya_s_instances()
    for container in (RADIANCE, SLY_RADIANCE, MLX, SPLASH):
        if runtime in ("", container):
            items += _container_instances(container)
    if role:
        items = [item for item in items if str(item.get("role", "llm")) == role]
    from app.models_mgmt import weights

    for item in items:
        weights.annotate(item)     # 重みの有無の判定はここ 1 か所（選ぶ側は印を読むだけ）
    return items


def llm_instances(*, runtime: str = "", without_llama: bool = False, include_missing: bool = False) -> list[dict]:
    """チャットに使える LLM だけ（embedding/reranker を除く）。

    重みのファイルが無い登録は選択肢に入れない（include_missing=True で含める。登録の一覧・削除の画面用）。
    """
    from app.models_mgmt import weights

    items = list_instances(runtime=runtime, role="llm", without_llama=without_llama)
    return items if include_missing else [item for item in items if weights.usable(item)]


def find(alias: str) -> dict | None:
    return next((item for item in list_instances() if str(item.get("alias")) == alias), None)


def runtime_of(alias: str) -> str:
    item = find(alias)
    return str(item.get("runtime")) if item else ""


def get_instance(alias: str) -> dict:
    item = find(alias)
    if item is None:
        raise KeyError(f"モデル設定が見つかりません: {alias}")
    return module_for(str(item["runtime"])).get_instance(alias)


def taken_elsewhere(alias: str) -> str:
    """別の機械の登録（切の物も）が同じ名前のモデルを持っていれば、断る文。名前だけで振り分けるので、違うモデルが同じ名前だと取り違える。"""
    from app.models_mgmt import nodes

    owner = nodes.holder(alias)
    return f"別の機械「{owner['name']}」に同じ名前のモデルがあります。ほかの名前にしてください" if owner else ""


def answers_to(instance: dict, name: str) -> bool:
    """この登録を指す名前か。Splash は、前の形で使っていた長い名前（配布元/名前:量子化）でも受ける。"""
    return str(instance.get("alias")) == name or (instance.get("runtime") == SPLASH and bool(name) and instance.get("model") == name)


def alias_taken_by_other_runtime(alias: str, runtime: str) -> str:
    """別ランタイムが同じ alias を使っていれば、そのランタイム名を返す。"""
    item = find(alias)
    if item is None:
        return ""
    other = str(item.get("runtime") or "")
    return other if other and other != runtime else ""


def port_taken_by_other_runtime(port: int, runtime: str) -> str:
    for item in list_instances():
        if int(item.get("port") or 0) != int(port):
            continue
        other = str(item.get("runtime") or "")
        if other and other != runtime:
            return other
    return ""


def instance_for_port(port: int) -> dict | None:
    return next((item for item in list_instances() if int(item.get("port") or 0) == int(port)), None)


def endpoint_ports() -> set[int]:
    return {int(item["port"]) for item in list_instances() if item.get("port")}


def residency_key(instance: dict) -> str:
    """ロード実測と GPU リースが共有する同一性キー（ランタイム別プレフィクス付き）。"""
    return module_for(str(instance.get("runtime") or LLAMA)).residency_key(instance)


def residency_key_for_alias(alias: str) -> str:
    item = find(alias)
    if item is None:
        return ""
    return module_for(str(item["runtime"])).residency_key(get_instance(alias))


async def health(alias: str) -> dict:
    item = await asyncio.to_thread(find, alias)
    if item is None:
        return {"ok": False, "status_code": None}
    return await module_for(str(item["runtime"])).health(alias)


async def health_map(instances: list[dict] | None = None) -> dict[str, dict]:
    items = await asyncio.to_thread(list_instances) if instances is None else instances
    states = await asyncio.gather(*(health(str(item["alias"])) for item in items))
    return {str(item["alias"]): state for item, state in zip(items, states, strict=True)}


async def ensure_ready(alias: str, *, timeout_seconds: int = 240) -> bool:
    item = await asyncio.to_thread(find, alias)
    if item is None:
        return False
    from app.models_mgmt import weights

    if not weights.usable(item):
        return False            # 重みのファイルが無い。載せようとしない（失敗の通知は gateway が 1 回だけ出す）
    if not item.get("loaded"):
        from app.models_mgmt import node_only

        if node_only.is_on(alias):
            return False        # 「この PC では動かさない」: 要求による自動起動をしない（別の機械のノードへ回す）
        # Add-on へ GPU を貸している間は起こさない。生成中の隣へ載ると両方落ちる。
        from app.models_mgmt.resource_provider import provider

        if not await provider().wait_returned(timeout=timeout_seconds):
            return False
    from app.models_mgmt import large_model_lifecycle

    # 要求による起動: 利用者の既定の選択（selected_runtime）を変えない（large_model_lifecycle.on_demand_start）
    with large_model_lifecycle.on_demand_start():
        try:
            return await module_for(str(item["runtime"])).ensure_ready(alias, timeout_seconds=timeout_seconds)
        finally:
            if not item.get("loaded"):
                invalidate_instances()    # 起動した（かもしれない）ので、載っている印の古い一覧を捨てる


async def ensure_ready_by_base_url(base_url: str, *, timeout_seconds: int = 240, model: str = "", usage: str = "") -> bool:
    """base_url が管理中のローカルモデルなら起こす。ゲートウェイの URL なら、選択中・指定のモデルを起こす。

    ゲートウェイの URL（…/api/v1/llm/v1）は自分のポートなので、以前はポートから instance が
    見つからず何もしなかった（OpenCode・Nexarch の事前の温めが空振り・段 1・R10）。
    `model` が空・auto なら選択中のランタイムのモデル（gateway.resolve_instance と同じ規則）。
    cloud: のモデルは起こすものが無いので False。別の機械で動く依頼（そこだけが持つモデル・用途 usage の割り当て）も False
    （使わないモデルをこの機械に読み込まない。眠っている機械は、依頼がゲートウェイへ届いた時に起きる）。
    """
    from urllib.parse import urlsplit

    from app.models_mgmt import gateway

    parsed = urlsplit(base_url)
    if parsed.hostname not in ("127.0.0.1", "localhost", "::1"):
        return False
    if gateway.is_gateway_url(base_url):
        if str(model or "").startswith("cloud:"):
            return False
        from app.models_mgmt import node_router, usage_placement

        usage = usage or usage_placement.current_usage()
        try:
            if await asyncio.to_thread(node_router.destination, model, usage) is not None:
                return False
            instance = await asyncio.to_thread(gateway.resolve_instance, model)
        except Exception:  # noqa: BLE001 - 登録が無い・ポート未解決は「温める先が無い」
            return False
        return await ensure_ready(str(instance["alias"]), timeout_seconds=timeout_seconds)
    if not parsed.port:
        return False
    instance = await asyncio.to_thread(instance_for_port, parsed.port)
    if instance is None:
        return False
    return await ensure_ready(str(instance["alias"]), timeout_seconds=timeout_seconds)


def start_instance(alias: str) -> tuple[bool, str]:
    invalidate_instances()
    item = find(alias)
    if item is None:
        return False, f"モデル設定が見つかりません: {alias}"
    from app.models_mgmt import weights

    if not weights.usable(item):
        return False, str(item.get("weights_reason") or weights.MISSING_MESSAGE)
    return module_for(str(item["runtime"])).start_instance(alias)


def cancel_start(alias: str) -> tuple[bool, str]:
    """起動の途中のモデルを止める（利用者が「切り替える」を選んだとき）。起動の操作ロックを待たずに止める。"""
    item = find(alias)
    if item is None:
        return False, f"モデル設定が見つかりません: {alias}"
    module = module_for(str(item["runtime"]))
    cancel = getattr(module, "cancel_start", None)
    return cancel(alias) if cancel else module.stop_instance(alias)


def stop_instance(alias: str) -> tuple[bool, str]:
    invalidate_instances()
    item = find(alias)
    if item is None:
        return False, f"モデル設定が見つかりません: {alias}"
    return module_for(str(item["runtime"])).stop_instance(alias)


def mark_used_by_base_url(base_url: str) -> str | None:
    from app.models_mgmt import llama

    return llama.mark_used_by_base_url(base_url)


async def await_capacity(alias: str, port: int, needed_tokens: int, *,
                         timeout_seconds: float) -> dict[str, Any]:
    """KV プールの空きを待つ。

    llama.cpp uses a shared KV cache.
    """
    if await asyncio.to_thread(runtime_of, alias) == LLAMA:
        from app.models_mgmt import llama

        return await llama.await_capacity(port, needed_tokens, timeout_seconds=timeout_seconds)
    return {"ok": True, "waited_seconds": 0.0, "reason": "capacity-not-tracked"}


def installed_runtimes() -> dict[str, bool]:
    from app.models_mgmt import llama

    from app.models_mgmt import strata, maya_s, mlx, radiance, sly_radiance, splash

    return {LLAMA: llama.is_installed(), STRATA: strata.installed(),
            MAYA_S: maya_s.installed(), RADIANCE: radiance.installed(),
            SLY_RADIANCE: sly_radiance.installed(), MLX: mlx.installed(), SPLASH: splash.installed()}


def adapter_for(runtime: str):
    """ランタイムの Adapter（登録表は llm_adapters）。登録の無い名前は None。"""
    from app.models_mgmt import llm_adapters

    return llm_adapters.get(runtime)
