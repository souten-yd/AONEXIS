"""ナレッジ（横断検索・文書・図・規格・PDF の取り込み）API。/api/v1/knowledge/...

既存のコレクション管理（app/workflows/knowledge_router.py）と同じ接頭辞に足す。閲覧は workflows.run、登録は workflows.edit。
画面での閲覧（consumer=human）では機密も見えるが、規格の本文は保存が許されたものしか持っていない。
"""
from __future__ import annotations

import asyncio
import re
import uuid
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from app.audit import service as audit
from app.database import get_db
from app.knowledge import access_gate, books, chat_space, docextract, docview, documents, ingest_resume, intake, library, material_kinds, standards, store, trash
from app.knowledge import standards_license as sl
from app.models import User
from app.security.deps import require_permission, require_permissions, user_permissions

router = APIRouter(prefix="/knowledge", tags=["knowledge"])
VIEW = Depends(require_permission("workflows.run"))
EDIT = require_permission("workflows.edit")
MAX_VIEW_CHARS = 400_000
PREVIEW_CHARS = 20_000          # 詳細（GET /documents/{ref}）が既定で載せる本文の冒頭。続きは GET /documents/{ref}/text（範囲）で取る
TEXT_PAGE_MAX = 60_000          # 範囲で取る本文の 1 回の上限

from app.knowledge.translate_router import router as _translate_router  # noqa: E402  全文の翻訳キュー（knowledge/translate_queue.py）

router.include_router(_translate_router)


def _wrap(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=404 if "ありません" in str(exc) else 422, detail=str(exc)) from exc


@router.get("/material-kinds")
async def material_kinds_table(user: User = VIEW):
    """資料の種類の表（id・表示名・並び・どこから引くか）。探す・資料・入れるの画面が同じ表を読む（knowledge/material_kinds の 1 か所。画面は読み替えの表を持たない）。"""
    return material_kinds.table()


@router.get("/documents")
async def list_documents(
        category: str = Query("patent", max_length=120),
        section: str = Query("", max_length=1), q: str = Query("", max_length=2000),
        assignee: str = Query("", max_length=300), publisher: str = Query("", max_length=120),
        year: int | None = Query(None, ge=1700, le=2200), status: str = Query("", max_length=40),
        sort: str = Query("", pattern="^(|newest|relevance)$"), match: str = Query("strict", pattern="^(strict|broad)$"),
        page: int = Query(1, ge=1), per_page: int = Query(50, ge=1, le=library.MAX_PER_PAGE),
        refs_only: bool = Query(False), user: User = VIEW):
    """資料の一覧（分類ごとの閲覧）。category は資料の種類（material_kinds）をカンマ区切りで複数選べる。空か all は全部。講座・参照コード・ベンチマークは Noesis の一覧を同じ表に並べる。大分類・出願人・年・発行元・状態で絞り、検索語は既存の文書検索を通す。

    match=strict は入力に合わせて絞る（語を含む文書だけ・全文検索だけで速い）。broad は意味の近い文書も（埋め込みが使えれば）。"""
    vector, model = (None, "")
    if q.strip() and match == "broad":
        from app.knowledge import context

        vector, model = await context.query_vector(q)
    return await asyncio.to_thread(
        _wrap, library.browse, category=category, section=section, q=q, assignee=assignee, publisher=publisher,
        year=year, status=status, sort=sort, match=match, page=page, per_page=per_page, query_vector=vector, model=model,
        refs_only=refs_only)


class RefsBody(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=trash.MAX_REFS)


def _audit_refs(db, user, request, action: str, refs: list[str], done: list[str]) -> None:
    # 題名は残さない。件数と ref だけ
    audit.record(db, action, user=user, resource_type="knowledge", resource_id=f"{len(done)}件", request=request,
                 metadata={"count": len(done), "requested": len(refs), "refs": done[:trash.MAX_REFS]})


