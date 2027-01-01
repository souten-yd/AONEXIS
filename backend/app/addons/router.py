from __future__ import annotations

import asyncio
import contextlib
import json
import time

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from app.addons import bridge, execution as addon_execution, health, registry
from app.addon_runtime import grants as runtime_grants
from app.addons.schema import AddonManifestV2, parse_manifest
from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.resources.broker import broker as resource_broker
from app.jobs import service as jobs_service
from app.security.deps import get_current_user, require_permission, user_permissions

router = APIRouter(prefix="/addons", tags=["addons"])
DISABLE_GRACE_SECONDS = 2.0


async def _wait_for_disable_grace() -> None:
    await asyncio.sleep(DISABLE_GRACE_SECONDS)


class EnableAddonRequest(BaseModel):
    granted_capabilities: list[str] | None = Field(default=None, max_length=32)
    # 委譲の許可（manifest の delegations の "相手:種類:contribution"）。None なら今の許可のまま。
    approved_delegations: list[str] | None = Field(default=None, max_length=16)


class DelegationApprovalRequest(BaseModel):
    approved: list[str] = Field(default_factory=list, max_length=16)


class AgentToolInvokeRequest(BaseModel):
    arguments: dict = Field(default_factory=dict, max_length=64)
    wait: bool = True


class ContextActionInvokeRequest(BaseModel):
    context_type: str = Field(pattern="^(file|project|workflow|job)$")
    resource_id: str = Field(min_length=1, max_length=1024)
    input: dict = Field(default_factory=dict, max_length=64)


class CommandInvokeRequest(BaseModel):
    kind: str = Field(default="quick_actions", pattern="^(commands|quick_actions)$")
    input: dict = Field(default_factory=dict, max_length=64)


class AddonFileGrantRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    kind: str = Field(pattern="^(read|export)$")


def _bridge_error(exc: bridge.BridgeAccessError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.detail())


def _registry_error(exc: registry.AddonRegistryError, status_code: int = 404) -> HTTPException:
    return HTTPException(status_code=status_code, detail=str(exc))


