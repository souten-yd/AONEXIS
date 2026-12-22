"""Web 収集 W3（サイトの巡回: キュー・sitemap・RSS・robots・間隔・停止と再開・上限）。

目的:
- 同じ origin の外・認証情報・許されないポート・フラグメントを候補に入れないこと。sitemap/RSS/Atom は DTD・ENTITY を拒むこと。
- キュー（重複・深さ・件数の上限・取り消し）が SQLite に残り、再起動（別のインスタンス）・電源断（running のまま）の後に続きから進むこと。
- robots.txt の禁止・Crawl-delay・間隔（ドメインごと）を守ること。429/Retry-After・CAPTCHA は回避せず止め、再開の時刻を残すこと。
- 上限（ページ数・深さ・要求数・容量・時間）を、再開をまたいで守ること。
- 通信は egress（関所）だけ。秘密の会話では robots.txt の取得の前にも止まること。

根拠: docs/PLAN-web-collector.md §5・§7（W3）、2026-12-02 利用者「Web 収集 W3（巡回: キュー・sitemap・RSS・停止と再開）」。
外のサイトへは出ない（手元の模擬の HTTP サーバーと httpx.MockTransport。名前の解決は差し替え）。
"""
from __future__ import annotations

import asyncio
import http.server
import threading

import httpx
import pytest

from app.web_collector import crawl, crawl_http, crawl_run, egress

SITE = "site.test"


def test_crawl_discovery_stays_same_origin_and_rejects_dtd():
    root = "https://example.test/start"
    assert crawl.scoped_url(root, root, "/a?q=1#section") == "https://example.test/a?q=1"
    for bad in ("//evil.test/a", "http://example.test/a", "https://example.test:8443/a",
                "https://user@example.test/a", "javascript:alert(1)", "/\\evil.test", "/a\nb"):
        assert crawl.scoped_url(root, root, bad) is None
    assert crawl.scoped_url(root, root, "https://example.test:8443/a", frozenset({8443})) is None   # origin（ポート）が違う
    xml = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>https://example.test/a?q=1</loc></url><url><loc>https://evil.test/a</loc></url></urlset>'
    assert crawl.discover_xml(root, root, xml) == [("https://example.test/a?q=1", "page")]
    for bad_xml in ('<!DOCTYPE x [<!ENTITY e "a">]><urlset/>', "<urlset", "<html/>"):
        with pytest.raises(ValueError):
            crawl.discover_xml(root, root, bad_xml)
    assert crawl.discover_xml(root, root, '<rss><channel><item><link>/a</link></item></channel></rss>') == [("https://example.test/a", "page")]
    assert crawl.discover_xml(root, root, '<feed xmlns="http://www.w3.org/2005/Atom"><entry><link href="/b"/></entry></feed>') == [("https://example.test/b", "page")]
    index = '<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><sitemap><loc>https://example.test/s2.xml</loc></sitemap></sitemapindex>'
    assert crawl.discover_xml(root, root, index) == [("https://example.test/s2.xml", "map")]


