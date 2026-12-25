"""サイトの巡回: 断っているサイトの扱い・範囲・PDF・くり返し・Knowledge へ入れるまで。

目的:
- 機械での取得を断っているサイト・ページ（robots.txt・noindex）は、既定で 1 ページも残さないこと。サイトごとに許したときだけ、
  10 秒以上の間隔で集めること。許しても、403・ロボット確認・ログインは回避しないこと。
- 「この場所の下だけ」の範囲・画像などの除外・リンクされた PDF・入口の www/https への転送・同じ中身の重複を正しく扱うこと。
- もう一度集めたとき、変わっていないページは 304 で済ませ、新しい・変わった・無くなったを見分けること。くり返しの時刻で始まること。
- 集めた物がいつもの取り込みの入口から Knowledge に入り、同じ URL は置き換わること。
- 設定を変えられるのは設定の権限を持つ人だけで、監査に残り、AI の道具からは触れないこと。

根拠: 2026-12-26 利用者「Webからのデータ取得機能の強化(bot禁止されているページは規定設定が巡回OFFとし、設定を変更できるようにして)」、
docs/PLAN-knowledge-patent-refresh.md §4。
対象: app/web_collector/{crawl,crawl_http,crawl_run,router,site_policy}.py。外へは出ない（手元の模擬サイト）。
"""
from __future__ import annotations

import asyncio
import time

import pytest

from app.web_collector import crawl, crawl_http, crawl_run, robots, site_policy
from tests.conftest import CSRF_HEADERS
from tests.test_web_crawl import _html, _Site, _start, fresh, site  # noqa: F401 - 模擬サイトの仕掛けを借りる

API = "/api/v1/web-collector"
PDF = b"%PDF-1.4 sample"
TEXT = "巡回で集める本文です。十分な長さにするための文を続けます。" * 30


def run(cid: str = "c1") -> dict:
    return asyncio.run(crawl_run.run_crawl(None, cid))


def paths(q, cid="c1") -> dict[str, dict]:
    return {"/" + p["url"].split("/", 3)[3]: p for p in q.pages(cid, text=True)}


def test_refusing_site_collects_nothing_by_default_and_only_after_the_setting(site):  # noqa: F811
    root, sleeps = site
    _Site.routes["/robots.txt"] = (200, {}, b"User-agent: *\nDisallow: /")
    q = _start(root, interval=1)
    assert run()["state"] == "finished"
    assert _Site.hits == ["/robots.txt"] and q.pages("c1") == []            # robots.txt のほかは 1 ページも取りに行かない
    assert "断って" in q.get("c1")["note"] and q.tally("c1")["counts"] == {"robots_denied": 1}

    site_policy.set_mode("site.test", "allow", by="u")
    sleeps.clear()
    q.begin_run("c1")
    run()
    assert {"/", "/a", "/private/x"} <= set(paths(q))
    assert max(sleeps) > robots.FORCED_DELAY_S - 1                          # 許しても、間隔は 10 秒以上

    site_policy.set_mode("site.test", "deny", by="u")
    robots.forget()
    _Site.hits.clear()
    q.begin_run("c1")
    run()
    assert _Site.hits == []                                                 # 「巡回しない」は robots.txt も読まない


@pytest.mark.parametrize("answer, status", [((403, {}, b"no"), "blocked"),
                                            ((200, {"Content-Type": "text/html"}, b"<title>Just a moment...</title><p>Verifying you are human</p>"), "captcha"),
                                            ((200, {"Content-Type": "text/html"}, b"<form><input name=u><input type=password></form>"), "login_required")])
def test_technical_refusals_stop_even_when_the_site_is_allowed(site, answer, status):  # noqa: F811
    root, _ = site
    site_policy.set_mode("site.test", "allow", by="u")
    _Site.routes["/a"] = answer
    q = _start(root, interval=1, use_sitemap=False)
    run()
    assert {"url": f"{root}a", "status": status, "http_status": 200 if status == "login_required" else 0} in q.skipped("c1")
    assert "/a" not in paths(q)
    assert (q.get("c1")["state"] == "paused") is (status == "captcha")


