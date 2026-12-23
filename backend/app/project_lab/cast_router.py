"""Project Lab「声と立ち絵」API（/project-lab/projects/{project_id}/cast）。

閲覧は project_lab.view。変える・作業列へ入れるのは project_lab.run と workflows.run の両方。
変えた操作は監査へ（人物 ID・操作名だけ。台詞・説明文の本文は残さない）。
"""
from __future__ import annotations

import asyncio
import mimetypes
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.project_lab import cast_bulk, cast_exec, cast_flow, cast_presets, cast_store
from app.project_lab.cast_store import CastError
from app.security.deps import require_permission

router = APIRouter(prefix="/projects/{project_id}/cast", tags=["project-lab-cast"])


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ImportBody(_Body):
    path: str = Field(min_length=1, max_length=512)


class NewPersonBody(_Body):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(default="", max_length=120)
    gender: str = ""
    age: int | None = Field(default=None, ge=1, le=120)
    role: str = Field(default="", max_length=120)
    personality: str = Field(default="", max_length=1000)
    look: str = Field(default="", max_length=1000)
    speech_style: str = Field(default="", max_length=1000)
    profile: str = Field(default="", max_length=2000)
    group: str = Field(default="", max_length=120)


class PersonEditBody(_Body):
    caption: str | None = Field(default=None, max_length=1000)
    ref_text: str | None = Field(default=None, max_length=400)
    look: str | None = Field(default=None, max_length=1000)
    profile: str | None = Field(default=None, max_length=2000)
    name: str | None = Field(default=None, max_length=120)


class RequestBody(_Body):
    fix: str = "voice"
    gender: str | None = None
    age: int | None = Field(default=None, ge=1, le=120)
    note: str = Field(default="", max_length=600)
    image_prompt: str = Field(default="", max_length=4000)


class IndexBody(_Body):
    index: int = Field(ge=1, le=16)


class NoteBody(_Body):
    note: str = Field(default="", max_length=400)
    prompt: str | None = Field(default=None, max_length=4000)


class PromptBody(_Body):
    prompt: str = Field(min_length=1, max_length=4000)


class CaptionBody(_Body):
    caption: str = Field(min_length=1, max_length=1000)


class SettingsBody(_Body):
    llm_model: str | None = Field(default=None, max_length=200)
    voice_prefix: str | None = Field(default=None, max_length=200)
    auto_lines_after_adopt: bool | None = None


class RetrialBody(_Body):
    mode: str
    readings: list[str] | None = None


class DescribeBody(_Body):
    caption: str | None = Field(default=None, max_length=1000)
    ref_text: str | None = Field(default=None, max_length=400)


class RetryBody(_Body):
    target: str


class LinesBody(_Body):
    only: list[str] | None = Field(default=None, max_length=200)   # 指定した台詞 id だけ読み直す（無ければ全部）
    readings: list[str] | None = Field(default=None, max_length=8)


class BulkBody(_Body):
    action: str
    ids: list[str] | None = Field(default=None, max_length=200)   # 無ければ全員


class ImportVoicesBody(_Body):
    ids: list[str] | None = Field(default=None, max_length=200)
    prefix: str | None = Field(default=None, max_length=200)


def _runner(user: User = Depends(require_permission("project_lab.run")),
            _workflows: User = Depends(require_permission("workflows.run"))) -> User:
    return user


def _project(project_id: str):
    try:
        return cast_store.project_dir(project_id)
    except CastError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _bad(exc: CastError) -> HTTPException:
    return HTTPException(status_code=409 if "受付" in str(exc) or "作業" in str(exc) else 422, detail=str(exc))


def _gpu() -> dict[str, Any] | None:
    try:
        from app.monitoring import gpu

        sample = gpu.detect_provider().sample()
    except Exception:  # noqa: BLE001 - 取れなければ「不明」（GPU 監視の失敗で画面を落とさない）
        return None
    if not sample:
        return None
    used, total = sample.get("vram_used_bytes"), sample.get("vram_total_bytes")
    return {"vram_used_bytes": used, "vram_total_bytes": total,
            "utilization_percent": sample.get("utilization_percent"),
            "free_bytes": (total - used) if used is not None and total else None}


def _audit(db: Session, user: User, request: Request, project_id: str, action: str, pid: str = "") -> None:
    audit.record(db, f"project_lab.cast.{action}", user=user, resource_type="project_lab_cast",
                 resource_id=f"{project_id}/{pid}" if pid else project_id, request=request,
                 metadata={"project_id": project_id, "person": pid})


