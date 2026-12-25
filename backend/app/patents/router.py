"""Patent（特許調査・検討）API。/api/v1/patents。

閲覧は workflows.run、書き換え・AI 支援・取り込みは workflows.edit。案件の作成・削除・AI 支援・文献の取り込みは監査に残す
（本文や請求項は監査に書かない）。重い処理（AI 支援・文献の取り込み）は Jobs で行う。
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.audit import service as audit
from app.database import get_db
from app.models import User
from app.patents import domain, service
from app.patents import store as pstore
from app.security.deps import require_permission

router = APIRouter(prefix="/patents", tags=["patents"])
LITERATURE_COLLECTION = "patent-literature"

VIEW = Depends(require_permission("workflows.run"))
EDIT = require_permission("workflows.edit")


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except pstore.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except pstore.PatentError as exc:
        from app.patents import egress

        if isinstance(exc, egress.QueryBlocked):      # 理由・重なった部分・言い換えの案を画面へ返す
            raise HTTPException(status_code=422, detail=exc.detail()) from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class CaseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    data: dict = {}


class CasePatch(BaseModel):
    title: str | None = Field(default=None, max_length=300)
    stage: str | None = None
    data: dict | None = None


class EventBody(BaseModel):
    kind: str
    date: str = Field(min_length=10, max_length=10)
    note: str = Field(default="", max_length=2000)


class ClaimsBody(BaseModel):
    text: str = Field(min_length=1, max_length=200_000)
    note: str = Field(default="", max_length=1000)


class RefBody(BaseModel):
    ref: str = Field(default="", max_length=300)
    doc_ref: str = Field(default="", max_length=80)
    category: str = "A"
    relevance: str = Field(default="", max_length=2000)
    note: str = Field(default="", max_length=2000)


class SearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=20, ge=1, le=50)
    scope: str = Field(default="patent", pattern="^(patent|all)$")            # patent＝公報と論文／all＝手元の資料の全部（ニュースは除く）
    exclude_terms: list[str] = Field(default_factory=list, max_length=20)      # 画面で外した「広げた語」


class ChartBody(BaseModel):
    claim_no: int = Field(default=1, ge=1, le=200)
    per_element: int = Field(default=3, ge=1, le=8)


class HearingBody(BaseModel):
    text: str = Field(default="", max_length=200_000)
    replace: bool = False


class AssistBody(BaseModel):
    task: str
    extra: str = Field(default="", max_length=20_000)


class ReviewBody(BaseModel):
    review_status: str


class JudgeBody(BaseModel):
    claim_no: int = Field(default=1, ge=1, le=200)
    doc_ref: str = Field(min_length=3, max_length=80)


class JudgeRowBody(BaseModel):
    verdict: str = Field(default="", max_length=2)
    note: str = Field(default="", max_length=1000)


class LiteratureBody(BaseModel):
    title: str = Field(default="", max_length=300)
    text: str = Field(default="", max_length=2_000_000)
    url: str = Field(default="", max_length=2000)
    path: str = Field(default="", max_length=4096)
    upload_id: str = Field(default="", max_length=64)    # 端末から送ったテキスト（POST /knowledge/uploads の戻り）
    public: bool = False


@router.get("/meta")
async def meta(user: User = VIEW):
    try:
        await service.resolve_local_target()
        local_ai = True
    except service.LocalAIUnavailable:
        local_ai = False
    return {"stages": domain.STAGES, "event_kinds": domain.EVENT_KINDS, "ref_categories": domain.REF_CATEGORIES,
            "tasks": {k: v["label"] for k, v in domain.PROMPTS.items()}, "local_ai_available": local_ai,
            "literature_collection": LITERATURE_COLLECTION}


@router.get("/cases")
def list_cases(user: User = VIEW):
    return pstore.list_cases()


@router.post("/cases", status_code=201)
def create_case(body: CaseCreate, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    case = _call(pstore.create_case, body.title, body.data)
    audit.record(db, "patents.case_create", user=user, resource_type="patent_case", resource_id=str(case["id"]),
                 request=request)
    return case


@router.get("/cases/{case_id}")
def get_case(case_id: int, user: User = VIEW):
    return _call(pstore.get_case, case_id)


@router.patch("/cases/{case_id}")
def patch_case(case_id: int, body: CasePatch, user: User = Depends(EDIT)):
    return _call(pstore.update_case, case_id, title=body.title, stage=body.stage, data=body.data)


@router.delete("/cases/{case_id}")
def delete_case(case_id: int, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    _call(pstore.delete_case, case_id)
    audit.record(db, "patents.case_delete", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request)
    return {"ok": True}


@router.post("/cases/{case_id}/events")
def add_event(case_id: int, body: EventBody, user: User = Depends(EDIT)):
    return _call(pstore.add_event, case_id, body.kind, body.date, body.note)


@router.delete("/cases/{case_id}/events/{event_id}")
def delete_event(case_id: int, event_id: int, user: User = Depends(EDIT)):
    return _call(pstore.delete_event, case_id, event_id)


@router.post("/cases/{case_id}/claims")
def save_claims(case_id: int, body: ClaimsBody, user: User = Depends(EDIT)):
    return _call(pstore.save_claims, case_id, body.text, body.note)


@router.post("/cases/{case_id}/hearing")
def append_hearing(case_id: int, body: HearingBody, user: User = Depends(EDIT)):
    """ヒアリングの記録（音声の文字起こし・手入力）に足す。replace=true なら置き換える（手で直したとき）。"""
    return _call(pstore.append_hearing, case_id, body.text, replace=body.replace)


@router.post("/cases/{case_id}/refs")
def add_ref(case_id: int, body: RefBody, user: User = Depends(EDIT)):
    return _call(pstore.add_ref, case_id, ref=body.ref, doc_ref=body.doc_ref, category=body.category,
                 relevance=body.relevance, note=body.note)


@router.delete("/cases/{case_id}/refs/{ref_id}")
def delete_ref(case_id: int, ref_id: int, user: User = Depends(EDIT)):
    return _call(pstore.delete_ref, case_id, ref_id)


@router.post("/search")
async def search(body: SearchBody, user: User = VIEW):
    expansion: dict = {}
    results = await service.search(body.query, limit=body.limit, scope=body.scope, exclude_terms=tuple(body.exclude_terms), expansion=expansion)
    return {"results": results, "expanded": [{"term": t["term"], "weight": t["weight"], "reason": t["reason"]} for t in expansion.get("terms", [])]}


@router.post("/cases/{case_id}/claim-chart")
async def claim_chart(case_id: int, body: ChartBody, user: User = VIEW):
    try:
        return await service.claim_chart(case_id, body.claim_no, body.per_element)
    except pstore.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except pstore.PatentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/cases/{case_id}/charts")
def list_charts(case_id: int, user: User = VIEW):
    """AI クレームチャートの判定（新しい順。請求項・文献の版が変わったものに stale）。"""
    from app.patents import judge

    _call(pstore.get_case, case_id)
    return {"charts": judge.list_charts(case_id)}


@router.post("/cases/{case_id}/charts", status_code=201)
async def start_chart(case_id: int, body: JudgeBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """請求項 N と 1 件の文献を構成要件ごとに AI で判定する（ローカル専用・Jobs）。"""
    from app.jobs import service as jobs
    from app.knowledge import store as kstore
    from app.patents import judge

    try:
        await service.resolve_local_target()
    except service.LocalAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    try:
        chart_id = await asyncio.to_thread(judge.start, case_id, body.claim_no, body.doc_ref)
    except kstore.KnowledgeError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except pstore.NotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except pstore.PatentError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def run(job: jobs.Job) -> dict:
        return await judge.run(job, case_id, chart_id)

    job = jobs.create("patents.claim_judge", f"クレームチャートの判定: 請求項{body.claim_no}", run, owner_user_id=user.id)
    judge._update(chart_id, status="queued", job_id=job.id)
    audit.record(db, "patents.claim_judge", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request, metadata={"claim_no": body.claim_no, "doc_ref": body.doc_ref, "job_id": job.id})
    return {"chart_id": chart_id, "job_id": job.id}


@router.patch("/cases/{case_id}/charts/{chart_id}/rows/{label}")
def set_chart_row(case_id: int, chart_id: int, label: str, body: JudgeRowBody, user: User = Depends(EDIT)):
    from app.patents import judge

    return _call(judge.set_row, case_id, chart_id, label, body.verdict, body.note)


@router.post("/cases/{case_id}/charts/{chart_id}/review")
def review_chart(case_id: int, chart_id: int, body: ReviewBody, user: User = Depends(EDIT)):
    from app.patents import judge

    return _call(judge.review, case_id, chart_id, body.review_status)


@router.delete("/cases/{case_id}/charts/{chart_id}", status_code=204)
def delete_chart(case_id: int, chart_id: int, user: User = Depends(EDIT)):
    from app.patents import judge

    _call(judge.delete, case_id, chart_id)


class SurveyBody(BaseModel):
    theme: str = Field(default="", max_length=2000)


class SurveyApproveBody(BaseModel):
    terms: list[str] = Field(default_factory=list, max_length=200)
    approved_public: bool = True          # 互換のため受けるが無視する（自動の検査に置き換え）


@router.get("/cases/{case_id}/surveys")
def list_surveys(case_id: int, user: User = VIEW):
    """調査の検索語の案（新しい順）。"""
    from app.patents import survey

    _call(pstore.get_case, case_id)
    return {"surveys": survey.list_surveys(case_id)}


@router.post("/cases/{case_id}/surveys", status_code=201)
async def start_survey(case_id: int, body: SurveyBody, request: Request, user: User = Depends(EDIT),
                       db=Depends(get_db)):
    """調査テーマ（空なら請求項 1）から検索語の案をローカル LLM で作る（Jobs。案件の内容は外へ出さない）。"""
    from app.jobs import service as jobs
    from app.patents import survey

    try:
        await service.resolve_local_target()
    except service.LocalAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    survey_id = await asyncio.to_thread(_call, survey.start, case_id, body.theme)

    async def run(job: jobs.Job) -> dict:
        return await survey.run(job, case_id, survey_id)

    job = jobs.create("patents.survey", "特許調査: 検索語の案", run, owner_user_id=user.id)
    survey._update(survey_id, status="queued", job_id=job.id)
    audit.record(db, "patents.survey", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request, metadata={"survey_id": survey_id, "job_id": job.id,
                                            "theme_chars": len(body.theme.strip())})   # テーマの本文は残さない
    return {"survey_id": survey_id, "job_id": job.id}


@router.get("/cases/{case_id}/surveys/{survey_id}")
def get_survey(case_id: int, survey_id: int, user: User = VIEW):
    from app.patents import survey

    return _call(survey.get, case_id, survey_id)


@router.post("/cases/{case_id}/surveys/{survey_id}/approve")
def approve_survey(case_id: int, survey_id: int, body: SurveyApproveBody, request: Request,
                   user: User = Depends(EDIT), db=Depends(get_db)):
    """外へ送る語を、利用者が選んだものだけ確認済みとして保存する。risk の付いた語は断る（値は監査に残さない）。"""
    from app.patents import survey

    out = _call(survey.approve, case_id, survey_id, body.terms)
    audit.record(db, "patents.survey_approve", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request, metadata={"survey_id": survey_id, "terms": len(out["approved"])})
    return out


@router.post("/cases/{case_id}/assists", status_code=201)
async def start_assist(case_id: int, body: AssistBody, request: Request, user: User = Depends(EDIT),
                       db=Depends(get_db)):
    from app.jobs import service as jobs

    try:
        await service.resolve_local_target()
    except service.LocalAIUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    assist_id = await asyncio.to_thread(_call, pstore.start_assist, case_id, body.task)

    async def run(job: jobs.Job) -> dict:
        return await service.run_assist(job, case_id, body.task, assist_id, body.extra)

    job = jobs.create("patents.assist", f"特許の AI 支援: {domain.PROMPTS[body.task]['label']}", run,
                      owner_user_id=user.id)
    pstore.finish_assist(assist_id, status="queued", job_id=job.id)
    audit.record(db, "patents.assist", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request, metadata={"task": body.task, "job_id": job.id})
    return {"assist_id": assist_id, "job_id": job.id}


@router.post("/cases/{case_id}/assists/{assist_id}/review")
def review_assist(case_id: int, assist_id: int, body: ReviewBody, user: User = Depends(EDIT)):
    return _call(pstore.review_assist, case_id, assist_id, body.review_status)


@router.delete("/cases/{case_id}/assists/{assist_id}")
def delete_assist(case_id: int, assist_id: int, user: User = Depends(EDIT)):
    return _call(pstore.delete_assist, case_id, assist_id)


class BiblioBody(BaseModel):
    fields: dict


@router.get("/analytics")
def analytics_overview(collection: str | None = None, user: User = VIEW):
    """特許の分析（年別・出願人・IPC・出願人×IPC・出願人×年・請求項の数・国と種別）。書誌の読めた件数も返す。"""
    from app.patents import analytics

    return analytics.overview(collection)


@router.get("/analytics/map")
def analytics_map(collection: str | None = None, user: User = VIEW):
    """類似マップ（公報の内容のベクトルを 2 次元に）。"""
    from app.patents import analytics

    return analytics.similarity_map(collection)


@router.post("/analytics/refresh-biblio", status_code=201)
async def refresh_biblio(request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """書誌の無い公報を読み直す（Jobs。1 ページ目の OCR を含む）。"""
    from app.jobs import service as jobs
    from app.patents import analytics

    job = jobs.create("patents.biblio", "公報の書誌を読み直す", lambda j: analytics.refresh_biblio(j), owner_user_id=user.id)
    audit.record(db, "patents.refresh_biblio", user=user, resource_type="knowledge", resource_id="patents", request=request,
                 metadata={"job_id": job.id})
    return {"job_id": job.id}


@router.patch("/documents/{ref}/biblio")
def patch_biblio(ref: str, body: BiblioBody, user: User = Depends(EDIT)):
    """書誌を手で直す（OCR の読み違いなど）。"""
    from app.knowledge import store as kstore
    from app.patents import analytics

    try:
        return analytics.set_biblio(ref, body.fields)
    except kstore.KnowledgeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/cases/{case_id}/similar")
async def similar(case_id: int, user: User = VIEW):
    """案件の請求項（無ければ課題・解決手段）に近い公報・論文。先行文献の候補に使う。"""
    from app.knowledge import documents as kdocs

    case = await asyncio.to_thread(_call, pstore.get_case, case_id)
    claims = case["claims"][0]["text"] if case["claims"] else case["data"].get("claims_draft", "")
    text = claims or " ".join(str(case["data"].get(k, "")) for k in ("problem", "solution")) or case["title"]
    query = " ".join(domain.keywords(text)[:12]) or case["title"]
    hits = [h for h in await service.search(query, limit=12, translate=False) if h["relation"] in ("match", "exact")][:10]
    out = []
    for h in hits:
        doc = await asyncio.to_thread(kdocs.get_document, h["doc_ref"])
        b = doc["meta"].get("biblio") or {}
        out.append({"ref": h["doc_ref"], "kind": h["kind"], "number": h["number"], "title": h["title"], "title_ja": h["title_ja"], "score": h["score"], "snippet": h["snippet"],
                    "applicants": b.get("applicants") or [], "ipc": b.get("ipc") or [],
                    "date": b.get("publication_date") or b.get("filing_date") or "",
                    "registered": any(r["doc_ref"] == h["doc_ref"] for r in case["refs"])})
    return {"query": query, "results": out}
# ---- 公開データの取得・ウォッチ（R3-2） ----

class SourceKeys(BaseModel):
    values: dict[str, str]


class FetchBody(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    limit: int = Field(default=25, ge=1, le=100)
    case_id: int | None = None            # 案件の検索なら指定する（無ければ全案件の未公開の文章と照らす）
    approved_public: bool = True          # 互換のため受けるが無視する


class WatchBody(BaseModel):
    source: str
    query: str = Field(min_length=1, max_length=500)
    interval_hours: int = Field(default=168, ge=6, le=720)
    approved_public: bool = True          # 互換のため受けるが無視する
    enabled: bool = True


class HitBody(BaseModel):
    status: str = Field(pattern="^(new|relevant|excluded|registered)$")
    category: str | None = Field(default=None, pattern="^[XYAPE]$")


def _guard_query(db, user, request, query: str, source: str, case_id: int | None, action: str) -> None:
    """外部の検索サービスへ送る直前の自動の検査（egress.check）。止めたら 422 と理由・言い換えの案。監査は長さと理由だけ。"""
    from app.patents import egress

    try:
        egress.check(query, case_id)
    except egress.QueryBlocked as blocked:
        audit.record(db, f"{action}_blocked", user=user, resource_type="patent_case",
                     resource_id=str(case_id if case_id is not None else "*"), request=request, result="denied",
                     metadata=egress.blocked_metadata(query, source, case_id, blocked))
        raise HTTPException(status_code=422, detail=blocked.detail()) from blocked


@router.get("/sources")
def list_sources(user: User = VIEW):
    from app.knowledge import sources

    return {"sources": sources.listing()}


@router.put("/sources/keys")
def set_source_keys(body: SourceKeys, request: Request, user: User = Depends(require_permission("settings.manage")),
                    db=Depends(get_db)):
    from app.knowledge import sources

    try:
        sources.set_keys(body.values)
    except sources.SourceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    audit.record(db, "patents.source_keys", user=user, resource_type="settings", resource_id="knowledge-sources",
                 request=request, metadata={"names": sorted(body.values)})   # 値は残さない
    return {"sources": sources.listing()}


@router.post("/sources/{source}/fetch", status_code=201)
async def fetch_source(source: str, body: FetchBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """公開データを 1 回取得して取り込む（Jobs）。検索語は外部へ送られるので、公開してよい語だけ。"""
    from app.jobs import service as jobs
    from app.knowledge import sources
    from app.patents import egress

    if source not in sources.SOURCES:
        raise HTTPException(status_code=404, detail="知らない取得先です")
    if body.case_id is not None:
        await asyncio.to_thread(_call, pstore.get_case, body.case_id)
    await asyncio.to_thread(_guard_query, db, user, request, body.query, source, body.case_id, "patents.source_fetch")

    async def run(job: jobs.Job) -> dict:
        job.set_progress("取得しています", 0, 2)
        records = await asyncio.to_thread(sources.fetch, source, body.query, body.limit)
        job.set_progress("取り込んでいます", 1, 2)
        return await sources.ingest(records, job)

    job = jobs.create("patents.fetch", f"公開データの取得: {sources.SOURCES[source]['label']}", run, owner_user_id=user.id)
    audit.record(db, "patents.source_fetch", user=user, resource_type="source", resource_id=source, request=request,
                 metadata={"job_id": job.id, **egress.sent_metadata(body.query, source, body.case_id)})
    return {"job_id": job.id}


@router.get("/cases/{case_id}/watches")
def list_watches(case_id: int, user: User = VIEW):
    from app.patents import watch

    return {"watches": _call(watch.list_watches, case_id), "hits": _call(watch.hits, case_id)}


@router.post("/cases/{case_id}/watches", status_code=201)
def create_watch(case_id: int, body: WatchBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    from app.patents import watch

    _call(pstore.get_case, case_id)
    _guard_query(db, user, request, body.query, body.source, case_id, "patents.watch_create")
    out = _call(watch.save_watch, case_id, source=body.source, query=body.query, interval_hours=body.interval_hours,
                enabled=body.enabled)
    audit.record(db, "patents.watch_create", user=user, resource_type="patent_case", resource_id=str(case_id),
                 request=request, metadata={"source": body.source, "query_chars": len(body.query), "checked": "auto"})
    return out


@router.put("/cases/{case_id}/watches/{watch_id}")
def update_watch(case_id: int, watch_id: int, body: WatchBody, request: Request, user: User = Depends(EDIT),
                 db=Depends(get_db)):
    from app.patents import watch

    _call(pstore.get_case, case_id)
    if body.enabled:      # 止める操作は検査しない（止めた監視を止められなくならないように）
        _guard_query(db, user, request, body.query, body.source, case_id, "patents.watch_update")
    return _call(watch.save_watch, case_id, source=body.source, query=body.query, interval_hours=body.interval_hours,
                 enabled=body.enabled, watch_id=watch_id, check=body.enabled)


@router.delete("/cases/{case_id}/watches/{watch_id}")
def delete_watch(case_id: int, watch_id: int, user: User = Depends(EDIT)):
    from app.patents import watch

    _call(watch.delete_watch, case_id, watch_id)
    return {"ok": True}


@router.post("/cases/{case_id}/watches/{watch_id}/run", status_code=201)
def run_watch(case_id: int, watch_id: int, user: User = Depends(EDIT)):   # 検査は watch.run_watch の中（実行のたび）
    from app.jobs import service as jobs
    from app.patents import watch

    if not any(w["id"] == watch_id for w in _call(watch.list_watches, case_id)):
        raise HTTPException(status_code=404, detail="ウォッチがありません")
    job = jobs.create("patents.watch", "特許ウォッチ（いま実行）", lambda j: watch.run_watch(j, watch_id), owner_user_id=user.id)
    return {"job_id": job.id}


@router.post("/cases/{case_id}/watch-hits/{hit_id}")
def decide_hit(case_id: int, hit_id: int, body: HitBody, user: User = Depends(EDIT)):
    from app.patents import watch

    return _call(watch.decide_hit, case_id, hit_id, body.status, body.category)


@router.get("/literature")
def literature(user: User = VIEW):
    from app.workflows import rag

    return {"collection": LITERATURE_COLLECTION,
            "documents": rag.list_documents(LITERATURE_COLLECTION) if rag.collection_exists(LITERATURE_COLLECTION) else []}


@router.post("/literature", status_code=201)
async def add_literature(body: LiteratureBody, request: Request, user: User = Depends(EDIT), db=Depends(get_db)):
    """公報・論文などを特許の分野（patents.sqlite3）へ取り込む。既定は機密。公開済みの公報だけ public にできる。"""
    from app.jobs import service as jobs
    from app.knowledge import intake
    from app.knowledge import store as kstore
    from app.workflows import rag

    if not (body.text.strip() or body.url.strip() or body.path.strip() or body.upload_id.strip()):
        raise HTTPException(status_code=422, detail="取り込むテキスト・URL・ファイルのいずれかを指定してください")
    if body.upload_id:
        from app.knowledge import upload

        try:
            await asyncio.to_thread(upload.read_text, body.upload_id, user.id)    # 無い・他人の・種類違いはジョブの前に断る
        except upload.UploadError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if body.url:
        from app.web_collector.router import refuse_closed_site

        await refuse_closed_site(body.url, one_page=True)
    if await asyncio.to_thread(kstore.find_collection, LITERATURE_COLLECTION) is None:
        await asyncio.to_thread(intake.create_collection, LITERATURE_COLLECTION, policy_kind="patent_literature",
                                shard="patents", kind="patent", config=dict(rag.DEFAULT_CONFIG),
                                description="Patent 機能で取り込んだ公報・論文")

    async def run(job: jobs.Job) -> dict:
        text, source, origin = body.text, body.title, {}
        # 特許の画面から入れた公開でない資料は自分の案件の資料（鍵のある会話だけが検索できる）。公開の区分は入口が決める
        policy = {"kind": "patent_literature", "public": body.public, "patent_idea": not body.public}
        if body.url:
            job.set_progress("URLを取得中", 0, 3)
            from app.workflows import scrape_tools as st

            page = await st.fetch_document(body.url, stop_at_pdf=True)
            if page is None:              # PDF は原本を取り、いつもの PDF の読み取り（図・表・ページの画像）へ
                from app.knowledge import upload
                from app.knowledge.reader import register

                job.set_progress("PDF を読んでいます", 1, 3)
                got = await upload.save_url(body.url, user.id)
                try:
                    path = await asyncio.to_thread(upload.resolve, got["upload_id"], user.id, kinds=("pdf",))
                    admission = await asyncio.to_thread(lambda: intake.admit(LITERATURE_COLLECTION, **policy))
                    return await register.ingest_file(LITERATURE_COLLECTION, path, title=source, admission=admission, job=job,
                                                      source=body.url, url=body.url, ext_id=f"web:{body.url}")
                finally:
                    await asyncio.to_thread(upload.discard, got["upload_id"])
            text, title, final = page
            source, origin = source or final, {"title": source or title, "url": final, "ext_id": f"web:{final}"}
        elif body.upload_id:
            job.set_progress("ファイルを読み込み中", 0, 3)
            from app.knowledge import upload

            try:
                text, name_ = await asyncio.to_thread(upload.read_text, body.upload_id, user.id)
                source = source or name_
            finally:
                await asyncio.to_thread(upload.discard, body.upload_id)
        elif body.path:
            job.set_progress("ファイルを読み込み中", 0, 3)
            from app.files.service import read_text

            text = await asyncio.to_thread(read_text, body.path)
            source = source or body.path
        if not text.strip():
            raise rag.RagError("取り込むテキストがありません")
        job.set_progress("分割・埋め込み中", 1, 3)
        out = await rag.add_document(LITERATURE_COLLECTION, text, source or "document",
                                     strategy="markdown" if body.url else None, **policy, **origin)
        job.set_progress("完了", 3, 3)
        return out

    job = jobs.create("patents.literature", f"特許文献の取り込み: {body.title or body.url or body.path or 'テキスト'}"[:120],
                      run, owner_user_id=user.id)
    audit.record(db, "patents.literature_add", user=user, resource_type="knowledge",
                 resource_id=LITERATURE_COLLECTION, request=request,
                 metadata={"job_id": job.id, "public": body.public, "source": (body.url or body.path or "text")[:200]})
    return {"job_id": job.id}
