"""Add-on が別の Add-on の機能を呼ぶ口（委譲）。

呼べるのは「呼ぶ側の manifest が宣言し・管理者が許可し・相手が有効で・Job の持ち主の利用者に
その機能の権限がある」ときだけ。主体は呼ぶ側 Add-on ではなく Job の持ち主の利用者。
委譲は 1 段だけ（委譲された実行は、さらに委譲できない）。迷うときは閉じる側に倒す。
設計: docs/addon-delegation.md
"""
from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from app.addon_runtime import grants as runtime_grants
from app.addon_runtime.auth import RuntimePrincipal, require_runtime_capability
from app.addon_runtime.service import host_job
from app.addons import execution, registry
from app.addons.schema import CONTRIBUTION_ID_PATTERN, PLUGIN_ID_PATTERN
from app.audit import service as audit
from app.database import SessionLocal
from app.models import User
from app.security.deps import user_permissions

router = APIRouter(prefix="/{addon_id}/delegate")
DelegateAuth = Annotated[RuntimePrincipal, Depends(require_runtime_capability())]
_KINDS = "commands|quick_actions|agent_tools|workflow_executors"


class DelegateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    input: dict[str, Any] = Field(default_factory=dict, max_length=64)
    # 渡したい grant（呼ぶ側が持つもの）。相手向けの短命な写しにして渡す。
    grant_ids: list[str] = Field(default_factory=list, max_length=8)
    # 守る資料を扱う呼び出しだと呼ぶ側が名乗る。Job が local_only なら名乗らなくても立つ。
    local_only: bool = False


# 委譲の結果に現れた asset を、(呼ぶ側, Host Job) ごとに覚える（メモリだけ。Job が終われば要らない）。
# 呼ぶ側が受け取れるのは「この Job の委譲で相手が作ったと答えた asset」だけ。相手の asset の総当たりを許さない。
_PRODUCED_JOBS_MAX = 256
_PRODUCED_PER_JOB_MAX = 5000
_PRODUCED_LOCK = threading.Lock()
_produced: OrderedDict[tuple[str, str], dict[str, str]] = OrderedDict()
_ASSET_RE = re.compile(r"^asset[_:][A-Za-z0-9._:-]{1,128}$")
ASSET_MAX_BYTES = 64 * 1024 * 1024


def _asset_ids(value: Any, found: list[str], depth: int = 0) -> None:
    if len(found) >= _PRODUCED_PER_JOB_MAX or depth > 8:
        return
    if isinstance(value, str):
        if _ASSET_RE.fullmatch(value):
            found.append(value)
    elif isinstance(value, dict):
        for item in value.values():
            _asset_ids(item, found, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _asset_ids(item, found, depth + 1)


def _remember_assets(caller: str, job_id: str, target: str, output: Any) -> None:
    found: list[str] = []
    _asset_ids(output, found)
    if not found:
        return
    with _PRODUCED_LOCK:
        bucket = _produced.setdefault((caller, job_id), {})
        _produced.move_to_end((caller, job_id))
        for asset_id in found:
            if len(bucket) < _PRODUCED_PER_JOB_MAX:
                bucket[asset_id] = target
        while len(_produced) > _PRODUCED_JOBS_MAX:
            _produced.popitem(last=False)


def _produced_by(caller: str, job_id: str, asset_id: str) -> str | None:
    with _PRODUCED_LOCK:
        return _produced.get((caller, job_id), {}).get(asset_id)


def reset_for_tests() -> None:
    with _PRODUCED_LOCK:
        _produced.clear()


def _swap_grants(value: Any, swaps: dict[str, str], depth: int = 0) -> Any:
    if depth > 16:
        return value
    if isinstance(value, str):
        return swaps.get(value, value)
    if isinstance(value, dict):
        return {key: _swap_grants(item, swaps, depth + 1) for key, item in value.items()}
    if isinstance(value, list):
        return [_swap_grants(item, swaps, depth + 1) for item in value]
    return value


def _audit_staged_delegate(request: Request, principal: RuntimePrincipal, target: str, job_id: str,
                           count: int, local_only: bool) -> None:
    with SessionLocal() as db:
        audit.record(db, "addon.runtime.staged.delegate", username=f"addon:{principal.addon_id}",
                     resource_type="addon", resource_id=target, request=request,
                     metadata={"caller": principal.addon_id, "target": target, "job_id": job_id,
                               "count": count, "local_only": local_only})


def _audit(request: Request, principal: RuntimePrincipal, target: str, kind: str, contribution: str,
           *, user_id: int | None, job_id: str, result: str, code: str, local_only: bool) -> None:
    """両側に残す。本文（input・output）は記録しない。"""
    metadata = {
        "caller": principal.addon_id, "target": target, "kind": kind, "contribution_id": contribution,
        "user_id": user_id, "job_id": job_id, "result_code": code, "local_only": local_only,
    }
    with SessionLocal() as db:
        audit.record(db, "addon.delegate", username=f"addon:{principal.addon_id}", resource_type="addon",
                     resource_id=target, result=result, request=request, metadata=metadata)
        audit.record(db, "addon.delegated_in", username=f"addon:{target}", resource_type="addon",
                     resource_id=principal.addon_id, result=result, request=request, metadata=metadata)


def _deny(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"code": code, "message": message})