# 作業列へ積みうる操作（SonicForge が要る）。積む前に使えるか確かめ、使えなければ何も変えずに 409 で理由を返す
_VOICE_ACTIONS = frozenset({"submit", "retry", "voice_pick", "voice_other", "voice_redo", "voice_adopt", "voice_reregister",
                            "voice_retrial", "lines_rebuild", "describe_confirm"})
_IMAGE_ACTIONS = frozenset({"image_redo", "submit", "retry"})   # submit・retry は依頼・対象が立ち絵のときだけ（下）


async def ensure_ready(user: User, project, pid: str, action: str, target: str | None = None) -> None:
    from app.security.deps import user_permissions

    image = False
    if action in _IMAGE_ACTIONS:
        if action == "image_redo" or (action == "retry" and target == "image"):
            image = True
        elif action == "submit":
            def wants_image() -> bool:
                person = cast_store.find_person(project, pid)
                request = (cast_store.load_state(project)["people"].get(pid) or {}).get("request") or {}
                return "image" in cast_flow.targets_of(request, person)

            try:
                image = await asyncio.to_thread(wants_image)
            except CastError:
                image = False   # 人物が無い等は本処理が理由を返す
    voice = action in _VOICE_ACTIONS and not (action == "retry" and target == "image")
    if not (voice or image):
        return
    reason = await asyncio.to_thread(cast_exec.availability, user_permissions(user), image=image)
    if reason:
        raise HTTPException(status_code=409, detail=reason)


async def _act(project_id: str, pid: str, action: str, request: Request, db: Session, user: User, fn, *args,
               target: str | None = None) -> dict[str, Any]:
    project = _project(project_id)
    await ensure_ready(user, project, pid, action, target)
    cast_store.person_id(pid) if pid else None
    try:
        queued = await asyncio.to_thread(fn, project, *args)
    except CastError as exc:
        raise _bad(exc) from exc
    _audit(db, user, request, project_id, action, pid)
    for kind in queued or []:
        cast_flow.enqueue(project_id, pid, kind, user.id)
    if queued:
        cast_flow.kick()
    return await _person_response(project, project_id, pid)


async def _person_response(project, project_id: str, pid: str) -> dict[str, Any]:
    def build() -> dict[str, Any]:
        person = cast_store.find_person(project, pid)
        state = cast_store.load_state(project)
        view = cast_flow.person_view(project, person, state["people"].get(pid))
        view["queue"] = cast_flow.queue_snapshot(project_id)
        return view

    try:
        return await asyncio.to_thread(build)
    except CastError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("")
async def cast_overview(project_id: str, user: User = Depends(require_permission("project_lab.view"))):
    project = _project(project_id)
    try:
        data = await asyncio.to_thread(cast_flow.list_view, project, project_id)
    except CastError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    data["gpu"] = await asyncio.to_thread(_gpu)
    return data


@router.get("/summary")
async def cast_summary(project_id: str, user: User = Depends(require_permission("project_lab.view"))):
    """帯・一覧の大きなボタン用の軽い要約（読むだけ。人物の詳しい状態は作らない）。"""
    from app.security.deps import user_permissions

    project = _project(project_id)
    return await asyncio.to_thread(cast_bulk.summary, project, user_permissions(user))


@router.get("/people/{pid}")
async def cast_person(project_id: str, pid: str, user: User = Depends(require_permission("project_lab.view"))):
    return await _person_response(_project(project_id), project_id, pid)


@router.get("/file")
def cast_file(project_id: str, path: str = Query(min_length=1, max_length=512),
              user: User = Depends(require_permission("project_lab.view"))):
    project = _project(project_id)
    try:
        target = cast_store.safe_relative(project, path, must_exist=True, suffixes=cast_store.MEDIA_SUFFIXES)
    except CastError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    media = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    return FileResponse(target, media_type=media, headers={
        "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox",
        # 作り直しは同じ名前へ上書きする。毎回 ETag で確かめさせ、古い絵・音を出さない（304 なら中身は送らない）
        "Cache-Control": "private, no-cache"})


@router.get("/import-candidates")
def cast_import_candidates(project_id: str, user: User = Depends(require_permission("project_lab.view"))):
    return {"items": cast_store.import_candidates(_project(project_id))}


