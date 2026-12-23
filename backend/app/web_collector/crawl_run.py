"""W3: 巡回の実行（Job 基盤・停止と再開）。

キュー・上限・間隔・robots は crawl / crawl_http が持ち、ここは Job（停止・再開・取り消し・再起動後の自動再開）へ結び付ける。
状態はすべて SQLite（crawl.CrawlQueue）にあり、Job の再開の記録（resume）には crawl_id だけを入れる。
停止＝Job の停止（途中の行は再開のとき recover で待ちへ戻る）、取り消し＝キューを cancelled にして終える。
1 crawl に動く runner は 1 つだけ（_active）。ページの本文は crawl_pages に残し、ナレッジへの登録は利用者が明示してから別の道で行う。
"""
from __future__ import annotations

import asyncio
import hashlib
import re
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from app.jobs import service as jobs
from app.web_collector import crawl, crawl_http, egress, extract, fetch

KIND = "web.crawl"
MAX_PAGE_CHARS = 200_000
BLOCKED_STREAK = 3     # 401/403 が続けて返ったら（アクセスを断られている）巡回を止める
_FEED_LINK = re.compile(r"""<link[^>]+rel=["']alternate["'][^>]*>""", re.I)
_active: set[str] = set()
_queue: crawl.CrawlQueue | None = None
# 試験・実機の確認が差し替える（本番は既定のまま）
policy: egress.Policy | None = None
parser: crawl_http.Parser | None = None


def db_path() -> Path:
    from app.config import data_dir

    root = data_dir() / "web_collector"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root / "crawl.sqlite3"


def queue() -> crawl.CrawlQueue:
    global _queue
    path = db_path()
    if _queue is None or _queue.path != path or _queue.ports != frozenset((policy or egress.DEFAULT_POLICY).ports):
        _queue = crawl.CrawlQueue(path, (policy or egress.DEFAULT_POLICY).ports)
    return _queue


def _feeds(html: str) -> list[tuple[str, str]]:
    """HTML の <link rel=alternate type=rss/atom> の href（自動発見）。"""
    out = []
    for tag in _FEED_LINK.findall(html[:200_000]):
        if re.search(r"type=[\"']application/(rss|atom)\+xml", tag, re.I):
            m = re.search(r"""href=["']([^"']+)["']""", tag, re.I)
            if m:
                out.append((m.group(1), "page"))
    return out[:3]


def _looks_xml(content_type: str, body: bytes) -> bool:
    head = body[:300].lstrip().lower()
    return ("xml" in content_type.casefold() and "html" not in content_type.casefold()) or head.startswith((b"<?xml", b"<rss", b"<feed", b"<urlset", b"<sitemapindex"))


