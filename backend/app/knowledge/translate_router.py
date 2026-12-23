"""全文の翻訳キューの API（/api/v1/knowledge/translate-queue ・ /documents/{ref}/translation）。処理は knowledge/translate_queue.py。
閲覧は workflows.run・操作は workflows.edit・設定は settings.manage。操作は監査ログへ（ref と件の id だけ。本文は書かない）。"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.audit import service as audit
from app.database import get_db
from app.knowledge import doc_translate, documents, store, translate_queue as tq
from app.models import User
from app.security.deps import require_permission

router = APIRouter(tags=["knowledge-translate"])   # 接頭辞 /knowledge は取り込み先の knowledge/router.py が付ける
VIEW = Depends(require_permission("workflows.run"))
EDIT = require_permission("workflows.edit")


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, tq.QueueError):
        return HTTPException(status_code=exc.status, detail=str(exc))
    return HTTPException(status_code=404 if "ありません" in str(exc) else 422, detail=str(exc))


class EnqueueBody(BaseModel):
    ref: str
    start: int = Field(default=0, ge=0)
    end: int | None = Field(default=None, ge=1)
    model: str = ""                      # 手元のモデルの別名。空は既定。クラウドへ出す指定は無い
    priority: int = Field(default=0, ge=-10, le=10)


class RetranslateBody(BaseModel):
    chunks: list[int] | None = None      # 空・省略は全部
    model: str | None = None


class PriorityBody(BaseModel):
    priority: int = Field(ge=-10, le=10)


class MoveBody(BaseModel):
    direction: str


class SettingsBody(BaseModel):
    yield_enabled: bool | None = None
    idle_seconds: int | None = Field(default=None, ge=0, le=3600)
    default_model: str | None = None


@router.get("/translate-queue")
async def queue_list(user: User = VIEW):
    return {"items": await asyncio.to_thread(tq.list_items), "status": await asyncio.to_thread(tq.status)}


@router.get("/translate-queue/models")
async def queue_models(user: User = VIEW):
    from app.models_mgmt import local_llm, splash

    rows = await asyncio.to_thread(local_llm.llm_instances)
    rows = rows + [item for item in [await asyncio.to_thread(splash.model)] if item]
    return {"models": [{"alias": str(r["alias"]), "runtime": str(r.get("runtime") or "")} for r in rows]}


@router.post("/translate-queue", status_code=201)
async def queue_add(body: EnqueueBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    try:
        doc = await asyncio.to_thread(documents.get_document, body.ref)
        text = await asyncio.to_thread(documents.document_text, body.ref)
        item = await asyncio.to_thread(tq.enqueue_sync, body.ref, doc, text, body.start, body.end, body.model, body.priority, user.id)
    except (tq.QueueError, store.KnowledgeError) as exc:
        raise _err(exc) from exc
    audit.record(db, "knowledge.translate_queue.add", user=user, resource_type="knowledge", resource_id=body.ref, request=request,
                 metadata={"item": item["id"], "chunks": item["chunks_total"], "model": body.model})
    return item


async def _op(name: str, item_id: str, fn, request: Request, user: User, db, **meta):
    try:
        out = await asyncio.to_thread(fn)
    except (tq.QueueError, store.KnowledgeError) as exc:
        raise _err(exc) from exc
    audit.record(db, f"knowledge.translate_queue.{name}", user=user, resource_type="knowledge", resource_id=item_id, request=request, metadata=meta)
    return out


@router.post("/translate-queue/{item_id}/pause")
async def queue_pause(item_id: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    return await _op("pause", item_id, lambda: tq.pause(item_id), request, user, db)


@router.post("/translate-queue/{item_id}/resume")
async def queue_resume(item_id: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    return await _op("resume", item_id, lambda: tq.resume(item_id), request, user, db)


@router.post("/translate-queue/{item_id}/stop")
async def queue_stop(item_id: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    return await _op("stop", item_id, lambda: tq.stop(item_id), request, user, db)


@router.post("/translate-queue/{item_id}/priority")
async def queue_priority(item_id: str, body: PriorityBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    return await _op("priority", item_id, lambda: tq.set_priority(item_id, body.priority), request, user, db, priority=body.priority)


@router.post("/translate-queue/{item_id}/move")
async def queue_move(item_id: str, body: MoveBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    return await _op("move", item_id, lambda: tq.move(item_id, body.direction), request, user, db, direction=body.direction)


@router.post("/translate-queue/{item_id}/retranslate")
async def queue_retranslate(item_id: str, body: RetranslateBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    def run():
        item = tq._find(item_id)                       # noqa: SLF001 - 同じ package の部品
        doc = documents.get_document(item["ref"])
        text = documents.document_text(item["ref"])
        return tq.retranslate(item_id, body.chunks, body.model, doc, text)

    return await _op("retranslate", item_id, run, request, user, db, chunks=len(body.chunks or []), model=body.model or "")


@router.delete("/translate-queue/{item_id}")
async def queue_remove(item_id: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    await _op("remove", item_id, lambda: tq.remove(item_id), request, user, db)
    return {"ok": True}


@router.put("/translate-queue-settings")
async def queue_settings(body: SettingsBody, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    patch = body.model_dump(exclude_none=True)
    return await _op("settings", "settings", lambda: tq.set_settings(patch), request, user, db, keys=sorted(patch))


@router.get("/documents/{ref}/translate-info")
async def translate_info(ref: str, user: User = VIEW):
    """資料の詳細の「全文を訳す」用: 入れてよいか（理由つき）・英語か・訳の済み具合・この資料のキューの項目。"""
    try:
        doc = await asyncio.to_thread(documents.get_document, ref)
        text = await asyncio.to_thread(documents.document_text, ref)
    except store.KnowledgeError as exc:
        raise _err(exc) from exc
    reason = tq.refuse_reason(doc)
    info = {"allowed": reason is None, "reason": reason, "english": doc_translate.is_english(text[:3000]), "chars": len(text),
            "items": [i for i in await asyncio.to_thread(tq.list_items) if i["ref"] == ref]}
    if reason is None and info["english"] and text.strip():
        data = await asyncio.to_thread(tq.read_chunks, doc, text, 0, None, 0, 0)
        info.update({"chunks": data["n"], "translated": data["translated"]})
    return info


@router.get("/documents/{ref}/translation")
async def translation_view(ref: str, offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
                           start: int = Query(0, ge=0), end: int | None = Query(None, ge=1), user: User = VIEW):
    """読む用: 原文の塊と覚えている訳（原文は置き換えない）。AI に入れてよい資料だけ（訳は AI の出力なので）。"""
    try:
        doc = await asyncio.to_thread(documents.get_document, ref)
        text = await asyncio.to_thread(documents.document_text, ref)
        reason = tq.refuse_reason(doc)
        if reason:
            raise HTTPException(status_code=422, detail=reason)
        return await asyncio.to_thread(tq.read_chunks, doc, text, start, end, offset, limit)
    except (store.KnowledgeError, doc_translate.DocTranslateError) as exc:
        raise _err(exc) from exc
