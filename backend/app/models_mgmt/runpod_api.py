"""RunPod（外部の GPU）の設定と管理の API。設計は models_mgmt/runpod.py。

- 設定・同期・Pod の操作は settings.manage、読むだけ（概要）は terminal.use（Nexarch の RunPod のタイルが読む）。
- API キーは暗号化して保存し、返さない（「設定済み」だけ）・監査にも残さない（変えた項目の名前だけ）。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.models_mgmt import runpod, runpod_lifecycle as life
from app.security.deps import require_permission

router = APIRouter(prefix="/runpod", tags=["runpod"])
MANAGE = Depends(require_permission("settings.manage"))
USE = Depends(require_permission("terminal.use"))


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: str | None = Field(default=None, max_length=300, repr=False)
    clear_key: bool = False
    daily_limit_usd: float | None = Field(default=None, ge=0, le=100000)
    idle_stop_min: int | None = Field(default=None, ge=1, le=1440)
    cold_start_wait_s: int | None = Field(default=None, ge=30, le=1800)
    max_pods: int | None = Field(default=None, ge=0, le=20)
    delete_stopped_after_h: int | None = Field(default=None, ge=0, le=720)
    auto_enabled: bool | None = None
    engines_enabled: bool | None = None


class PodAction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str = Field(pattern="^(start|stop)$")


def _fail(exc: Exception, status: int = 422):
    raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.get("")
async def get_status(user: User = USE):
    """鍵の有無・設定・ブロックの状態（RunPod へは問い合わせない）。"""
    return await asyncio.to_thread(runpod.public_status)


@router.get("/overview")
async def get_overview(refresh: bool = True, user: User = USE):
    return await runpod.overview(refresh=refresh)


@router.put("/settings")
async def put_settings(body: SettingsBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    fields = body.model_fields_set
    try:
        saved, changed = await asyncio.to_thread(
            runpod.update_settings, api_key_value=body.api_key, clear_key=body.clear_key,
            daily_limit_usd=body.daily_limit_usd if "daily_limit_usd" in fields else "keep",
            idle_stop_min=body.idle_stop_min, cold_start_wait_s=body.cold_start_wait_s,
            max_pods=body.max_pods, delete_stopped_after_h=body.delete_stopped_after_h, auto_enabled=body.auto_enabled,
            engines_enabled=body.engines_enabled)
    except runpod.RunpodError as exc:
        audit.record(db, "runpod.settings", user=user, resource_type="runpod", result="denied", request=request,
                     metadata={"reason": str(exc)})
        _fail(exc)
    audit.record(db, "runpod.settings", user=user, resource_type="runpod", request=request, metadata={"changed": changed})
    return {**saved, **runpod.public_status()}


@router.post("/verify")
async def verify(request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        result = await runpod.verify()
    except runpod.RunpodError as exc:
        audit.record(db, "runpod.verify", user=user, resource_type="runpod", result="denied", request=request,
                     metadata={"reason": str(exc)})
        _fail(exc)
    audit.record(db, "runpod.verify", user=user, resource_type="runpod", request=request)
    return result


@router.post("/sync")
async def sync(request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        result = await runpod.sync_nodes()
    except runpod.RunpodError as exc:
        _fail(exc)
    audit.record(db, "runpod.sync", user=user, resource_type="runpod", request=request,
                 metadata={"added": result["added"], "removed": result["removed"]})
    return result


@router.post("/endpoints/{endpoint_id}/models")
async def refresh_models(endpoint_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """`/v1/models` でモデルを確かめる（worker が起きる＝冷えた起動 1 回分の課金）。"""
    try:
        ids = await runpod.refresh_models(endpoint_id)
    except runpod.RunpodError as exc:
        _fail(exc)
    audit.record(db, "runpod.models_refresh", user=user, resource_type="runpod", resource_id=endpoint_id, request=request)
    return {"models": ids}


@router.post("/pods/{pod_id}/action")
async def pod_action(pod_id: str, body: PodAction, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        result = await runpod.pod_action(pod_id, body.action)
    except runpod.RunpodError as exc:
        audit.record(db, f"runpod.pod.{body.action}", user=user, resource_type="runpod_pod", resource_id=pod_id,
                     result="denied", request=request, metadata={"reason": str(exc)})
        _fail(exc, 409 if "上限" in str(exc) else 422)
    audit.record(db, f"runpod.pod.{body.action}", user=user, resource_type="runpod_pod", resource_id=pod_id, request=request)
    return result


@router.post("/pods/{pod_id}/touch")
async def touch(pod_id: str, user: User = MANAGE):
    """使っている印（自動停止の時計を戻す）。"""
    await asyncio.to_thread(runpod.touch_pod, pod_id)
    return {"ok": True}


# ---- 準備から片付けまで（作成・削除・お任せ）。費用の守りと「ControlDeck が作った物だけ」の判定は runpod_lifecycle 側 ----

class PodCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50)
    image: str = Field(max_length=200)
    gpu_type_id: str | None = Field(default=None, max_length=80)
    gpu_count: int = Field(default=1, ge=1, le=8)
    cpu_id: str | None = Field(default=None, max_length=80)
    vcpu_count: int = Field(default=2, ge=2, le=64)
    disk_gb: int = Field(default=30, ge=10, le=2000)
    volume_id: str | None = Field(default=None, max_length=64)
    env: dict[str, str] | None = None
    ports: list[str] | None = None
    cloud: str = Field(default="SECURE", pattern="^(SECURE|COMMUNITY)$")
    expected_hours: float = Field(default=1.0, ge=0.05, le=72)
    dry_run: bool = False
    serve_model: str = Field(default="", max_length=200)      # vLLM の推論 Pod にする（鍵は AONEXIS が作る・推論ノードへ自動登録）


class RunModelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(min_length=3, max_length=200)
    on: bool = True


class TemplateCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50)
    image: str = Field(max_length=200)
    disk_gb: int = Field(default=30, ge=10, le=2000)
    env: dict[str, str] | None = None
    ports: list[str] | None = None
    serverless: bool = False


class VolumeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50)
    size_gb: int = Field(ge=10, le=4096)
    data_center: str = Field(max_length=40)


class EndpointCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=50)
    model: str = Field(default="", max_length=200)
    image: str = Field(default="", max_length=200)
    gpu_id: str = Field(max_length=80)
    gpu_count: int = Field(default=1, ge=1, le=8)
    workers_max: int = Field(default=1, ge=1, le=3)
    idle_timeout_s: int = Field(default=30, ge=1, le=3600)
    env: dict[str, str] | None = None
    max_model_len: int | None = Field(default=None, ge=512, le=1000000)
    expected_hours: float = Field(default=1.0, ge=0.05, le=72)
    dry_run: bool = False


class EndpointUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workers_max: int | None = Field(default=None, ge=0, le=3)
    idle_timeout_s: int | None = Field(default=None, ge=1, le=3600)


class AutoPrepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(max_length=200)
    duration_min: float = Field(default=10, ge=1, le=4320)
    data_class: str | None = Field(default=None, max_length=40)
    vram_gb: float | None = Field(default=None, ge=1, le=2000)
    use_volume: bool = False


async def _run(coro, db: Session, user: User, request: Request, action: str, resource_id: str = "", meta: dict | None = None):
    """作成・削除の共通: 成否とも監査に残す（鍵・環境変数の値は残さない）。守りの断りは 409、入力の誤りは 422。"""
    try:
        result = await coro
    except runpod.RunpodError as exc:
        audit.record(db, action, user=user, resource_type="runpod", resource_id=resource_id or None, result="denied", request=request,
                     metadata={"reason": str(exc)[:300], **(meta or {})})
        _fail(exc, 409 if any(w in str(exc) for w in ("断りました", "上限", "収まり", "force_foreign", "区分")) else 422)
    audit.record(db, action, user=user, resource_type="runpod", resource_id=resource_id or str(result.get("id") or "") or None,
                 request=request, metadata=meta or {})
    return result


@router.get("/gpus")
async def gpus(product: str = "POD", user: User = USE):
    """GPU の種類・VRAM・時間単価（作る前に選ぶため）。"""
    try:
        return {"gpus": await life.gpu_catalog(product=product)}
    except runpod.RunpodError as exc:
        _fail(exc)


@router.post("/pods")
async def create_pod(body: PodCreate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    args = body.model_dump(exclude={"dry_run"})
    return await _run(life.create_pod(**args, dry_run=body.dry_run), db, user, request, "runpod.pod.create",
                      meta={"name": body.name, "gpu": body.gpu_type_id or body.cpu_id, "dry_run": body.dry_run})


@router.delete("/pods/{pod_id}")
async def delete_pod(pod_id: str, request: Request, force_foreign: bool = False, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.delete_pod(pod_id, force_foreign=force_foreign), db, user, request, "runpod.pod.delete", pod_id,
                      {"force_foreign": force_foreign})


@router.get("/templates")
async def templates(user: User = USE):
    try:
        return {"templates": await life.list_templates()}
    except runpod.RunpodError as exc:
        _fail(exc)


@router.post("/templates")
async def create_template(body: TemplateCreate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.create_template(**body.model_dump()), db, user, request, "runpod.template.create", meta={"name": body.name})


@router.delete("/templates/{template_id}")
async def delete_template(template_id: str, request: Request, force_foreign: bool = False, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.delete_template(template_id, force_foreign=force_foreign), db, user, request, "runpod.template.delete", template_id,
                      {"force_foreign": force_foreign})


@router.get("/volumes")
async def volumes(user: User = USE):
    try:
        return {"volumes": await life.list_volumes()}
    except runpod.RunpodError as exc:
        _fail(exc)


@router.post("/volumes")
async def create_volume(body: VolumeCreate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.create_volume(**body.model_dump()), db, user, request, "runpod.volume.create", meta={"size_gb": body.size_gb})


@router.delete("/volumes/{volume_id}")
async def delete_volume(volume_id: str, request: Request, force_foreign: bool = False, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.delete_volume(volume_id, force_foreign=force_foreign), db, user, request, "runpod.volume.delete", volume_id,
                      {"force_foreign": force_foreign})


class VolumeCleanup(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirm: bool = False


@router.post("/volumes/cleanup-unused")
async def cleanup_unused_volumes(body: VolumeCleanup, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """ControlDeck が作り、どの Pod にも付いていないボリュームを消す（月額の課金を止める。中の重みも消える）。"""
    return await _run(life.delete_unused_volumes(confirm=body.confirm), db, user, request, "runpod.volume.cleanup")


@router.post("/endpoints")
async def create_endpoint(body: EndpointCreate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    args = body.model_dump(exclude={"dry_run"})
    return await _run(life.create_endpoint(**args, dry_run=body.dry_run), db, user, request, "runpod.endpoint.create",
                      meta={"name": body.name, "model": body.model, "gpu": body.gpu_id, "dry_run": body.dry_run})


@router.patch("/endpoints/{endpoint_id}")
async def update_endpoint(endpoint_id: str, body: EndpointUpdate, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.update_endpoint(endpoint_id, **body.model_dump()), db, user, request, "runpod.endpoint.update", endpoint_id)


@router.delete("/endpoints/{endpoint_id}")
async def delete_endpoint(endpoint_id: str, request: Request, force_foreign: bool = False, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.delete_endpoint(endpoint_id, force_foreign=force_foreign), db, user, request, "runpod.endpoint.delete",
                      endpoint_id, {"force_foreign": force_foreign})


@router.get("/run-models")
async def get_run_models(user: User = USE):
    """「RunPod で動かす」と目録に印を付けたモデル。要求がこのモデルを指すと、送ってよい区分なら自動で準備する（runpod_auto）。"""
    return {"models": await asyncio.to_thread(runpod.run_models)}


@router.put("/run-models")
async def put_run_model(body: RunModelBody, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    try:
        models = await asyncio.to_thread(runpod.set_run_model, body.model, body.on)
    except runpod.RunpodError as exc:
        _fail(exc)
    audit.record(db, "runpod.run_model", user=user, resource_type="runpod", request=request, metadata={"model": body.model, "on": body.on})
    return {"models": models}


@router.post("/auto/prepare")
async def auto_prepare(body: AutoPrepare, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.prepare(**body.model_dump()), db, user, request, "runpod.auto.prepare", meta={"model": body.model, "minutes": body.duration_min})


@router.post("/auto/release/{item_id}")
async def auto_release(item_id: str, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    return await _run(life.release(item_id), db, user, request, "runpod.auto.release", item_id)


@router.post("/emergency-stop")
async def emergency_stop(request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """「全部止める」: ControlDeck の Pod を全部止め、endpoint の worker を 0 にし、お任せを切る。"""
    return await _run(life.emergency_stop(), db, user, request, "runpod.emergency_stop")


# ---- 使えるもの目録（用途ごとのモデル × VRAM × GPU の価格・在庫 × Pod か Serverless か）。中身は runpod_catalog ----

class CatalogBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: str = Field(max_length=60)
    shape: str = Field(pattern="^(pod|serverless)$")
    hours: float | None = Field(default=None, ge=0.05, le=72)
    gpu_id: str | None = Field(default=None, max_length=80)


class CatalogPrepare(CatalogBody):
    data_class: str | None = Field(default=None, max_length=40)
    confirm: bool = False


@router.get("/catalog")
async def catalog(user: User = USE):
    """目録の 1 表（行ごとの構成・時間単価・費用の目安）と選び方。鍵が無いときは価格なしの目録だけ。"""
    from app.models_mgmt import runpod_catalog

    return await runpod_catalog.build()


@router.post("/catalog/estimate")
async def catalog_estimate(body: CatalogBody, user: User = USE):
    """「この構成で用意する」の見積り（何も作らない）。"""
    from app.models_mgmt import runpod_catalog

    try:
        return await runpod_catalog.estimate(**body.model_dump())
    except runpod.RunpodError as exc:
        _fail(exc)


@router.post("/catalog/prepare")
async def catalog_prepare(body: CatalogPrepare, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """目録の 1 行から用意する。confirm=true と送ってよい区分が要る。上限・区分の守りは lifecycle.prepare の中。"""
    from app.models_mgmt import runpod_catalog

    return await _run(runpod_catalog.prepare(**body.model_dump()), db, user, request, "runpod.catalog.prepare",
                      meta={"entry": body.entry_id, "shape": body.shape})


class CatalogEval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: str = Field(max_length=60)
    gpu_id: str | None = Field(default=None, max_length=80)
    max_usd: float | None = Field(default=None, ge=0.05, le=2.0)
    confirm: bool = False


@router.post("/catalog/eval")
async def catalog_eval(body: CatalogEval, request: Request, db: Session = Depends(get_db), user: User = MANAGE):
    """「試しに動かす」を裏で始める（Pod を起こす→1 回推論→速さ・秒・費用を記録→必ず消す）。confirm=true が要る。区分は public 固定。"""
    from app.models_mgmt import runpod_eval

    async def go():
        return runpod_eval.start(**body.model_dump())

    return await _run(go(), db, user, request, "runpod.catalog.eval", meta={"entry": body.entry_id})


@router.get("/catalog/evals")
async def catalog_evals(user: User = USE):
    """動いている評価と履歴（新しい順）。"""
    from app.models_mgmt import runpod_eval

    return {"running": runpod_eval.running(), "history": await asyncio.to_thread(runpod_eval.history)}
