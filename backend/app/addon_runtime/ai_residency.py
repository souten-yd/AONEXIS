from __future__ import annotations

import asyncio
import time
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request

from app.addon_runtime.auth import RuntimePrincipal, require_runtime_capability
from app.addon_runtime.service import audit_runtime
from app.addons import tokens
from app.models_mgmt import local_llm, resource_provider
from app.models_mgmt.ai_gateway import AITargetUnavailable, resolve_ai_target


router = APIRouter(prefix="/{addon_id}/ai/residency", tags=["addon-runtime-ai-residency"])
AIAuth = Annotated[RuntimePrincipal, Depends(require_runtime_capability("ai.inference"))]
HOLD_TTL_SECONDS = 120
HEARTBEAT_INTERVAL_SECONDS = 30


def _owner(principal: RuntimePrincipal) -> str:
    return f"addon:{principal.addon_id}:{principal.subject}"


def _fresh_credential(principal: RuntimePrincipal) -> dict[str, str | int]:
    token = tokens.issue(
        principal.addon_id,
        subject=principal.subject,
        kind="service",
        actor_user_id=principal.actor_user_id,
        grant_ids=sorted(principal.grant_ids) if principal.grant_ids is not None else None,
        **principal.token_claims(),
    )
    payload = tokens.verify(token, addon_id=principal.addon_id, kind="service")
    return {
        "access_token": token,
        "token_type": "Bearer",
        "token_expires_at": payload["exp"],
    }


def _mark_used(target) -> None:
    """選択中のランタイムの最終利用時刻を更新する（アイドル解放で落とされないように）。"""
    runtime = local_llm.runtime_of(target.model)
    if runtime:
        local_llm.module_for(runtime).mark_used_by_base_url(target.base_url)


async def _managed_text_target(*, wait: bool = True):
    try:
        target = await resolve_ai_target("text.generate", wait=wait)
    except AITargetUnavailable as exc:
        raise HTTPException(status_code=503, detail="text.generate target is unavailable") from exc
    return target


@router.post("/holds", status_code=201)
async def create_hold(request: Request, principal: AIAuth):
    """Keep the Host-selected LLM warm for a live conversational session.

    Holds are short, renewable and in-memory. Rolling the service credential in
    the same heartbeat lets multi-hour voice/meeting sessions continue without
    making the original Add-on service token long-lived.
    """
    target = await _managed_text_target()
    if not target.gateway_managed:
        return {
            "held": False,
            "hold_id": None,
            "reason": "runtime_manages_residency",
            "heartbeat_interval_seconds": 0,
            "expires_at": None,
        }
    # 選択中のランタイム（llama.cpp・Strata・Maya・Radiance）を local_llm 経由で温める（以前は llama.cpp 固定で Strata は 503）
    if not await local_llm.ensure_ready(target.model, timeout_seconds=180):
        raise HTTPException(status_code=503, detail="AI model failed to become ready")
    instance = await asyncio.to_thread(local_llm.get_instance, target.model)
    residency_key = local_llm.residency_key(instance)
    provider = resource_provider.provider()
    hold_id = provider.create_residency_hold(
        residency_key,
        _owner(principal),
        ttl_seconds=HOLD_TTL_SECONDS,
    )
    _mark_used(target)
    expires_at = int(time.time()) + HOLD_TTL_SECONDS
    audit_runtime(
        request,
        principal,
        "addon.runtime.ai.residency.hold",
        "ai_gateway",
        "text.generate",
        {"held": True},
    )
    return {
        "held": True,
        "hold_id": hold_id,
        "reason": "session_hold",
        "heartbeat_interval_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "expires_at": expires_at,
        **_fresh_credential(principal),
    }


@router.post("/holds/{hold_id}/renew")
async def renew_hold(hold_id: str, request: Request, principal: AIAuth):
    if not hold_id.startswith("hold:") or len(hold_id) > 80:
        raise HTTPException(status_code=404, detail="residency hold not found")
    target = await _managed_text_target(wait=False)      # 読み込みを待つと、延ばす前に期限（120 秒）が切れる
    if not target.gateway_managed:
        raise HTTPException(status_code=409, detail="selected runtime does not use ControlDeck residency holds")
    provider = resource_provider.provider()
    if not provider.renew_residency_hold(
        hold_id,
        _owner(principal),
        ttl_seconds=HOLD_TTL_SECONDS,
    ):
        raise HTTPException(status_code=404, detail="residency hold expired or was not found")
    _mark_used(target)
    expires_at = int(time.time()) + HOLD_TTL_SECONDS
    return {
        "held": True,
        "hold_id": hold_id,
        "reason": "session_hold",
        "heartbeat_interval_seconds": HEARTBEAT_INTERVAL_SECONDS,
        "expires_at": expires_at,
        **_fresh_credential(principal),
    }


@router.delete("/holds/{hold_id}")
async def release_hold(hold_id: str, request: Request, principal: AIAuth):
    if not hold_id.startswith("hold:") or len(hold_id) > 80:
        raise HTTPException(status_code=404, detail="residency hold not found")
    released = resource_provider.provider().release_residency_hold(
        hold_id,
        _owner(principal),
    )
    audit_runtime(
        request,
        principal,
        "addon.runtime.ai.residency.release",
        "ai_gateway",
        "text.generate",
        {"released": released},
    )
    return {"released": released, "hold_id": hold_id}