def test_a_recaptcha_script_on_an_ordinary_page_is_not_a_robot_check(site):  # noqa: F811
    """問い合わせ欄の reCAPTCHA の部品があるだけのページで、巡回全体を止めない（前の版は「captcha」の字だけで止めていた）。"""
    root, _ = site
    _Site.routes["/a"] = _html("製品の案内", TEXT + '<script src="https://www.google.com/recaptcha/api.js"></script>')
    q = _start(root, interval=1, use_sitemap=False)
    assert run()["state"] == "finished" and "/a" in paths(q)


def test_noindex_page_is_not_kept_but_its_links_are_followed(site):  # noqa: F811
    root, _ = site
    status, headers, body = _html("目次", TEXT, "/c")
    _Site.routes["/a"] = (status, {**headers, "X-Robots-Tag": "noindex"}, body)
    _Site.routes["/b"] = _html("たどらない", TEXT + '<meta name="robots" content="nofollow">', "/only-from-b")
    _Site.routes["/only-from-b"] = _html("B の先", TEXT)
    q = _start(root, interval=1, use_sitemap=False)
    run()
    assert "/a" not in paths(q) and {"/b", "/c"} <= set(paths(q)) and "/only-from-b" not in _Site.hits
    assert q.tally("c1")["counts"]["noindex"] == 1


@pytest.mark.parametrize("root, inside, outside", [
    ("https://a.test/guide/intro", ["https://a.test/guide/next", "https://a.test/guide/", "https://a.test/files/x.pdf"], ["https://a.test/blog", "https://a.test/guidebook"]),
    ("https://a.test/blog", ["https://a.test/blog", "https://a.test/blog/1"], ["https://a.test/", "https://a.test/blogs"]),
    ("https://a.test/docs/index.html", ["https://a.test/docs/b.html"], ["https://a.test/x.html"]),
    ("https://a.test/", ["https://a.test/any/where"], []),
])
def test_scope_path_is_the_place_and_below(root, inside, outside):
    assert all(crawl.in_scope(root, u, "path") for u in inside) and not any(crawl.in_scope(root, u, "path") for u in outside)
    assert all(crawl.in_scope(root, u, "site") for u in outside)


def test_discovery_drops_assets_and_tracking_queries():
    root = "https://a.test/"
    links = [{"url": u, "text": t} for u, t in (("/p?utm_source=x&id=1", "ページ"), ("/p?id=1", "同じ"), ("/logo.png", ""), ("/a.zip", ""), ("/doc.PDF", "仕様書"))]
    assert crawl.discover_links(root, root, links) == [("https://a.test/p?id=1", "page", "ページ"), ("https://a.test/doc.PDF", "page", "仕様書")]


def test_linked_pdf_is_kept_as_a_file_with_the_link_text_as_title(site):  # noqa: F811
    root, _ = site
    _Site.routes["/docs/start"] = _html("入口", TEXT + '<a href="/files/spec-01.pdf">制御回路の仕様書</a><a href="/files/b.pdf">PDF</a><a href="/x.xlsx">表</a>')
    _Site.routes["/files/spec-01.pdf"] = (200, {"Content-Type": "application/pdf"}, PDF)
    _Site.routes["/files/b.pdf"] = (200, {"Content-Type": "application/octet-stream"}, PDF + b" 2")
    _Site.routes["/x.xlsx"] = (200, {"Content-Type": "application/vnd.ms-excel"}, b"PK")
    q = _start(root + "docs/start", interval=1, scope="path")
    run()
    got = paths(q)
    assert got["/files/spec-01.pdf"]["title"] == "制御回路の仕様書" and got["/files/b.pdf"]["title"] == "b.pdf"
    assert (crawl_run.files_dir("c1") / f"{got['/files/spec-01.pdf']['sha256']}.pdf").read_bytes() == PDF
    assert "/a" not in _Site.hits and q.tally("c1")["files"] == 2            # 場所の外のページは取らない
    assert "/x.xlsx" not in got
    asyncio.run(crawl_run.delete("c1"))
    assert not crawl_run.files_dir("c1").exists()


