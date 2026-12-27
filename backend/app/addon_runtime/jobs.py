from __future__ import annotations

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.addon_runtime.auth import RuntimePrincipal, require_runtime_capability
from app.addon_runtime.schema import RuntimeJobCreate, RuntimeJobTerminal, RuntimeJobUpdate
from app.addon_runtime.service import (
    RuntimeAuthorityError,
    audit_runtime,
    host_job,
    host_job_control,
    principal_user_id,
)
from app.addons import tokens
from app.database import SessionLocal
from app.jobs import service as jobs
from app.models import User

router = APIRouter(prefix="/{addon_id}/jobs")
JobAuth = Annotated[RuntimePrincipal, Depends(require_runtime_capability("jobs.write"))]
JobControlAuth = Annotated[
    RuntimePrincipal, Depends(require_runtime_capability("jobs.write", allow_inactive=True)),
]
MAX_RESULT_BYTES = 16 * 1024


@router.post("/{host_job_id}/terminal/reconcile")
async def reconcile_terminal(
    host_job_id: str, body: RuntimeJobTerminal, request: Request, principal: JobAuth,
) -> dict:
    if body.result is not None and len(json.dumps(body.result, ensure_ascii=False).encode()) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=413, detail="terminal resultが16KiB上限を超えています")
    target = await jobs.get_any(host_job_id)
    if target is None or target["kind"] != f"addon.runtime.{principal.addon_id}":
        raise HTTPException(status_code=404, detail="Add-on Host Jobが見つかりません")
    owner = target["owner_user_id"]
    if principal.subject.startswith("job:"):
        if principal.subject != f"job:{host_job_id}":
            caller = host_job(principal, principal.subject.removeprefix("job:"))
            caller_kind_valid = (caller.kind == f"addon.runtime.{principal.addon_id}"
                                 or caller.kind.startswith((f"addon.agent_tool.{principal.addon_id}.",
                                                            f"addon.lent.{principal.addon_id}.")))
            if principal.actor_user_id != owner or caller.owner_user_id != owner or not caller_kind_valid:
                raise HTTPException(status_code=403, detail="終端照合のactor scopeが一致しません")
    else:
        try:
            actor = principal_user_id(principal)
        except RuntimeAuthorityError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if actor != owner:
            raise HTTPException(status_code=403, detail="終端照合のowner scopeが一致しません")
    with SessionLocal() as db:
        user = db.get(User, owner) if owner is not None else None
        if user is None or not user.is_active:
            raise HTTPException(status_code=403, detail="終端照合のownerが有効ではありません")
    # No await between reading live state and committing its terminal update.
    live = jobs.get(host_job_id)
    if live is not None:
        target = live.to_dict()
    disposition = "already_terminal"
    if target["status"] in {"queued", "running"}:
        if live is None:
            raise HTTPException(status_code=409, detail="Add-on Host Jobの実行状態を確認できません")
        jobs.update_external(
            live, addon_id=principal.addon_id, phase=body.status,
            completed=live.progress.get("completed"), total=live.progress.get("total"),
            message=None, wait_reason=None, terminal_status=body.status, result=body.result, error=body.error,
        )
        target = live.to_dict()
        disposition = "applied"
    elif target["status"] not in {"succeeded", "failed", "canceled", "interrupted"}:
        raise HTTPException(status_code=409, detail="Add-on Host Jobの終端を確認できません")
    matches = (target["status"] == body.status
               and json.dumps(target["result"], sort_keys=True) == json.dumps(body.result, sort_keys=True)
               and (target["error"] or "") == (body.error or ""))
    receipt = {"host_job_id": host_job_id, "status": target["status"],
               "disposition": disposition, "terminal_matches": matches}
    audit_runtime(request, principal, "addon.runtime.job.terminal.reconcile", "job", host_job_id,
                  {key: value for key, value in receipt.items() if key != "host_job_id"})
    return receipt


