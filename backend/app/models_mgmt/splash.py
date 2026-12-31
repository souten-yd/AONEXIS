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

# いまの居かた（occupancy）。文は、載せ替えを断るときに利用者へそのまま見せる
IDLE = "idle"
STARTING = "Splash が起動している途中です。終わってからやり直してください"
ANSWERING = "Splash が答えている途中です。終わってからやり直してください"
UNREADABLE = "Splash の状態を読めないため、止めませんでした。答えている途中でなければ、画面で止めてからやり直してください"

_booting_until = 0.0                 # AONEXIS が起動してから、受けられるようになるまで（または待つ上限まで）
_weights_bytes = 0                   # 重みを載せていたときの使用量（アイドルで降ろした後、次の要求で要る量の目安）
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
    global _status, _weights_bytes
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
    if result.get("ready") and not result["released"]:
        _weights_bytes = result["memory_bytes"]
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
    # 並んでいる・読んでいる・答えている途中（AONEXIS を通らない要求も含む）
    active = sum(number("scheduler", key) for key in (
        "queued", "waiting_resources", "waiting_prefix", "waiting_mask", "prefilling", "decoding"))
    return {"ready": pick("ready") is True, "waiting": number("admission", "waiting"), "active": active, "context": number("maximum_context_tokens"),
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
    global _status, _booting_until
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
    _booting_until = deadline if running else 0.0
    while running:
        _status = (0.0, "", None)
        if (await engine_status()).get("ready"):
            break
        if time.monotonic() > deadline:
            raise SplashError("Splash が時間内に起動しませんでした")
        await asyncio.sleep(1)
    _status, _booting_until = (0.0, "", None), 0.0
    current = await asyncio.to_thread(node)
    if current is not None:
        await nodes.probe(current)        # 健康確認（30 秒ごと）を待たずに、会話の一覧へ反映する


async def occupancy() -> str:
    """載せ替えのために止めてよいか: ""（動いていない）・IDLE（止めてよい）・STARTING・ANSWERING・UNREADABLE。
    読めない状態を「空いている」とはみなさない。"""
    global _status
    item = await asyncio.to_thread(model)
    if item is None or not item["loaded"]:
        return ""
    from app.models_mgmt import live_stats, nodes

    if live_stats.snapshot(item["port"])["busy"] or nodes.state(item["node_id"]).inflight:
        return ANSWERING
    _status = (0.0, "", None)                    # 数秒前の値で決めない
    status = await engine_status()
    if status.get("waiting") or status.get("active"):
        return ANSWERING
    if not status.get("ready") and time.monotonic() < _booting_until:
        return STARTING
    return IDLE if status else UNREADABLE


def idle_weights_bytes() -> int:
    """アイドルで重みを降ろしている Splash が、次の要求で載せ直す量の目安。載せたままなら 0（使用量に入っている）。"""
    status = _status[2] or {}
    return (_weights_bytes or int(status.get("memory_limit_bytes") or 0)) if status.get("released") else 0


def can_wake(item: dict) -> bool:
    """止まっていて（または起動の途中で）、要求が来れば使えるようになるか。"""
    return bool(item["controllable"]) and (not item["loaded"] or time.monotonic() < _booting_until)


async def start(alias: str, *, on_demand: bool) -> None:
    """ほかの大きなモデルを降ろしてから起動する（画面の操作と、要求による起動の共通の口）。できなければ理由つきの RuntimeError。"""
    from app.models_mgmt import large_model_lifecycle, model_turn
    from app.resources import pressure

    if pressure.acts() and pressure.stage() == pressure.DANGER:      # 圧迫で止めた直後の要求で、また載せない（ほかのモデルは vram_gate が断る）
        raise SplashError(pressure.REFUSE_MESSAGE)
    async with model_turn.starting(RUNTIME, on_demand=on_demand) as turn:
        loaded = (await asyncio.to_thread(model) or {}).get("loaded")
        if not loaded or not (on_demand or (await engine_status()).get("ready")):       # 待つ間に載っていれば何もしない
            await large_model_lifecycle.release_for(RUNTIME)
            await set_running(alias, True)
        turn.ready = True


async def ensure_ready(alias: str, *, node_id: str = "") -> bool:
    """載せ替えなどで止まっている（起動の途中の）Splash を、要求が来たときに起動する。この Splash のモデルでない・もう動いている・
    ここから起動できないときは False。待っても起動できなければ、理由つきの RuntimeError。"""
    item = await asyncio.to_thread(model)
    if item is None or item["alias"] != alias or (node_id and item["node_id"] != node_id) or not can_wake(item):
        return False
    from app.models_mgmt import model_turn

    while item and item["loaded"] and time.monotonic() < _booting_until:      # もう起動している途中。順番には並ばず、終わるのを待つ
        await asyncio.sleep(model_turn.POLL_SECONDS)
        item = await asyncio.to_thread(model)
    if item and item["loaded"]:
        return True
    try:
        await start(alias, on_demand=True)
    except RuntimeError as exc:                     # SplashError・TurnRefused も含む
        logger.warning("Splash を起動できませんでした: %s", exc)
        raise
    return True


async def set_autostart(enabled: bool) -> None:
    item = await asyncio.to_thread(model)
    if item is None or not item["registered"]:
        raise SplashError("自動起動に登録していない Splash です")
    ok, error = await asyncio.to_thread(host.login_service_autostart, SERVICE, enabled)
    if not ok:
        raise SplashError(error or "自動起動の設定を変えられませんでした")