def test_same_body_under_another_url_and_redirects_are_kept_once(site):  # noqa: F811
    root, _ = site
    _Site.routes["/"] = _html("入口", TEXT, "/a", "/a?print=1", "/old", "/away")
    _Site.routes["/a?print=1"] = _Site.routes["/a"]
    _Site.routes["/old"] = (301, {"Location": "/a"}, b"")
    _Site.routes["/away"] = (302, {"Location": "https://other.test/"}, b"")
    q = _start(root, interval=1, use_sitemap=False, max_depth=1)
    run()
    assert set(paths(q)) == {"/", "/a"}
    assert {s["url"].rsplit("/", 1)[1]: s["status"] for s in q.skipped("c1")} == {"a?print=1": "duplicate", "old": "duplicate", "away": "out_of_scope"}


def test_root_that_moved_to_https_or_www_is_followed_but_another_site_is_not(site, monkeypatch):  # noqa: F811
    root, _ = site
    port = root.rsplit(":", 1)[1].strip("/")
    policy = crawl_run.policy
    policy.resolver_override["www.site.test"] = ["127.0.0.1"]
    q = _start(root, interval=1, use_sitemap=False, max_depth=0)
    real = _Site.do_GET

    def moved(self):
        if self.path == "/" and not self.headers["Host"].startswith("www."):
            _Site.routes["/moved"] = (301, {"Location": f"http://www.site.test:{port}/"}, b"")
            self.path = "/moved"
        real(self)

    monkeypatch.setattr(_Site, "do_GET", moved)
    run()
    assert q.get("c1")["root"] == f"http://www.site.test:{port}/" and len(q.pages("c1")) == 1
    monkeypatch.setattr(_Site, "do_GET", real)
    _Site.routes["/"] = (301, {"Location": "https://elsewhere.test/"}, b"")
    q.create("c2", root, use_sitemap=False)
    run("c2")
    assert "elsewhere.test" in q.get("c2")["note"] and q.pages("c2") == []


def test_second_run_asks_only_what_changed(site):  # noqa: F811
    root, _ = site
    for path, tag in (("/", '"r1"'), ("/a", '"a1"'), ("/b", '"b1"')):
        status, headers, body = _Site.routes[path]
        _Site.routes[path] = (status, {**headers, "ETag": tag}, body)
    q = _start(root, interval=1, use_sitemap=False, max_depth=2)
    run()
    assert q.tally("c1")["changes"] == {"new": 5, "changed": 0, "same": 0, "gone": 0}      # / a b c と、RSS の先
    asked: list = []
    real = _Site.do_GET

    def conditional(self):
        asked.append((self.path, self.headers.get("If-None-Match")))
        status, headers, _body = _Site.routes.get(self.path, (404, {}, b""))
        if headers.get("ETag") and headers["ETag"] == self.headers.get("If-None-Match"):
            _Site.routes["/_304"] = (304, {}, b"")
            self.path = "/_304"
        real(self)

    _Site.do_GET = conditional
    try:
        status, headers, _ = _Site.routes["/a"]
        _Site.routes["/a"] = (200, {**headers, "ETag": '"a2"'}, _html("ページ A（改）", TEXT, "/new")[2])
        _Site.routes["/new"] = _html("新しいページ", "新しく足されたページの本文。" * 30)
        del _Site.routes["/c"]
        q.begin_run("c1")
        run()
    finally:
        _Site.do_GET = real
    got = {p: row["change"] for p, row in paths(q).items()}
    assert got == {"/": "same", "/a": "changed", "/b": "same", "/c": "gone", "/new": "new", "/in-feed": "same"}
    assert ("/b", '"b1"') in asked and q.tally("c1")["saved"] == 5            # 無くなったページは、集めた数に入れない（本文は残す）
    assert paths(q)["/c"]["markdown"]