def test_queue_persists_dedups_limits_depth_and_recovers_after_crash(tmp_path):
    path = tmp_path / "crawl.sqlite3"
    q = crawl.CrawlQueue(path)
    q.create("j", "https://example.test/start", max_pages=10, max_depth=1)
    item = q.claim("j")
    assert item["depth"] == 0
    assert q.enqueue("j", item["id"], [("/a", "page"), ("/a#x", "page"), ("//evil.test/a", "page")]) == 1   # 重複・外は入らない
    q.finish("j", item["id"], "success")
    child = q.claim("j")
    assert child["depth"] == 1
    assert q.enqueue("j", child["id"], [("/deeper", "page")]) == 0                      # max_depth=1 を超える
    # 電源断: running のまま別のインスタンス（再起動の後）から開く → recover で待ちへ戻り、続きから取れる
    q2 = crawl.CrawlQueue(path)
    assert q2.counts("j") == {"success": 1, "running": 1}
    assert q2.recover("j") == 1
    assert q2.claim("j")["url"] == "https://example.test/a"
    # 件数の上限（根 1 + 9）
    q2.create("k", "https://example.test/start", max_pages=10)
    kroot = q2.claim("k")
    assert q2.enqueue("k", kroot["id"], [(f"/p{i}", "page") for i in range(300)]) == 9
    assert sum(q2.counts("k").values()) == 10
    # sitemap の子は同じ深さ（地図は「たどる段」に数えない）
    q2.create("m", "https://example.test/start", max_depth=1)
    root = q2.claim("m")
    assert q2.seed("m", [("/sitemap.xml", "map")]) == 1 and q2.seed("m", [("/other.xml", "map")]) == 0
    q2.finish("m", root["id"], "success")
    smap = q2.claim("m")
    assert smap["kind"] == "map" and smap["depth"] == 0
    assert q2.enqueue("m", smap["id"], [("/x", "page")]) == 1 and q2.claim("m")["depth"] == 0   # 地図の子の深さは地図と同じ
    # 取り消し: 待ちは cancelled、走っていた行は終わると cancelled
    q2.state("k", "cancel")
    assert q2.claim("k") is None
    q2.finish("k", kroot["id"], "success")
    assert set(q2.counts("k")) == {"cancelled"}
    with pytest.raises(ValueError):
        q2.state("k", "resume")
    with pytest.raises(ValueError):
        q2.create("bad", "https://user@example.test/")


def test_pause_blocked_until_refuses_resume(tmp_path):
    import time

    q = crawl.CrawlQueue(tmp_path / "c.sqlite3")
    q.create("j", "https://example.test/")
    q.state("j", "pause", note="429", blocked_until=time.time() + 600)
    with pytest.raises(ValueError):
        q.state("j", "resume")
    q.state("j", "pause", note="", blocked_until=time.time() - 1)
    q.state("j", "resume")
    assert q.get("j")["state"] == "active"


def test_crawl_delay_and_builtin_robots():
    text = "User-agent: *\nCrawl-delay: 7\nDisallow: /deny\n\nUser-agent: ControlDeck-WebCollector\nCrawl-delay: 3\n"
    assert crawl_http.crawl_delay(text) == 3.0
    assert crawl_http.crawl_delay("User-agent: *\nCrawl-delay: 7\n") == 7.0
    assert crawl_http.crawl_delay("User-agent: other\nCrawl-delay: 9\n") == 0.0
    assert crawl_http.retry_after_seconds("120") == 120.0
    assert crawl_http.retry_after_seconds("garbage") == 3600.0
    assert crawl_http.retry_after_seconds("99999999") == 86400.0


def test_transport_checks_robots_every_redirect_and_stops_on_429(monkeypatch):
    requests = []

    async def handler(req):
        requests.append(str(req.url))
        path = req.url.path
        if path == "/robots.txt":
            return httpx.Response(200, content=b"User-agent: *\nDisallow: /deny")
        if path == "/redirect":
            return httpx.Response(302, headers={"Location": "/deny"})
        if path == "/outside":
            return httpx.Response(302, headers={"Location": "https://other.test/a"})
        if path == "/rate":
            return httpx.Response(429, headers={"Retry-After": "120"})
        return httpx.Response(200, content=b"ok")

    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(
        transport=httpx.MockTransport(handler), follow_redirects=False))

    async def run():
        sleeps = []
        real = asyncio.sleep

        async def fake(s, *a):
            sleeps.append(s)
            await real(0)

        monkeypatch.setattr(crawl_http, "_sleep", fake)
        t = crawl_http.CrawlTransport("https://site.test/", parser=crawl_http.builtin_parser, interval=2)
        for path, status in (("/redirect", "robots_denied"), ("/outside", "security_rejected"), ("/rate", "blocked"), ("/ok", "blocked")):
            with pytest.raises(crawl_http.StopCrawl) as exc:
                await t.get(path)
            assert exc.value.status == status
        assert t.stopped and t.retry_after == 120.0
        assert requests == ["https://site.test/robots.txt", "https://site.test/redirect",
                            "https://site.test/outside", "https://site.test/rate"]
        assert all(s >= 0 for s in sleeps)

    asyncio.run(run())