@router.post("/documents/delete")
async def delete_documents(body: RefsBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """資料を選んで消す（ごみ箱へ。30 日間は戻せる。守る資料も同じ）。"""
    out = await asyncio.to_thread(_wrap, trash.trash, body.refs)
    _audit_refs(db, user, request, "knowledge.documents_delete", body.refs, out["trashed"])
    return {**out, "retention_days": trash.RETENTION_DAYS}


@router.post("/documents/restore")
async def restore_documents(body: RefsBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    out = await asyncio.to_thread(_wrap, trash.restore, body.refs)
    _audit_refs(db, user, request, "knowledge.documents_restore", body.refs, out["restored"])
    return out


@router.get("/trash")
async def list_trash(user: User = VIEW, db=Depends(get_db)):
    """ごみ箱の一覧（資料の中のエキスパートから見る）。他の人の会話の添付は出さない。"""
    items = await asyncio.to_thread(trash.list_trash)
    items = await asyncio.to_thread(chat_space.visible, db, user, items)
    return {"items": items, "collections": trash.trashed_collections(items), "retention_days": trash.RETENTION_DAYS}


@router.delete("/documents/{ref}")
async def delete_document(ref: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    out = await asyncio.to_thread(_wrap, trash.trash, [ref])
    if not out["trashed"]:
        raise HTTPException(status_code=404, detail="文書がありません")
    _audit_refs(db, user, request, "knowledge.documents_delete", [ref], out["trashed"])
    return {**out, "retention_days": trash.RETENTION_DAYS}


class BookTitleBody(BaseModel):
    title: str = Field(min_length=1, max_length=books.BOOK_TITLE_MAX)


@router.patch("/books/{ref}/title")
def rename_book(ref: str, body: BookTitleBody, request: Request,
                user: User = Depends(require_permissions("workflows.run", "workflows.edit")), db=Depends(get_db)):
    """本の表示名だけを変える。監査に題名は残さない。"""
    out = _wrap(books.rename, ref, body.title)
    _audit_refs(db, user, request, "knowledge.book_rename", [out["ref"]], [out["ref"]])
    return out


@router.get("/research/settings")
def research_settings(user: User = VIEW):
    from app.knowledge import research

    return research.settings()


class ResearchSettingsBody(BaseModel):
    auto_save_mode: Literal["deep", "all", "off"]


@router.put("/research/settings")
def put_research_settings(body: ResearchSettingsBody, user: User = Depends(EDIT)):
    from app.knowledge import research

    return research.set_settings(body.auto_save_mode)


class ResearchBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    answer: str = Field(min_length=1, max_length=100_000)
    evidence: list[dict] = Field(min_length=1, max_length=40)
    claims: list[dict] | None = None
    points: list[str] | None = None
    conversation_id: str = ""
    confidential: bool = False


@router.post("/research", status_code=201)
async def save_research(body: ResearchBody, user: User = Depends(EDIT)):
    """調査と根拠を知識へ入れる（画面の「保存」・外の道具用。入口は intake）。"""
    from app.knowledge import research

    return await asyncio.to_thread(_wrap, lambda: research.save(
        question=body.question, answer=body.answer, evidence=body.evidence, claims=body.claims, points=body.points,
        created_by="assistant", conversation_id=body.conversation_id, confidential=body.confidential))


class VerdictsBody(BaseModel):
    verdicts: list[dict] = Field(min_length=1, max_length=200)


@router.post("/research/{ref}/verdicts")
async def set_research_verdicts(ref: str, body: VerdictsBody, user: User = Depends(EDIT)):
    """主張ごとの判定（Supported など）を書く。判定を付ける段（別の班）がここへ書く。"""
    from app.knowledge import research

    return await asyncio.to_thread(_wrap, research.set_verdicts, ref, body.verdicts)


@router.get("/research/{ref}")
def get_research(ref: str, user: User = VIEW):
    """調査と根拠（答え・主張ごとの根拠・根拠の一覧）。"""
    from app.knowledge import research

    return _wrap(research.get, ref)


@router.get("/documents/{ref}/cited-by")
def document_cited_by(ref: str, user: User = VIEW):
    """この資料を根拠にした調査（逆引き）。"""
    from app.knowledge import research

    return {"research": _wrap(research.cited_by, ref)}


@router.get("/documents/{ref}/copies")
async def document_copies(ref: str, user: User = VIEW):
    """同じ公報の、ほかの文書（公開のページと手元の PDF など）。資料の一覧では 1 件にまとめて見せ、詳細で出どころを並べる。"""
    return {"copies": await asyncio.to_thread(library.copies, ref)}


@router.get("/documents/{ref}")
def get_document(ref: str, text_limit: int = Query(PREVIEW_CHARS, ge=0, le=MAX_VIEW_CHARS), user: User = VIEW):
    """文書の詳細。本文は冒頭 text_limit 字（既定 20,000）だけ載せる（1,400 ページの本で応答が 800KB になり重かった・2026-12-04）。
    全体の長さは text_chars。続き・章の本文は GET /documents/{ref}/text?start&end で必要なときに取る。"""
    doc = _wrap(documents.get_document, ref)
    text = _wrap(documents.document_text, ref)
    doc["text"] = text[:text_limit]
    doc["text_chars"] = len(text)
    doc["text_truncated"] = len(text) > text_limit
    doc["related"] = _wrap(documents.related_documents, ref, 12)
    from app.knowledge import analysis

    doc["annotations"] = _wrap(analysis.annotations_with_state, ref)
    doc["analysis_kinds"] = {k: v["label"] for k, v in analysis.KINDS.items()}
    # 図 1 枚ごとの資産（layout_figure）は何千件にもなる（1,400 ページの本で 2,700 件）。図は GET /documents/{ref}/figures（ページ送り）で取る
    doc["figure_assets"] = sum(1 for a in doc["assets"] if a["role"] == "layout_figure")
    doc["assets"] = [a for a in doc["assets"] if a["role"] != "layout_figure"]
    for asset in doc["assets"]:
        asset["url"] = f"/api/v1/knowledge/assets/{asset['sha256']}"
    return doc


@router.get("/documents/{ref}/text")
def document_text_range(ref: str, start: int = Query(0, ge=0), end: int | None = Query(None, ge=1), user: User = VIEW):
    """本文の範囲（文字位置 [start, end)。1 回 60,000 字まで）。章の本文・「続きを読む」用。返した範囲の次の位置を next に返す（無ければ null）。"""
    text = _wrap(documents.document_text, ref)
    stop = min(len(text), start + TEXT_PAGE_MAX, end if end is not None else len(text))
    return {"start": start, "end": stop, "text": text[start:stop], "chars": len(text), "next": stop if stop < min(len(text), end or len(text)) else None}


class RangeBody(BaseModel):
    start: int = Field(default=0, ge=0)
    end: int | None = Field(default=None, ge=1)
    force: bool = False


@router.get("/documents/{ref}/chapters")
def document_chapters(ref: str, user: User = VIEW):
    """本の章の一覧（目次 meta.book.toc から。章ごとのページ・本文の文字位置の範囲。目次が無ければ空）。本文は返さない。"""
    from app.knowledge import chapters

    return _wrap(chapters.build, ref)


@router.get("/documents/{ref}/ranges")
def document_ranges(ref: str, user: User = VIEW):
    """「訳す」「要約する」の範囲の選択肢（章・ページ）と、本文が英語か・手元の LLM が許されているか（判定シートを読むだけ）。"""
    from app.knowledge import doc_translate

    doc = _wrap(documents.get_document, ref)
    text = _wrap(documents.document_text, ref)
    try:
        doc_translate.allowed(doc)
        ok = True
    except doc_translate.DocTranslateError:
        ok = False
    return {"sections": doc_translate.sections(text[:MAX_VIEW_CHARS]), "english": doc_translate.is_english(text[:3000]), "allowed": ok, "chars": len(text)}


@router.post("/documents/{ref}/translate")
async def translate_document(ref: str, body: RangeBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """範囲を手元の LLM で日本語に訳す。塊ごとに 1 行の JSON（NDJSON）で、できた所から流す。覚えがある塊は LLM を呼ばず即返す。"""
    import json as _json

    from app.knowledge import doc_translate

    stream = doc_translate.translate_stream(ref, body.start, body.end, request)
    try:
        first = await stream.__anext__()           # 断る理由はここで 4xx にする（流し始めてからでは変えられない）
    except doc_translate.DocTranslateError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=404 if "ありません" in str(exc) else 422, detail=str(exc)) from exc
    audit.record(db, "knowledge.translate", user=user, resource_type="knowledge", resource_id=ref, request=request, metadata={"start": body.start, "end": body.end})

    async def lines():
        yield _json.dumps(first, ensure_ascii=False) + "\n"
        try:
            async for row in stream:
                yield _json.dumps(row, ensure_ascii=False) + "\n"
        except doc_translate.DocTranslateError as exc:
            yield _json.dumps({"error": str(exc)}, ensure_ascii=False) + "\n"

    return StreamingResponse(lines(), media_type="application/x-ndjson")


@router.post("/documents/{ref}/summarize")
async def summarize_document(ref: str, body: RangeBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """範囲を手元の LLM で日本語に要約する。覚えがあれば即返す。"""
    from app.knowledge import doc_translate

    try:
        out = await doc_translate.summarize(ref, body.start, body.end, request, force=body.force)
    except doc_translate.DocTranslateError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=404 if "ありません" in str(exc) else 422, detail=str(exc)) from exc
    audit.record(db, "knowledge.summarize", user=user, resource_type="knowledge", resource_id=ref, request=request, metadata={"start": body.start, "end": body.end})
    return out


@router.get("/assets/{sha256}")
def get_asset(sha256: str, user: User = VIEW):
    """文書に付いた原本・図。ハッシュで指定し、登録された blob だけを返す（任意のパスは開かない）。"""
    info = _wrap(store.blob_info, sha256)
    if info is None:
        raise HTTPException(status_code=404, detail="ありません")
    path = _wrap(store.blob_path, sha256)
    mime = info[1]["mime"]
    if mime not in ("application/pdf", "image/png", "image/jpeg", "image/webp", "application/json"):
        raise HTTPException(status_code=415, detail="表示できない形式です")
    return FileResponse(path, media_type=mime, headers={"Cache-Control": "private, max-age=86400",
                                                        "X-Content-Type-Options": "nosniff"})


@router.get("/documents/{ref}/layout")
def get_layout(ref: str, user: User = VIEW):
    """文書の構造（ページ・表・図の数）。取り出していなければ null。"""
    layout = _wrap(docview.summary, ref)
    if layout is not None:
        from app.knowledge import pdf_tables

        # 👁️（VLM で読む）を出してよいか。判定は入口の方針（meta.policy）を読むだけ（pdf_tables.vlm_permitted_doc）
        layout["vlm_ok"] = pdf_tables.vlm_permitted_doc(_wrap(documents.get_document, ref))
    return {"layout": layout}


@router.post("/documents/{ref}/layout", status_code=201)
async def build_layout(ref: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """保存済みの原本から文章・表・図を取り出し直す（既存の文書への後付け）。ローカルの CPU だけを使う。"""
    if not docextract.available():
        raise HTTPException(status_code=503, detail="pypdfium2・pdfplumber・Pillow が入っていません")
    info = await asyncio.to_thread(lambda: _wrap(docview.build, ref))
    audit.record(db, "knowledge.layout", user=user, resource_type="knowledge", resource_id=ref, request=request,
                 metadata={"figures": info.get("figures"), "pages": info.get("pages")})
    return info


@router.get("/documents/{ref}/pages/{page}/rebuilt")
def rebuilt_page(ref: str, page: int, mode: str = "layout", user: User = VIEW):
    """軽い部品から組み直した 1 ページ分の HTML（mode=layout は元の位置どおり、flow は読む順）。"""
    if mode not in ("layout", "flow"):
        raise HTTPException(status_code=422, detail="mode は layout か flow")
    try:
        return {"page": page, "mode": mode, "html": _wrap(docview.page_html, ref, page, mode), "css": docextract.PAGE_CSS}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/documents/{ref}/pages/{page}/original.webp")
def original_page(ref: str, page: int, user: User = VIEW):
    """見比べ用の、元の PDF のページ（保存せず都度描いた WebP）。"""
    try:
        data = _wrap(docview.original_page_webp, ref, page)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(content=data, media_type="image/webp", headers={"Cache-Control": "private, max-age=3600"})


@router.get("/documents/{ref}/tables")
def list_tables(ref: str, offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1, le=500),
                page_from: int | None = Query(None, ge=1), page_to: int | None = Query(None, ge=1), user: User = VIEW):
    """表の一覧。limit を付けるとページ送り（offset・limit）、page_from・page_to でページの範囲（章）に絞る。total は範囲に入る全件。"""
    items, total = docview.window(_wrap(docview.tables, ref), offset=offset, limit=limit, page_from=page_from, page_to=page_to)
    return {"tables": items, "total": total, "offset": offset}


@router.get("/documents/{ref}/tables/{table_id}")
def get_table(ref: str, table_id: str, format: str = "json", user: User = VIEW):
    table = next((t for t in _wrap(docview.tables, ref) if t["id"] == table_id), None)
    if table is None:
        raise HTTPException(status_code=404, detail="表がありません")
    if format == "csv":
        return Response(content=docextract.table_csv(table["rows"]), media_type="text/csv; charset=utf-8")
    return table


@router.get("/documents/{ref}/figures")
def list_figures(ref: str, offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1, le=500),
                 page_from: int | None = Query(None, ge=1), page_to: int | None = Query(None, ge=1), user: User = VIEW):
    """図の一覧（ページ送り・ページの範囲は表と同じ）。"""
    items, total = docview.window(_wrap(docview.figures, ref), offset=offset, limit=limit, page_from=page_from, page_to=page_to)
    return {"figures": items, "total": total, "offset": offset}


class AnalysisBody(BaseModel):
    kind: str = Field(pattern="^(summary|claim_review)$")


class ReviewBody(BaseModel):
    review_status: str = Field(pattern="^(unreviewed|checked|rejected)$")


@router.post("/documents/{ref}/analyses", status_code=201)
async def analyze(ref: str, body: AnalysisBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """文献をローカル専用の AI で要約・請求項の確認をする（Jobs）。結果は未確認の推論として注釈に残る。"""
    from app.jobs import service as jobs
    from app.knowledge import analysis
    from app.patents import service as patents_service

    doc = await asyncio.to_thread(_wrap, documents.get_document, ref)
    if intake.effective_policy(doc)["ai_use"] == "prohibited":
        raise HTTPException(status_code=422, detail="この文書は利用条件により AI に入力できません")
    try:
        await patents_service.resolve_local_target()
    except patents_service.LocalAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    async def run(job: jobs.Job) -> dict:
        return await analysis.run(job, ref, body.kind)

    job = jobs.create("knowledge.analysis", f"文献の{analysis.KINDS[body.kind]['label']}: {doc['title']}"[:120], run,
                      owner_user_id=user.id)
    audit.record(db, "knowledge.analyze", user=user, resource_type="knowledge", resource_id=ref, request=request,
                 metadata={"kind": body.kind, "job_id": job.id})
    return {"job_id": job.id}


@router.post("/documents/{ref}/annotations/{note_id}/review")
def review_annotation(ref: str, note_id: int, body: ReviewBody, user: User = Depends(EDIT)):
    from app.knowledge import analysis

    _wrap(analysis.review, ref, note_id, body.review_status)
    return {"ok": True}


@router.delete("/documents/{ref}/annotations/{note_id}")
def remove_annotation(ref: str, note_id: int, user: User = Depends(EDIT)):
    from app.knowledge import analysis

    _wrap(analysis.remove, ref, note_id)
    return {"ok": True}


class EssenceReviewBody(BaseModel):
    decision: str = Field(pattern="^(approved|rejected|returned)$")
    note: str = Field(default="", max_length=1000)


@router.post("/documents/{ref}/essences", status_code=201)
async def extract_essences(ref: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """文献から知識エッセンスをローカル専用の AI で抽出する（Jobs）。結果は未確認の推論として版付きで残る。"""
    from app.jobs import service as jobs
    from app.knowledge import essence
    from app.patents import service as patents_service

    doc = await asyncio.to_thread(_wrap, documents.get_document, ref)
    if intake.effective_policy(doc)["ai_use"] == "prohibited":
        raise HTTPException(status_code=422, detail="この文書は利用条件により AI に入力できません")
    try:
        await patents_service.resolve_local_target()
    except patents_service.LocalAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    essence_id = await asyncio.to_thread(_wrap, essence.start, ref)

    async def run(job: jobs.Job) -> dict:
        return await essence.run(job, ref, essence_id)

    job = jobs.create("knowledge.essence", f"知識エッセンスの抽出: {doc['title']}"[:120], run,
                      owner_user_id=user.id)
    # 監査には id だけ（抽出させる文書の本文は書かない）
    audit.record(db, "knowledge.essence", user=user, resource_type="knowledge", resource_id=ref, request=request,
                 metadata={"job_id": job.id, "essence_id": essence_id})
    return {"job_id": job.id, "essence_id": essence_id,
            "essence_ref": f"{documents.parse_ref(ref)[0]}:{essence_id}"}


@router.get("/documents/{ref}/essences")
def list_essences(ref: str, user: User = VIEW):
    """版ごとの一覧。各件に最新のレビューの状態と stale を付ける（承認しても「原文の事実」にはならない）。"""
    from app.knowledge import essence

    return {"essences": _wrap(essence.list_essences, ref), "kinds": essence.KINDS}


@router.post("/essences/{essence_ref}/items/{index}/review")
def review_essence_item(essence_ref: str, index: int, body: EssenceReviewBody, request: Request,
                        user: User = Depends(EDIT), db=Depends(get_db)):
    """1 件の人のレビュー（承認・却下・差し戻し）を追記する（消さない・書き換えない）。

    抽出は「分野:番号」で指す。番号は分野ごとに振られるので、分野を付けないと別の分野の
    同じ番号へ人の承認が誤着するのを防げない。
    """
    from app.knowledge import essence

    out = _wrap(essence.review, essence_ref, index, body.decision, body.note, user.username)
    # 監査には id と判断だけ（summary・引用の全文は書かない）
    audit.record(db, "knowledge.essence_review", user=user, resource_type="knowledge",
                 resource_id=str(essence_ref), request=request,
                 metadata={"item_index": int(index), "decision": body.decision})
    return out


class EssenceSearchBody(BaseModel):
    q: str = Field(min_length=1, max_length=2000)
    kind: str = Field(default="", max_length=32)
    limit: int = Field(default=50, ge=1, le=50)
    cursor: int = Field(default=0, ge=0, le=500)


class EssenceCompareBody(BaseModel):
    refs: list[str] = Field(min_length=2, max_length=3)


@router.post("/essences/search")
def search_essences(body: EssenceSearchBody, user: User = VIEW):
    """承認済みの知識エッセンスを文献ごとに横断して探す（読み取りだけ。監査は不要）。

    どの文献を探すかは画面の「探す」と同じ検索の入口（search_documents）に任せる。
    consumer は local: エッセンスはローカル専用の AI の推論なので、利用条件で AI に
    使えない文献（ai_use=prohibited）の知識は出さない。
    同じ文献の item はページの途中で切らないため、応答は limit を最後の 1 文献の分だけ
    超えうる（欠落・重複なしを優先する）。
    """
    from app.knowledge import cross

    return _wrap(cross.search, body.q, body.kind, body.limit, body.cursor)


@router.post("/essences/compare")
def compare_essences(body: EssenceCompareBody, user: User = VIEW):
    """別の文献 2〜3 件の承認済みのエッセンスを種類ごとに並べて見せる（読み取りだけ）。

    AI の判断（意味の一致・新規性・進歩性など）は足さない。並べるだけ。
    """
    from app.knowledge import cross

    return _wrap(cross.compare, body.refs)


@router.get("/documents/{ref}/map")
def get_knowledge_map(ref: str, hops: int = 1, user: User = VIEW):
    """知識マップ: 1 つの文献を中心に 1〜2 hop の文献と承認済みの知識をノードとエッジで返す
    （読み取りだけ。LLM は呼ばない。上限はノード 61・エッジ 60、超えたら打ち切りの印）。

    同期の DB 読み取りを含むため endpoint は def で threadpool へ（AGENTS.md 絶対ルール 9）。
    """
    from app.knowledge import map as kmap

    hops = hops or 1
    if hops not in (1, 2):
        raise HTTPException(status_code=422, detail="hop は 1 か 2 で指定してください")
    return _wrap(kmap.knowledge_map, ref, hops)


class LinkBody(BaseModel):
    target_essence_ref: str = Field(min_length=3, max_length=64)
    target_item: int = Field(ge=0, le=11)
    note: str = Field(min_length=1, max_length=1000)


@router.post("/essences/{essence_ref}/items/{index}/links", status_code=201)
def create_link(essence_ref: str, index: int, body: LinkBody, request: Request,
                user: User = Depends(EDIT), db=Depends(get_db)):
    """承認済みの知識どうし（別の文献）を、利用者の明示操作で結ぶ（技術仮説のリンク）。

    basis=inferred で固定し、作っただけでは未確認。理由のメモは必須。
    監査には id と組合せだけ（summary・引用の本文は書かない）。
    """
    from app.knowledge import links

    out = _wrap(links.create, essence_ref, index, body.target_essence_ref, body.target_item,
                 body.note, user.username)
    audit.record(db, "knowledge.link", user=user, resource_type="knowledge",
                 resource_id=str(essence_ref), request=request,
                 metadata={"item_index": int(index), "target_essence_ref": body.target_essence_ref,
                           "target_item": int(body.target_item)})
    return out


@router.get("/documents/{ref}/links")
def list_links(ref: str, user: User = VIEW):
    """1 文献に関わる技術仮説のリンクの一覧（source でも target でも。読み取りだけ。"""
    from app.knowledge import links

    return _wrap(links.list_for, ref)


class LinkReviewBody(BaseModel):
    decision: str = Field(pattern="^(approved|rejected)$")
    note: str = Field(default="", max_length=1000)


@router.post("/links/{link_ref}/review")
def review_link(link_ref: str, body: LinkReviewBody, request: Request,
                user: User = Depends(EDIT), db=Depends(get_db)):
    """リンクへの人のレビュー（承認・却下）を追記する（消さない・書き換えない）。

    承認しても basis は inferred のまま（推論は事実にならない）。監査には id と判断だけ。
    """
    from app.knowledge import links

    out = _wrap(links.review, link_ref, body.decision, body.note, user.username)
    audit.record(db, "knowledge.link_review", user=user, resource_type="knowledge",
                 resource_id=str(link_ref), request=request,
                 metadata={"decision": body.decision})
    return out


class PdfJobBody(BaseModel):
    path: str = Field(default="", max_length=4096)            # サーバーのパス（エキスパート）。端末から送るときは upload_id
    upload_id: str = Field(default="", max_length=64)         # POST /knowledge/uploads の戻り（端末から送ったファイル）
    title: str = Field(default="", max_length=300)
    describe_figures: bool = True
    quality: str | None = Field(default=None, max_length=20)      # 取り込み品質の段（fast・standard・high・max）。省略は設定の既定
    exclusive: bool = False       # エキスパート: GPU を専有して速く（常駐 LLM を降ろし表専用 VLM を同時数を上げて載せる。settings.manage が要る・既定は使わない）


def _quality(value: str | None) -> str | None:
    from app.knowledge.reader import tiers

    if value is not None and value not in tiers.TIERS:
        raise HTTPException(status_code=422, detail=f"不明な品質の段: {value}")
    return value


def _exclusive_allowed(exclusive: bool, user: User) -> None:
    """GPU の専有は常駐の LLM を降ろすので、設定の管理権限（settings.manage）のある人だけ。"""
    if exclusive and "settings.manage" not in user_permissions(user):
        raise HTTPException(status_code=403, detail="権限がありません: settings.manage（GPU の専有は常駐のモデルを降ろします）")


class QualityDefaultBody(BaseModel):
    default: str = Field(max_length=20)


@router.get("/ingest/quality")
def ingest_quality(user: User = VIEW):
    """取り込み品質の段の一覧と既定（画面の選択肢の説明・時間の目安つき）。"""
    from app.knowledge.reader import tiers

    return {"default": tiers.default_name(), "tiers": tiers.describe(), "settings": tiers.settings_view()}


class IngestTuningBody(BaseModel):
    vlm_concurrency: int | None = Field(default=None, ge=1, le=16)           # 1 冊の中で VLM へ同時に投げる本数（既定 4）
    exclusive_concurrency: int | None = Field(default=None, ge=1, le=16)     # GPU を専有する一括モードの同時数（既定 8）
    render_workers: int | None = Field(default=None, ge=0, le=8)             # ページの描画の CPU プロセス数（既定 2・0 でスレッド）
    table_vlm: bool | None = None                                            # 表専用の VLM を使うか（登録が無ければ今の vision）
    exclusive_max_seconds: int | None = Field(default=None, ge=60, le=86400)  # GPU 専有の最長時間（既定 4 時間）


@router.put("/ingest/tuning")
def ingest_tuning_set(body: IngestTuningBody, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """表の読みの並列数・表専用 VLM の入切・GPU 専有の最長時間（reader/tiers.py の設定）。"""
    from app.knowledge.reader import tiers

    out = tiers.update_settings(body.model_dump(exclude_none=True))
    audit.record(db, "knowledge.ingest_tuning", user=user, resource_type="knowledge", resource_id="ingest", request=request,
                 metadata=body.model_dump(exclude_none=True))
    return out


@router.put("/ingest/quality")
def ingest_quality_set(body: QualityDefaultBody, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    from app.knowledge.reader import tiers

    _quality(body.default)
    tiers.set_default(body.default)
    audit.record(db, "knowledge.ingest_quality_default", user=user, resource_type="knowledge", resource_id="ingest", request=request,
                 metadata={"default": body.default})
    return {"default": body.default}


def _upload_path(upload_id: str, user: User, kinds: tuple[str, ...]) -> Path:
    """端末から送ったファイル（POST /knowledge/uploads）のパス。取り込みの口はどれも path の代わりにこれを取れる。"""
    from app.knowledge import upload

    try:
        return upload.resolve(upload_id, user.id, kinds=kinds)
    except upload.UploadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


async def _start_pdf_job(name: str, body: PdfJobBody, request: Request, user: User, db) -> dict:
    from app.files.service import FileAccessError, resolve
    from app.jobs import service as jobs
    from app.workflows import rag

    if bool(body.path.strip()) == bool(body.upload_id.strip()):
        raise HTTPException(status_code=422, detail="ファイルを選んでください（端末のファイルかサーバーのパスのどちらか 1 つ）")
    if body.upload_id:
        path = _upload_path(body.upload_id, user, ("pdf", "epub"))
    else:
        try:
            path = resolve(body.path)
        except FileAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
    if path.suffix.lower() not in (".pdf", ".epub"):
        raise HTTPException(status_code=422, detail="PDF（本の資料集は EPUB も）を選んでください")
    quality = _quality(body.quality)
    _exclusive_allowed(body.exclusive, user)
    if not await asyncio.to_thread(rag.collection_exists, name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")

    # 再起動で中断されても続きから作り直せる（knowledge/ingest_resume.py。Job 基盤の再開の仕組み）。端末から送ったファイルは
    # 取り込みが終わるまで消さない。
    params = ingest_resume.pdf_params(collection=name, path=path, upload_id=body.upload_id, user_id=user.id, title=body.title,
                                      describe_figures=body.describe_figures, quality=quality, exclusive=body.exclusive)
    job = jobs.create(ingest_resume.KIND_PDF, ingest_resume.pdf_title(params), ingest_resume.pdf_runner(params),
                      owner_user_id=user.id, resume=params)
    audit.record(db, "knowledge.add_pdf", user=user, resource_type="knowledge", resource_id=name, request=request,
                 metadata={"job_id": job.id, "file": path.name, "quality": quality or "default", "via": "upload" if body.upload_id else "path"})
    return {"job_id": job.id}


@router.post("/uploads", status_code=201)
async def upload_file(request: Request, file: UploadFile = File(...), user: User = Depends(EDIT), db=Depends(get_db)):
    """端末（PC・iPhone）で選んだ資料を受け取る（PDF・EPUB・.md・.txt）。1 MiB ずつ書き、上限（config の knowledge.max_upload_mb）を超えたら 413。
    戻りの upload_id を、各取り込み（pdf-jobs・books/pdf-jobs・standards・ingest-jobs）の path の代わりに渡す。判定は取り込み側の入口（intake）が行う。"""
    from app.knowledge import upload

    try:
        out = await upload.save(file, file.filename or "", user.id)
    except upload.UploadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    await asyncio.to_thread(audit.record, db, "knowledge.upload", user=user, resource_type="knowledge", resource_id=out["upload_id"],
                            request=request, metadata={"file": out["name"], "bytes": out["bytes"], "kind": out["kind"]})
    return out


@router.post("/collections/{name}/pdf-jobs", status_code=201)
async def pdf_job(name: str, body: PdfJobBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """PDF を取り込む（文章・OCR・図・図表の説明）。ファイルはファイル管理の許可ルートの中から選ぶ。"""
    return await _start_pdf_job(name, body, request, user, db)


@router.post("/books/pdf-jobs", status_code=201)
async def book_job(body: PdfJobBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """本（PDF・EPUB）を本の資料集（books。なければ作る）へ取り込む。読み取りは pdf-jobs と同じ（種類 book の入口の方針・profile）。
    本は常に機密・手元の LLM だけ（クラウドへは渡さない）。"""
    from app.knowledge import books

    try:
        await asyncio.to_thread(books.ensure_collection)
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return await _start_pdf_job(books.COLLECTION, body, request, user, db)


# ---- 一括取り込み・書き出し（NDJSON/CSV） ----

@router.post("/collections/{name}/import", status_code=201)
async def import_collection(name: str, request: Request, file: UploadFile = File(...),
                            format: str = Form(""), allow_public: bool = Form(False),
                            user: User = Depends(EDIT), db=Depends(get_db)):
    """NDJSON/CSV を一括で取り込む（1 行 1 文書）。保存は既存の取り込み（ingest.ingest_text）を通す。

    機密のコレクションでは行の sensitivity=public を機密のまま入れる（allow_public=true を明示したときだけ公開）。
    規格の分野のコレクションは断る（bulk の docstring）。

    アップロードは data_dir()/knowledge/imports/ に置き、Job の最後（成功・失敗・取り消し）で消す。
    上限を超えたファイルは 413（読む前に断る）。
    """
    from app.config import data_dir
    from app.jobs import service as jobs
    from app.knowledge import bulk
    from app.workflows import rag

    try:
        fmt = bulk.normalize_format(format)
    except bulk.BulkError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not await asyncio.to_thread(rag.collection_exists, name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    try:   # 書き込みの判定は入口（intake）だけ。規格の分野は一括では入れない
        await asyncio.to_thread(intake.admit, name)
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in (".ndjson", ".jsonl", ".json", ".csv"):
        suffix = ""
    directory = data_dir() / "knowledge" / "imports"
    await asyncio.to_thread(directory.mkdir, parents=True, exist_ok=True)
    # プロセス再起動で残った古いアップロードを先に掃除する（消せなくても取り込みは続ける）。
    await asyncio.to_thread(bulk.cleanup_old_imports, directory)
    target = directory / f"{uuid.uuid4().hex}{suffix}"
    written = 0
    newlines = 0
    ends_with_newline = True
    try:
        with target.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                written += len(chunk)
                if written > bulk.MAX_IMPORT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail=f"一括取り込みのファイルは {bulk.MAX_IMPORT_BYTES // (1024 * 1024)} MiB までです")
                # 書きながら改行を数え、上限超過ならここで 413（書いた分は下で消す）。
                newlines += chunk.count(b"\n")
                ends_with_newline = chunk.endswith(b"\n")
                if newlines + (0 if ends_with_newline else 1) > bulk.MAX_LINES:
                    raise HTTPException(status_code=413, detail=bulk.MAX_LINES_MESSAGE)
                await asyncio.to_thread(out.write, chunk)
        if written == 0:
            raise HTTPException(status_code=422, detail="ファイルが空です")

        def read_first_line() -> str:
            # 見出しは短いので先頭行だけ読む。文字コードが途中で切れても取り込み自体は止めない。
            with target.open("rb") as fh:
                return fh.readline(65536).decode("utf-8-sig", errors="replace")

        first_line = await asyncio.to_thread(read_first_line)
        try:
            detected = bulk.detect_format(fmt, target.name, first_line)
            if detected == bulk.CSV:
                bulk.validate_csv_header_line(first_line)
        except bulk.BulkError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    except BaseException:
        target.unlink(missing_ok=True)
        raise

    async def run(job: jobs.Job) -> dict:
        try:
            return await bulk.import_file(name, target, format=fmt, job=job, allow_public=allow_public)
        finally:
            await asyncio.to_thread(target.unlink, missing_ok=True)

    try:
        job = jobs.create("knowledge.import", f"一括取り込み: {name}"[:120], run, owner_user_id=user.id)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    # audit.record は db.commit を伴う同期処理なので event loop を止めない。
    await asyncio.to_thread(audit.record, db, "knowledge.bulk_import", user=user, resource_type="knowledge",
                            resource_id=name, request=request,
                            metadata={"job_id": job.id, "file": Path(file.filename or "").name[:200],
                                      "format": fmt or "auto", "bytes": written, "allow_public": allow_public})
    return {"job_id": job.id, "format": fmt or "auto"}


def _download_disposition(name: str, fmt: str) -> str:
    """Content-Disposition を組み立てる。

    HTTP ヘッダは latin-1 しか書けないので、ASCII の filename に加え、元の名前は
    RFC 5987 の filename* で渡す。filename には引用符・改行・空白を残さない。
    """
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("_") or "export"
    return f"attachment; filename=\"{safe}.{fmt}\"; filename*=UTF-8''{quote(name + '.' + fmt)}"


@router.get("/collections/{name}/export")
def export_collection(name: str, request: Request, format: str = "ndjson", user: User = Depends(EDIT),
                      db=Depends(get_db)):
    """コレクションを NDJSON/CSV で書き出す（1 文書ずつ返す。全件をメモリに載せない）。

    全文の一括の複製なので編集の権限から（閲覧の権限では書き出せない）。規格の分野は断る（購入した規格の複製）。"""
    from app.knowledge import bulk
    from app.workflows import rag

    try:
        fmt = bulk.normalize_format(format) or bulk.NDJSON
    except bulk.BulkError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    ref = store.require_collection(name)
    try:    # 書き出しを始めてからでは断れない（壊れたファイルが届く）。規格・守るデータを含むものは断る
        bulk.refuse_export(ref)
    except bulk.BulkError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "knowledge.bulk_export", user=user, resource_type="knowledge", resource_id=name,
                 request=request, metadata={"format": fmt, "sensitivity": ref.sensitivity})
    media_type = "application/x-ndjson; charset=utf-8" if fmt == bulk.NDJSON else "text/csv; charset=utf-8"
    return StreamingResponse(bulk.iter_export(name, fmt), media_type=media_type,
                             headers={"Content-Disposition": _download_disposition(name, fmt)})


# ---- 規格 ----

class DecideBody(BaseModel):
    designation: str = Field(min_length=2, max_length=120)
    instrument: str = "purchase"
    permission_ref: str = Field(default="", max_length=120)
    reviewer: str = Field(default="", max_length=80)
    reviewed_on: str = Field(default="", max_length=10)
    # 組織契約・書面許諾で認められた範囲（契約に書かれたとおりに）
    granted_storage: str | None = Field(default=None, pattern="^(metadata_only|personal_copy|shared_server)$")
    granted_ai_use: str | None = Field(default=None, pattern="^(prohibited|local_only|allowed)$")


class StandardBody(DecideBody):
    title: str = Field(default="", max_length=300)
    edition: str = Field(default="", max_length=20)
    status: str = "current"
    text: str = Field(default="", max_length=3_000_000)
    pdf_path: str = Field(default="", max_length=4096)
    pdf_upload_id: str = Field(default="", max_length=64)      # 端末から送った PDF（POST /knowledge/uploads）
    note: str = Field(default="", max_length=2000)


# ---- 資料の区分の表（カテゴリ → 区分・区分 × 呼び手の扱い）。判定は資料の関所（access_gate）1 か所、ここは管理者が表を読む・変える口だけ ----
MANAGE = Depends(require_permission("settings.manage"))


class AccessCategory(BaseModel):
    id: str = Field(max_length=60)
    label: str = Field(default="", max_length=200)
    when: dict = Field(default_factory=dict)
    processing: dict = Field(default_factory=dict)        # 取得の処理（区分の雛形を項目ごとに上書き）
    protection: dict = Field(default_factory=dict)        # 保護の方針（用途 → 呼び手 → 扱い を項目ごとに上書き）
    class_: str = Field(alias="class", max_length=40)
    why: str = Field(default="", max_length=600)
    basis: str = Field(default="", max_length=600)

    model_config = {"populate_by_name": True}


class AccessRulesBody(BaseModel):
    categories: list[AccessCategory] | None = Field(default=None, max_length=access_gate.MAX_CATEGORY_ROWS)
    rules: dict | None = None
    confirm_license_downgrade: bool = False        # AI 利用不可（license_prohibited）を緩める変更を、理由を見て確かめた


@router.get("/access-rules")
def get_access_rules(user: User = MANAGE):
    """資料の区分の表: カテゴリの行（当てはまる資料の件数つき）・区分 × 呼び手の扱い・既定のカテゴリ・検査の問題。"""
    return access_gate.report()


@router.put("/access-rules")
def put_access_rules(body: AccessRulesBody, user: User = MANAGE, db=Depends(get_db)):
    """表を保存する（管理者・検査に通らなければ 422・AI 利用不可を緩めるなら confirm_license_downgrade が無いと 409・監査 knowledge.access_rules.change）。"""
    patch: dict = {}
    if body.categories is not None:
        patch["categories"] = [c.model_dump(by_alias=True) for c in body.categories]
    if body.rules is not None:
        patch["rules"] = body.rules
    try:
        return access_gate.save_table(patch, db=db, user=user, confirm_license=body.confirm_license_downgrade)
    except access_gate.AccessRulesError as exc:
        raise HTTPException(status_code=422, detail={"message": "表が検査に通りません", "problems": exc.problems}) from exc
    except access_gate.NeedConfirmation as exc:
        raise HTTPException(status_code=409, detail={"message": "守る資料・AI 利用不可の扱いを緩める変更です。理由を確かめてから保存してください",
                                                     "need_confirmation": True, "reasons": exc.reasons}) from exc


@router.delete("/access-rules")
def reset_access_rules(user: User = MANAGE, db=Depends(get_db)):
    """上書きを消して既定の表へ戻す（監査 knowledge.access_rules.reset）。"""
    return access_gate.reset_override(db=db, user=user)


@router.get("/standards")
def list_standards(user: User = VIEW):
    return {"standards": _wrap(standards.list_standards),
            "instruments": {k: v for k, v in access_gate.license_instruments().items() if k != "unknown"}}


@router.post("/standards/decide")
def decide(body: DecideBody, user: User = VIEW):
    """登録する前に、保存・AI 利用の判定と理由を見る（保存しない）。"""
    if body.instrument not in access_gate.license_instruments():
        raise HTTPException(status_code=422, detail="入手経路が不正です")
    return standards.decide(body.designation, body.instrument, permission_ref=body.permission_ref,
                            reviewer=body.reviewer, reviewed_on=body.reviewed_on, storage=body.granted_storage,
                            ai_use=body.granted_ai_use).to_dict()


@router.post("/standards", status_code=201)
async def add_standard(body: StandardBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    from app.files.service import FileAccessError, resolve
    from app.jobs import service as jobs

    if body.instrument not in access_gate.license_instruments():
        raise HTTPException(status_code=422, detail="入手経路が不正です")
    pdf_path = ""
    if body.pdf_upload_id:
        pdf_path = str(_upload_path(body.pdf_upload_id, user, ("pdf",)))
    elif body.pdf_path:
        try:
            pdf_path = str(resolve(body.pdf_path))
        except FileAccessError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc

    async def run(job: jobs.Job) -> dict:
        return await standards.register(
            designation=body.designation, title=body.title, edition=body.edition, status=body.status,
            instrument=body.instrument, text=body.text, pdf_path=pdf_path, permission_ref=body.permission_ref,
            reviewer=body.reviewer, reviewed_on=body.reviewed_on, granted_storage=body.granted_storage,
            granted_ai_use=body.granted_ai_use, note=body.note, job=job)

    async def run_and_discard(job: jobs.Job) -> dict:
        try:
            return await run(job)
        finally:
            if body.pdf_upload_id:
                from app.knowledge import upload

                await asyncio.to_thread(upload.discard, body.pdf_upload_id)

    try:
        standards._own(body.designation, body.edition)   # 番号が読めないものは受け付けない
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if pdf_path and not body.text.strip():
        # PDF を渡す登録は、再起動のあと続きから（ingest_resume）。本文（text）は再開の記録に入れないので、その形は従来どおり 1 回きり
        params = ingest_resume.standard_params(body, path=Path(pdf_path), user_id=user.id)
        job = jobs.create(ingest_resume.KIND_STANDARD, ingest_resume.standard_title(params), ingest_resume.standard_runner(params),
                          owner_user_id=user.id, resume=params)
    else:
        job = jobs.create("knowledge.standard", f"規格の登録: {body.designation}"[:120], run_and_discard, owner_user_id=user.id)
    audit.record(db, "knowledge.add_standard", user=user, resource_type="standard", resource_id=body.designation,
                 request=request, metadata={"job_id": job.id, "instrument": body.instrument})
    return {"job_id": job.id}


@router.delete("/standards/{ref}")
def remove_standard(ref: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    _wrap(standards.remove, ref)
    audit.record(db, "knowledge.remove_standard", user=user, resource_type="standard", resource_id=ref, request=request)
    return {"ok": True}


# ---- 特許の検討項目（会社・氏名・題名・課題・解決手段・効果・請求項・要約）を後から付ける ----

class PatentFieldsBody(BaseModel):
    refs: list[str] | None = None
    force: bool = False
    cloud_model: str = ""       # 公開済みの公報だけクラウドの道で（例: deepseek/deepseek-v4.1-flash-1017）。空ならローカルだけ


@router.get("/patent-fields")
def patent_fields_plan(user: User = VIEW):
    """特許の分野の文書のうち、項目がまだ無い・LLM の項目が未了・済みの件数（書き込まない）。"""
    from app.knowledge import patent_meta

    return _wrap(patent_meta.plan)


class BookFrontBody(BaseModel):
    refs: list[str] | None = None      # 省略で本の資料集の全部
    force: bool = False


@router.get("/books/front")
def book_front_plan(user: User = VIEW):
    """本の著者・出版社・年を補う対象の件数（書き込まない）。"""
    from app.knowledge.reader import book_front

    return _wrap(book_front.plan)


@router.post("/books/front", status_code=201)
async def book_front_apply(body: BookFrontBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """取り込み済みの本へ、前付けから著者・出版社・年を補う Job（本の情報を補う）。規則→足りなければ手元の LLM だけ。冪等・入っている値は上書きしない。"""
    from app.jobs import service as jobs
    from app.knowledge.reader import book_front

    for ref in body.refs or []:
        await asyncio.to_thread(_wrap, documents.get_document, ref)
    job = jobs.create("knowledge.book_front", "本の著者・出版社・年を補う",
                      lambda j: book_front.run_job(j, body.refs, body.force), owner_user_id=user.id)
    audit.record(db, "knowledge.book_front", user=user, resource_type="knowledge", resource_id="books", request=request,
                 metadata={"job_id": job.id, "refs": len(body.refs or []), "force": body.force})
    return {"job_id": job.id}


@router.post("/patent-fields", status_code=201)
async def patent_fields_apply(body: PatentFieldsBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """既に取り込まれている特許へ項目を付ける Job。冪等（済みは飛ばす・force で作り直し）。LLM はローカル専用・1 件ずつ。"""
    from app.jobs import service as jobs
    from app.knowledge import patent_meta

    for ref in body.refs or []:
        await asyncio.to_thread(_wrap, documents.get_document, ref)
    job = jobs.create("knowledge.patent_fields", "特許の検討項目の取り出し",
                      lambda j: patent_meta.run_job(j, body.refs, body.force, body.cloud_model), owner_user_id=user.id)
    audit.record(db, "knowledge.patent_fields", user=user, resource_type="knowledge", resource_id="patents", request=request,
                 metadata={"job_id": job.id, "refs": len(body.refs or []), "force": body.force})
    return {"job_id": job.id}


# ---- 既存の PDF の読めない表を VLM で読み直す（画像→VLM・サーバーの中の Job なので GPU の割り当てが通る） ----

class TableRefineBody(BaseModel):
    refs: list[str] | None = None      # 省略で VLM へ渡してよい PDF 文書の全部
    force: bool = False                # 今の規則で読み直し済みでもやり直す


@router.get("/tables/refine")
def table_refine_plan(force: bool = False, user: User = Depends(require_permission("settings.manage"))):
    """読み直す文書の件数（todo）・済み（done）・VLM へ渡せない（blocked）・PDF でない（not_pdf）。書き込まない。"""
    from app.knowledge import table_refine

    return table_refine.plan(force)


@router.post("/tables/refine", status_code=201)
async def table_refine_apply(body: TableRefineBody, request: Request,
                             user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """既に取り込まれている PDF の読めない表を、今の規則で画像→VLM に読み直す Job。冪等（済みは飛ばす）。
    守る資料・購入した規格・local_only の文書は VLM に渡さない（pdf_tables.vlm_permitted_doc）。"""
    from app.jobs import service as jobs
    from app.knowledge import table_refine

    for ref in body.refs or []:
        await asyncio.to_thread(_wrap, documents.get_document, ref)
    job = jobs.create("knowledge.table_refine", "PDF の表の読み直し",
                      lambda j: table_refine.run_job(j, body.refs, body.force), owner_user_id=user.id)
    audit.record(db, "knowledge.table_refine", user=user, resource_type="knowledge", resource_id="tables", request=request,
                 metadata={"job_id": job.id, "refs": len(body.refs or []), "force": body.force})
    return {"job_id": job.id}


# ---- 読み取りハーネス: 段の版での読み直し・図表 1 つ単位の読み直し（2026-12-02） ----

class ReaderRefreshBody(BaseModel):
    refs: list[str] | None = None
    force: bool = False
    stages: list[str] | None = None            # 既定は表とグラフ（core.STAGE_VERSIONS の段）。表・グラフを含めないときは VLM を使わない（機械だけ）
    include_local: bool = True                 # VLM へ渡せない文書も、VLM を使わない方法で読み直す
    quality: str | None = None                 # 取り込み品質の段。指定すると、文書の段がそれより低い文書を段を上げて読み直す
    exclusive: bool = False                    # エキスパート: GPU を専有して速く（既定は使わない）


@router.get("/reader/refresh")
def reader_refresh_plan(force: bool = False, stages: str = "", quality: str | None = None, refs: str = "", user: User = Depends(require_permission("settings.manage"))):
    """段の版が古い文書の件数（書かない）。stages はカンマ区切り。"""
    from app.knowledge.reader import refresh

    got = tuple(s for s in stages.split(",") if s) or refresh.DEFAULT_STAGES
    return _wrap(refresh.plan, got, force, True, _quality(quality), [r for r in refs.split(",") if r] or None)


@router.post("/reader/refresh", status_code=201)
async def reader_refresh_apply(body: ReaderRefreshBody, request: Request,
                               user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)):
    """段の版が古い文書だけを原本から読み直す Job（table_refine の一般化）。冪等。扱い（VLM へ渡すか）は入口の方針が決める。"""
    from app.jobs import service as jobs
    from app.knowledge.reader import core as reader_core, refresh

    quality = _quality(body.quality)
    bad = [s for s in (body.stages or []) if s not in reader_core.STAGE_VERSIONS]
    if bad:
        raise HTTPException(status_code=422, detail=f"不明な段: {bad}")
    for ref in body.refs or []:
        await asyncio.to_thread(_wrap, documents.get_document, ref)
    async def run(j):
        from app.knowledge.reader import exclusive

        async with exclusive.hold(body.exclusive):
            return await refresh.run_job(j, body.refs, body.force, body.stages, body.include_local, quality)

    job = jobs.create("knowledge.reader_refresh", "文書の読み直し", run, owner_user_id=user.id)
    audit.record(db, "knowledge.reader_refresh", user=user, resource_type="knowledge", resource_id="reader", request=request,
                 metadata={"job_id": job.id, "refs": len(body.refs or []), "force": body.force, "stages": body.stages or list(refresh.DEFAULT_STAGES)})
    return {"job_id": job.id}


class BlockMethodBody(BaseModel):
    method: str = "auto"                       # auto＝次に点数の高い方法／方法名


class BlockVersionBody(BaseModel):
    version: str


def _block(fn, *a, **k):
    from app.knowledge.reader import blocks

    try:
        return fn(*a, **k)
    except blocks.BlockError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except store.KnowledgeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/documents/{ref}/graphs")
def list_graphs(ref: str, offset: int = Query(0, ge=0), limit: int | None = Query(None, ge=1, le=500),
                page_from: int | None = Query(None, ge=1), page_to: int | None = Query(None, ge=1), user: User = VIEW):
    """グラフの一覧（ページ送り・ページの範囲は表と同じ）。"""
    items, total = docview.window(_wrap(docview.graphs, ref), offset=offset, limit=limit, page_from=page_from, page_to=page_to)
    return {"graphs": items, "total": total, "offset": offset}


@router.get("/documents/{ref}/blocks/{block_id}/versions")
def block_versions(ref: str, block_id: str, user: User = VIEW):
    from app.knowledge.reader import blocks

    return _block(blocks.list_versions, ref, block_id)


@router.get("/documents/{ref}/blocks/{block_id}/preview")
def block_preview(ref: str, block_id: str, version: str | None = None, user: User = VIEW):
    """今の読みと、指定した版を並べるための中身。"""
    from app.knowledge.reader import blocks

    return _block(blocks.preview, ref, block_id, version)


@router.post("/documents/{ref}/blocks/{block_id}/reextract", status_code=201)
async def block_reextract(ref: str, block_id: str, body: BlockMethodBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """この図表だけを別の方法で読み直す Job（結果は版として積み、採るまで表示は変わらない）。VLM へ渡すかは入口の方針。"""
    from app.jobs import service as jobs
    from app.knowledge.reader import blocks

    await asyncio.to_thread(_block, blocks.list_versions, ref, block_id)
    job = jobs.create("knowledge.block_reextract", f"図表の読み直し: {block_id}", lambda j: blocks.reextract(ref, block_id, body.method, j),
                      owner_user_id=user.id)
    audit.record(db, "knowledge.block_reextract", user=user, resource_type="knowledge", resource_id=f"{ref}/{block_id}", request=request,
                 metadata={"job_id": job.id, "method": body.method})
    return {"job_id": job.id}


@router.post("/documents/{ref}/blocks/{block_id}/adopt")
async def block_adopt(ref: str, block_id: str, body: BlockVersionBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    from app.knowledge.reader import blocks

    out = await asyncio.to_thread(_block, blocks.adopt, ref, block_id, body.version)
    audit.record(db, "knowledge.block_adopt", user=user, resource_type="knowledge", resource_id=f"{ref}/{block_id}", request=request,
                 metadata={"version": body.version})
    return out


@router.post("/documents/{ref}/blocks/{block_id}/revert")
async def block_revert(ref: str, block_id: str, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    from app.knowledge.reader import blocks

    out = await asyncio.to_thread(_block, blocks.revert, ref, block_id)
    audit.record(db, "knowledge.block_revert", user=user, resource_type="knowledge", resource_id=f"{ref}/{block_id}", request=request, metadata={})
    return out


@router.post("/documents/{ref}/blocks/{block_id}/flag")
async def block_flag(ref: str, block_id: str, body: BlockMethodBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """この図表で、この方法の結果は崩れている（以後この図表では選ばない・方法の成績に反映）。"""
    from app.knowledge.reader import blocks

    out = await asyncio.to_thread(_block, blocks.flag, ref, block_id, body.method)
    audit.record(db, "knowledge.block_flag", user=user, resource_type="knowledge", resource_id=f"{ref}/{block_id}", request=request,
                 metadata={"method": body.method})
    return out


# ---- 作り直し（AI の回答の区別・埋め込み・PDF の取り込み直し） ----

@router.get("/rebuild")
def rebuild_plan(user: User = Depends(require_permission("settings.manage"))):
    """何を作り直すかの計画（書き込まない）。"""
    from app.knowledge import rebuild

    todo = rebuild.plan()
    return {k: len(v) for k, v in todo.items()}


class RebuildBody(BaseModel):
    describe_figures: bool = True
    quality: str | None = None
    exclusive: bool = False                    # エキスパート: GPU を専有して速く（既定は使わない）


@router.post("/rebuild", status_code=201)
async def rebuild_apply(body: RebuildBody, request: Request, user: User = Depends(require_permission("settings.manage")),
                        db=Depends(get_db)):
    from app.jobs import service as jobs
    from app.knowledge import rebuild

    quality = _quality(body.quality)
    async def run(j):
        from app.knowledge.reader import exclusive

        async with exclusive.hold(body.exclusive):
            return await rebuild.apply_job(j, describe_figures=body.describe_figures, quality=quality)

    job = jobs.create("knowledge.rebuild", "ナレッジの作り直し", run, owner_user_id=user.id)
    audit.record(db, "knowledge.rebuild", user=user, resource_type="knowledge", resource_id="all", request=request,
                 metadata={"job_id": job.id, "describe_figures": body.describe_figures, "quality": quality or "default"})
    return {"job_id": job.id}
