"""ナレッジ（RAG）管理 API。コレクション/ドキュメントの CRUD と検索テスト。"""
from __future__ import annotations

import asyncio
import re
from urllib.parse import urlsplit
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.audit import service as audit
from app.database import get_db
from sqlalchemy.orm import Session

from app.knowledge import collection_groups
from app.models import Conversation, User
from app.models_mgmt.gateway import default_llm_url
from app.security.deps import require_permission
from app.workflows import rag

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class CollectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    config: dict = {}
    # 一般の資料 / 審査基準・法令（AI 支援が [基準n] で引く）/ 分類辞書（IPC・FI など。1 行 1 コード）
    kind: str = Field(default="general", pattern="^(general|law|classification)$")


async def _ingest(name: str, text: str, source: str, api_key: str, reset: bool, strategy: str | None = None, **origin) -> dict:
    """コレクションの種類に合わせて取り込む（分類辞書は行ごと）。"""
    import asyncio

    from app.knowledge import ingest, store as kstore

    ref = await asyncio.to_thread(kstore.find_collection, name)
    if ref is not None and ref.kind == "classification":
        return await ingest.ingest_classification(name, text, source=source)
    return await rag.add_document(name, text, source or "document", api_key=api_key, reset=reset, strategy=strategy, **origin)


class ConfigPatch(BaseModel):
    config: dict


class DocumentAdd(BaseModel):
    source: str = Field(default="", max_length=256)
    text: str = ""
    url: str = ""
    path: str = ""  # 許可ルート配下のファイル（サーバーのパス。エキスパート）
    upload_id: str = ""  # 端末から送ったテキスト（POST /knowledge/uploads の戻り）
    api_key: str = ""
    reset: bool = False


class SearchBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=20)
    mode: str | None = None
    api_key: str = ""


@router.get("/collections")
def list_collections(user: User = Depends(require_permission("workflows.run")), db: Session = Depends(get_db)):
    """置き場所の一覧。各項目に category（本・特許・規格・調査・Deep Research・自分で作った置き場・会話・その他）と表示名 label を付ける
    （knowledge/collection_groups。会話の置き場の題名は会話の DB から引く。消えた会話の置き場も残る）。"""
    items = rag.list_collections()
    ids = {i[5:] for i in (c["collection"] for c in items) if i.startswith("chat-") and len(i) > 5}
    convs: dict[str, str | None] = {}
    if ids:
        for conv in db.query(Conversation).filter(Conversation.id.in_(ids)).all():
            # 他の人の会話の題名は見せない（置き場は残る）
            mine = conv.owner_user_id in (None, user.id)
            convs[conv.id] = (conv.title if mine else "他の人の会話")
    return collection_groups.annotate(items, convs)


@router.get("/defaults")
def defaults(user: User = Depends(require_permission("workflows.run"))):
    return {"config": rag.DEFAULT_CONFIG, "strategies": _strategies(), "search_modes": ["vector", "fulltext", "hybrid"]}


def _strategies() -> list[dict]:
    from app.workflows import chunkers

    labels = {
        "recursive": "再帰分割（既定・汎用）",
        "markdown": "Markdown 見出し単位",
        "parent_child": "親子（子で検索し親を文脈に）",
    }
    return [{"value": s, "label": labels.get(s, s)} for s in chunkers.STRATEGIES]


