"""ノードの自己紹介と状態（GET /api/v1/llm/v1/node の本文）を組み立てる。

形は node-agent の `/status`（schema=controldeck-node/1）と同じ語・同じ入れ物に合わせる（node / busy / reason / gpu / server{state・loaded・available・slots} / inflight）。
フルの ControlDeck だけが足す欄（models の詳細・gpu の名前・温度・空き・jobs・power・roles）は足すだけで、node-agent の欄の意味は変えない。
司令塔の読み手は nodes.parse_node_status 1 本（両方の形を同じ平らな形へ直す）。GPU の計測が無い機械では gpu の数値が null になるだけで落ちない。
"""
from __future__ import annotations

import logging
import platform
import socket
import time
from typing import Any

logger = logging.getLogger("control_deck.node_status")

SCHEMA = "controldeck-node/1"      # node-agent と同じ。形の違い（フルか代理か）は node.kind と roles で分ける
KIND_BY_ROLE = {"llm": "chat", "embedding": "embedding", "reranker": "rerank", "asr": "asr", "tts": "tts"}
MB = 1024 * 1024


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) != float("inf") else None


def gpu_section() -> dict:
    """既存の計測（monitoring.collector の GPU 標本）を node-agent の gpu（vendor・busy_percent・vram_*_mb）の形で返す。
    名前・温度・空きは足す欄。読めなければ全部 null（落ちない）。"""
    out: dict = {"vendor": None, "name": None, "busy_percent": None, "vram_used_mb": None, "vram_total_mb": None,
                 "vram_free_mb": None, "temperature_c": None}
    try:
        from app.monitoring.collector import collector

        gpu = (collector.latest or {}).get("gpu") or {}
        if not gpu and getattr(collector, "gpu", None) is not None:
            gpu = collector.gpu.sample() or {}
    except Exception:  # noqa: BLE001 - GPU が読めないだけで状態の口を落とさない
        logger.debug("GPU の標本が読めません", exc_info=True)
        return out
    name = gpu.get("name")
    used, total = _num(gpu.get("vram_used_bytes")), _num(gpu.get("vram_total_bytes"))
    busy = _num(gpu.get("utilization_percent"))
    out.update(vendor=(str(name).split()[0].lower() if name else None), name=str(name) if name else None,
               busy_percent=int(round(busy)) if busy is not None else None,
               vram_used_mb=int(used // MB) if used is not None else None,
               vram_total_mb=int(total // MB) if total else None,
               temperature_c=_num(gpu.get("temperature_c")))
    if used is not None and total:
        out["vram_free_mb"] = max(0, int(total // MB) - int(used // MB))
    return out


def _model_row(item: dict) -> dict:
    role = str(item.get("role") or "llm")
    kind = "vlm" if role == "llm" and item.get("mmproj_path") else KIND_BY_ROLE.get(role, role)
    ctx = item.get("ctx_size")
    dim = item.get("embedding_dim") or item.get("dimensions")
    return {"id": str(item.get("alias") or ""), "kind": kind, "loaded": bool(item.get("loaded")),
            "context_length": int(ctx) if isinstance(ctx, (int, float)) and not isinstance(ctx, bool) else None,
            "embedding_dim": int(dim) if kind == "embedding" and isinstance(dim, (int, float)) and not isinstance(dim, bool) else None,
            "runtime": str(item.get("runtime") or "")}


def models_section() -> list[dict]:
    from app.models_mgmt import local_llm, weights

    try:
        # 重みのファイルが無い登録は、他の機械へ「使えるモデル」として知らせない
        return [_model_row(i) for i in local_llm.list_instances() if i.get("alias") and weights.usable(i)]
    except Exception:  # noqa: BLE001 - 設定の破損で口を落とさない
        logger.warning("モデルの一覧が読めません", exc_info=True)
        return []


def slots_section(items: list[dict]) -> dict:
    """空き枠（total・in_use）。数え方は /models の枠の見積り（parallel_slots）とスケジューラの実行中の数を使い回す。"""
    from app.models_mgmt import local_llm, nodes, parallel_slots

    try:
        instances = [i for i in local_llm.list_instances() if str(i.get("role") or "llm") == "llm"]
        total = sum(parallel_slots.slots_of(i) for i in instances if i.get("loaded")) or max([parallel_slots.slots_of(i) for i in instances] or [1])
        return {"total": int(total), "in_use": int(nodes._local_busy(instances))}  # noqa: SLF001 - この機械の「使用中」の数え方は 1 つ
    except Exception:  # noqa: BLE001
        return {"total": 0, "in_use": 0}


def build(usage: dict | None = None) -> dict:
    """状態の本文。usage はゲートウェイの前景・背景の数（gateway._usage）。"""
    models = models_section()
    loaded = [m["id"] for m in models if m["loaded"]]
    kinds = sorted({m["kind"] for m in models}) or ["chat"]
    usage = usage or {}
    fg, bg = int(usage.get("foreground") or 0), int(usage.get("background") or 0)
    return {
        "schema": SCHEMA,
        "node": {"id": socket.gethostname(), "name": socket.gethostname(), "kind": "controldeck", "os": f"{platform.system().lower()} {platform.release()}".strip(),
                 "version": _app_version(), "roles": sorted(set(kinds) | {"chat"})},
        "busy": False, "reason": None,        # フルの ControlDeck は代理のように使わせない状態（ゲーム中など）を持たない
        "gpu": gpu_section(),
        "server": {"state": "running", "loaded": loaded, "available": sorted(m["id"] for m in models), "slots": slots_section(models)},
        "models": models,
        "inflight": fg + bg,
        "jobs": {"foreground": fg, "background": bg, "last_foreground_at": usage.get("last_foreground_at")},
        "power": {"can_suspend": False, "wake": "none"},
        "time": time.time(),
    }


def _app_version() -> str:
    try:
        from app.integrations.opencode.chat_server import app_version

        return str(app_version())[:12]
    except Exception:  # noqa: BLE001
        return ""
