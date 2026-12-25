"""サイトの巡回の実行（Job 基盤・停止と再開・くり返し）と、集めたページを Knowledge へ入れるまで。

キュー・上限は crawl、間隔・断りの判定は crawl_http と robots が持ち、ここは Job（停止・再開・取り消し・再起動後の自動再開）へ結び付ける。
状態はすべて SQLite（crawl.CrawlQueue）にあり、Job の再開の記録（resume）には crawl_id だけを入れる。
停止＝Job の停止（途中の行は再開のとき recover で待ちへ戻る）、取り消し＝キューを cancelled にして終える。
1 巡回に動く runner は 1 つだけ（_active）。

集めた本文は crawl_pages、PDF は web_collector/files/<巡回>/ に置く。Knowledge へは、利用者が選んだとき（import）か、
入れ先を決めた巡回が終わったときに、いつもの取り込みの入口（rag.add_document・register.ingest_file → intake）で入れる。
くり返しの時刻の見回り（tick）は、保守の周期（maintenance）が呼ぶ。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import shutil
import time
import uuid
import zlib
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import unquote, urlsplit

from app.jobs import service as jobs
from app.web_collector import crawl, crawl_http, egress, fetch, js_detect, robots, site_policy

logger = logging.getLogger("control_deck.web_collector.crawl")

KIND = "web.crawl"
IMPORT_KIND = "web.crawl_import"
MAX_PAGE_CHARS = 200_000
RENDER_S = 45          # ブラウザで読む 1 ページの締め切り（起動・描画・本文の取り出し）
BLOCKED_STREAK = 3     # 401/403 が続けて返ったら（アクセスを断られている）巡回を止める
ROOT_NOTES = {
    "robots_denied": "入口のページは、サイトが機械での取得を断っています", "blocked": "入口のページを断られました（ログインが要る・許可されていない）",
    "login_required": "入口のページはログインが要ります", "timeout": "入口のページが時間内に返りませんでした", "http_error": "入口のページを取れませんでした",
    "unsupported": "入口は、読める種類のページではありません", "noindex": "入口のページは、登録を断る印（noindex）が付いています",
    "needs_js": "入口のページは JavaScript が要ります（機能「Web 収集のブラウザ」を入れると読めます）", "security_rejected": "入口の URL は安全の検査で止めました",
    "too_large": "入口のページが大きすぎます", "empty": "入口のページに本文がありませんでした",
}
_FEED_LINK = re.compile(r"""<link[^>]+rel=["']alternate["'][^>]*>""", re.I)
_PASSWORD = re.compile(r"""<input\b[^<>]{0,300}\btype\s*=\s*["']?password""", re.I)
_PLAIN_LABEL = re.compile(r"^\W*(?:pdf|download|ダウンロード|こちら|here|詳細|link|リンク|\d+|[\d.,]+\s*[km]b)?\W*$", re.I)
_active: set[str] = set()
_queue: crawl.CrawlQueue | None = None
# 試験・実機の確認が差し替える（本番は既定のまま）
policy: egress.Policy | None = None


def db_path() -> Path:
    return site_policy.db_path()


def files_dir(cid: str) -> Path:
    if not re.fullmatch(r"[0-9a-z]{1,64}", cid):
        raise ValueError("invalid crawl id")
    return db_path().parent / "files" / cid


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


def _unzipped(body: bytes) -> bytes:
    """圧縮した sitemap（.xml.gz）を、上限までほどく。"""
    if not body.startswith(b"\x1f\x8b"):
        return body
    try:
        return zlib.decompressobj(31).decompress(body, crawl.MAX_XML_CHARS + 1)
    except zlib.error:
        return b""


async def _to(fn: Callable[..., Any], *args: Any, **kw: Any) -> Any:
    return await asyncio.to_thread(lambda: fn(*args, **kw))


def _store_file(cid: str, sha: str, body: bytes) -> None:
    root = files_dir(cid)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = root / f"{sha}.pdf"
    if not target.exists():
        part = target.with_suffix(".part")
        part.write_bytes(body)
        part.chmod(0o600)
        part.replace(target)


def _file_title(url: str, label: str) -> str:
    """PDF の題: リンクの文字（「PDF」「ダウンロード」などだけなら使わない）→ ファイル名。"""
    return label if len(label) >= 4 and not _PLAIN_LABEL.match(label) else unquote(urlsplit(url).path.rsplit("/", 1)[-1])


async def _handle(q: crawl.CrawlQueue, cid: str, scope: str, item: dict, t: crawl_http.CrawlTransport) -> tuple[str, int]:
    """1 行を取得して処理する。戻り値は (終端の状態, HTTP 状態)。取得の停止は StopCrawl のまま上へ。"""
    old = await _to(q.page, cid, item["url"]) if item["kind"] == "page" else None
    response = await t.get(item["url"], etag=(old or {}).get("etag", ""), last_modified=(old or {}).get("last_modified", ""))
    url = response.url
    if response.status == 304 and old:             # 変わっていない。リンクの先は前の回で分かっている（begin_run が待ちへ入れてある）
        await _to(q.touch_page, cid, url, "same")
        return "success", 304
    if response.status != 200:
        if old and response.status in (404, 410):
            await _to(q.touch_page, cid, item["url"], "gone")
        return "http_error", response.status
    if url != item["url"]:                         # 転送された。転送先が範囲の外・もう候補にあるなら、ここでは持たない
        if item["kind"] == "page" and item["depth"] and not crawl.in_scope(t.root, url, scope):
            return "out_of_scope", 200
        if not await _to(q.rename, cid, item["id"], url):
            return "duplicate", 200
    ctype, body = response.content_type.casefold(), response.body
    page = {"http_status": 200, "depth": item["depth"], "bytes_": len(body), "etag": response.etag, "last_modified": response.last_modified}
    marks = set() if t.forced else robots.page_marks(response.marks)
    if body.startswith(b"%PDF"):
        if "noindex" in marks:
            return "noindex", 200
        sha = hashlib.sha256(body).hexdigest()
        await _to(_store_file, cid, sha, body)
        saved = await _to(q.save_page, cid, url, title=_file_title(url, item["label"]), markdown="", sha256=sha, kind="pdf", **page)
        if saved == "changed" and old and old["sha256"] != sha:
            await _to((files_dir(cid) / f"{old['sha256']}.pdf").unlink, missing_ok=True)
        return ("duplicate" if saved == "duplicate" else "success"), 200
    if item["kind"] == "map" or _looks_xml(ctype, body):
        try:
            text = fetch._decode(await _to(_unzipped, body), response.content_type)
            found = await _to(crawl.discover_xml, t.root, url, text, t.ports, scope)
        except ValueError:
            return "unsupported", 200
        await _to(q.enqueue, cid, item["id"], found)
        return "success", 200
    html = "html" in ctype or (not ctype and b"<html" in body[:2000].lower())
    if not html and not ctype.startswith("text/"):
        return "unsupported", 200
    text = fetch._decode(body, response.content_type)
    if html:
        if not t.forced:
            marks = robots.page_marks(response.marks, text)
        got = await _read_html(t, url, text)
        if got["status"] != "success":
            return got["status"], 200
        if "nofollow" not in marks:
            await _to(q.enqueue, cid, item["id"],
                      [*crawl.discover_links(t.root, url, got["links"], t.ports, scope), *_feeds(text)])
        title, markdown = got["title"], got["markdown"].strip()
    else:
        title, markdown = _file_title(url, item["label"]), text.strip()
    if "noindex" in marks:                         # リンクはたどってよいが、このページは残さない
        return "noindex", 200
    if not markdown:
        return "empty", 200
    markdown = markdown[:MAX_PAGE_CHARS]
    saved = await _to(q.save_page, cid, url, title=title or item["label"], markdown=markdown,
                      sha256=hashlib.sha256(markdown.encode()).hexdigest(), **page)
    return ("duplicate" if saved == "duplicate" else "success"), 200


async def _read_html(t: crawl_http.CrawlTransport, url: str, html: str) -> dict:
    """HTML の本文とリンク。JavaScript が要るページは、初期の JSON → 機能「Web 収集のブラウザ」（入っているときだけ）の順で読む。
    読めなければ status（needs_js・login_required・blocked など）を返す。"""
    from app.web_collector import browser, extract

    got = await extract.extract(html, url, "article")
    page = fetch._page(url, "success", http_status=200, title=got.get("title") or "", markdown=(got.get("markdown") or "")[:MAX_PAGE_CHARS],
                       links=got.get("links", []), metadata=got.get("metadata", {}))
    short = len(page["markdown"].strip()) < js_detect.SHORT_CHARS
    if short and _PASSWORD.search(html[:500_000]):
        return {**page, "status": "login_required"}
    if not short:
        return page
    verdict = await asyncio.to_thread(js_detect.assess, html, page["markdown"])
    if verdict.needs_js and not verdict.json_text:
        if not await asyncio.to_thread(browser.is_enabled):
            return {**page, "status": "needs_js"} if len(page["markdown"].strip()) < js_detect.EMPTY_CHARS else page
        await t.pause()                            # ブラウザもサイトへの 1 回の訪問として、間隔と回数に数える
    try:
        async with asyncio.timeout(RENDER_S) as clock:
            return await fetch._maybe_render(page, html, "article", t.policy, MAX_PAGE_CHARS, clock)
    except TimeoutError:
        return page if len(page["markdown"].strip()) >= js_detect.EMPTY_CHARS else {**page, "status": "timeout"}


async def run_crawl(job: jobs.Job | None, cid: str) -> dict:
    """巡回を最後まで（または止まるまで）進める。停止・取り消し・再起動の中断は CancelledError で来る。"""
    if cid in _active:
        raise ValueError("この巡回はすでに動いています")
    _active.add(cid)
    q = queue()
    row = await _to(q.get, cid)
    t = None

    def transport(root: str) -> crawl_http.CrawlTransport:
        used = t or crawl_http.CrawlTransport(root, policy=policy, requests=row["requests"], bytes_=row["bytes"], elapsed=row["elapsed"])
        return crawl_http.CrawlTransport(root, policy=policy, interval=row["interval"], requests=used.requests, bytes_=used.bytes, elapsed=used.elapsed)

    async def close(action: str, note: str, blocked_until: float = 0.0) -> dict:
        await _to(q.set_usage, cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
        await _to(q.state, cid, action, note=note, blocked_until=blocked_until)
        return await _summary(q, cid)

    try:
        await _to(q.recover, cid)                    # 前の worker が途中だった行（電源断・停止）を待ちへ戻す
        if job is not None:
            await _to(q.set_runner, cid, job.id)
        t = transport(row["root"])
        blocked, moves, note = 0, 0, ""
        seeded = bool(row["seeded"]) or not row["use_sitemap"]
        while True:
            item = await _to(q.claim, cid)
            if item is None:
                if seeded or t.sitemaps is None:
                    break
                seeded = True                       # リンクをたどり終えて、まだ余りがあるときだけ sitemap で補う
                maps = [("/sitemap.xml", "map"), *((u, "map") for u in t.sitemaps[:5])]
                if not await _to(q.seed, cid, maps):
                    break
                continue
            is_root = item["depth"] == 0 and item["kind"] == "page" and item["url"] == t.root
            try:
                status, http_status = await _handle(q, cid, row["scope"], item, t)
            except crawl_http.Moved as moved:
                if is_root and moved.same and moves < 3:     # 入口が https・www へ移っている: そこから取り直す
                    moves += 1
                    await _to(q.move_root, cid, item["id"], moved.url)
                    t = transport(moved.url)
                    continue
                status, http_status = moved.status, 0
                if is_root:
                    note = f"入口が別のサイト（{urlsplit(moved.url).hostname}）へ移っています。移った先の URL で巡回してください"
            except crawl_http.StopCrawl as stop:
                status, http_status = stop.status, 0
                if status == "budget_exhausted":
                    await _to(q.requeue, cid, item["id"])
                    return await close("finish", "上限（時間・要求数・容量）に達したので止めました")
                if t.stopped:                           # 429/503/Retry-After・ロボット確認: 回避せず止める。待つ時間を記録する
                    await _to(q.finish, cid, item["id"], status if status in crawl.TERMINAL else "blocked")
                    why = "サイトに止められました（ロボット確認が出ました）" if status == "captcha" else "サイトに止められました（時間をおくよう求められています）"
                    return await close("pause", why, time.time() + t.retry_after)
            except Exception as exc:                    # noqa: BLE001 - 1 ページの失敗で巡回全体を落とさない
                status, http_status = "http_error", 0
                logger.warning("巡回のページの処理に失敗しました: %s", type(exc).__name__, exc_info=True)
                if job is not None:
                    job.log(f"取得に失敗: {urlsplit(item['url']).path[:80]} {type(exc).__name__}")
            status = status if status in crawl.TERMINAL else "http_error"
            if status != "robots_denied":           # 取りに行っていないので、断られ続けているかの数には入れない
                blocked = blocked + 1 if status == "blocked" else 0
            if is_root and status not in ("success", "duplicate"):
                note = note or ROOT_NOTES.get(status, "")
            await _to(q.finish, cid, item["id"], status, http_status=http_status)
            await _to(q.set_usage, cid, requests=t.requests, bytes_=t.bytes, elapsed=t.elapsed)
            if job is not None:
                counts = await _to(q.counts, cid)
                done = sum(n for s, n in counts.items() if s not in ("queued", "running"))
                job.set_progress(f"{done} / {sum(counts.values())} 件", done, sum(counts.values()))
            if blocked >= BLOCKED_STREAK:
                return await close("pause", "アクセスを断られ続けたので止めました（401/403）")
        if (await _to(q.get, cid))["state"] == "active":
            return await close("finish", note)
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


# ---- Knowledge へ入れる ----

async def import_pages(job: jobs.Job | None, cid: str, collection: str, urls: list[str] | None = None) -> dict:
    """集めたページを Knowledge へ入れる。同じ URL は置き換える。1 件の失敗で全体を止めず、理由を記録に残す。"""
    from app.knowledge import store
    from app.knowledge.reader import register
    from app.workflows import rag

    q = queue()
    rows = await _to(q.to_import, cid, collection, urls)
    ref = await asyncio.to_thread(store.require_collection, collection)
    done, failed = 0, 0
    for i, row in enumerate(rows):
        if job is not None:
            job.set_progress(f"Knowledge に入れています（{i + 1} / {len(rows)}）", i, len(rows))
        ext_id = f"web:{row['url']}"
        try:
            if row["kind"] == "pdf":
                out = await register.ingest_file(collection, files_dir(cid) / f"{row['sha256']}.pdf", title=row["title"], source=row["url"], url=row["url"], ext_id=ext_id,
                                                 describe_figures=False)   # 一度に何十件も入り得る。図の説明（手元の画像モデル）は作り直しの計画が後から拾う
            else:
                page = await _to(q.page, cid, row["url"])
                out = await rag.add_document(collection, page["markdown"], row["url"], title=row["title"], url=row["url"], ext_id=ext_id,
                                             strategy="markdown")
        except (rag.RagError, store.KnowledgeError, OSError, ValueError, RuntimeError) as exc:
            failed += 1
            if job is not None:
                job.log(f"入れられませんでした: {row['title'][:60] or row['url'][:80]} — {exc}"[:300])
            continue
        await _to(q.mark_imported, cid, row["url"], sha256=row["sha256"], collection=collection, ref=f"{ref.shard}:{out['doc_id']}")
        done += 1
    if job is not None:
        job.set_progress(f"{done} 件を入れました" + (f"（{failed} 件は入りませんでした）" if failed else ""), len(rows), len(rows))
    return {"crawl_id": cid, "collection": collection, "imported": done, "failed": failed}


def launch_import(cid: str, collection: str, urls: list[str] | None, owner: int | None) -> str:
    params = {"crawl_id": cid, "collection": collection, **({"urls": urls} if urls is not None else {})}
    return jobs.create(IMPORT_KIND, _title(params), _import_factory(params), owner_user_id=owner, resume=params).id


def _import_factory(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    cid, collection, urls = _crawl_id(params), str(params.get("collection") or ""), params.get("urls")

    async def run(job: jobs.Job) -> dict:
        return await import_pages(job, cid, collection, urls)

    return run


# ---- Job への結び付け ----

def _crawl_id(params: dict[str, Any]) -> str:
    cid = str(params.get("crawl_id") or "")
    if not re.fullmatch(r"[0-9a-f]{32}", cid):
        raise ValueError("crawl_id がありません")
    return cid


def _factory(params: dict[str, Any]) -> Callable[[jobs.Job], Awaitable[Any]]:
    cid = _crawl_id(params)

    async def run(job: jobs.Job) -> dict:
        job.set_progress("巡回しています", 0, 1)
        result = await run_crawl(job, cid)
        row = await _to(queue().get, cid)
        if row["collection"] and result["state"] in ("finished", "paused"):      # 入れ先が決まっている巡回は、終わりに自動で入れる
            result["import"] = await import_pages(job, cid, row["collection"])
        return result

    return run


def _title(params: dict[str, Any]) -> str:
    try:
        root = queue().get(str(params.get("crawl_id")))["root"]
    except (ValueError, OSError):
        root = ""
    return f"Web 巡回 {urlsplit(root).netloc}"


jobs.register_resumable(KIND, _factory, title=_title)
jobs.register_resumable(IMPORT_KIND, _import_factory, title=_title)


async def start(root: str, *, owner: int | None, **options) -> dict:
    """巡回を作って Job で始める（ensure_external_allowed と断りの確認は呼び出し側）。Job は event loop の上でしか作れない。"""
    cid = uuid.uuid4().hex
    await _to(queue().create, cid, root, owner=owner, **options)
    return {"crawl_id": cid, "job_id": launch(cid, owner)}


def launch(cid: str, owner: int | None) -> str:
    params = {"crawl_id": cid}
    job = jobs.create(KIND, _title(params), _factory(params), owner_user_id=owner, resume=params)
    return job.id


async def rerun(cid: str, owner: int | None) -> str:
    """同じ巡回をもう 1 回（前の回から変わった所だけが新しくなる）。"""
    if cid in _active:
        raise ValueError("巡回は動いています")
    await _to(queue().begin_run, cid)
    return launch(cid, owner)


async def delete(cid: str) -> None:
    """巡回の記録と、集めた本文・PDF を消す（Knowledge に入れた資料は残る）。"""
    if cid in _active:
        raise ValueError("巡回は動いています。先に止めてください")
    await _to(queue().delete, cid)
    await _to(shutil.rmtree, files_dir(cid), ignore_errors=True)


async def tick(now: float | None = None) -> int:
    """くり返しの時刻が来た巡回を始める。戻り値は始めた数。"""
    if not await _to(db_path().is_file):
        return 0
    started = 0
    for row in await _to(queue().due, now or time.time()):
        if row["id"] in _active:
            continue
        try:
            await rerun(row["id"], row["owner"])
            started += 1
        except ValueError as exc:
            logger.info("くり返しの巡回を始められませんでした: %s", exc)
    return started