@router.post("/import")
async def cast_import(project_id: str, body: ImportBody, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    project = _project(project_id)
    try:
        people = await asyncio.to_thread(cast_store.import_cast, project, body.path)
    except CastError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, request, project_id, "import")
    return {"imported": len(people)}


@router.post("/people", status_code=201)
async def cast_new_person(project_id: str, body: NewPersonBody, request: Request,
                          user: User = Depends(_runner), db: Session = Depends(get_db)):
    project = _project(project_id)
    try:
        person = await asyncio.to_thread(cast_store.add_person, project, body.model_dump())
    except CastError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, request, project_id, "new_person", person["id"])
    return person


@router.put("/people/{pid}")
async def cast_edit_person(project_id: str, pid: str, body: PersonEditBody, request: Request,
                           user: User = Depends(_runner), db: Session = Depends(get_db)):
    def edit(project):
        cast_store.update_person(project, pid, body.model_dump(exclude_none=True))
        return []

    return await _act(project_id, pid, "edit_person", request, db, user, edit)


@router.put("/people/{pid}/request")
async def cast_request(project_id: str, pid: str, body: RequestBody, request: Request,
                       user: User = Depends(_runner), db: Session = Depends(get_db)):
    def save(project):
        data = body.model_dump()
        if data.get("gender") is None:
            data.pop("gender")
        cast_flow.save_request(project, pid, data)
        return []

    return await _act(project_id, pid, "request", request, db, user, save)


@router.post("/people/{pid}/submit")
async def cast_submit(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "submit", request, db, user,
                      lambda project: cast_flow.submit(project, project_id, pid, user.id))


@router.post("/people/{pid}/cancel")
async def cast_cancel(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "cancel", request, db, user,
                      lambda project: cast_flow.cancel_request(project, project_id, pid, user.id))


@router.post("/people/{pid}/retry")
async def cast_retry(project_id: str, pid: str, body: RetryBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "retry", request, db, user,
                      lambda project: cast_flow.retry(project, project_id, pid, body.target, user.id), target=body.target)


# ---- 声 ----

@router.post("/people/{pid}/voice/pick")
async def voice_pick(project_id: str, pid: str, body: IndexBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_pick", request, db, user,
                      lambda project: cast_flow.voice_pick(project, project_id, pid, body.index, user.id))


@router.post("/people/{pid}/voice/star")
async def voice_star(project_id: str, pid: str, body: IndexBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_star", request, db, user,
                      lambda project: (cast_flow.star(project, pid, "voice", body.index), [])[1])


@router.post("/people/{pid}/voice/other")
async def voice_other(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_other", request, db, user,
                      lambda project: cast_flow.voice_other(project, project_id, pid, user.id))


@router.post("/people/{pid}/voice/redo")
async def voice_redo(project_id: str, pid: str, body: NoteBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_redo", request, db, user,
                      lambda project: cast_flow.voice_redo(project, project_id, pid, body.note, user.id))


@router.post("/people/{pid}/voice/adopt")
async def voice_adopt(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_adopt", request, db, user,
                      lambda project: cast_flow.voice_adopt(project, project_id, pid, user.id))


@router.post("/people/{pid}/voice/reregister")
async def voice_reregister(project_id: str, pid: str, request: Request,
                           user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_reregister", request, db, user,
                      lambda project: cast_flow.voice_reregister(project, project_id, pid, user.id))


@router.get("/presets/sonic-status")
async def preset_sonic_status(project_id: str, user: User = Depends(require_permission("project_lab.run")),
                              _workflows: User = Depends(require_permission("workflows.run"))):
    """各プリセットの声が SonicForge に今あるか（sonic.voice.list を 1 回。開いたときだけ呼ぶ）。"""
    project = _project(project_id)
    presets = await asyncio.to_thread(cast_presets.list_presets, project)
    try:
        user_ctx = await asyncio.to_thread(cast_flow._load_user, user.id)
        voices = await cast_exec.executors.voice_list(user_ctx)
    except (CastError, cast_exec.ExecError) as exc:
        return {"ok": False, "reason": str(exc), "status": {}}
    by_id = {v.get("voice_id") for v in voices}
    by_name = {v.get("name") for v in voices}
    status = {}
    for p in presets:
        if p.get("voice_id") in by_id:
            status[p["id"]] = "present"
        elif p.get("voice_name") in by_name:
            status[p["id"]] = "name_conflict"
        else:
            status[p["id"]] = "missing"
    return {"ok": True, "status": status}