@router.post("/{target}/{kind}/{contribution}")
async def delegate(
    addon_id: str, target: str, kind: str, contribution: str,
    body: DelegateRequest, request: Request, principal: DelegateAuth,
) -> dict:
    if addon_id != principal.addon_id:
        # URL の呼ぶ側と資格の Add-on が食い違う呼び出しは断る（資格の側だけを信じるが、食い違いは誤りか細工）
        raise _deny(403, "delegation_caller_mismatch", "呼ぶ側の Add-on が資格と一致しません")
    if (re.fullmatch(PLUGIN_ID_PATTERN, target) is None or re.fullmatch(_KINDS, kind) is None
            or re.fullmatch(CONTRIBUTION_ID_PATTERN, contribution) is None):
        raise _deny(422, "invalid_delegation_target", "委譲先の指定が不正です")
    # 1 段だけ: 委譲された実行（資格の delegated_by・subject）は、さらに委譲できない。
    if principal.delegated_by is not None or principal.subject.startswith("delegated:"):
        raise _deny(403, "delegation_depth_exceeded", "委譲された実行からさらに委譲することはできません")
    # Host の Job の中からだけ。Job の所属 Add-on・持ち主・実行中は host_job が確かめる。
    job = host_job(principal, body.job_id)
    local_only = bool(job.local_only or principal.local_only or body.local_only)
    user_id = job.owner_user_id

    def refuse(status_code: int, code: str, message: str) -> HTTPException:
        _audit(request, principal, target, kind, contribution, user_id=user_id, job_id=job.id,
               result="failure", code=code, local_only=local_only)
        return _deny(status_code, code, message)

    if job.delegated_by is not None:
        raise refuse(403, "delegation_depth_exceeded", "委譲された Job からさらに委譲することはできません")
    if not execution.delegation_rate_ok(principal.addon_id):
        raise refuse(429, "delegation_rate_limited", "委譲の呼び出しが多すぎます。少し待ってください")
    with SessionLocal() as db:
        user = db.get(User, user_id) if user_id is not None else None
        permissions = user_permissions(user) if user is not None and user.is_active else None
    if permissions is None:
        raise refuse(403, "delegation_user_unavailable", "Job の持ち主の利用者が有効ではありません")
    state = registry.delegation_state(principal.addon_id, target, kind, contribution)
    if state != "allowed":
        message = {
            "not_declared": "この Add-on はその委譲を宣言していません",
            "not_approved": "その委譲は管理者に許可されていません",
        }.get(state, "呼ぶ側の Add-on が有効ではありません")
        raise refuse(403, f"delegation_{state}", message)
    try:
        # 利用者の権限（∩ 宣言 ∩ 許可）。相手が無効・利用不可ならここで断られる。
        item = execution.find_for_runtime(kind, target, contribution)
    except execution.AddonExecutionError as exc:
        raise refuse(exc.status_code, exc.code, str(exc)) from exc
    if item["permission"] not in permissions:
        raise refuse(403, "delegation_permission_denied", "Job の持ち主にその機能の権限がありません")
    if local_only and not job.local_only:
        job.local_only = True  # 立てたら下ろさない
    derived: list[str] = []
    swaps: dict[str, str] = {}
    staged_count = 0
    try:
        for grant_id in body.grant_ids:
            new_id = runtime_grants.derive_for_delegate(
                grant_id, principal, target_addon_id=target, job_id=job.id)
            derived.append(new_id)
            swaps[f"grant:{grant_id.removeprefix('grant:')}"] = new_id
            if runtime_grants.is_staged(new_id):
                staged_count += 1
    except runtime_grants.GrantError as exc:
        raise refuse(403, "delegation_grant_denied", str(exc)) from exc
    # 呼ぶ側は写しの id を知らない。入力の中の元の grant id を、相手向けの写しの id に置き換えて渡す。
    delegated_input = _swap_grants(body.input, swaps) if swaps else body.input
    if staged_count:
        _audit_staged_delegate(request, principal, target, job.id, staged_count, local_only)
    try:
        output = await execution.invoke_delegated(
            principal.addon_id, target, kind, contribution, delegated_input,
            owner_user_id=user_id, permissions=permissions, job_id=job.id,
            local_only=local_only, grant_ids=tuple(derived),
        )
    except execution.AddonExecutionError as exc:
        raise refuse(exc.status_code, exc.code, str(exc)) from exc
    # 呼んだ後にも、呼ぶ側が有効で許可が残っているか確かめる（invoke は相手の有効を確かめる）。
    if registry.delegation_state(principal.addon_id, target, kind, contribution) != "allowed":
        raise refuse(409, "delegation_revoked", "委譲の途中で許可または有効状態が失われました")
    _remember_assets(principal.addon_id, job.id, target, output)
    _audit(request, principal, target, kind, contribution, user_id=user_id, job_id=job.id,
           result="success", code="ok", local_only=local_only)
    try:
        registry.record_activity(principal.addon_id, f"delegate.{target}", "success")
    except registry.AddonRegistryError:
        pass
    return {"result": output, "delegation": {"target": target, "kind": kind, "contribution": contribution,
                                            "local_only": local_only}}


