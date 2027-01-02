"""仕事（ゲートウェイの要求）から自動で RunPod の準備を呼ぶ配線（利用者の決定 2026-12-04「RunPod の操作を一切せずに ControlDeck から」）。

動く条件（すべて満たすときだけ。1 つでも欠ければ RunPod へは回さない）:
  1. 要求のモデルが手元に無い（local_llm に登録が無い。あれば手元で処理する）。
  2. 次のどちらか: (a) 目録の印（runpod.run_models）に「RunPod で動かす」と登録されている
     (b) Hugging Face の「組織/名前」の形で、必要な VRAM の目安が手元の GPU の全体より大きく、お任せが入っている。
  3. 要求が自分で「送ってよい区分」（public・open・dev）を名乗っている（ヘッダ x-control-deck-data-class）。
     区分が分からない要求（OpenCode・アシスタント・外部のクライアントなど、区分を付けない経路）は RunPod へ回さず、断る
     （決まり「分からない区分は断る」。守る区分を名乗る要求はクラウドと同じく手元だけ）。
  4. 費用の守り（runpod_lifecycle.cost_gate・同時 Pod 数・お任せの設定）を prepare の中で必ず通る。
準備が整うまでは既存の「冷えた起動を待つ」と同じ見せ方（ノードは起動中）。同じモデルの準備は 1 つにまとめる（single-flight）。
片付けは runpod_lifecycle（Pod は idle_stop_min で止めて削除・期限切れも削除・Serverless は worker 0 なので endpoint は残す）。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from fastapi import HTTPException

from app.models_mgmt import runpod
from app.models_mgmt.runpod import RunpodError
from app.knowledge import access_gate      # 区分の語の読み方は資料の関所 1 か所（runpod_lifecycle.ensure_public_data と同じ）

logger = logging.getLogger("control_deck.runpod.auto")
_audit_log = logging.getLogger("control_deck.audit")

DATA_CLASS_HEADER = "x-control-deck-data-class"
AUTO_DURATION_MIN = 10.0          # 要求ごとの準備は短い・たまの推論（Serverless）。30 分以上の一括処理は batch（Pod）
_MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}/[A-Za-z0-9][A-Za-z0-9._-]{0,120}")
_inflight: dict[str, asyncio.Task] = {}


def class_of(headers: Any) -> str:
    """要求のヘッダから資料の区分（小文字）。無ければ空（= 分からない）。"""
    return str(headers.get(DATA_CLASS_HEADER, "") or "").strip().lower()[:40]


def is_public(data_class: str) -> bool:
    return access_gate.class_of_name(data_class) == "public"


def is_protected(data_class: str) -> bool:
    return access_gate.class_of_name(data_class) == "protected"


def _local_vram_gb() -> float | None:
    from app.models_mgmt import vram_gate

    card = vram_gate.card_bytes()
    return round(card[1] / 1e9, 1) if card else None


async def trigger_reason(model: str) -> str:
    """RunPod を要る理由（空なら要らない）。registered=目録の印・too_big=手元の GPU の全体より大きい（お任せが入っているとき）。"""
    from app.models_mgmt import runpod_lifecycle

    if runpod.is_run_model(model):
        return "registered"
    if _MODEL_RE.fullmatch(model or "") and runpod.settings()["auto_enabled"]:
        vram = await asyncio.to_thread(_local_vram_gb)
        if vram and runpod_lifecycle.estimate_vram_gb(model) > vram:
            return "too_big"
    return ""


async def _prepare_once(model: str, data_class: str) -> dict:
    from app.models_mgmt import runpod_lifecycle

    task = _inflight.get(model)
    if task is None or task.done():
        task = asyncio.ensure_future(runpod_lifecycle.prepare(model=model, duration_min=AUTO_DURATION_MIN, data_class=data_class))
        _inflight[model] = task
        task.add_done_callback(lambda t, m=model: _inflight.pop(m, None) if _inflight.get(m) is t else None)
    return await asyncio.shield(task)


async def ensure_for_request(model: str, data_class: str) -> str:
    """要求の前に呼ぶ。RunPod を使う準備をした／既にあるなら "prepared"・"ready"、対象外なら ""。
    断るときは HTTPException（区分が分からない・守る区分・費用の守り）。手元で処理できる要求は何もしない。"""
    from app.models_mgmt import local_llm, nodes

    if not model or model == "auto" or model.startswith("cloud:"):
        return ""
    if await asyncio.to_thread(local_llm.find, model) is not None:
        return ""
    serving = await asyncio.to_thread(nodes.nodes_serving, model)
    reason = await trigger_reason(model)
    if not reason:
        return ""
    if not is_public(data_class):
        why = ("守る区分" if is_protected(data_class) else "資料の区分が分からない")
        _audit_log.warning("audit action=runpod.auto.refused model=%s reason=%s result=denied", model[:120], "protected" if is_protected(data_class) else "unknown_class")
        raise HTTPException(status_code=403, detail=f"{why}ので、モデル {model} は RunPod へ回せません。手元のモデルを選ぶか、"
                                                    "送ってよい区分（public・open・dev）を付けて依頼してください")
    from app.models_mgmt import node_router

    if (held := await asyncio.to_thread(node_router.outside_held, model)) is not None:          # 「家の外の AI」の設定（聞いてから・使わない）
        raise held
    if any(runpod.is_runpod_node(n) for n in serving):
        await _wait_pending(serving)
        return "ready"
    try:
        info = await _prepare_once(model, data_class)
    except RunpodError as exc:
        _audit_log.warning("audit action=runpod.auto.declined model=%s reason=%s result=denied", model[:120], reason)
        raise HTTPException(status_code=503, detail=f"RunPod を使えません: {exc}", headers={"Retry-After": "30"}) from exc
    _audit_log.info("audit action=runpod.auto.prepared model=%s reason=%s shape=%s", model[:120], reason, info.get("shape"))
    return "prepared"


async def _wait_pending(serving: list[dict]) -> None:
    """準備中（pending）のノードがあれば、使えるようになるまで待つ（冷えた起動を待つのと同じ。上限は cold_start_wait_s）。"""
    from app.models_mgmt import nodes

    if not any(n.get("pending") for n in serving):
        return
    deadline = asyncio.get_running_loop().time() + float(runpod.settings()["cold_start_wait_s"])
    while asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(2.0)
        if not any(n.get("pending") for n in await asyncio.to_thread(lambda: [x for x in nodes.list_nodes() if x["id"] in {s["id"] for s in serving}])):
            return