@router.get("/people/{pid}/lines")
async def lines_report(project_id: str, pid: str, user: User = Depends(require_permission("project_lab.view"))):
    """全台詞の作り直しの報告（行ごとの判定・ファイル）。"""
    project = _project(project_id)
    cast_store.person_id(pid)

    def build() -> dict[str, Any]:
        state = cast_store.load_state(project)
        fl = ((state["people"].get(pid) or {}).get("flow") or {}).get("lines")
        report = cast_presets.load_report(project, pid)
        return {"report": report, "summary": cast_flow.lines_summary(project, pid, fl),
                "readings": list((fl or {}).get("readings") or [])}

    try:
        return await asyncio.to_thread(build)
    except CastError as exc:
        raise _bad(exc) from exc


@router.get("/lines/overview")
async def lines_overview(project_id: str, user: User = Depends(require_permission("project_lab.view"))):
    """全員の台詞（人ごとの合格・要確認・外した・未評価と合計）。"""
    project = _project(project_id)
    try:
        return await asyncio.to_thread(cast_bulk.overview, project)
    except CastError as exc:
        raise _bad(exc) from exc


@router.post("/lines/bulk/plan")
async def lines_bulk_plan(project_id: str, body: BulkBody, user: User = Depends(require_permission("project_lab.view"))):
    """押す前の見積り（対象の人数・行数・見込み時間と、対象にならない人）。何も積まない。"""
    project = _project(project_id)
    try:
        made = await asyncio.to_thread(cast_bulk.plan, project, body.action, body.ids)
    except CastError as exc:
        raise _bad(exc) from exc
    made.pop("_only", None)
    return made