def test_transport_never_connects_in_confidential_scope(monkeypatch):
    from app.security.offline import ExternalResearchBlocked, confidential_scope

    monkeypatch.setattr(egress, "guarded_client", lambda **kw: pytest.fail("unexpected network"))

    async def run():
        with confidential_scope():
            with pytest.raises(ExternalResearchBlocked):
                await crawl_http.CrawlTransport("https://site.test/").get("/")

    asyncio.run(run())


# ---- 手元の模擬サイト（127.0.0.1。名前は差し替え）で、実行まで通す ----

class _Site(http.server.BaseHTTPRequestHandler):
    routes: dict = {}
    hits: list = []

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        status, headers, body = self.routes.get(self.path, (404, {}, b"not found"))
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def _html(title: str, body: str, *links: str) -> tuple:
    anchors = "".join(f'<a href="{href}">リンク</a>' for href in links)
    page = f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1><p>{body}</p>{anchors}</article></body></html>"
    return 200, {"Content-Type": "text/html; charset=utf-8"}, page.encode()


@pytest.fixture()
def site(tmp_path, monkeypatch):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    _Site.hits = []
    xml = {"Content-Type": "application/xml"}
    _Site.routes = {
        "/robots.txt": (200, {}, b"User-agent: *\nDisallow: /private\nCrawl-delay: 1\nSitemap: http://site.test:%d/sitemap.xml\n" % port),
        "/": _html("入口", "ゲート駆動の損失を減らす入口のページです。" * 3, "/a", "/b", "/private/x", "http://other.test/out", "/feed.xml"),
        "/a": _html("ページ A", "窒化ガリウムの素子の話。" * 3, "/c", "/"),
        "/b": _html("ページ B", "ゲート抵抗を小さくする話。" * 3),
        "/c": _html("ページ C（深さ 2）", "深い所のページ。" * 3, "/d"),
        "/d": _html("ページ D（深さ 3）", "さらに深いページ。" * 3),
        "/private/x": _html("非公開", "取ってはいけない。" * 3),
        "/from-sitemap": _html("sitemap だけにあるページ", "sitemap から見つけたページ。" * 3),
        "/in-feed": _html("RSS だけにあるページ", "RSS から見つけたページ。" * 3),
        "/sitemap.xml": (200, xml, ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>http://site.test:%d/from-sitemap</loc></url>'
                                    '<url><loc>http://evil.test/x</loc></url></urlset>' % port).encode()),
        "/feed.xml": (200, {"Content-Type": "application/rss+xml"}, b'<rss><channel><item><link>/in-feed</link></item></channel></rss>'),
    }
    monkeypatch.setattr(crawl_run, "policy", egress.Policy(
        ports=frozenset({port}), resolver_override={SITE: ["127.0.0.1"]}, allow_networks=("127.0.0.1/32",)))
    monkeypatch.setattr(crawl_run, "_queue", None)
    monkeypatch.setattr(crawl_run, "db_path", lambda: tmp_path / "crawl.sqlite3")
    sleeps: list[float] = []
    real = asyncio.sleep

    async def fake(s, *a):
        sleeps.append(s)
        await real(0)

    monkeypatch.setattr(crawl_http, "_sleep", fake)
    yield f"http://{SITE}:{port}/", sleeps
    httpd.shutdown()


def _start(root, **kw):
    q = crawl_run.queue()
    q.create("c1", root, **kw)
    return q


def test_crawl_runs_sitemap_rss_robots_depth_and_interval(site):
    root, sleeps = site
    q = _start(root, max_depth=2, max_pages=50, interval=5)
    result = asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert result["state"] == "finished"
    pages = {p["url"].split(":", 2)[-1].split("/", 1)[-1] for p in q.pages("c1")}
    assert pages == {"", "a", "b", "c", "from-sitemap", "in-feed"}          # 深さ 3 の d・robots 禁止の private・外のサイトは無い
    assert "/private/x" not in _Site.hits and "/d" not in _Site.hits
    row = q.get("c1")
    assert row["requests"] == len(_Site.hits) and row["bytes"] > 0
    assert [s for s in sleeps if s][:3] and min(s for s in sleeps if s) > 0
    assert max(sleeps) <= 5.0                                                  # 間隔は interval（robots の Crawl-delay=1 より長い方）
    assert q.counts("c1").get("robots_denied") == 1
    saved = q.pages("c1", text=True)
    assert all(p["markdown"] and len(p["sha256"]) == 64 for p in saved)


