"""Web 収集 API。/api/v1/web-collector（サイトの巡回・集めた物を Knowledge へ入れる・サイトごとの設定）。

閲覧は workflows.run、始める・止める・入れる・消すは workflows.edit、サイトごとの設定（断っているサイトを取ってよいか）は settings.manage。
変える操作は監査に残す（本文は監査に書かない）。AI の道具（MCP）からはどれも呼べない。
通信は crawl_run → crawl_http → egress（関所）だけ。止める・再開する・取り消す操作は Job 基盤（/jobs/{id}/stop・resume・cancel）と同じ道
（jobs.stop / resume_stopped / cancel_visible_job）を使い、巡回の画面のために別の止め方を作らない。
"""
from __future__ import annotations

import asyncio
import time
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.audit import service as audit
from app.database import get_db
from app.jobs import router as jobs_router
from app.jobs import service as jobs
from app.models import User
from app.security.deps import require_permission
from app.security.offline import ExternalResearchBlocked, ensure_external_allowed
from app.web_collector import crawl, crawl_run, robots, site_policy

router = APIRouter(prefix="/web-collector", tags=["web-collector"])
VIEW = Depends(require_permission("workflows.run"))
EDIT = Depends(require_permission("workflows.edit"))
MANAGE = Depends(require_permission("settings.manage"))
Repeat = Literal[0, 24, 168, 720]
BAD_URL = "巡回できる URL は、公開の http(s) の入口（認証情報なし・許可されたポート）だけです"


class CrawlStart(BaseModel):
    url: str = Field(min_length=4, max_length=crawl.MAX_URL_CHARS)
    max_pages: int = Field(default=50, ge=1, le=crawl.MAX_PAGES)
    max_depth: int = Field(default=2, ge=0, le=crawl.MAX_DEPTH)
    interval: float = Field(default=2.0, ge=1.0, le=30.0)
    use_sitemap: bool = True
    scope: Literal["path", "site"] = "path"
    repeat_hours: Repeat = 0
    collection: str = Field(default="", max_length=200)


class CrawlPatch(BaseModel):
    repeat_hours: Repeat | None = None
    collection: str | None = Field(default=None, max_length=200)


class CrawlImport(BaseModel):
    collection: str = Field(min_length=1, max_length=200)
    urls: list[str] | None = Field(default=None, max_length=1000)


class SiteMode(BaseModel):
    mode: Literal["default", "allow", "deny"]


def _own(cid: str, user: User) -> dict:
    try:
        row = crawl_run.queue().get(cid)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail="巡回が見つかりません") from exc
    if row["owner"] != user.id:
        raise HTTPException(status_code=404, detail="巡回が見つかりません")
    return row


def _view(row: dict) -> dict:
    tally = crawl_run.queue().tally(row["id"])
    counts = tally.pop("counts")
    return {
        "id": row["id"], "root": row["root"], "state": row["state"], "running": row["id"] in crawl_run._active, "note": row["note"],
        "job_id": row["job_id"], "created_at": row["created_at"], "updated_at": row["updated_at"],
        "blocked_until": row["blocked_until"] if row["blocked_until"] > time.time() else 0,
        "limits": {"max_pages": row["max_pages"], "max_depth": row["max_depth"], "interval": row["interval"]},
        "usage": {"requests": row["requests"], "bytes": row["bytes"], "elapsed": round(row["elapsed"], 1)},
        "scope": row["scope"], "repeat_hours": row["repeat_hours"], "next_run_at": row["next_run"], "collection": row["collection"],
        "mode": site_policy.mode(urlsplit(row["root"]).hostname or ""), "run_no": row["run_no"],
        "counts": counts, "total": sum(counts.values()), "done": sum(n for s, n in counts.items() if s not in ("queued", "running")),
        "skipped": {s: n for s, n in counts.items() if s not in ("queued", "running", "success", "cancelled")},
        **tally,          # saved・files・imported・to_import・changes
    }


def _root(url: str) -> str:
    """入力の URL をそろえる（https:// の省略を許す）。"""
    url = url.strip()
    try:
        return crawl._url(url if "://" in url else f"https://{url}", crawl_run.queue().ports)[0]
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=422, detail=BAD_URL) from exc


async def _verdict(url: str) -> robots.Verdict:
    try:
        ensure_external_allowed("Web 巡回")
    except ExternalResearchBlocked as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return await robots.verdict(url, policy=crawl_run.policy)


async def refuse_closed_site(url: str) -> None:
    """機械での取得を断っているサイトは 409 で返す（画面が、そのサイトの設定を変える道を出す）。URL を 1 つ入れる口も使う。"""
    if not url.startswith(("http://", "https://")):
        raise HTTPException(status_code=422, detail="URL は http:// または https:// で始めてください")
    seen = await _verdict(url)
    if not seen.allowed:
        raise HTTPException(status_code=409, detail={"code": "robots_denied", "host": urlsplit(url).hostname or "", "message": seen.reason})


async def _known_collection(name: str) -> None:
    from app.workflows import rag

    if name and not await asyncio.to_thread(rag.collection_exists, name):
        raise HTTPException(status_code=422, detail="入れ先の置き場所が見つかりません")


@router.get("/check")
async def check_site(url: str, user: User = VIEW):
    """始める前に、そのサイトを巡回してよいかを見る（robots.txt だけを読む）。"""
    root = await asyncio.to_thread(_root, url)
    seen = await _verdict(root)
    return {"url": root, "host": urlsplit(root).hostname, "allowed": seen.allowed, "robots": seen.robots, "reason": seen.reason,
            "crawl_delay": seen.delay or None, "mode": seen.mode}