@router.post("/lines/bulk")
async def lines_bulk(project_id: str, body: BulkBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    """人ごとに作業列へ積む（要確認だけ読み直す・全台詞を作り直す・今の音を ASR で評価し直す）。"""
    project = _project(project_id)
    await ensure_ready(user, project, "", "lines_rebuild")
    try:
        made = await asyncio.to_thread(cast_bulk.start, project, project_id, body.action, body.ids, user.id)
    except CastError as exc:
        raise _bad(exc) from exc
    _audit(db, user, request, project_id, f"lines_bulk_{body.action}")
    for pid, kind in made["queued"]:
        cast_flow.enqueue(project_id, pid, kind, user.id)
    if made["queued"]:
        cast_flow.kick()
    made["queued"] = [{"id": pid, "kind": kind} for pid, kind in made["queued"]]
    return made


@router.post("/lines/bulk/cancel")
async def lines_bulk_cancel(project_id: str, request: Request,
                            user: User = Depends(_runner), db: Session = Depends(get_db)):
    """順番待ちは外し、動いている人はいまの 20 行を終えたところで止める。"""
    project = _project(project_id)
    stopped = await asyncio.to_thread(cast_bulk.cancel_all, project, project_id)
    _audit(db, user, request, project_id, "lines_bulk_cancel")
    return {"stopped": stopped}


@router.post("/voices/import")
async def voices_import(project_id: str, body: ImportVoicesBody, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    """SonicForge にある既存の声を「取り込んだ声（版 0）」として登録する（声は作り直さない）。"""
    project = _project(project_id)
    try:
        user_ctx = await asyncio.to_thread(cast_flow._load_user, user.id)
        result = await cast_bulk.import_voices(project, user_ctx, body.ids, body.prefix)
    except (CastError, cast_exec.ExecError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, request, project_id, "voices_import")
    return result


@router.post("/people/{pid}/lines/rebuild")
async def lines_rebuild(project_id: str, pid: str, body: LinesBody, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    names = body.readings
    if names is not None and any(not re.fullmatch(r"[A-Za-z0-9_.\-぀-ヿ㐀-鿿]{1,64}", r) for r in names):
        raise HTTPException(status_code=422, detail="読みの辞書の名前が不正です")
    return await _act(project_id, pid, "lines_rebuild", request, db, user,
                      lambda project: cast_flow.lines_rebuild(project, project_id, pid, user.id, only=body.only, readings=names))


@router.post("/people/{pid}/lines/cancel")
async def lines_cancel(project_id: str, pid: str, request: Request,
                       user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "lines_cancel", request, db, user,
                      lambda project: cast_flow.lines_cancel(project, project_id, pid))


@router.post("/people/{pid}/lines/{stem}/accept")
async def lines_accept(project_id: str, pid: str, stem: str, request: Request,
                       user: User = Depends(_runner), db: Session = Depends(get_db)):
    """要確認・読み飛ばしの行を、聞いて「これでよい」（合格）にする。元の判定は残る。"""
    return await _act(project_id, pid, "lines_accept", request, db, user,
                      lambda project: cast_flow.lines_accept(project, pid, stem))


@router.post("/people/{pid}/lines/{stem}/accept/undo")
async def lines_accept_undo(project_id: str, pid: str, stem: str, request: Request,
                            user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "lines_accept_undo", request, db, user,
                      lambda project: cast_flow.lines_accept_undo(project, pid, stem))


@router.post("/people/{pid}/voice/retrial")
async def voice_retrial(project_id: str, pid: str, body: RetrialBody, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_retrial", request, db, user,
                      lambda project: cast_flow.voice_retrial(project, project_id, pid, body.mode, body.readings, user.id))


# ---- 立ち絵 ----

@router.post("/people/{pid}/image/pick")
async def image_pick(project_id: str, pid: str, body: IndexBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_pick", request, db, user,
                      lambda project: (cast_flow.image_pick(project, pid, body.index), [])[1])


@router.post("/people/{pid}/image/star")
async def image_star(project_id: str, pid: str, body: IndexBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_star", request, db, user,
                      lambda project: (cast_flow.star(project, pid, "image", body.index), [])[1])


@router.post("/people/{pid}/image/other")
async def image_other(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_other", request, db, user,
                      lambda project: (cast_flow.image_other(project, pid), [])[1])


@router.post("/people/{pid}/image/redo")
async def image_redo(project_id: str, pid: str, body: NoteBody, request: Request,
                     user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_redo", request, db, user,
                      lambda project: cast_flow.image_redo(project, project_id, pid, body.note, user.id, body.prompt))


@router.post("/people/{pid}/image/adopt")
async def image_adopt(project_id: str, pid: str, request: Request,
                      user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_adopt", request, db, user,
                      lambda project: cast_flow.image_adopt(project, project_id, pid, user.id))


@router.put("/people/{pid}/image/prompt")
async def image_prompt(project_id: str, pid: str, body: PromptBody, request: Request,
                       user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "image_prompt", request, db, user,
                      lambda project: (cast_flow.image_prompt(project, pid, body.prompt), [])[1])


# ---- 新しい人物の説明文 ----

@router.put("/people/{pid}/describe")
async def describe_save(project_id: str, pid: str, body: DescribeBody, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "describe_save", request, db, user,
                      lambda project: (cast_flow.describe_save(project, pid, body.caption, body.ref_text), [])[1])


@router.post("/people/{pid}/describe/redo")
async def describe_redo(project_id: str, pid: str, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "describe_redo", request, db, user,
                      lambda project: cast_flow.describe_redo(project, project_id, pid, user.id))


@router.post("/people/{pid}/describe/confirm")
async def describe_confirm(project_id: str, pid: str, request: Request,
                           user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "describe_confirm", request, db, user,
                      lambda project: cast_flow.describe_confirm(project, project_id, pid, user.id))


@router.put("/people/{pid}/voice/caption")
async def voice_caption(project_id: str, pid: str, body: CaptionBody, request: Request,
                        user: User = Depends(_runner), db: Session = Depends(get_db)):
    return await _act(project_id, pid, "voice_caption", request, db, user,
                      lambda project: (cast_flow.voice_caption(project, pid, body.caption), [])[1])


# ---- 設定（手元の LLM のモデル。空ならゲートウェイが選んだ手元のモデル）----

@router.get("/settings")
async def cast_settings(project_id: str, user: User = Depends(require_permission("project_lab.view"))):
    return await asyncio.to_thread(cast_store.load_settings, _project(project_id))


@router.put("/settings")
async def cast_save_settings(project_id: str, body: SettingsBody, request: Request,
                             user: User = Depends(_runner), db: Session = Depends(get_db)):
    try:
        result = await asyncio.to_thread(cast_store.save_settings, _project(project_id), body.llm_model, body.voice_prefix,
                                            body.auto_lines_after_adopt)
    except CastError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    _audit(db, user, request, project_id, "settings")
    return result