def test_crawl_respects_max_pages(site):
    root, _ = site
    q = _start(root, max_depth=3, max_pages=3, interval=1)
    asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert sum(q.counts("c1").values()) == 3 and len(q.pages("c1")) <= 3


def test_crawl_stop_via_job_flag_keeps_state_and_resume_continues(site, monkeypatch):
    monkeypatch.setattr(crawl_run.jobs, "is_shutting_down", lambda: False)
    """停止（Job の停止・再起動）は途中のまま残し、再開は取得済みを取り直さずに続きから進む。"""
    root, _ = site
    q = _start(root, max_depth=2, interval=1)

    class FakeJob:
        id = "j1"
        pause_requested = True       # 利用者の「停止」

        def set_progress(self, *a, **k):
            pass

        def log(self, m, **k):
            pass

    real = asyncio.sleep
    n = 0

    async def boom(s, *a):
        nonlocal n
        n += 1
        if n == 4:
            raise asyncio.CancelledError
        await real(0)

    async def fast(s, *a):
        await real(0)

    monkeypatch.setattr(crawl_http, "_sleep", boom)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(crawl_run.run_crawl(FakeJob(), "c1"))
    mid = q.get("c1")
    assert mid["state"] == "active" and mid["job_id"] == "j1" and mid["requests"] >= 2
    assert q.counts("c1").get("queued", 0) + q.counts("c1").get("running", 0) >= 1
    fetched = list(_Site.hits)
    monkeypatch.setattr(crawl_http, "_sleep", fast)
    result = asyncio.run(crawl_run.run_crawl(FakeJob(), "c1"))
    assert result["state"] == "finished"
    # 取得済みのページは取り直さない（取り直すのは、止まったとき走っていた 1 件だけ）
    again = [u for u in set(fetched) if u != "/robots.txt" and _Site.hits.count(u) > 1]
    assert len(again) <= 1
    assert q.get("c1")["requests"] > mid["requests"] and len(q.pages("c1")) >= 5


def test_crawl_cancel_via_job_marks_queue_cancelled(site, monkeypatch):
    monkeypatch.setattr(crawl_run.jobs, "is_shutting_down", lambda: False)      # 別の試験が残したサーバー停止の印で「停止」扱いにならないように（全体の実行で揺れた）
    root, _ = site
    q = _start(root, interval=1)

    class FakeJob:
        id = "j2"
        pause_requested = False      # 取り消し（停止ではない）

        def set_progress(self, *a, **k):
            pass

        def log(self, m, **k):
            pass

    async def run():
        n = 0
        real = asyncio.sleep

        async def boom(s, *a):
            nonlocal n
            n += 1
            if n == 3:
                raise asyncio.CancelledError
            await real(0)
        monkeypatch.setattr(crawl_http, "_sleep", boom)
        with pytest.raises(asyncio.CancelledError):
            await crawl_run.run_crawl(FakeJob(), "c1")

    asyncio.run(run())
    assert q.get("c1")["state"] == "cancelled" and "running" not in q.counts("c1") and "queued" not in q.counts("c1")


def test_crawl_pauses_on_429_and_records_retry_time(site):
    root, _ = site
    _Site.routes["/a"] = (429, {"Retry-After": "300"}, b"slow down")
    q = _start(root, max_depth=2, interval=1)
    result = asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert result["state"] == "paused" and "止められ" in result["note"]
    row = q.get("c1")
    assert row["blocked_until"] > 0
    with pytest.raises(ValueError):
        q.state("c1", "resume")                       # 待つ時刻の前は再開できない


def test_crawl_stops_after_repeated_403(site):
    root, _ = site
    for path in ("/a", "/b", "/sitemap.xml", "/from-sitemap", "/feed.xml"):
        _Site.routes[path] = (403, {}, b"no")
    q = _start(root, interval=1)
    result = asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert result["state"] == "paused" and "断られ" in result["note"]