def _execution_error(exc: addon_execution.AddonExecutionError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": str(exc)})


@router.get("/effective")
def effective_addons(
    user: User = Depends(get_current_user),
    if_none_match: str | None = Header(default=None),
):
    payload = registry.effective_for_permissions(user_permissions(user))
    etag = payload["etag"]
    if if_none_match == etag:
        return Response(status_code=304, headers={"ETag": etag, "Cache-Control": "private, no-cache"})
    return JSONResponse(payload, headers={"ETag": etag, "Cache-Control": "private, no-cache"})


@router.get("/execution-contributions")
async def execution_contributions(user: User = Depends(get_current_user)):
    """Return only enabled, available and user-authorized executable contributions."""
    permissions = user_permissions(user)
    groups = {
        kind: await asyncio.to_thread(addon_execution.discover, kind, permissions)
        for kind in ("workflow_executors", "agent_tools", "context_actions")
    }
    schema_errors: dict[str, str] = {}
    for contribution in groups["workflow_executors"]:
        key = f"{contribution['addon_id']}:{contribution['id']}"
        try:
            input_schema, output_schema = await addon_execution.workflow_schemas(
                contribution["addon_id"], contribution["id"], permissions=permissions,
            )
            contribution["input_schema"] = input_schema
            contribution["output_schema"] = output_schema
        except addon_execution.AddonExecutionError as exc:
            schema_errors[key] = exc.code
    groups["workflow_executors"] = [
        item for item in groups["workflow_executors"]
        if f"{item['addon_id']}:{item['id']}" not in schema_errors
    ]
    return {"revision": registry.revision(), "contributions": groups, "schema_errors": schema_errors}


@router.post("/{addon_id}/agent-tools/{contribution_id}/invoke")
async def invoke_agent_tool(
    addon_id: str,
    contribution_id: str,
    body: AgentToolInvokeRequest,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    permissions = user_permissions(user)
    try:
        job = await addon_execution.create_agent_tool_job(
            addon_id, contribution_id, body.arguments,
            owner_user_id=user.id, permissions=permissions,
        )
        result = await addon_execution.wait_agent_tool_job(job) if body.wait else None
    except addon_execution.AddonExecutionError as exc:
        audit.record(
            db, "addon.agent_tool", user=user, resource_type="addon", resource_id=addon_id,
            result="failure", request=request,
            metadata={"contribution_id": contribution_id, "result_code": exc.code, "field_count": len(body.arguments)},
        )
        raise _execution_error(exc) from exc
    response.status_code = 200 if body.wait else 202
    audit.record(
        db, "addon.agent_tool", user=user, resource_type="addon", resource_id=addon_id,
        request=request,
        metadata={"contribution_id": contribution_id, "job_id": job.id, "field_count": len(body.arguments)},
    )
    return result if body.wait else {"job_id": job.id, "status": job.status}


@router.post("/{addon_id}/commands/{contribution_id}/invoke")
async def invoke_command(
    addon_id: str,
    contribution_id: str,
    body: CommandInvokeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    """宣言された command / quick action を実行し、route が返れば呼び元へ渡す。"""
    try:
        result = await addon_execution.invoke_command(
            addon_id, contribution_id,
            kind=body.kind,
            input_value=body.input,
            owner_user_id=user.id,
            permissions=user_permissions(user),
        )
    except addon_execution.AddonExecutionError as exc:
        audit.record(
            db, "addon.command", user=user, resource_type="addon", resource_id=addon_id,
            result="failure", request=request,
            metadata={"contribution_id": contribution_id, "kind": body.kind, "result_code": exc.code},
        )
        raise _execution_error(exc) from exc
    audit.record(
        db, "addon.command", user=user, resource_type="addon", resource_id=addon_id,
        request=request,
        metadata={"contribution_id": contribution_id, "kind": body.kind, "opened_route": bool(result["route"])},
    )
    return result


@router.post("/{addon_id}/context-actions/{contribution_id}/invoke")
async def invoke_context_action(
    addon_id: str,
    contribution_id: str,
    body: ContextActionInvokeRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    try:
        result = await addon_execution.invoke_context_action(
            addon_id, contribution_id,
            context_type=body.context_type,
            resource_id=body.resource_id,
            input_value=body.input,
            owner_user_id=user.id,
            permissions=user_permissions(user),
        )
    except addon_execution.AddonExecutionError as exc:
        audit.record(
            db, "addon.context_action", user=user, resource_type="addon", resource_id=addon_id,
            result="failure", request=request,
            metadata={"contribution_id": contribution_id, "context_type": body.context_type, "result_code": exc.code},
        )
        raise _execution_error(exc) from exc
    audit.record(
        db, "addon.context_action", user=user, resource_type="addon", resource_id=addon_id,
        request=request,
        metadata={"contribution_id": contribution_id, "context_type": body.context_type, "field_count": len(body.input)},
    )
    return result


EVENT_STREAM_POLL_SECONDS = 1.0
EVENT_STREAM_KEEPALIVE_SECONDS = 25.0


async def _effective_event_stream(request: Request, permissions: set[str]):
    """Add-on の有効な一覧が変わったら知らせる SSE。

    以前は変化を `asyncio.to_thread(registry.wait_for_revision, …, 25)` で待っていた。接続ごとに
    スレッドを最大 25 秒占有し、切断されても待ち終わるまで返さない。再読み込みや画面の開き直しが
    続くと共有のスレッドが埋まり、to_thread を使う他の API（容量・Job 一覧など）が止まった
    （E2E で 28 回の読み込みのあと、公開ワークフローの実行が返らなくなった）。
    いまはスレッドを使わず、1 秒ごとに版の番号と切断だけを確かめて待つ。"""
    previous = -1
    loop = asyncio.get_running_loop()
    while True:
        payload = await asyncio.to_thread(registry.effective_for_permissions, permissions)
        current = payload["revision"]
        if current != previous:
            yield f"event: addons.effective.changed\ndata: {json.dumps({'revision': current, 'etag': payload['etag']})}\n\n"
            previous = current
        deadline = loop.time() + EVENT_STREAM_KEEPALIVE_SECONDS
        while registry.revision_nowait() == previous and loop.time() < deadline:
            if await request.is_disconnected():
                return
            await asyncio.sleep(EVENT_STREAM_POLL_SECONDS)
        if await request.is_disconnected():
            return


@router.get("/effective/events")
def effective_addon_events(request: Request, user: User = Depends(get_current_user)):
    return StreamingResponse(
        _effective_event_stream(request, user_permissions(user)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("")
def list_addons(user: User = Depends(require_permission("settings.manage"))):
    try:
        return registry.list_addons()
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc, 503) from exc


@router.post("", status_code=201)
def install_addon(
    body: dict,
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    if len(json.dumps(body, ensure_ascii=False).encode()) > 64 * 1024:
        raise HTTPException(status_code=413, detail="manifestは64KiB以下にしてください")
    try:
        parsed = parse_manifest(body)
        if not isinstance(parsed.manifest, AddonManifestV2):
            raise ValueError("/addonsにはapi_version 2 manifestが必要です")
        result = registry.install(parsed)
    except (ValueError, ValidationError, registry.AddonRegistryError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(
        db, "addon.install", user=user, resource_type="addon", resource_id=parsed.manifest.id, request=request,
        metadata={
            "version": parsed.manifest.version,
            "contribution_counts": {
                name: len(getattr(parsed.manifest.contributions, name))
                for name in type(parsed.manifest.contributions).model_fields
            },
            "requested_capability_count": len(parsed.manifest.host_capabilities),
            "warning_count": len(parsed.warnings),
        },
    )
    return result


@router.get("/{addon_id}")
def addon_detail(addon_id: str, user: User = Depends(require_permission("settings.manage"))):
    try:
        return registry.status(addon_id)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc) from exc


@router.post("/{addon_id}/file-grants", status_code=201)
def create_addon_file_grant(
    addon_id: str,
    body: AddonFileGrantRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    required_capability = "files.pick" if body.kind == "read" else "files.export"
    required_permission = "files.view" if body.kind == "read" else "files.edit"
    current_permissions = user_permissions(user)
    try:
        current = registry.status(addon_id)
        if not current["enabled"] or current["state"] == "disable_pending":
            raise HTTPException(status_code=409, detail="Add-onは有効ではありません")
        if required_capability not in current["granted_capabilities"]:
            raise HTTPException(status_code=403, detail=f"{required_capability}がgrantされていません")
        if required_permission not in current_permissions:
            raise HTTPException(status_code=403, detail=f"{required_permission}権限が必要です")
        result = runtime_grants.create(addon_id, user.id, body.path, body.kind)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc) from exc
    except (runtime_grants.GrantError, PermissionError, FileNotFoundError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(
        db,
        "addon.file_grant.create",
        user=user,
        resource_type="addon_grant",
        resource_id=result["grant_id"],
        request=request,
        metadata={"addon_id": addon_id, "kind": body.kind, "size": result.get("size")},
    )
    return result


@router.get("/{addon_id}/activity")
def addon_activity(addon_id: str, user: User = Depends(require_permission("settings.manage"))):
    try:
        return registry.activity(addon_id)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc) from exc


@router.post("/{addon_id}/bridge/handshake")
def bridge_handshake(
    addon_id: str,
    body: bridge.BridgeHandshake,
    request: Request,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    try:
        result = bridge.handshake(addon_id, body, user)
    except bridge.BridgeAccessError as exc:
        audit.record(db, "addon.bridge", user=user, resource_type="addon", resource_id=addon_id, result="failure", request=request, metadata={"method": "host.handshake"})
        raise _bridge_error(exc) from exc
    registry.record_activity(addon_id, "host.handshake", "success")
    audit.record(db, "addon.bridge", user=user, resource_type="addon", resource_id=addon_id, request=request, metadata={"method": "host.handshake"})
    return result


@router.post("/{addon_id}/bridge/call")
def bridge_call(
    addon_id: str,
    body: bridge.BridgeCall,
    request: Request,
    user: User = Depends(get_current_user),
    db=Depends(get_db),
):
    started = time.monotonic()
    try:
        result = bridge.authorize(addon_id, body, user)
    except bridge.BridgeAccessError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        with contextlib.suppress(registry.AddonRegistryError):
            registry.record_activity(addon_id, body.method, exc.code, {"duration_ms": duration_ms, "field_count": len(body.params)})
        audit.record(db, "addon.bridge", user=user, resource_type="addon", resource_id=addon_id, result="failure", request=request, metadata={"method": body.method, "result_code": exc.code, "field_count": len(body.params)})
        raise _bridge_error(exc) from exc
    duration_ms = int((time.monotonic() - started) * 1000)
    registry.record_activity(addon_id, body.method, "success", {"duration_ms": duration_ms, "field_count": len(body.params)})
    audit.record(db, "addon.bridge", user=user, resource_type="addon", resource_id=addon_id, request=request, metadata={"method": body.method, "field_count": len(body.params)})
    return result


@router.post("/{addon_id}/enable")
async def enable_addon(
    addon_id: str,
    request: Request,
    body: EnableAddonRequest = Body(default_factory=EnableAddonRequest),
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    from app.features import registry as features

    try:
        before = bool(registry.status(addon_id)["enabled"])
        registry.set_enabled(addon_id, True, body.granted_capabilities, body.approved_delegations)
        # 止まっては困る常駐を持つ物は、ここで起こす（「機能」の面から有効にしたときと同じ）
        await asyncio.to_thread(features.addon_enabled, addon_id, before)
        result = await health.recheck(addon_id)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc, 422) from exc
    except features.FeatureError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    audit.record(
        db, "addon.enable", user=user, resource_type="addon", resource_id=addon_id, request=request,
        metadata={"granted_capability_count": len(result["granted_capabilities"]), "health_state": result["state"],
                  "approved_delegation_count": len(result["approved_delegations"])},
    )
    return result


@router.put("/{addon_id}/delegations")
def set_delegations(
    addon_id: str,
    body: DelegationApprovalRequest,
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    """委譲の許可を置き換える。外す・空にすると取り消し（次の呼び出しから閉じる）。"""
    try:
        before = set(registry.status(addon_id)["approved_delegations"])
        result = registry.set_approved_delegations(addon_id, body.approved)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc, 422) from exc
    after = set(result["approved_delegations"])
    audit.record(
        db, "addon.delegations.set", user=user, resource_type="addon", resource_id=addon_id, request=request,
        metadata={"added": sorted(after - before), "removed": sorted(before - after)},
    )
    return result


@router.post("/{addon_id}/disable")
async def disable_addon(
    addon_id: str,
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    from app.features import registry as features
    from app.features import release_bundle

    try:
        pending = registry.begin_disable(addon_id)
        if pending["enabled"]:
            canceled_jobs = jobs_service.cancel_addon(addon_id)
            await _wait_for_disable_grace()
        # 登録を無効にし、この Add-on の常駐（止まっては困る物）も同じ鍵の中で止める
        result = await asyncio.to_thread(features.withdraw_addon, addon_id, lambda: registry.complete_disable(addon_id))
        canceled_resources = await resource_broker.cancel_waiting_owner(f"addon:{addon_id}")
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc) from exc
    except release_bundle.ReleaseBundleError as exc:
        raise HTTPException(status_code=409, detail=f"無効にしましたが、常駐を止められませんでした: {exc}") from exc
    audit.record(
        db,
        "addon.disable",
        user=user,
        resource_type="addon",
        resource_id=addon_id,
        request=request,
        metadata={"canceled_jobs": canceled_jobs if pending["enabled"] else 0, "canceled_resource_requests": canceled_resources["requests"], "active_resource_leases_released": 0},
    )
    return result


@router.post("/{addon_id}/recheck")
async def recheck_addon(
    addon_id: str,
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    try:
        result = await health.recheck(addon_id)
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc, 409) from exc
    audit.record(
        db, "addon.recheck", user=user, resource_type="addon", resource_id=addon_id, request=request,
        metadata={"health_state": result["state"]},
    )
    return result


@router.delete("/{addon_id}")
async def uninstall_addon(
    addon_id: str,
    request: Request,
    user: User = Depends(require_permission("settings.manage")),
    db=Depends(get_db),
):
    from app.features import registry as features
    from app.features import release_bundle

    try:
        result = await asyncio.to_thread(features.remove_addon, addon_id)
        canceled_resources = await resource_broker.cancel_waiting_owner(f"addon:{addon_id}")
    except registry.AddonRegistryError as exc:
        raise _registry_error(exc) from exc
    except release_bundle.ReleaseBundleError as exc:
        raise HTTPException(status_code=409, detail=f"削除しましたが、常駐を止められませんでした: {exc}") from exc
    audit.record(
        db,
        "addon.uninstall",
        user=user,
        resource_type="addon",
        resource_id=addon_id,
        request=request,
        metadata={"canceled_resource_requests": canceled_resources["requests"], "active_resource_leases_released": 0},
    )
    return result