async def _to(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    return await asyncio.to_thread(lambda: fn(*args, **kw))


async def _handle(q: crawl.CrawlQueue, cid: str, item: dict, t: crawl_http.CrawlTransport) -> tuple[str, int]:
    """1 行を取得して処理する。戻り値は (終端の状態, HTTP 状態)。取得の停止は StopCrawl のまま上へ。"""
    root = t.root
    response = await t.get(item["url"])
    if response.status != 200:
        return "http_error", response.status
    ctype = response.content_type
    text = fetch._decode(response.body, ctype)
    if item["kind"] == "map" or _looks_xml(ctype, response.body):
        try:
            found = crawl.discover_xml(root, item["url"], text, t.ports)
        except ValueError:
            return "unsupported", 200
        await _to(q.enqueue, cid, item["id"], found)
        return "success", 200
    if "html" not in ctype.casefold() and not ctype.casefold().startswith("text/"):
        return "unsupported", 200
    if "html" not in ctype.casefold():
        result = {"markdown": text, "title": "", "links": []}
    else:
        result = await extract.extract(text, item["url"], "article")
    markdown = (result.get("markdown") or "").strip()
    links = list(crawl.discover_links(root, item["url"], result.get("links", []), t.ports))
    if "html" in ctype.casefold():
        links += _feeds(text)
    await _to(q.enqueue, cid, item["id"], links)
    if not markdown:
        return "empty", 200
    await _to(q.save_page, cid, item["url"], title=result.get("title") or "", markdown=markdown[:MAX_PAGE_CHARS],
              sha256=hashlib.sha256(response.body).hexdigest(), http_status=200)
    return "success", 200


async def run_crawl(job: jobs.Job | None, cid: str) -> dict:
    """crawl を最後まで（または止まるまで）進める。停止・取り消し・再起動の中断は CancelledError で来る。"""
    if cid in _active:
        raise ValueError("この巡回はすでに動いています")
    _active.add(cid)
    q = queue()
    row = await _to(q.get, cid)
    t = None
    try:
        await _to(q.recover, cid)                    # 前の worker が途中だった行（電源断・停止）を待ちへ戻す
        if job is not None:
            await _to(q.set_runner, cid, job.id)
        t = crawl_http.CrawlTransport(
            row["root"], policy=policy, parser=parser or crawl_http.parse_robots, interval=row["interval"],
            requests=row["requests"], bytes_=row["bytes"], elapsed=row["elapsed"])
        blocked = 0
        seeded = bool(row["seeded"])
        while True:
            item = await _to(q.claim, cid)
            if item is None:
                break
            try:
                status, http_status = await _handle(q, cid, item, t)
                blocked = 0
            except crawl_http.StopCrawl as stop:
                status, http_status = stop.status, 0
                if status == "budget_exhausted":
                    await _to(q.requeue, cid, item["id"])
                    await _to(q.set_usage, cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
                    await _to(q.state, cid, "finish", note="上限（時間・要求数・容量）に達したので止めました")
                    return await _summary(q, cid)
                if t.stopped:                           # 429/503/Retry-After・CAPTCHA: 回避せず止める。待つ時間を記録する
                    await _to(q.finish, cid, item["id"], status if status in crawl.TERMINAL else "blocked")
                    await _to(q.set_usage, cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
                    await _to(q.state, cid, "pause", note=f"サイトに止められました（{status}）。時間をおいて再開してください",
                              blocked_until=time.time() + t.retry_after)
                    return await _summary(q, cid)
                if status == "blocked":
                    blocked += 1
                if status not in crawl.TERMINAL:
                    status = "http_error"
            except Exception as exc:                    # noqa: BLE001 - 1 ページの失敗で巡回全体を落とさない
                status, http_status = "http_error", 0
                if job is not None:
                    job.log(f"取得に失敗: {urlsplit(item['url']).path[:80]} {type(exc).__name__}")
            await _to(q.finish, cid, item["id"], status, http_status=http_status)
            if not seeded and t._robots is not None:    # robots.txt を読んだ後、sitemap（既定の場所と Sitemap 行）を起点へ 1 回だけ足す
                seeded = True
                if row["use_sitemap"]:
                    await _to(q.seed, cid, [("/sitemap.xml", "map"), *((u, "map") for u in t.sitemaps)])
            await _to(q.set_usage, cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
            if job is not None:
                counts = await _to(q.counts, cid)
                done = sum(n for s, n in counts.items() if s not in ("queued", "running"))
                job.set_progress(f"{done} / {sum(counts.values())} 件", done, sum(counts.values()))
            if blocked >= BLOCKED_STREAK:
                await _to(q.state, cid, "pause", note="アクセスを断られ続けたので止めました（401/403）")
                return await _summary(q, cid)
        if (await _to(q.get, cid))["state"] == "active":
            await _to(q.state, cid, "finish", note="")
        return await _summary(q, cid)
    except asyncio.CancelledError:
        # 停止（Job の停止）とサーバーの停止は途中のまま残す。それ以外（取り消し）はキューを終える
        if (job is None or not (job.pause_requested or jobs.is_shutting_down())):
            try:
                await asyncio.shield(_to(q.state, cid, "cancel"))
                await asyncio.shield(_to(q.recover, cid))      # 途中だった行も cancelled へ
            except ValueError:
                pass
        raise
    finally:
        if t is not None:
            try:
                q.set_usage(cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
            except Exception:  # noqa: BLE001
                pass
        _active.discard(cid)


async def _summary(q: crawl.CrawlQueue, cid: str) -> dict:
    row = await _to(q.get, cid)
    return {"crawl_id": cid, "state": row["state"], "note": row["note"], "counts": await _to(q.counts, cid)}


def _factory(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    cid = str(params.get("crawl_id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("crawl_id がありません")

    async def run(job: jobs.Job) -> dict:
        job.set_progress("巡回しています", 0, 1)
        return await run_crawl(job, cid)

    return run


def _title(params: dict[str, Any]) -> str:
    try:
        root = queue().get(str(params.get("crawl_id")))["root"]
    except (ValueError, OSError):
        root = ""
    return f"Web 巡回 {urlsplit(root).netloc}"


jobs.register_resumable(KIND, _factory, title=_title)


async def start(root: str, *, owner: int | None, max_pages: int = 50, max_depth: int = 2, interval: float = 2.0,
          use_sitemap: bool = True) -> dict:
    """巡回を作って Job で始める（ensure_external_allowed は呼び出し側）。Job は event loop の上でしか作れない。"""
    cid = uuid.uuid4().hex
    await _to(queue().create, cid, root, owner=owner, max_pages=max_pages, max_depth=max_depth, interval=interval,
               use_sitemap=use_sitemap)
    return {"crawl_id": cid, "job_id": launch(cid, owner)}


def launch(cid: str, owner: int | None) -> str:
    params = {"crawl_id": cid}
    job = jobs.create(KIND, _title(params), _factory(params), owner_user_id=owner, resume=params)
    return job.id