def test_crawl_budget_limits_persist_across_resume(site, monkeypatch):
    root, _ = site
    monkeypatch.setattr(crawl_http, "MAX_REQUESTS", 3)
    q = _start(root, interval=1)
    result = asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert result["state"] == "finished" and "上限" in result["note"]
    assert q.get("c1")["requests"] == 3 and q.counts("c1").get("queued", 0) >= 1      # 取らなかった分は待ちのまま
    # 再開しても、使った要求数は引き継がれる（さらに 3 回までにならない）
    q.state("c1", "resume")
    asyncio.run(crawl_run.run_crawl(None, "c1"))
    assert q.get("c1")["requests"] == 3


def test_crawl_runner_is_single_per_crawl(site):
    root, _ = site
    _start(root)
    crawl_run._active.add("c1")
    try:
        with pytest.raises(ValueError):
            asyncio.run(crawl_run.run_crawl(None, "c1"))
    finally:
        crawl_run._active.discard("c1")


def test_crawl_api_start_list_pages_cancel(admin_client, site, monkeypatch):
    """API は認証・権限つき。始める入口は同一 origin の http(s) だけ。Job は作らず（実行は上の試験）に入口の検査だけを見る。"""
    from tests.conftest import CSRF_HEADERS

    monkeypatch.setattr(crawl_run, "launch", lambda cid, owner: "job-x")
    root, _ = site
    r = admin_client.post("/api/v1/web-collector/crawls", json={"url": root, "max_pages": 5, "max_depth": 1}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    cid = r.json()["crawl_id"]
    bad = admin_client.post("/api/v1/web-collector/crawls", json={"url": "https://user:pw@example.test/"}, headers=CSRF_HEADERS)
    assert bad.status_code == 422
    assert admin_client.post("/api/v1/web-collector/crawls", json={"url": "ftp://example.test/x"}, headers=CSRF_HEADERS).status_code == 422
    listed = admin_client.get("/api/v1/web-collector/crawls").json()
    assert [c["id"] for c in listed if c["id"] == cid] and listed[0]["limits"]["max_pages"] in (5, 50)
    assert admin_client.get(f"/api/v1/web-collector/crawls/{cid}").json()["state"] == "active"
    assert admin_client.get(f"/api/v1/web-collector/crawls/{cid}/pages").json() == []
    assert admin_client.get("/api/v1/web-collector/crawls/nope").status_code == 404
    assert admin_client.post(f"/api/v1/web-collector/crawls/{cid}/cancel", headers=CSRF_HEADERS).status_code == 200
    assert admin_client.get(f"/api/v1/web-collector/crawls/{cid}").json()["state"] == "cancelled"
    assert admin_client.post(f"/api/v1/web-collector/crawls/{cid}/resume", headers=CSRF_HEADERS).status_code == 409


def test_crawl_api_really_creates_the_job(admin_client, site, monkeypatch):
    """目的: 「巡回を始める」「再開」で Job が本当に作られること。
    根拠: 2026-12-22 実機で、Job を別の thread から作っていて必ず 500 になっていた（上の試験は launch を差し替えていて気づけなかった）。"""
    from tests.conftest import CSRF_HEADERS

    ran = []

    def factory(params):
        async def run(job):
            ran.append(params["crawl_id"])
            return {}
        return run

    monkeypatch.setattr(crawl_run, "_factory", factory)
    root, _ = site
    r = admin_client.post("/api/v1/web-collector/crawls", json={"url": root, "max_pages": 1, "max_depth": 0}, headers=CSRF_HEADERS)
    assert r.status_code == 201 and r.json()["job_id"], r.text
    cid = r.json()["crawl_id"]
    assert admin_client.post(f"/api/v1/web-collector/crawls/{cid}/resume", headers=CSRF_HEADERS).status_code in (200, 201), "再開"
    assert ran and set(ran) == {cid}
    admin_client.post(f"/api/v1/web-collector/crawls/{cid}/cancel", headers=CSRF_HEADERS)
