"""この Mac で動く Splash（Apple シリコン用の推論サーバー）を、ほかのランタイムと同じ画面で扱う。

要求の通り道は変えない: Splash は「手元のノード」（nodes.py・127.0.0.1・鍵あり・home_lan）として登録し、ゲートウェイが
node_router で振る。ここは、その登録のうち**この機械の中で動くもの**を見つけ、状態・起動と停止・自動起動を足すだけ。
OS の操作（常駐の登録）は platforms の `login_service*` を通す。持たない OS では `model()` が None になり、何も増えない。
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any
from urllib.parse import urlsplit

from app.platforms import host

logger = logging.getLogger("control_deck.splash")

RUNTIME = "splash"
LABEL = "Splash"
SERVICE = "llm"                      # 自動起動の登録の名前（deploy/macos/service.sh install llm）
STATUS_TTL_SECONDS = 2.0
START_TIMEOUT_SECONDS = 120.0

_starting = asyncio.Lock()
_status: tuple[float, str, dict | None] = (0.0, "", None)


class SplashError(RuntimeError):
    pass


def node() -> dict | None:
    """この機械の中で動く Splash の登録。手元と認められていないもの・無効にしたものは扱わない。"""
    if not host.has_login_services:
        return None
    from app.models_mgmt import nodes

    return next((n for n in nodes.list_nodes() if is_ours(n)), None)


def is_ours(item: dict) -> bool:
    from app.models_mgmt import nodes

    return (host.has_login_services and item.get("kind") == "mac" and bool(item.get("enabled", True)) and not item.get("provider")
            and nodes._is_loopback(urlsplit(str(item.get("base_url") or "")).hostname or "")  # noqa: SLF001 - 判定は nodes の 1 か所
            and nodes.is_hand(item))


def port_of(item: dict) -> int:
    parsed = urlsplit(str(item["base_url"]))
    return parsed.port or (443 if parsed.scheme == "https" else 80)


def short_name(alias: str) -> str:
    """配布元と -GGUF を除いた名前（「unsloth/X-GGUF:UD-Q4_K_XL」→「X」）。"""
    return alias.split(":", 1)[0].rsplit("/", 1)[-1].removesuffix("-GGUF")


def quantization(alias: str) -> str:
    return alias.split(":", 1)[1] if ":" in alias else ""


def model() -> dict | None:
    """登録してあるモデル 1 つの、止まっていても分かる情報。Splash は 1 つの常駐で 1 モデルを持つ。"""
    item = node()
    alias = next(iter((item or {}).get("models") or []), "")
    if not item or not alias:
        return None
    from app.models_mgmt import nodes

    service = host.login_service(SERVICE)
    return {"alias": str(alias), "runtime": RUNTIME, "name": short_name(str(alias)), "quantization": quantization(str(alias)),
            "node_id": item["id"], "port": port_of(item), "slots": nodes.slots_total(item),
            "registered": bool(service.get("installed")), "controllable": bool(service.get("installed") and service.get("operable")),
            "autostart": bool(service.get("autostart")),
            # 常駐に登録していない（手で動かしている）ときは、健康確認の結果で見る
            "loaded": bool(service.get("running")) if service.get("installed") else nodes.is_available(item)}


async def engine_status() -> dict:
    """Splash 自身の状態（/status）から、画面に要る分だけ。読めなければ空。"""
    global _status
    item = await asyncio.to_thread(node)
    if item is None:
        return {}
    now = time.monotonic()
    if _status[1] == item["id"] and _status[2] is not None and now - _status[0] < STATUS_TTL_SECONDS:
        return _status[2]
    from app.models_mgmt import nodes

    base = str(item["base_url"])
    async with nodes.http_client(item, base, timeout=1.5) as client:
        code, body, _ = await nodes._get(client, nodes._root(base) + "/status", nodes.auth_headers(item), 1.5)  # noqa: SLF001
    result = parse_status(body) if code == 200 else {}
    _status = (now, item["id"], result)
    return result


def parse_status(body: Any) -> dict:
    def pick(*path: str) -> Any:
        value = body
        for key in path:
            value = value.get(key) if isinstance(value, dict) else None
        return value if not isinstance(value, bool) or path[-1] in ("ready", "released", "restoring") else None

    def number(*path: str) -> int:
        value = pick(*path)
        return int(value) if isinstance(value, (int, float)) else 0

    if not isinstance(body, dict):
        return {}
    released = pick("weights", "released") is True
    return {"ready": pick("ready") is True, "waiting": number("admission", "waiting"), "context": number("maximum_context_tokens"),
            "memory_bytes": number("memory_actual", "current_bytes"),
            "memory_limit_bytes": number("memory_governor", "limit_bytes"),
            "idle_release_seconds": number("weights", "idle_release_seconds"), "released": released}


async def endpoint() -> dict | None:
    """稼働中の 1 行（capacity の endpoints と同じ形）。止まっていれば None。"""
    item = await asyncio.to_thread(model)
    if item is None or not item["loaded"]:
        return None
    from app.models_mgmt import live_stats

    status = await engine_status()
    stats = live_stats.snapshot(item["port"])
    slots, context = item["slots"], int(status.get("context") or 0)
    return {"id": f"{RUNTIME}:{item['alias']}", "label": item["name"], "port": item["port"], "running_alias": item["alias"],
            "runtime": RUNTIME, "available": bool(status.get("ready")), "slots": slots, "busy": min(slots, stats["busy"]),
            "ctx_total": context, "ctx_used": 0, "ctx_free": context, "usable": context,
            "deferred": int(status.get("waiting") or 0), "accepting": stats["busy"] < slots,
            "tokens_per_second": stats["tokens_per_second"], "tokens_per_second_single": stats["tokens_per_second_single"],
            "phase": stats["phase"], "prefill_tokens_per_second": stats["prefill_tokens_per_second"],
            "prefilling": stats["prefilling"], "prompt_tokens": 0, "prompt_tokens_done": 0, "timed_by_controldeck": True,
            "ctx_active": live_stats.last_context(item["port"]), "memory_released": bool(status.get("released"))}


async def detail() -> dict | None:
    """個別設定の画面用。"""
    item = await asyncio.to_thread(model)
    if item is None:
        return None
    from app.models_mgmt.runtime_policy import get_policy

    status = await engine_status() if item["loaded"] else {}
    return {**item, "status": status, "selected": (await asyncio.to_thread(get_policy)).selected_runtime == RUNTIME}


async def list_models() -> list[dict]:
    """Models の一覧の行（provider_adapters.list_models と同じ形）。"""
    item = await asyncio.to_thread(model)
    if item is None:
        return []
    status = await engine_status() if item["loaded"] else {}
    return [{"id": item["alias"], "name": item["name"], "size_bytes": 0, "modified_at": "", "loaded": item["loaded"],
             "details": {"runtime": RUNTIME, "port": item["port"], "display_name": item["name"], "quantization": item["quantization"],
                         "vision_enabled": False, "controllable": item["controllable"],
                         "memory_bytes": int(status.get("memory_bytes") or 0), "memory_released": bool(status.get("released"))}}]


async def set_running(alias: str, running: bool) -> None:
    """起動は、要求を受けられるようになるまで待つ。"""
    global _status
    item = await asyncio.to_thread(model)
    if item is None or item["alias"] != alias:
        raise SplashError("この Splash のモデルは登録されていません")
    if not item["controllable"]:
        raise SplashError("この環境からは Splash を起動・停止できません（自動起動に登録していないか、AONEXIS が隔離した環境で動いています）")
    ok, error = await asyncio.to_thread(host.login_service_run, SERVICE, running)
    if not ok:
        raise SplashError(error or "Splash を操作できませんでした")
    from app.models_mgmt import nodes

    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while running:
        _status = (0.0, "", None)
        if (await engine_status()).get("ready"):
            break
        if time.monotonic() > deadline:
            raise SplashError("Splash が時間内に起動しませんでした")
        await asyncio.sleep(1)
    _status = (0.0, "", None)
    current = await asyncio.to_thread(node)
    if current is not None:
        await nodes.probe(current)        # 健康確認（30 秒ごと）を待たずに、会話の一覧へ反映する


async def release() -> None:
    """同じメモリを使う大きなモデルを載せる前に、止める（重みを降ろしていても、次の要求で載り直すので止める）。
    答えている途中・止められない環境では、理由つきで断る。"""
    row = await endpoint()
    if row is None:
        return
    if row["busy"] or row["deferred"]:
        raise RuntimeError("Splash が答えている途中です。終わってからやり直してください")
    try:
        await set_running(row["running_alias"], False)
    except SplashError as exc:
        raise RuntimeError(str(exc)) from exc


async def ensure_ready(alias: str) -> bool:
    """載せ替えなどで止まっている Splash を、要求が来たときに起動する。ほかの大きなモデルは先に降ろす。"""
    from app.models_mgmt import large_model_lifecycle

    item = await asyncio.to_thread(model)
    if item is None or item["alias"] != alias or item["loaded"] or not item["controllable"]:
        return False
    async with _starting:
        if (await asyncio.to_thread(model) or {}).get("loaded"):
            return True
        try:
            await large_model_lifecycle.release_for(RUNTIME)
            await set_running(alias, True)
        except RuntimeError as exc:                 # SplashError も含む
            logger.warning("Splash を起動できませんでした: %s", exc)
            return False
    return True


async def set_autostart(enabled: bool) -> None:
    item = await asyncio.to_thread(model)
    if item is None or not item["registered"]:
        raise SplashError("自動起動に登録していない Splash です")
    ok, error = await asyncio.to_thread(host.login_service_autostart, SERVICE, enabled)
    if not ok:
        raise SplashError(error or "自動起動の設定を変えられませんでした")
