from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import json
import logging
import types

import httpx
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.addon_runtime.auth import RuntimePrincipal, require_runtime_capability
from app.addon_runtime.service import audit_runtime
from app.models_mgmt.ai_gateway import AIModelRejected, AITargetUnavailable, addon_selectable_models, resolve_addon_model, capability_available, resolve_ai_target, local_capability_available, require_local_target
from app.models_mgmt import generation_provenance, llm_admission, llm_trace, media_parts
from app.models_mgmt.runtime_provider import RuntimeChatRequest, RuntimeProviderError, RuntimeChunk, provider_for_base_url


_log = logging.getLogger(__name__)
router = APIRouter(prefix="/{addon_id}/ai")
AIAuth = Annotated[RuntimePrincipal, Depends(require_runtime_capability("ai.inference"))]

MAX_REQUEST_JSON_BYTES = 12 * 1024 * 1024
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGES = 4
MAX_RESPONSE_SCHEMA_BYTES = 64 * 1024
_IMAGE_PREFIXES = (
    "data:image/png;base64,",
    "data:image/jpeg;base64,",
    "data:image/webp;base64,",
)


class RuntimeAIRequest(BaseModel):
    """Provider-neutral bounded request from an Add-on to ControlDeck AI."""

    model_config = ConfigDict(extra="forbid")

    capability: Literal["text.generate", "vision.analyze"]
    messages: list[dict[str, Any]] = Field(min_length=1, max_length=32)
    response_format: dict[str, Any] | None = None
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int = Field(default=2048, ge=1, le=8192)
    timeout_seconds: int = Field(default=120, ge=1, le=300)
    thinking: StrictBool = False
    local_only: StrictBool = False
    require_provenance: StrictBool = False
    # 任意: ControlDeck に登録された手元の LLM の alias（GET …/ai/models の alias）。無ければ既定の選択。
    model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")

    @model_validator(mode="after")
    def validate_bounds(self) -> "RuntimeAIRequest":
        if self.require_provenance and not self.local_only:
            raise ValueError("provenance requires local_only")
        try:
            encoded = json.dumps(self.messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("messages はJSON化可能な値にしてください") from exc
        if len(encoded) > MAX_REQUEST_JSON_BYTES:
            raise ValueError("AI request が大きすぎます")
        self.messages = media_parts.only_text_and_own_images(self.messages)
        if self.response_format is not None:
            try:
                schema = json.dumps(self.response_format, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise ValueError("response_format はJSON化可能な値にしてください") from exc
            if len(schema) > MAX_RESPONSE_SCHEMA_BYTES:
                raise ValueError("response_format が大きすぎます")

        image_count = 0
        total_image_bytes = 0
        for message in self.messages:
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "image_url":
                    continue
                image_count += 1
                if image_count > MAX_IMAGES:
                    raise ValueError(f"画像は最大{MAX_IMAGES}枚です")
                image_url = part.get("image_url")
                url = str(image_url.get("url") if isinstance(image_url, dict) else "")
                prefix = next((value for value in _IMAGE_PREFIXES if url.startswith(value)), None)
                if prefix is None:
                    raise ValueError("画像入力はbounded data URLだけを使用できます")
                try:
                    raw = base64.b64decode(url[len(prefix):], validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError("画像data URLのbase64が不正です") from exc
                if not raw or len(raw) > MAX_IMAGE_BYTES:
                    raise ValueError("画像1枚は2MiB以内にしてください")
                total_image_bytes += len(raw)
                if total_image_bytes > MAX_TOTAL_IMAGE_BYTES:
                    raise ValueError("画像入力の合計は8MiB以内にしてください")
        if self.capability == "vision.analyze" and image_count == 0:
            raise ValueError("vision.analyze には画像入力が必要です")
        return self


def _runtime_request(body: RuntimeAIRequest, target) -> RuntimeChatRequest:
    return RuntimeChatRequest(
        base_url=target.base_url,
        model=target.model,
        messages=body.messages,
        temperature=body.temperature,
        max_tokens=body.max_tokens,
        thinking=body.thinking,
        disable_thinking=not body.thinking,
        response_format=body.response_format,
        timeout_seconds=body.timeout_seconds,
        local_only=body.local_only,
    )


async def _target_for(body: RuntimeAIRequest):
    """既定の選択か、Add-on が名指ししたモデル（登録済み・手元のものだけ。それ以外は 400/403）。"""
    if not body.model:
        return await resolve_ai_target(body.capability)
    try:
        return await asyncio.to_thread(resolve_addon_model, body.model, body.capability)
    except AIModelRejected as exc:
        raise HTTPException(status_code=exc.status, detail=exc.reason) from exc


@router.get("/models")
async def ai_models(principal: AIAuth):
    """Add-on が `model` に指定できる手元の LLM の一覧（表示名・alias・runtime・起動中か・思考と画像の対応・文脈の長さ）。"""
    del principal
    return {"models": await asyncio.to_thread(addon_selectable_models)}


@router.get("/capabilities")
async def ai_capabilities(principal: AIAuth):
    del principal
    return {
        capability: {
            "available": await capability_available(capability),
            "stream": capability == "text.generate",
            "request_options": {"thinking": {"default": False}, "local_only": {"default": False, "supported": True}, "require_provenance": {"default": False, "supported": True, "requires_local_only": True}},
            "local_only_available": await local_capability_available(capability),
        }
        for capability in ("text.generate", "vision.analyze")
    }


async def _admit_for_addon(alias: str, request: Request, *, ready_error, busy_error):
    """P4: Add-on の生成の受け入れ（llm_admission.admit）。待ちの上限（internal_admission_max_wait_sec）を超えたら busy_error。"""
    from app.models_mgmt.runtime_policy import get_policy

    limit = float(get_policy().internal_admission_max_wait_sec)
    try:
        return await llm_admission.admit(alias, request, ready_timeout=180, wait_limit=limit, ready_error=ready_error)
    except TimeoutError:
        llm_trace.count_admit("refused")
        raise busy_error() from None


def _is_outside_server() -> bool:
    """このプロセスの broker に GPU の機器が 1 つも無い＝サーバー（main.py の機器の更新ループ）でない（CLI など）。"""
    from app.resources.broker import broker

    return not broker.devices.list()


async def _early_provenance(target, require_provenance: bool):
    """起動前の「選んだ構成」の記録。モデルが止まっている（起動の記録がまだ無い・設定が変わった）ときは
    ここで断らず、受け入れと ensure_ready のあとで取り直す（止まったモデルを起こせなくなる 502 を防ぐ）。
    ゲートウェイ管理でない・サーバーの外から呼ぶ道は、起こす処理を通らないので従来どおりここで断る。"""
    if not require_provenance:
        return None
    try:
        return await asyncio.to_thread(generation_provenance.configured, target)
    except AITargetUnavailable:
        if target.gateway_managed and not _is_outside_server():
            return None
        raise


async def _complete_via_server_gateway(target, runtime_request: RuntimeChatRequest, provider, selected):
    """CLI など、サーバーの外から呼ばれたとき: GPU の調停はサーバーだけが持つので、同じ要求を手元のサーバーの
    AI ゲートウェイ（loopback）へ HTTP で送る。行き先の保証は落とさない:
    ① 送る前に require_local_target（ゲートウェイ管理・loopback・Host 登録のローカルのモデル）② local_only の要求は
    機密の印（runtime_provider._request_headers が付ける）で送り、ゲートウェイは手元のノード以外へ振り分けない
    ③ local_only の送り先は loopback の check_destination が確かめる。新しい外への道ではない。サーバーが無ければ断る。"""
    from app.models_mgmt import gateway as llm_gateway

    await asyncio.to_thread(require_local_target, target)
    gateway_url = llm_gateway.base_url()
    gateway_provider = provider_for_base_url(gateway_url)
    sent = dataclasses.replace(runtime_request, base_url=gateway_url, pre_admitted=False)
    proof = await asyncio.to_thread(generation_provenance.capture, target, selected) if selected else None
    try:
        content = await gateway_provider.complete(sent)
    except (OSError, httpx.TransportError) as exc:
        raise AITargetUnavailable(
            "このプロセスに GPU の割り当ての機器が登録されていません（CLI など、サーバーの外から呼んでいる可能性）。"
            "サーバーも応答しないため実行できません。AONEXIS のサーバーを起動してください") from exc
    except RuntimeProviderError as exc:
        if "connect" in str(exc).lower() or "接続" in str(exc):
            raise AITargetUnavailable(
                "このプロセスに GPU の割り当ての機器が登録されていません（CLI など、サーバーの外から呼んでいる可能性）。"
                "サーバーにも接続できません") from exc
        raise
    if proof is not None and await asyncio.to_thread(generation_provenance.capture, target, selected) != proof:
        raise AITargetUnavailable("local generation identity changed during inference")
    return content, proof


def _addon_usage(request: Request) -> str:
    """Add-on 用 AI の用途（addon:<id>。usage_placement の用途ごとの割り当てが使う）。"""
    addon_id = str((getattr(request, "path_params", None) or {}).get("addon_id") or "")
    return f"addon:{addon_id}" if addon_id else "addon"


def _usage_of(request: Request) -> str:
    """この部品を通る生成の用途。Add-on からの要求は addon:<id>、知識・特許・Project Lab などサーバー内の処理は呼び出し元の用途（調査など）。"""
    from app.models_mgmt import usage_placement

    if (getattr(request, "path_params", None) or {}).get("addon_id"):
        return _addon_usage(request)
    usage = usage_placement.current_usage(skip=(__name__,))
    return usage if usage != "other" else "addon"


def _refuse_when_off(request: Request) -> None:
    """用途の入切（models_mgmt/llm_tasks）。Add-on の AI を切っていれば 403。"""
    from app.models_mgmt import llm_tasks

    reason = llm_tasks.off_reason(_addon_usage(request))
    if reason:
        raise HTTPException(status_code=403, detail=reason)


async def _complete_via_nodes(target, runtime_request: RuntimeChatRequest, request: Request, *, allow_local: bool = False):
    """「この PC では動かさない」（models_mgmt/node_only.py）のモデル: この PC の受け入れ・起動を通さず、ゲートウェイと同じ振り分け
    （node_router）で別の機械のノードへ送る。ノードが使えなければ 503 + Retry-After（HTTPException のまま通す。この PC へは落とさない）。
    守る資料（local_only）は手元のノードだけ。来歴は node_proof（どのノードが答えたか）。"""
    from app.models_mgmt import gateway as llm_gateway
    from app.models_mgmt import node_router

    if not hasattr(request, "state"):
        request.state = types.SimpleNamespace()     # Job・サーバー内の処理が渡す代わりの request は、接続を見る口しか持たない
    confidential = bool(runtime_request.local_only or runtime_request.confidential)
    payload = provider_for_base_url(llm_gateway.base_url())._payload(runtime_request, stream=False)  # noqa: SLF001 - ゲートウェイ宛と同じ本文の形
    payload["model"] = await asyncio.to_thread(llm_gateway.settle_auto, target.model)
    usage = _usage_of(request)
    plan = await node_router.plan_with_wake(payload["model"], "batch", confidential, "", usage=usage, asked=target.model)
    plan = await node_router.guard_external(request, payload, plan)
    if plan is None and allow_local:
        return None             # 用途の割り当てにノードが関わらない: 従来どおりこの PC
    response = await node_router.dispatch(request, payload, plan or [], confidential=confidential, usage=usage)
    if response is None:        # 用途の割り当て「優先」で、先頭の機械が使えず、この PC の番になった
        if allow_local:
            return None
        # node_only なら plan に手元の機械は入らない。入ったら設計の誤り（この PC へは落とさない）
        raise HTTPException(status_code=503, detail="別の機械のノードが使えません（この PC へは回しません）", headers={"Retry-After": "30"})
    try:
        if response.status_code >= 300:
            fields = upstream_error_fields(_json_body(response.body))
            raise RuntimeProviderError(fields.get("message") or f"ノードがエラーを返しました（{response.status_code}）",
                                       status=response.status_code if 400 <= response.status_code < 500 else 0,
                                       upstream=fields or None, retry_after=str(response.headers.get("retry-after") or ""))
        body = json.loads(response.body)
        content = str(body["choices"][0]["message"].get("content") or "")
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        raise RuntimeProviderError("ノードの応答の形式が不正です") from exc
    chosen = str(getattr(request.state, "node_chosen", "") or "")
    return content, generation_provenance.node_proof(chosen, target.model) if chosen else None


async def _complete_with_host_admission(
    target,
    runtime_request: RuntimeChatRequest,
    request: Request,
    require_provenance: bool = False,
) -> tuple[str, dict[str, str] | None]:
    from app.models_mgmt import node_only

    from app.models_mgmt import usage_placement

    forced = node_only.via_nodes(target.model)
    if forced or usage_placement.wants_nodes(_usage_of(request)):
        placed = await _complete_via_nodes(target, runtime_request, request, allow_local=not forced)
        if placed is not None:
            return placed
    selected = await _early_provenance(target, require_provenance)
    provider = provider_for_base_url(target.base_url)
    if not target.gateway_managed:
        return await provider.complete(runtime_request), None
    if _is_outside_server():
        return await _complete_via_server_gateway(target, runtime_request, provider, selected)

    # Managed local models must obey the exact same Broker lease/yield path as /api/v1/llm/v1.
    # Add-ons do not acquire a second GPU lease themselves for this Host-owned
    # inference; the selected LLM remains owner=llm:<alias> inside ControlDeck.
    from app.models_mgmt import gateway as llm_gateway
    from app.models_mgmt import local_llm

    adapter = None
    lease_id = ""
    renew = None
    admission = None
    try:
        if llm_admission.enabled():
            # P4（設定 internal_admission が入のとき）: ゲートウェイと同じ受け入れ（載せ替えの順番・借り受け・起動の確認）
            admission = await _admit_for_addon(
                target.model, request,
                ready_error=lambda: HTTPException(status_code=503, detail="AIモデルの起動に失敗しました",
                                                  headers={"Retry-After": "5"}),
                busy_error=lambda: HTTPException(status_code=503, detail="AIモデルが載せ替えか GPU の貸し出しの最中です",
                                                 headers={"Retry-After": "5"}))
        else:
            llm_admission.shadow(target.model)
            adapter, lease_id, renew = await llm_gateway._acquire_gateway_lease(target.model, request)
            if not await local_llm.ensure_ready(target.model, timeout_seconds=180):
                raise HTTPException(
                    status_code=503,
                    detail="AIモデルの起動に失敗しました",
                    headers={"Retry-After": "5"},
                )
        runtime_request.pre_admitted = True       # この中の provider は二重に受け入れない
        if runtime_request.local_only:
            await asyncio.to_thread(require_local_target, target)
        if require_provenance and selected is None:
            selected = await asyncio.to_thread(generation_provenance.configured, target)
        proof = await asyncio.to_thread(generation_provenance.capture, target, selected) if selected else None
        content = await provider.complete(runtime_request)
        if proof is not None and await asyncio.to_thread(generation_provenance.capture, target, selected) != proof:
            raise AITargetUnavailable("local generation identity changed during inference")
        return content, proof
    finally:
        if admission is not None:
            await admission.release()
        elif adapter is not None and lease_id and renew is not None:
            await llm_gateway._release_gateway_lease(adapter, lease_id, renew)


class AIReleaseRequest(BaseModel):
    """What the caller needs, so ControlDeck can tell whether the turn is enough.

    Generic on purpose: a byte count, not a workload description. The caller
    knows how much it measured itself needing; ControlDeck knows what is
    resident. Neither has to learn the other's vocabulary.
    """

    model_config = ConfigDict(extra="forbid")

    required_bytes: int = Field(default=0, ge=0, le=2**50)


async def _admitted_free_bytes() -> int:
    from app.resources.broker import broker

    snapshot = await broker.snapshot()
    return max((int(device.get("admitted_free_bytes") or 0)
                for device in snapshot.get("devices", [])), default=0)


@dataclass(frozen=True)
class ProvenanceChunk:
    provenance: dict[str, str]
    type: Literal["provenance"] = "provenance"


async def _stream_with_host_admission(
    target,
    runtime_request: RuntimeChatRequest,
    request: Request,
    require_provenance: bool = False,
) -> AsyncIterator[RuntimeChunk | ProvenanceChunk]:
    """Stream through the same Host-owned admission path as normal chat.

    The lease is held only for the LLM stage and is always returned when the
    caller disconnects/cancels or the provider finishes. Add-ons never receive
    provider/model identity or a raw provider credential.
    """
    from app.models_mgmt import node_only

    from app.models_mgmt import usage_placement

    forced = node_only.via_nodes(target.model)
    if forced or usage_placement.wants_nodes(_usage_of(request)):
        # 別の機械のノードへは 1 回の応答として受け、1 つの塊で返す（ノードのストリームを中継する道は Add-on 用 AI には無い）
        placed = await _complete_via_nodes(target, runtime_request, request, allow_local=not forced)
        if placed is not None:
            content, proof = placed
            yield RuntimeChunk("content", content)
            if proof is not None:
                yield ProvenanceChunk(proof)
            return
    selected = await _early_provenance(target, require_provenance)
    provider = provider_for_base_url(target.base_url)
    if not target.gateway_managed:
        async for chunk in provider.stream_chat(runtime_request):
            yield chunk
        return

    from app.models_mgmt import gateway as llm_gateway
    from app.models_mgmt import local_llm

    adapter = None
    lease_id = ""
    renew = None
    admission = None
    try:
        if llm_admission.enabled():
            admission = await _admit_for_addon(
                target.model, request,
                ready_error=lambda: RuntimeProviderError("AI model failed to become ready"),
                busy_error=lambda: RuntimeProviderError("AI model is being swapped or lent to an add-on; try again later"))
        else:
            llm_admission.shadow(target.model)
            adapter, lease_id, renew = await llm_gateway._acquire_gateway_lease(target.model, request)
            if not await local_llm.ensure_ready(target.model, timeout_seconds=180):
                raise RuntimeProviderError("AI model failed to become ready")
        runtime_request.pre_admitted = True       # この中の provider は二重に受け入れない
        if runtime_request.local_only:
            await asyncio.to_thread(require_local_target, target)
        if require_provenance and selected is None:
            selected = await asyncio.to_thread(generation_provenance.configured, target)
        proof = await asyncio.to_thread(generation_provenance.capture, target, selected) if selected else None
        async for chunk in provider.stream_chat(runtime_request):
            yield chunk
        if proof is not None:
            if await asyncio.to_thread(generation_provenance.capture, target, selected) != proof:
                raise AITargetUnavailable("local generation identity changed during inference")
            yield ProvenanceChunk(proof)
    finally:
        if admission is not None:
            await admission.release()
        elif adapter is not None and lease_id and renew is not None:
            await llm_gateway._release_gateway_lease(adapter, lease_id, renew)


@router.post("/release")
async def ai_release(request: Request, principal: AIAuth, body: AIReleaseRequest | None = None):
    """Accept a consumer's declaration that its AI turn is over.

    Generic for any add-on holding `ai.inference`: an add-on that needs the GPU
    for its own work right after an AI step has no other way to say so, because
    model lifetime belongs to ControlDeck.

    This is a request, not a command. ControlDeck refuses whenever its own chat,
    an OpenCode session, or another add-on is still using the shared model, and
    reports the reason so the caller can explain the outcome instead of hitting
    an anonymous out-of-memory later.
    """
    from app.models_mgmt import resource_provider

    try:
        target = await resolve_ai_target("text.generate", wait=False)
    except AITargetUnavailable:
        released, reason, freed = True, "no_ai_target", 0
    else:
        if not target.gateway_managed:
            released, reason, freed = False, "runtime_not_gateway_managed", 0
        elif target.loading:
            # ほかの誰かのために読み込んでいる途中。終わるのを待たず、途中で止めもしない。
            released, reason, freed = False, "model_loading", 0
        else:
            from app.models_mgmt.runtime_policy import get_policy

            provider = resource_provider.provider()
            owner = f"addon:{principal.addon_id}"
            if get_policy().addon_gpu.mode == "llm_first":
                # 利用者が「LLM を降ろさない」を選んでいる。Add-on は RAM で動く。
                released, reason, freed = False, "llm_first", 0
            else:
                released, reason, freed = await provider.release_on_request(lend_to=owner)
            # embedding / reranker は既定では降ろさない。小さく、RAG が常時
            # 使うので、毎回外すのは無駄な載せ替えになる。ただし小さいことと
            # 無害であることは違う: 1.16GB の embedding が載っているだけで、
            # 33.35GB を要る画像モデルが 34.2GB のカードに入らなくなる。
            # 足りないと分かったときだけ、そこまで降ろす。
            required = int(body.required_bytes) if body else 0
            if released and required and await _admitted_free_bytes() < required:
                escalated, escalated_reason, extra = await provider.release_on_request(
                    include_helpers=True, lend_to=owner
                )
                if escalated and extra:
                    reason = "released_with_helpers"
                    freed += extra
                elif not escalated and escalated_reason not in {"already_released"}:
                    reason = escalated_reason

    audit_runtime(
        request,
        principal,
        "addon.runtime.ai.release",
        "ai_gateway",
        "release",
        {"released": released, "reason": reason},
    )
    return {"released": released, "reason": reason, "freed_bytes": freed}


def _json_body(content: bytes) -> Any:
    try:
        return json.loads(content)
    except (ValueError, TypeError):
        return None


def _complete_failure(exc: Exception) -> HTTPException:
    """生成の失敗を Add-on へ返す形にする。上流（ランタイム・ノード）が 4xx を返したときは 502 にまとめず、同じ状態で
    code・message・n_prompt_tokens・n_ctx を渡す（context_length_exceeded は 400 のまま。429 は Retry-After つきの「混んでいる」）。
    記録にもこの項目だけを残す（入力の本文・秘密は出さない）。"""
    status = int(getattr(exc, "status", 0) or 0)
    upstream = getattr(exc, "upstream", None) or {}
    if 400 <= status < 500:
        _log.warning("addon ai complete: 上流が %s を返しました code=%s n_prompt_tokens=%s n_ctx=%s message=%s", status,
                     upstream.get("code"), upstream.get("n_prompt_tokens"), upstream.get("n_ctx"),
                     str(upstream.get("message") or "")[:200])
        headers: dict[str, str] = {}
        if status == 429:
            headers["Retry-After"] = str(getattr(exc, "retry_after", "") or "5")
        detail: dict[str, Any] = {"message": "AONEXIS AI gatewayで生成に失敗しました（上流が断りました）", "upstream_status": status, **upstream}
        if status == 429:
            detail.setdefault("code", "upstream_busy")
        return HTTPException(status_code=status, detail=detail, headers=headers or None)
    return HTTPException(status_code=502, detail="AONEXIS AI gatewayで生成に失敗しました")


@router.post("/complete")
async def ai_complete(body: RuntimeAIRequest, request: Request, principal: AIAuth):
    _refuse_when_off(request)
    if principal.local_only and not body.local_only:
        # 守る資料から委譲された実行は、Add-on が local_only を付け忘れても手元の LLM だけを使う。
        body = body.model_copy(update={"local_only": True})
    try:
        target = await _target_for(body)
        if body.local_only:
            await asyncio.to_thread(require_local_target, target)
    except (AITargetUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="要求されたAI capabilityを利用できません") from exc

    runtime_request = _runtime_request(body, target)
    try:
        content, proof = await _complete_with_host_admission(target, runtime_request, request, body.require_provenance)
    except (RuntimeProviderError, AITargetUnavailable, OSError) as exc:
        raise _complete_failure(exc) from exc

    audit_runtime(
        request,
        principal,
        "addon.runtime.ai.complete",
        "ai_gateway",
        body.capability,
        {"capability": body.capability},
    )
    response = {"content": content, "capability": body.capability}
    if body.local_only:
        response["execution_policy"] = "local_only"
    if proof is not None:
        response["provenance"] = proof
    return response


@router.post("/stream")
async def ai_stream(body: RuntimeAIRequest, request: Request, principal: AIAuth):
    _refuse_when_off(request)
    if principal.local_only and not body.local_only:
        # 守る資料から委譲された実行は、Add-on が local_only を付け忘れても手元の LLM だけを使う。
        body = body.model_copy(update={"local_only": True})
    if body.capability != "text.generate":
        raise HTTPException(status_code=400, detail="streaming currently supports text.generate only")
    try:
        target = await _target_for(body)
        if body.local_only:
            await asyncio.to_thread(require_local_target, target)
    except (AITargetUnavailable, OSError) as exc:
        raise HTTPException(status_code=503, detail="要求されたAI capabilityを利用できません") from exc

    runtime_request = _runtime_request(body, target)

    async def events() -> AsyncIterator[str]:
        result = "success"
        try:
            async for chunk in _stream_with_host_admission(target, runtime_request, request, body.require_provenance):
                if await request.is_disconnected():
                    result = "client_disconnected"
                    return
                if chunk.type == "thinking":
                    # Add-on text.generate intentionally suppresses private/reasoning text.
                    continue
                payload = {"type": chunk.type}
                if chunk.type == "provenance":
                    payload["provenance"] = chunk.provenance
                elif chunk.type == "content":
                    payload["content"] = chunk.content
                elif chunk.type == "usage":
                    payload["usage"] = chunk.usage
                yield "data: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n\n"
            yield 'data: {"type":"done"}\n\n'
        except HTTPException:
            result = "node_unavailable"        # 「この PC では動かさない」のモデルで、別の機械のノードが使えない（あとで再試行）
            yield 'data: {"type":"error","code":"node_unavailable"}\n\n'
        except (RuntimeProviderError, AITargetUnavailable, OSError):
            result = "provider_error"
            yield 'data: {"type":"error","code":"generation_failed"}\n\n'
        finally:
            audit_runtime(
                request,
                principal,
                "addon.runtime.ai.stream",
                "ai_gateway",
                body.capability,
                {"capability": body.capability, "result": result},
            )

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