@router.post("/collections", status_code=201)
def create_collection(
    body: CollectionCreate,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    try:
        out = rag.create_collection(body.name, body.config)
        if body.kind != "general":
            from app.knowledge import store as kstore

            kstore.set_collection_kind(body.name, body.kind)
    except rag.RagError as e:
        raise HTTPException(status_code=422, detail=str(e))
    audit.record(db, "knowledge.create", user=user, resource_type="knowledge", resource_id=body.name, request=request)
    return out


@router.get("/collections/{name}")
def get_collection(name: str, user: User = Depends(require_permission("workflows.run"))):
    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    return {"collection": name, "config": rag.get_config(name), "documents": rag.list_documents(name)}


@router.patch("/collections/{name}")
def patch_collection(
    name: str,
    body: ConfigPatch,
    user: User = Depends(require_permission("workflows.edit")),
):
    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    return {"collection": name, "config": rag.set_config(name, body.config)}


def _trash_errors(fn, *args):
    from app.knowledge import store as kstore

    try:
        return fn(*args)
    except kstore.KnowledgeError as e:
        raise HTTPException(status_code=404 if "ありません" in str(e) else 422, detail=str(e))


@router.get("/collections/{name}/delete-preview")
async def delete_preview(name: str, user: User = Depends(require_permission("workflows.edit"))):
    """置き場を消すと、何件（本・守る資料・規格の数）がごみ箱へ入るか。確認の画面が出す（読むだけ）。"""
    from app.knowledge import store as kstore, trash

    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    if kstore.find_collection(name) is None:     # まだ取り込んでいない旧コレクション（ごみ箱は通らない）
        return {"collection": name, "documents": 0, "chunks": 0, "protected": 0, "books": 0, "standards": 0, "fixed": False,
                "keeps_collection": False, "retention_days": trash.RETENTION_DAYS, "legacy": True}
    return await asyncio.to_thread(_trash_errors, trash.preview_collection, name)


@router.delete("/collections/{name}")
async def delete_collection(
    name: str,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    """置き場を消す = 中身をごみ箱へ（30 日間は戻せる）。本・規格・ニュースなど決まった置き場は置き場を残して中身だけ。
    まだ取り込んでいない旧コレクションだけは、従来どおり取り込み済みとして外す。"""
    from app.knowledge import store as kstore, trash

    if kstore.find_collection(name) is None:
        try:
            await asyncio.to_thread(rag.delete_collection, name)
        except rag.RagError as e:
            raise HTTPException(status_code=422, detail=str(e))
        audit.record(db, "knowledge.delete", user=user, resource_type="knowledge", resource_id=name, request=request)
        return {"ok": True, "trashed": 0, "collection_removed": True, "retention_days": trash.RETENTION_DAYS}
    out = await asyncio.to_thread(_trash_errors, trash.trash_collection, name)
    audit.record(db, "knowledge.collection_trash", user=user, resource_type="knowledge", resource_id=name, request=request,
                 metadata={k: out[k] for k in ("trashed", "documents", "protected", "books", "standards", "fixed", "collection_removed")})
    return {"ok": True, **out}


@router.post("/collections/{name}/restore")
async def restore_collection(
    name: str,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    """ごみ箱から、この置き場の資料をまとめて戻す（置き場が消えていれば同じ名前・設定で作り直す）。"""
    from app.knowledge import trash

    out = await asyncio.to_thread(_trash_errors, trash.restore_collection, name)
    audit.record(db, "knowledge.collection_restore", user=user, resource_type="knowledge", resource_id=name, request=request,
                 metadata={"count": len(out["restored"]), "conflicts": len(out["conflicts"])})
    return out


class _UrlAcquisitionTimeout(Exception):
    """Only a typed collector timeout may select the fixed safe retry advice."""


def _robots_denied_message(host: str) -> str:
    return f"{host} は、このページの機械での読み取りを断っています（robots.txt）。"


async def _ingest_url_pdf(name: str, body: DocumentAdd, user, job, scope, authorized) -> tuple[dict, str]:
    """One live URL job, sealed download and exact current collection admission."""
    from app.knowledge import ingest_resume, intake, store as kstore, upload, url_origin
    from app.web_collector import save

    def verify():
        intake.verify_processing_scope(scope, job=job, request_user_id=user.id)

    aliases = ()

    def final_origin(final):
        nonlocal aliases
        verify()
        url_origin.reject_legacy(name, authorized.requested, final)
        aliases = url_origin.legacy_identities(name, authorized.requested, final)

    def seal(upload_id, path):
        verify()
        digest = url_origin.file_digest(path)
        verify()
        return url_origin.seal_resume(authorized, upload_id=upload_id, scope=scope, job=job, source_sha=digest, aliases=aliases)

    got = None
    try:
        if job is None or job.kind != ingest_resume.KIND_URL or job.owner_user_id != user.id:
            raise kstore.KnowledgeError("取り込み元と実行する利用者が一致しません")
        await asyncio.to_thread(verify)
        await asyncio.to_thread(url_origin.reject_legacy, name, authorized.requested)
        await asyncio.to_thread(verify)
        got = await upload.save_url(authorized.requested, user.id, check_origin=final_origin, seal_origin=seal)
        await asyncio.to_thread(verify)
        params = ingest_resume.pdf_params(collection=name, path=Path(got["name"]), upload_id=got["upload_id"], user_id=user.id,
                                          title=authorized.origin.url, describe_figures=True, quality=None, exclusive=False,
                                          url_origin=got["url_origin"])
        return await ingest_resume.pdf_runner(params, processing_scope=scope)(job), authorized.origin.url
    except kstore.KnowledgeError as exc:
        raise rag.RagError(str(exc)) from None
    except save.SaveError as exc:
        if exc.status == "timeout":
            raise _UrlAcquisitionTimeout() from None
        raise rag.RagError("PDF の取得に失敗しました。") from None
    except Exception:
        raise rag.RagError("PDF の取り込みに失敗しました。") from None
    finally:
        # URL job is not registered resumable. No durable URL or reusable upload remains.
        if got is not None:
            await asyncio.to_thread(upload.discard, got["upload_id"])


async def _ingest_body(name: str, body: DocumentAdd, user, progress=lambda message, done: None, job=None, preflight=None) -> tuple[dict, str]:
    """URL・端末から送ったファイル・サーバーのファイル・貼り付けた文を読んで取り込む（その場の口とジョブの口が同じ 1 つを使う）。

    本文と出典の決め方・ファイルを読む場所（裏のスレッド）・送ったファイルの後始末を、ここだけに持つ。返すのは取り込みの結果と出典。
    """
    text, source, origin = body.text, body.source, {}
    if body.url:
        progress("URLを取得中", 0)
        from app.knowledge import ingest_resume, intake, store as kstore, url_origin
        from app.workflows import scrape_tools as st

        try:
            authorized = url_origin.authorize(body.url, name, user.id)
            if job is not None and job.kind != ingest_resume.KIND_URL:
                raise kstore.KnowledgeError("取り込み元と実行する利用者が一致しません")
            if preflight is not None:
                await asyncio.to_thread(intake.verify_processing_scope, preflight, request_user_id=user.id)
            scope = await asyncio.to_thread(intake.capture_processing_scope, name, job=job, request_user_id=user.id)
            if preflight is not None and (preflight.scope != scope.scope or preflight.stamp != scope.stamp
                                          or preflight.actor[2:] != scope.actor[2:]):
                raise kstore.KnowledgeError("取り込み先または利用者の状態が変わりました")
        except (kstore.KnowledgeError, ValueError) as exc:
            raise rag.RagError(str(exc)) from None

        # PDF は原本ごと取り込む。時間がかかるので Job のときだけ。全部の入れ替え・外部の埋め込みのキー・分類の辞書は、
        # PDF の取り込みに無い形なので、文字だけの道のまま
        ref = await asyncio.to_thread(kstore.find_collection, name)
        original = job is not None and not (body.reset or body.api_key or ref is not None and ref.kind == "classification")
        # 本文だけ（メニュー・フッターを除く、見出し・表は Markdown）。取得は Web 収集エンジンの安全な取得
        try:
            await asyncio.to_thread(intake.verify_processing_scope, scope, job=job, request_user_id=user.id)
            page = await st.fetch_document(authorized.requested, stop_at_pdf=original)
        except st.SiteRefused as exc:
            host = exc.host if re.fullmatch(r"[A-Za-z0-9.:-]+", exc.host) else urlsplit(authorized.origin.url).hostname
            safe_url = f"https://[{host}]/" if ":" in host else f"https://{host}/"
            raise st.SiteRefused(safe_url, _robots_denied_message(host)) from None
        except st.ScrapeError:
            raise rag.RagError("URL の取得に失敗しました。") from None
        except kstore.KnowledgeError as exc:
            raise rag.RagError(str(exc)) from None
        try:
            await asyncio.to_thread(intake.verify_processing_scope, scope, job=job, request_user_id=user.id)
        except kstore.KnowledgeError as exc:
            raise rag.RagError(str(exc)) from exc
        if page is None:
            return await _ingest_url_pdf(name, body, user, job, scope, authorized)
        text, title, final = page
        try:
            await asyncio.to_thread(url_origin.reject_legacy, name, authorized.requested, final)
            await asyncio.to_thread(intake.verify_processing_scope, scope, job=job, request_user_id=user.id)
        except (ValueError, kstore.KnowledgeError) as exc:
            raise rag.RagError(str(exc)) from None
        source = authorized.origin.url
        origin = {**authorized.origin.fields(), "title": source, "legacy_url_identities": url_origin.legacy_identities(name, authorized.requested, final)}
    elif body.upload_id:
        progress("ファイルを読み込み中", 0)
        from app.knowledge import upload

        try:
            text, name_ = await asyncio.to_thread(_read_upload, body.upload_id, user)
            source = source or name_
        finally:
            await asyncio.to_thread(upload.discard, body.upload_id)
    elif body.path:
        progress("ファイルを読み込み中", 0)
        from app.files.service import read_text

        text = await asyncio.to_thread(read_text, body.path)
        source = source or body.path
    if not text.strip():
        raise rag.RagError("取り込むテキストがありません")
    progress("チャンク分割・埋め込み中", 1)
    try:
        return await _ingest(name, text, source, body.api_key, body.reset, "markdown" if body.url else None, **origin), source
    except Exception:
        if body.url:
            raise rag.RagError("URL の取り込みに失敗しました。") from None
        raise


@router.post("/collections/{name}/documents", status_code=201)
async def add_document(
    name: str,
    body: DocumentAdd,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    from app.files.service import FileAccessError
    from app.workflows import scrape_tools as st

    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    try:
        out, source = await _ingest_body(name, body, user)
    except st.SiteRefused as e:
        raise HTTPException(status_code=409, detail=e.detail) from e
    except (rag.RagError, st.ScrapeError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    except (FileAccessError, OSError) as e:
        if body.url:
            raise HTTPException(status_code=422, detail="URL の取り込みに失敗しました。") from None
        raise HTTPException(status_code=422, detail=f"ファイル読み込み失敗: {e}") from e
    except Exception:
        if body.url:
            raise HTTPException(status_code=422, detail="URL の取り込みに失敗しました。") from None
        raise
    audit.record(db, "knowledge.add_doc", user=user, resource_type="knowledge", resource_id=name, request=request, metadata={"source": source})
    return out


def _read_upload(upload_id: str, user) -> tuple[str, str]:
    """端末から送ったテキストを読む（POST /knowledge/uploads）。失敗は理由つきで返す。"""
    from app.knowledge import upload

    try:
        return upload.read_text(upload_id, user.id)
    except upload.UploadError as e:
        raise HTTPException(status_code=e.status, detail=str(e))


@router.post("/collections/{name}/ingest-jobs", status_code=201)
async def ingest_job(
    name: str,
    body: DocumentAdd,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    """取り込みをサーバー側ジョブで実行する（URL取得・埋め込み中にブラウザを閉じても継続）。"""
    from app.jobs import service as jobs
    from app.knowledge import ingest_resume
    from app.web_collector.router import refuse_closed_site

    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    if not (body.text.strip() or body.url.strip() or body.path.strip() or body.upload_id.strip()):
        raise HTTPException(status_code=422, detail="取り込むテキスト・URL・ファイルのいずれかを指定してください")
    if body.upload_id:
        _read_upload(body.upload_id, user)   # 無い・他人の・種類違いは、ジョブを作る前に断る
    preflight = None
    authorized = None
    if body.url:
        from app.knowledge import intake, store as kstore, url_origin

        try:
            authorized = url_origin.authorize(body.url, name, user.id)
            preflight = await asyncio.to_thread(intake.capture_processing_scope, name, request_user_id=user.id)
            await refuse_closed_site(authorized.requested, one_page=True)
            await asyncio.to_thread(intake.verify_processing_scope, preflight, request_user_id=user.id)
        except (kstore.KnowledgeError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from None
        except HTTPException as exc:
            if exc.status_code == 409:
                host = urlsplit(authorized.origin.url).hostname
                raise HTTPException(status_code=409, detail={"code": "robots_denied", "host": host, "message": _robots_denied_message(host)}) from None
            raise HTTPException(status_code=exc.status_code, detail="URL の取得を開始できません。") from None

    async def run(job: jobs.Job) -> dict:
        try:
            out, _source = await _ingest_body(name, body, user, lambda message, done: job.set_progress(message, done, 3), job, preflight=preflight)
        except _UrlAcquisitionTimeout:
            raise rag.RagError("PDF の取得が期限内に終わらないため、やめました。端末へ保存してから、ファイルとして入れてください") from None
        except Exception:
            if body.url:
                raise rag.RagError("URL の取り込みに失敗しました。") from None
            raise
        job.set_progress("完了", 3, 3)
        return out

    job = jobs.create(ingest_resume.KIND_URL if body.url else "rag.ingest", f"RAG取り込み: {name}", run, owner_user_id=user.id,
                      idempotency_key=request.headers.get("idempotency-key"))
    audit.record(db, "knowledge.add_doc", user=user, resource_type="knowledge",
                 resource_id=name, request=request,
                 metadata={"job_id": job.id, "source": authorized.origin.url if body.url else body.source or body.path})
    return {"job_id": job.id}


@router.delete("/collections/{name}/documents/{doc_id}")
def delete_document(
    name: str,
    doc_id: int,
    user: User = Depends(require_permission("workflows.edit")),
):
    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    rag.delete_document(name, doc_id)
    return {"ok": True}


@router.post("/collections/{name}/search")
async def search(
    name: str,
    body: SearchBody,
    user: User = Depends(require_permission("workflows.run")),
):
    try:
        return await rag.search(name, body.question, body.top_k, api_key=body.api_key, mode_override=body.mode)
    except rag.RagError as e:
        raise HTTPException(status_code=422, detail=str(e))


class GraphBuildBody(BaseModel):
    base_url: str = Field(default_factory=default_llm_url)
    model: str = "llama3.2"
    api_key: str = ""
    max_chunks: int = Field(default=200, ge=1, le=1000)


@router.get("/collections/{name}/graph")
def graph_stats(name: str, user: User = Depends(require_permission("workflows.run"))):
    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    from app.workflows import rag_graph

    return rag_graph.graph_stats(name)


@router.post("/collections/{name}/graph-jobs", status_code=201)
async def build_graph_job(
    name: str,
    body: GraphBuildBody,
    request: Request,
    user: User = Depends(require_permission("workflows.edit")),
    db=Depends(get_db),
):
    """グラフ構築をサーバー側ジョブで実行する（LLM抽出中にブラウザを閉じても継続）。"""
    from app.jobs import service as jobs

    if not rag.collection_exists(name):
        raise HTTPException(status_code=404, detail="コレクションが見つかりません")
    from app.workflows import rag_graph

    async def run(job: jobs.Job) -> dict:
        return await rag_graph.build_graph(
            name, body.base_url, body.model, body.api_key, body.max_chunks,
            on_progress=lambda done, total: job.set_progress("グラフ抽出中", done, total),
        )

    job = jobs.create("rag.graph", f"グラフ構築: {name}", run, owner_user_id=user.id,
                      idempotency_key=request.headers.get("idempotency-key"))
    audit.record(db, "knowledge.graph", user=user, resource_type="knowledge",
                 resource_id=name, request=request, metadata={"job_id": job.id})
    return {"job_id": job.id}
