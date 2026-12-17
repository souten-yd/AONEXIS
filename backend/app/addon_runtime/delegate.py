"""Add-on が別の Add-on の機能を呼ぶ口（委譲）。

呼べるのは「呼ぶ側の manifest が宣言し・管理者が許可し・相手が有効で・Job の持ち主の利用者に
その機能の権限がある」ときだけ。主体は呼ぶ側 Add-on ではなく Job の持ち主の利用者。
委譲は 1 段だけ（委譲された実行は、さらに委譲できない）。迷うときは閉じる側に倒す。
設計: docs/addon-delegation.md
"""
from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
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
    try:
        for grant_id in body.grant_ids:
            derived.append(runtime_grants.derive_for_delegate(
                grant_id, principal, target_addon_id=target, job_id=job.id))
    except runtime_grants.GrantError as exc:
        raise refuse(403, "delegation_grant_denied", str(exc)) from exc
    try:
        output = await execution.invoke_delegated(
            principal.addon_id, target, kind, contribution, body.input,
            owner_user_id=user_id, permissions=permissions, job_id=job.id,
            local_only=local_only, grant_ids=tuple(derived),
        )
    except execution.AddonExecutionError as exc:
        raise refuse(exc.status_code, exc.code, str(exc)) from exc
    # 呼んだ後にも、呼ぶ側が有効で許可が残っているか確かめる（invoke は相手の有効を確かめる）。
    if registry.delegation_state(principal.addon_id, target, kind, contribution) != "allowed":
        raise refuse(409, "delegation_revoked", "委譲の途中で許可または有効状態が失われました")
    _audit(request, principal, target, kind, contribution, user_id=user_id, job_id=job.id,
           result="success", code="ok", local_only=local_only)
    try:
        registry.record_activity(principal.addon_id, f"delegate.{target}", "success")
    except registry.AddonRegistryError:
        pass
    return {"result": output, "delegation": {"target": target, "kind": kind, "contribution": contribution,
                                            "local_only": local_only}}