def _fresh_job_credential(
    principal: RuntimePrincipal, *, subject: str | None = None, local_only: bool = False
) -> dict[str, str | int]:
    token = tokens.issue(
        principal.addon_id,
        subject=subject or principal.subject,
        kind="service",
        actor_user_id=principal.actor_user_id,
        grant_ids=sorted(principal.grant_ids) if principal.grant_ids is not None else None,
        **{**principal.token_claims(), "local_only": principal.local_only or local_only},
    )
    payload = tokens.verify(token, addon_id=principal.addon_id, kind="service")
    return {
        "access_token": token,
        "token_type": "Bearer",
        "expires_at": payload["exp"],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_or_attach_job(
    body: RuntimeJobCreate,
    request: Request,
    principal: JobAuth,
):
    if principal.subject.startswith("job:") and not body.detached:
        job = host_job(principal, principal.subject.removeprefix("job:"))
        created = False
        if body.local_only:
            job.local_only = True
    else:
        if principal.subject.startswith("job:"):
            parent = host_job(principal, principal.subject.removeprefix("job:"))
            owner_user_id = parent.owner_user_id
            if owner_user_id is None:
                raise HTTPException(status_code=403, detail="Add-on Host Jobのownerを解決できません")
        else:
            try:
                owner_user_id = principal_user_id(principal)
            except RuntimeAuthorityError as exc:
                raise HTTPException(status_code=403, detail=str(exc)) from exc
        with SessionLocal() as db:
            user = db.get(User, owner_user_id)
            if user is None or not user.is_active:
                raise HTTPException(status_code=403, detail="service tokenのuserが有効ではありません")
        try:
            inherited_local_only = principal.local_only
            if principal.subject.startswith("job:"):
                inherited_local_only = inherited_local_only or parent.local_only
            job = jobs.create_external(
                principal.addon_id, body.title, owner_user_id=owner_user_id,
                local_only=body.local_only or inherited_local_only,
                delegated_by=principal.delegated_by,
            )
        except RuntimeError as exc:
            raise HTTPException(status_code=429, detail=str(exc)) from exc
        created = True
    audit_runtime(
        request,
        principal,
        "addon.runtime.job.attach" if not created else "addon.runtime.job.create",
        "job",
        job.id,
    )
    result: dict[str, object] = {"created": created, "job": job.to_dict()}
    if created:
        result.update(_fresh_job_credential(
            principal, subject=f"job:{job.id}", local_only=job.local_only,
        ))
    return result


@router.post("/{host_job_id}/credential/refresh")
async def refresh_job_credential(
    host_job_id: str,
    request: Request,
    principal: JobAuth,
):
    """Roll the short-lived service credential while an owned Host Job is active.

    This is the generic heartbeat for long CPU-only setup, meeting and other
    durable executions that may not own a Resource Broker lease or AI residency
    hold. The caller must still present a currently valid service credential;
    heartbeat does not turn an expired bearer token into a refresh token.
    """
    job = host_job(principal, host_job_id)
    result = _fresh_job_credential(principal, local_only=job.local_only)
    audit_runtime(
        request,
        principal,
        "addon.runtime.job.credential.refresh",
        "job",
        job.id,
        {"status": job.status},
    )
    return result


@router.patch("/{host_job_id}")
async def update_job(
    host_job_id: str,
    body: RuntimeJobUpdate,
    request: Request,
    principal: JobAuth,
):
    job = host_job(principal, host_job_id)
    if body.result is not None and len(
        json.dumps(body.result, ensure_ascii=False, default=str).encode()
    ) > MAX_RESULT_BYTES:
        raise HTTPException(status_code=413, detail="terminal resultが16KiB上限を超えています")
    progress = body.progress
    try:
        jobs.update_external(
            job,
            addon_id=principal.addon_id,
            phase=body.phase,
            completed=progress.completed if progress else None,
            total=progress.total if progress else None,
            message=body.message,
            wait_reason=body.wait_reason,
            terminal_status=body.status,
            result=body.result,
            error=body.error,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        code = 429 if "2Hz" in str(exc) else 409
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    audit_runtime(
        request,
        principal,
        "addon.runtime.job.update",
        "job",
        job.id,
        {
            "phase": body.phase,
            "terminal_status": body.status,
            "has_progress": body.progress is not None,
        },
    )
    return job.to_dict()


@router.get("/{host_job_id}/control")
async def job_control(host_job_id: str, principal: JobControlAuth):
    job = await host_job_control(principal, host_job_id)
    return {
        "host_job_id": job["id"],
        "cancel_requested": job["status"] == "canceled",
        "status": job["status"],
        "revision": job["revision"],
    }
