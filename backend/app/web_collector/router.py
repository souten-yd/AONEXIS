"""Web 収集 API。/api/v1/web-collector（W3: サイトの巡回を始める・止める・再開する・見る。設定: 断っているサイトも読むか）。

閲覧は workflows.run、始める・止める・再開・取り消しは workflows.edit（監査に残す。本文は監査に書かない）。
通信は crawl_run → crawl_http → egress（関所）だけ。止める・再開する・取り消す操作は Job 基盤（/jobs/{id}/stop・resume・cancel）と同じ道
（jobs.stop / resume_stopped / cancel_visible_job）を使い、巡回の画面のために別の止め方を作らない。
設定（robots.txt が断っているサイトも読むか）は、見るのは workflows.run、変えるのは settings.manage だけ。巡回はこの設定に関係なく robots.txt を守る。
"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from app.audit import service as audit
from app.database import get_db
from app.jobs import router as jobs_router
from app.jobs import service as jobs
from app.models import User
from app.security.deps import require_permission
from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.web_collector import crawl, crawl_run, robots

router = APIRouter(prefix="/web-collector", tags=["web-collector"])
VIEW = Depends(require_permission("workflows.run"))
EDIT = Depends(require_permission("workflows.edit"))


class CrawlStart(BaseModel):
    url: str = Field(min_length=8, max_length=crawl.MAX_URL_CHARS)
    max_pages: int = Field(default=50, ge=1, le=crawl.MAX_PAGES)
    max_depth: int = Field(default=2, ge=0, le=crawl.MAX_DEPTH)
    interval: float = Field(default=2.0, ge=1.0, le=30.0)
    use_sitemap: bool = True


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")
    read_disallowed: StrictBool


@router.get("/settings")
async def get_settings(user: User = VIEW) -> dict:
    return {"read_disallowed": await asyncio.to_thread(robots.read_disallowed)}


@router.put("/settings")
async def put_settings(body: Settings, request: Request, user: User = Depends(require_permission("settings.manage")), db=Depends(get_db)) -> dict:
    def apply() -> dict:
        robots.set_read_disallowed(body.read_disallowed)
        audit.record(db, "web_collector.settings", user=user, resource_type="settings", resource_id="web_collector",
                     request=request, metadata={"read_disallowed": body.read_disallowed})
        return {"read_disallowed": robots.read_disallowed()}

    return await asyncio.to_thread(apply)


def _own(cid: str, user: User) -> dict:
    try:
        row = crawl_run.queue().get(cid)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="巡回が見つかりません") from exc
    if row["owner"] != user.id:
        raise HTTPException(status_code=404, detail="巡回が見つかりません")
    return row


def _view(row: dict, counts: dict[str, int]) -> dict:
    running = row["id"] in crawl_run._active
    return {
        "id": row["id"], "root": row["root"], "state": row["state"], "running": running, "note": row["note"],
        "job_id": row["job_id"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "blocked_until": row["blocked_until"] if row["blocked_until"] > time.time() else 0,
        "limits": {"max_pages": row["max_pages"], "max_depth": row["max_depth"], "interval": row["interval"]},
        "usage": {"requests": row["requests"], "bytes": row["bytes"], "elapsed": round(row["elapsed"], 1)},
        "counts": counts,
        "total": sum(counts.values()), "done": sum(n for s, n in counts.items() if s not in ("queued", "running")),
        "saved": counts.get("success", 0),
    }


@router.post("/crawls", status_code=201)
async def start_crawl(body: CrawlStart, request: Request, user: User = EDIT, db=Depends(get_db)):
    try:
        ensure_external_allowed("Web 巡回")
        started = await crawl_run.start(
            body.url.strip(), owner=user.id, max_pages=body.max_pages, max_depth=body.max_depth,
            interval=body.interval, use_sitemap=body.use_sitemap)
    except ExternalResearchBlocked as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="巡回できる URL は、公開の http(s) の入口（認証情報なし・許可されたポート）だけです") from exc
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_start", user=user, resource_type="crawl",
                            resource_id=started["crawl_id"], request=request,
                            metadata={"host": urlsplit(body.url).hostname, "max_pages": body.max_pages})
    return started


@router.get("/crawls")
async def list_crawls(limit: int = 30, user: User = VIEW):
    def build() -> list[dict]:
        q = crawl_run.queue()
        return [_view(r, q.counts(r["id"])) for r in q.list_jobs(user.id, limit)]

    return await asyncio.to_thread(build)


@router.get("/crawls/{cid}")
async def get_crawl(cid: str, user: User = VIEW):
    def build() -> dict:
        row = _own(cid, user)
        return _view(row, crawl_run.queue().counts(cid))

    return await asyncio.to_thread(build)


@router.get("/crawls/{cid}/pages")
async def crawl_pages(cid: str, text: bool = False, user: User = VIEW):
    def build() -> list[dict]:
        _own(cid, user)
        return crawl_run.queue().pages(cid, text=text)

    return await asyncio.to_thread(build)


@router.post("/crawls/{cid}/stop")
async def stop_crawl(cid: str, request: Request, user: User = EDIT, db=Depends(get_db)):
    row = await asyncio.to_thread(_own, cid, user)
    try:
        status = await jobs.stop(row["job_id"])
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_stop", user=user, resource_type="crawl",
                            resource_id=cid, request=request)
    return {"ok": True, "status": status}


@router.post("/crawls/{cid}/resume")
async def resume_crawl(cid: str, request: Request, user: User = EDIT, db=Depends(get_db)):
    row = await asyncio.to_thread(_own, cid, user)
    if row["state"] == "cancelled":
        raise HTTPException(status_code=409, detail="取り消した巡回は再開できません")
    if cid in crawl_run._active:
        raise HTTPException(status_code=409, detail="巡回は動いています")
    try:
        status = None
        if row["job_id"]:
            live = jobs.get(row["job_id"])
            status = live.status if live is not None else ((await jobs.get_any(row["job_id"])) or {}).get("status")
        if status == "interrupted":
            new_id = (await jobs.resume_stopped(row["job_id"])).id           # 停止・再起動で中断した Job
        else:                                                                 # サイトに止められた・上限で終えた巡回
            if row["state"] in ("paused", "finished"):
                await asyncio.to_thread(crawl_run.queue().state, cid, "resume")
            new_id = crawl_run.launch(cid, user.id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="まだ再開できません（サイトに待つよう求められています）" if "blocked" in str(exc) else str(exc)) from exc
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_resume", user=user, resource_type="crawl",
                            resource_id=cid, request=request, metadata={"job_id": new_id})
    return {"ok": True, "job_id": new_id}


@router.post("/crawls/{cid}/cancel")
async def cancel_crawl(cid: str, request: Request, user: User = EDIT, db=Depends(get_db)):
    row = await asyncio.to_thread(_own, cid, user)
    if row["job_id"]:
        try:
            await jobs_router.cancel_visible_job(row["job_id"], user.id)
        except LookupError:
            pass
    try:                                    # 動いていない（止めた・終えた）巡回もキューを終える
        await asyncio.to_thread(crawl_run.queue().state, cid, "cancel")
        await asyncio.to_thread(crawl_run.queue().recover, cid)
    except ValueError:
        pass
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_cancel", user=user, resource_type="crawl",
                            resource_id=cid, request=request)
    return {"ok": True}