@pytest.mark.parametrize("limit,expected", [(4, 4), (10, 8)])
def test_next_run_checks_old_pages_and_keeps_room_for_new_ones(tmp_path, limit, expected):
    """上限まで集めた巡回の次の回: 入口は枠を余分に使わず、枠が広いときは 1/5 を新しいページに空け、残りは長く確かめていないものから。"""
    q = crawl.CrawlQueue(tmp_path / "crawl.sqlite3")
    root = "https://a.example/"
    q.create("c1", root, max_pages=limit)
    with q._connect() as db:
        for i in range(limit):
            url = root if i == 0 else f"{root}p{i}"
            db.execute("INSERT INTO crawl_pages(job_id,url,title,markdown,sha256,http_status,fetched_at,run_no) VALUES ('c1',?,?,?,?,200,?,?)",
                       (url, "", "本文", str(i), i, 1 if i % 2 else 2))
    q.begin_run("c1")
    with q._connect() as db:
        queued = [r["url"] for r in db.execute("SELECT url FROM crawl_queue WHERE job_id='c1' ORDER BY id")]
    assert len(queued) == len(set(queued)) == expected and queued[0] == root
    assert queued[1:3] == [f"{root}p1", f"{root}p3"]                          # 前の回で確かめなかったもの（run_no が小さい）が先


def test_repeat_runs_when_due_and_not_when_stopped_by_hand(site, monkeypatch):  # noqa: F811
    root, _ = site
    q = _start(root, interval=1, use_sitemap=False, max_depth=0, repeat_hours=24)
    run()
    row = q.get("c1")
    assert row["next_run"] == pytest.approx(time.time() + 86400, abs=60)
    launched = []
    monkeypatch.setattr(crawl_run, "launch", lambda cid, owner: launched.append(cid) or "job")
    assert asyncio.run(crawl_run.tick()) == 0
    assert asyncio.run(crawl_run.tick(time.time() + 86500)) == 1 and launched == ["c1"]
    assert q.get("c1")["state"] == "active" and q.get("c1")["run_no"] == 2 and q.get("c1")["next_run"] == 0
    assert asyncio.run(crawl_run.tick(time.time() + 2 * 86500)) == 0           # 動いている間は重ねて始めない
    q.state("c1", "cancel")
    assert asyncio.run(crawl_run.tick(time.time() + 9 * 86500)) == 0


def test_diagnostic_tells_overdue_and_stopped_repeats(tmp_path, monkeypatch):
    """診断「Web から集める」: 時刻を過ぎても始まらないくり返しと、サイトに止められたままの物を警告にする。1 回だけの巡回は数えるだけ。"""
    from app.diagnostics import selftest

    path = tmp_path / "crawl.sqlite3"
    monkeypatch.setattr(site_policy, "db_path", lambda: path)
    assert selftest._web_crawls() == (True, "集めているサイトはありません")
    q = crawl.CrawlQueue(path)
    q.create("once", "https://once.example/")
    q.create("weekly", "https://weekly.example/", repeat_hours=168)
    assert selftest._web_crawls()[0] is True
    with q._connect() as db:
        db.execute("UPDATE crawl_jobs SET state='finished', next_run=? WHERE id='weekly'", (time.time() - 7 * 3600,))
    status, text = selftest._web_crawls()
    assert status == "warn" and "weekly.example" in text and "始まらない" in text
    with q._connect() as db:
        db.execute("UPDATE crawl_jobs SET state='paused', next_run=0, note='サイトに止められました' WHERE id='weekly'")
    status, text = selftest._web_crawls()
    assert status == "warn" and "止まったまま" in text and "once" not in text