@router.get("/sites")
async def list_sites(user: User = VIEW):
    return await asyncio.to_thread(site_policy.rules)


@router.put("/sites/{host}")
async def set_site(host: str, body: SiteMode, request: Request, user: User = MANAGE, db=Depends(get_db)):
    """サイトごとの設定。allow は、サイトが断っていても取る（ログイン・拒否の応答・ロボット確認は、これでも回避しない）。"""
    try:
        host = site_policy.normal_host(host)
        before = await asyncio.to_thread(site_policy.set_mode, host, body.mode, by=user.username)
    except (ValueError, UnicodeError) as exc:
        raise HTTPException(status_code=422, detail="サイトの名前が正しくありません") from exc
    await asyncio.to_thread(audit.record, db, "web_collector.site_mode", user=user, resource_type="web_site", resource_id=host,
                            request=request, metadata={"before": before, "after": body.mode})
    return {"host": host, "mode": body.mode}


@router.post("/crawls", status_code=201)
async def start_crawl(body: CrawlStart, request: Request, user: User = EDIT, db=Depends(get_db)):
    root = await asyncio.to_thread(_root, body.url)
    await _known_collection(body.collection)
    await refuse_closed_site(root)
    started = await crawl_run.start(root, owner=user.id, **body.model_dump(exclude={"url"}))
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_start", user=user, resource_type="crawl",
                            resource_id=started["crawl_id"], request=request,
                            metadata={"host": urlsplit(root).hostname, "max_pages": body.max_pages, "scope": body.scope,
                                      "repeat_hours": body.repeat_hours, "collection": body.collection,
                                      "site_mode": site_policy.mode(urlsplit(root).hostname or "")})
    return started


@router.get("/crawls")
async def list_crawls(limit: int = 30, user: User = VIEW):
    return await asyncio.to_thread(lambda: [_view(r) for r in crawl_run.queue().list_jobs(user.id, limit)])


@router.get("/crawls/{cid}")
async def get_crawl(cid: str, user: User = VIEW):
    return await asyncio.to_thread(lambda: _view(_own(cid, user)))


@router.patch("/crawls/{cid}")
async def patch_crawl(cid: str, body: CrawlPatch, request: Request, user: User = EDIT, db=Depends(get_db)):
    await asyncio.to_thread(_own, cid, user)
    await _known_collection(body.collection or "")
    changes = body.model_dump(exclude_none=True)
    try:
        await asyncio.to_thread(crawl_run.queue().configure, cid, **changes)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail="取り消した巡回は、くり返せません") from exc
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_configure", user=user, resource_type="crawl", resource_id=cid,
                            request=request, metadata=changes)
    return await asyncio.to_thread(lambda: _view(_own(cid, user)))


@router.delete("/crawls/{cid}")
async def delete_crawl(cid: str, request: Request, user: User = EDIT, db=Depends(get_db)):
    """巡回の記録と集めた本文・PDF を消す（Knowledge に入れた資料は残る）。"""
    await asyncio.to_thread(_own, cid, user)
    try:
        await crawl_run.delete(cid)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_delete", user=user, resource_type="crawl", resource_id=cid, request=request)
    return {"ok": True}


@router.get("/crawls/{cid}/pages")
async def crawl_pages(cid: str, text: bool = False, user: User = VIEW):
    def build() -> list[dict]:
        _own(cid, user)
        return crawl_run.queue().pages(cid, text=text)

    return await asyncio.to_thread(build)


@router.get("/crawls/{cid}/skipped")
async def crawl_skipped(cid: str, user: User = VIEW):
    def build() -> list[dict]:
        _own(cid, user)
        return crawl_run.queue().skipped(cid)

    return await asyncio.to_thread(build)


@router.post("/crawls/{cid}/import", status_code=201)
async def import_crawl(cid: str, body: CrawlImport, request: Request, user: User = EDIT, db=Depends(get_db)):
    """集めたページと PDF を Knowledge の置き場所へ入れる（裏のジョブ。同じ URL は置き換える）。"""
    await asyncio.to_thread(_own, cid, user)
    await _known_collection(body.collection)
    job_id = crawl_run.launch_import(cid, body.collection, body.urls, user.id)
    await asyncio.to_thread(audit.record, db, "web_collector.crawl_import", user=user, resource_type="crawl", resource_id=cid,
                            request=request, metadata={"collection": body.collection, "pages": len(body.urls) if body.urls is not None else "all",
                                                       "job_id": job_id})
    return {"job_id": job_id}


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
    await refuse_closed_site(row["root"])           # 始めた後に、サイトが断るように変わっていることがある
    try:
        status = None
        if row["job_id"]:
            live = jobs.get(row["job_id"])
            status = live.status if live is not None else ((await jobs.get_any(row["job_id"])) or {}).get("status")
        if status == "interrupted":
            new_id = (await jobs.resume_stopped(row["job_id"])).id           # 停止・再起動で中断した Job
        else:                                                                 # サイトに止められた巡回は続きから、終わった巡回はもう 1 回
            if row["state"] == "paused":
                await asyncio.to_thread(crawl_run.queue().state, cid, "resume")
            new_id = await crawl_run.rerun(cid, user.id) if row["state"] == "finished" else crawl_run.launch(cid, user.id)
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