@router.get("/{target}/assets/{asset_id}/content")
async def delegated_asset_content(
    addon_id: str, target: str, asset_id: str, request: Request, principal: DelegateAuth,
    job_id: Annotated[str, Query(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")],
) -> Response:
    """委譲で相手が作った asset の中身を、呼ぶ側が受け取る（TaleForge が SonicForge の音声を受け取る道）。

    相手の URL は渡さない。Host が相手の読み出し口（execution.ASSET_CONTENT_PATHS）から取り、そのまま返す。
    受け取れるのは、同じ Job の委譲の結果に現れた asset だけ。条件は委譲の口と同じ（宣言・許可・有効・
    Job の持ち主の権限）で、迷うときは閉じる。"""
    if addon_id != principal.addon_id:
        raise _deny(403, "delegation_caller_mismatch", "呼ぶ側の Add-on が資格と一致しません")
    if re.fullmatch(PLUGIN_ID_PATTERN, target) is None or _ASSET_RE.fullmatch(asset_id) is None:
        raise _deny(422, "invalid_delegation_target", "委譲先または asset の指定が不正です")
    if principal.delegated_by is not None or principal.subject.startswith("delegated:"):
        raise _deny(403, "delegation_depth_exceeded", "委譲された実行は asset を受け取れません")
    job = host_job(principal, job_id)
    user_id = job.owner_user_id

    def refuse(status_code: int, code: str, message: str) -> HTTPException:
        audit_meta = {"caller": principal.addon_id, "target": target, "user_id": user_id, "job_id": job.id,
                      "result_code": code}
        with SessionLocal() as db:
            audit.record(db, "addon.delegate.asset", username=f"addon:{principal.addon_id}", resource_type="addon",
                         resource_id=target, result="failure", request=request, metadata=audit_meta)
        return _deny(status_code, code, message)

    if job.delegated_by is not None:
        raise refuse(403, "delegation_depth_exceeded", "委譲された Job は asset を受け取れません")
    with SessionLocal() as db:
        user = db.get(User, user_id) if user_id is not None else None
        permissions = user_permissions(user) if user is not None and user.is_active else None
    if permissions is None:
        raise refuse(403, "delegation_user_unavailable", "Job の持ち主の利用者が有効ではありません")
    if not registry.delegation_allowed_to(principal.addon_id, target):
        raise refuse(403, "delegation_not_approved", "この相手への委譲が許可されていません")
    if "workflows.run" not in permissions:
        raise refuse(403, "delegation_permission_denied", "Job の持ち主にその機能の権限がありません")
    if _produced_by(principal.addon_id, job.id, asset_id) != target:
        raise refuse(404, "asset_not_delegated", "この Job の委譲で作られた asset ではありません")
    template = execution.ASSET_CONTENT_PATHS.get(target)
    if template is None:
        raise refuse(422, "asset_unsupported", "この相手の asset は受け取れません")
    try:
        data = await execution.fetch_asset(
            target, template, asset_id, subject=f"delegated:{principal.addon_id}:{job.id}",
            actor_user_id=user_id, limit=ASSET_MAX_BYTES)
    except execution.AddonExecutionError as exc:
        raise refuse(exc.status_code, exc.code, str(exc)) from exc
    if registry.delegation_allowed_to(principal.addon_id, target) is not True:
        raise refuse(409, "delegation_revoked", "受け取りの途中で許可または有効状態が失われました")
    with SessionLocal() as db:
        audit.record(db, "addon.delegate.asset", username=f"addon:{principal.addon_id}", resource_type="addon",
                     resource_id=target, result="success", request=request,
                     metadata={"caller": principal.addon_id, "target": target, "user_id": user_id,
                               "job_id": job.id, "bytes": len(data), "result_code": "ok"})
    return Response(content=data, media_type="application/octet-stream",
                    headers={"Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff",
                             "Cache-Control": "private, no-store"})