def test_old_database_gets_the_new_columns(tmp_path):
    """前の版の DB（列が少ない）を開いても、記録が残って読めること。"""
    import sqlite3

    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE crawl_jobs (id TEXT PRIMARY KEY, root TEXT NOT NULL, state TEXT NOT NULL, owner INTEGER, created_at REAL NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL DEFAULT 0, max_pages INTEGER NOT NULL DEFAULT 200, max_depth INTEGER NOT NULL DEFAULT 3, interval REAL NOT NULL DEFAULT 2,
        use_sitemap INTEGER NOT NULL DEFAULT 1, seeded INTEGER NOT NULL DEFAULT 0, requests INTEGER NOT NULL DEFAULT 0, bytes INTEGER NOT NULL DEFAULT 0,
        elapsed REAL NOT NULL DEFAULT 0, blocked_until REAL NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '', job_id TEXT NOT NULL DEFAULT '');
        CREATE TABLE crawl_pages (job_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, markdown TEXT NOT NULL, sha256 TEXT NOT NULL,
        http_status INTEGER NOT NULL, fetched_at REAL NOT NULL, PRIMARY KEY(job_id, url));
        INSERT INTO crawl_jobs(id,root,state,owner) VALUES ('o','https://a.test/x','finished',1);
        INSERT INTO crawl_pages VALUES ('o','https://a.test/x','t','本文','s',200,1);""")
    db.commit()
    db.close()
    q = crawl.CrawlQueue(path)
    assert q.get("o")["scope"] == "site" and q.pages("o")[0]["change"] == "new" and q.tally("o")["to_import"] == 1
    q.begin_run("o")
    assert q.claim("o")["url"] == "https://a.test/x"


def test_collected_pages_go_into_knowledge_once_per_url(site, monkeypatch):  # noqa: F811
    """入口は 1 つ（intake）。同じ URL は置き換わり、変わっていない物は入れ直さない。PDF は PDF の読み取りへ渡す。"""
    from app.knowledge import intake, store
    from app.knowledge.reader import register

    root, _ = site
    intake.create_collection("web-crawl-test")
    _Site.routes["/"] = _html("入口", TEXT, "/a", "/s.pdf")
    _Site.routes["/s.pdf"] = (200, {"Content-Type": "application/pdf"}, PDF)
    seen = []

    async def pdf(collection, path, **options):
        assert options["describe_figures"] is False      # まとめて入れるときは、図の説明（手元の画像モデル）を後回しにする
        seen.append((collection, path.read_bytes(), options["url"], options["ext_id"]))
        return {"doc_id": 7}

    monkeypatch.setattr(register, "ingest_file", pdf)
    q = _start(root, interval=1, use_sitemap=False, max_depth=1)
    run()
    out = asyncio.run(crawl_run.import_pages(None, "c1", "web-crawl-test"))
    assert out == {"crawl_id": "c1", "collection": "web-crawl-test", "imported": 3, "failed": 0}
    assert seen == [("web-crawl-test", PDF, f"{root}s.pdf", f"web:{root}s.pdf")]
    docs = {d["url"]: d for d in store.list_documents("web-crawl-test")}
    assert set(docs) == {root, f"{root}a"} and docs[f"{root}a"]["title"] == "ページ A"
    assert paths(q)["/a"]["knowledge_ref"] == f"general:{docs[f'{root}a']['id']}" and q.tally("c1")["to_import"] == 0
    assert asyncio.run(crawl_run.import_pages(None, "c1", "web-crawl-test"))["imported"] == 0

    _Site.routes["/a"] = _html("ページ A", "書き換わった本文。" * 40)
    q.begin_run("c1")
    run()
    assert q.tally("c1")["to_import"] == 1 and paths(q)["/a"]["stale"]
    asyncio.run(crawl_run.import_pages(None, "c1", "web-crawl-test"))
    assert len(store.list_documents("web-crawl-test")) == 2                   # 増えずに置き換わる


def test_api_refuses_before_starting_and_only_managers_change_the_setting(admin_client, client, site):  # noqa: F811
    from app.audit import service as audit

    root, _ = site
    _Site.routes["/robots.txt"] = (200, {}, b"User-agent: *\nDisallow: /")
    seen = admin_client.get(f"{API}/check", params={"url": root}).json()
    assert seen["allowed"] is False and seen["robots"] == "denied" and seen["mode"] == "default" and "断って" in seen["reason"]
    before = len(admin_client.get(f"{API}/crawls").json())
    r = admin_client.post(f"{API}/crawls", json={"url": root}, headers=CSRF_HEADERS)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "robots_denied" and r.json()["detail"]["host"] == "site.test"
    assert len(admin_client.get(f"{API}/crawls").json()) == before            # 空の巡回を残さない
    recorded = []
    real = audit.record
    try:
        audit.record = lambda *a, **k: recorded.append((a[1], k.get("resource_id"), k.get("metadata"))) or real(*a, **k)
        assert admin_client.put(f"{API}/sites/site.test", json={"mode": "allow"}, headers=CSRF_HEADERS).json() == {"host": "site.test", "mode": "allow"}
    finally:
        audit.record = real
    assert recorded == [("web_collector.site_mode", "site.test", {"before": "default", "after": "allow"})]
    assert admin_client.get(f"{API}/check", params={"url": root}).json()["allowed"] is True
    assert [(s["host"], s["mode"]) for s in admin_client.get(f"{API}/sites").json()] == [("site.test", "allow")]
    assert admin_client.put(f"{API}/sites/a%20b", json={"mode": "allow"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put(f"{API}/sites/site.test", json={"mode": "everything"}, headers=CSRF_HEADERS).status_code == 422


def test_site_setting_needs_the_settings_permission_and_is_not_an_ai_tool():
    from pathlib import Path

    from app.web_collector import router

    route = next(r for r in router.router.routes if r.path.endswith("/sites/{host}"))
    needed = [d.call.__closure__[0].cell_contents for d in route.dependant.dependencies if d.call.__name__ == "checker"]
    assert needed == ["settings.manage"]
    app = Path(router.__file__).parents[1]
    callers = {str(p.relative_to(app)) for p in app.rglob("*.py") if "site_policy.set_mode" in p.read_text()}
    assert callers == {"web_collector/router.py"}


def test_single_url_import_also_respects_the_refusal(admin_client, monkeypatch):
    """URL を 1 つ入れる口（Knowledge・Patent）も、断っているサイトは既定で止め、設定を変える道の分かる 409 を返す。"""
    from app.knowledge import intake

    async def refused(url, **_):
        return False, f"closed.test は、このページの機械での読み取りを断っています（robots.txt）。{robots.HOW_TO_ALLOW}"

    monkeypatch.setattr(robots, "check", refused)
    intake.create_collection("web-single-test")
    for path in ("/api/v1/knowledge/collections/web-single-test/ingest-jobs", "/api/v1/knowledge/collections/web-single-test/documents",
                 "/api/v1/patents/literature"):
        r = admin_client.post(path, json={"url": "https://closed.test/x"}, headers=CSRF_HEADERS)
        assert r.status_code == 409, path
        assert r.json()["detail"] == {"code": "robots_denied", "host": "closed.test", "message": "closed.test は、このページの機械での読み取りを断っています（robots.txt）。"}, path


def test_patent_literature_reads_a_pdf_url_with_the_pdf_reader(admin_client, monkeypatch):
    """目的: 特許文献の URL が PDF なら、文字だけを抜かずに原本を取り、Knowledge と同じ PDF の読み取り（図・表・ページの画像）へ渡すこと。
    公開と印を付けない文献は、自分の案件の資料として入ること。同じ URL は置き換える名前を持ち、一時の写しは消えること。
    評価: 取得と読み取りを差し替え、渡した中身・区分・残ったファイルを見る。"""
    from app.jobs import service as jobs
    from app.knowledge import upload
    from app.knowledge.reader import register
    from app.web_collector import save as web_save
    from app.workflows import scrape_tools

    url, got = "https://a.test/files/spec.pdf", {}

    async def allowed(target, **_):
        return True, ""

    async def is_pdf(target, *_, **options):
        assert options["stop_at_pdf"]
        return None

    async def original(target, folder, **_):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "spec.pdf").write_bytes(PDF)
        return web_save.Saved(folder / "spec.pdf", len(PDF), target, "application/pdf")

    async def ingest(collection, path, *, admission, job, **options):
        got.update(options, collection=collection, body=path.read_bytes(), idea=admission.policy.get("patent_idea"))
        return {"doc_id": 1}

    monkeypatch.setattr(robots, "check", allowed)
    monkeypatch.setattr(scrape_tools, "fetch_document", is_pdf)
    monkeypatch.setattr(web_save, "save_url", original)
    monkeypatch.setattr(register, "ingest_file", ingest)
    r = admin_client.post("/api/v1/patents/literature", json={"url": url, "title": "仕様書"}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    for _ in range(400):
        job = jobs.get(r.json()["job_id"])
        if job.status not in ("queued", "running"):
            break
        time.sleep(0.025)
    assert job.status == "succeeded", job.error
    assert got == {"collection": "patent-literature", "body": PDF, "title": "仕様書", "source": url, "url": url, "ext_id": f"web:{url}", "idea": True}
    assert not [p for p in upload.root().rglob("*") if p.is_file()]
