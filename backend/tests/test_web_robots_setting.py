"""機械での読み取りを断っているサイト（robots.txt）の関所と、その設定（既定 切）。

目的:
- 既定では、断っているページを読まない・保存しない・ブラウザで開かない。設定を入にすれば読む。どの道も同じ関所（robots.check）を通る。
- 設定を入にしても、403・429・ログイン・ロボット確認・内部のアドレス・秘密の会話の決まりは何も変わらない。
- 断ったときは「資料が無い」ではなく、断られたことと、設定で変えられることが伝わる。
- 確かめるのは速く・少なく（同じサイトへは 1 回・確かめられなかったことは短い間だけ覚える）。
- 断っているページは、書き方を変えた URL・リダイレクト・JavaScript の移動・iframe・ニュースの画像探しからも読まない（2026-12-26 の評価で見つけた抜け道）。
根拠: 2026-12-26 利用者「Webを読み取る機能も導入し、pdfなどのダウンロード機能も。禁止されているところでは規定OFFとして設定を変えられるようにして。」
対象: feature:web-egress, api:GET /api/v1/web-collector/settings, api:PUT /api/v1/web-collector/settings, file:backend/app/web_collector/robots.py, file:backend/app/web_collector/fetch.py, file:backend/app/web_collector/browser.py, file:backend/app/news/images.py, file:backend/app/workflows/research_tools.py
評価: 相手はこの PC の試験サーバーだけ（外へは出ない）。サーバーに届いた要求の記録で、読んでいないことを見る。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import http.server
import shutil
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from app.security import offline
from app.web_collector import browser, egress, fetch, robots
from app.workflows import nodes, research_gather, research_tools as rt
from tests.conftest import CSRF_HEADERS, _sandbox, only_in

BODY = "<html><head><title>題</title></head><body><p>" + "窒化ガリウムの素子は速く切り替わる。" * 30 + "</p></body></html>"
DENY = "User-agent: *\nDisallow: /private/\n"
needs_chrome = pytest.mark.skipif(not browser.system_chrome(), reason="この PC に Chrome が無い")
SETTINGS = "/api/v1/web-collector/settings"


class Site(http.server.BaseHTTPRequestHandler):
    """パス → (状態, ヘッダー, 本文)。robots_delay 秒だけ robots.txt の答えを遅らせられる。"""
    routes: dict = {}
    hits: list = []
    robots_delay = 0.0

    def do_GET(self):  # noqa: N802
        self.hits.append(self.path)
        if self.path == "/robots.txt" and self.robots_delay:
            time.sleep(self.robots_delay)
        status, headers, body = self.routes.get(self.path, (404, {}, "not found"))
        body = body.encode() if isinstance(body, str) else body
        try:
            self.send_response(status)
            for key, value in {"Content-Type": "text/html; charset=utf-8", "Content-Length": str(len(body)), **headers}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *args):
        pass


@pytest.fixture(autouse=True)
def clean():
    """覚えた robots.txt と設定を、前後の試験へ持ち越さない（データの置き場は共有）。"""
    def clear():
        robots._cache.clear()  # noqa: SLF001
        robots._settings_path().unlink(missing_ok=True)  # noqa: SLF001
    clear()
    yield
    clear()


@pytest.fixture()
def site(monkeypatch):
    Site.routes, Site.hits, Site.robots_delay = {"/robots.txt": (200, {"Content-Type": "text/plain"}, DENY)}, [], 0.0
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    policy = egress.Policy(ports=frozenset({port}), allow_networks=("127.0.0.1/32",),
                           resolver_override={"site.test": ["127.0.0.1"], "other.test": ["127.0.0.1"]})
    monkeypatch.setattr(egress, "DEFAULT_POLICY", policy)
    monkeypatch.setattr(egress, "configured_lan_policy", lambda: policy)
    yield f"http://site.test:{port}"
    httpd.shutdown()


def collect(url, **kw):
    return asyncio.run(fetch.collect(url, timeout=20, **kw))


# ---- 既定で読まない・入で読む ----

def test_a_refused_page_is_not_read_until_the_setting_is_on(site):
    """目的: 既定では要求も送らず、設定を入にすれば同じページが読めること。評価: サーバーに届いた要求と status。"""
    Site.routes["/private/a"] = Site.routes["/open"] = (200, {}, BODY)
    page = collect(site + "/private/a")
    assert page["status"] == "robots_denied" and page["markdown"] == "" and Site.hits == ["/robots.txt"]
    assert "robots.txt" in page["error"] and robots.HOW_TO_ALLOW in page["error"]
    assert collect(site + "/open")["status"] == "success"
    robots.set_read_disallowed(True)
    assert collect(site + "/private/a")["status"] == "success"


def test_every_redirect_step_is_checked(site):
    """目的: 許されたページから、断っているページ（同じサイト・別のサイト）へ送られても、送られた先は読まないこと。"""
    port = site.rpartition(":")[2]
    Site.routes |= {"/go": (302, {"Location": "/private/a"}, ""), "/away": (302, {"Location": f"http://other.test:{port}/private/b"}, ""),
                    "/private/a": (200, {}, BODY), "/private/b": (200, {}, BODY)}
    for path, last in (("/go", "/private/a"), ("/away", "/private/b")):
        page = collect(site + path)
        assert page["status"] == "robots_denied" and page["final_url"].endswith(last), page
    assert not [hit for hit in Site.hits if hit.startswith("/private/")]
    robots.set_read_disallowed(True)
    assert collect(site + "/away")["status"] == "success"


@pytest.mark.parametrize("answer,status", [
    ((401, {}, "login"), "blocked"), ((403, {}, "no"), "blocked"), ((429, {}, "wait"), "blocked"),
    ((200, {}, "<title>Just a moment...</title><script>window._cf_chl_opt={}</script>"), "captcha"),
], ids=["401", "403", "429", "ロボット確認"])
def test_the_setting_does_not_open_logins_refusals_or_robot_checks(site, answer, status):
    """目的: 設定を入にしても、ログイン・403・429・ロボット確認は今までどおり止まること。
    評価: 状態の名前が変わらず、同じページをもう一度取りに行ったり、名乗りを変えたりもしない（要求は 1 回）。"""
    robots.set_read_disallowed(True)
    Site.routes["/private/a"] = answer
    page = collect(site + "/private/a", render="auto")
    assert page["status"] == status and page["markdown"] == "" and Site.hits == ["/private/a"]


def test_the_setting_does_not_open_internal_addresses_or_confidential_chats(site):
    """目的: 設定を入にしても、内部のアドレスへは行かず、秘密の会話は通信ゼロ（robots.txt も見に行かない）であること。"""
    for on in (False, True):
        robots.set_read_disallowed(on)
        for url in ("http://169.254.169.254/latest/meta-data/", "http://192.168.1.10/", "http://[::1]/"):
            assert collect(url)["status"] == "security_rejected"
        if not on:          # 切のときは、robots.txt を見に行く所でも同じ検査で止まる
            with pytest.raises(egress.EgressRejected):
                asyncio.run(robots.check("http://10.0.0.5:80/x", policy=egress.Policy()))

        async def confidential():
            with offline.confidential_scope():
                with pytest.raises(offline.ExternalResearchBlocked):
                    await robots.check(site + "/open")
                return await fetch.collect(site + "/open", timeout=5)
        try:
            assert asyncio.run(confidential())["status"] == "security_rejected"
        except offline.ExternalResearchBlocked:
            pass
    assert Site.hits == []


def test_a_confidential_chat_does_not_use_what_was_already_checked(site):
    """目的: ほかの会話が確かめた結果を覚えていても、秘密の会話は先へ進まないこと。"""
    async def scenario():
        assert (await robots.check(site + "/open"))[0]
        with offline.confidential_scope(), pytest.raises(offline.ExternalResearchBlocked):
            await robots.check(site + "/open")
    asyncio.run(scenario())


# ---- 確かめ方 ----

def test_one_question_per_site_even_when_many_pages_are_read_at_once(site):
    """目的: 同じサイトを 30 ページ並べて読んでも、robots.txt を見に行くのは 1 回で、誰かが待つのをやめても残りは答えを受け取ること。"""
    Site.robots_delay = 0.3

    async def scenario():
        quitter = asyncio.create_task(robots.check(site + "/p/quit"))
        await asyncio.sleep(0.05)
        rest = [asyncio.create_task(robots.check(f"{site}/{'private' if i % 2 else 'p'}/{i}")) for i in range(30)]
        await asyncio.sleep(0.05)
        quitter.cancel()
        return [ok for ok, _ in await asyncio.gather(*rest)]
    assert asyncio.run(scenario()) == [True, False] * 15
    assert Site.hits == ["/robots.txt"] and not robots._asking  # noqa: SLF001


def test_a_short_failure_is_forgotten_soon(site, monkeypatch):
    """目的: 確かめられないサイト（5xx）は読まないが、長く引きずらず、直れば読めること。4xx（robots.txt が無い）は制限なし。
    根拠: 一時的な不調を 1 時間覚えると、その間の調査が全部そのサイトを読まない。"""
    Site.routes |= {"/robots.txt": (503, {}, "busy"), "/open": (200, {}, BODY)}
    page = collect(site + "/open")
    assert page["status"] == "robots_denied" and "確かめられません" in page["error"] and "断っています" not in page["error"]
    Site.routes["/robots.txt"] = (200, {}, DENY)
    assert collect(site + "/open")["status"] == "robots_denied" and Site.hits == ["/robots.txt"]        # 続けて聞きに行かない
    real = time.monotonic
    only_in(monkeypatch, robots, "time", monotonic=lambda: real() + robots.RETRY_S + 1)
    assert collect(site + "/open")["status"] == "success"
    robots._cache.clear()  # noqa: SLF001
    del Site.routes["/robots.txt"]
    assert collect(site + "/open")["status"] == "success"


def test_a_busy_robots_txt_is_not_permission(site):
    """目的: robots.txt が 429（しばらく待って）のとき、「制限なし」と読まず、確かめられないとして止まること。覚えるのは 1 分だけ。"""
    Site.routes |= {"/robots.txt": (429, {}, "slow down"), "/open": (200, {}, BODY)}
    page = collect(site + "/open")
    assert page["status"] == "robots_denied" and "確かめられません" in page["error"] and Site.hits == ["/robots.txt"]
    assert robots._known(site)[1] is None      # noqa: SLF001


def test_a_site_that_is_down_is_not_called_refused(site, monkeypatch):
    """目的: サイトにつながらないだけのとき、「設定を入にすると読めます」と案内しないこと（入にしても読めない）。
    評価: 設定の入・切で同じ状態と文になる。保存でも同じ。"""
    from app.web_collector import save

    policy = egress.Policy(ports=frozenset({1}), allow_networks=("127.0.0.1/32",), resolver_override={"down.test": ["127.0.0.1"]})
    monkeypatch.setattr(egress, "DEFAULT_POLICY", policy)
    for on in (False, True):
        robots.set_read_disallowed(on)
        page = collect("http://down.test:1/a")
        assert page["status"] == "http_error" and page["error"] == "サイトにつながりません（down.test）"
        with pytest.raises(save.SaveError, match="サイトにつながりません") as error:
            asyncio.run(save.save_url("http://down.test:1/a.pdf", Path("/nonexistent"), max_bytes=10))
        assert error.value.status == "http_error" and "設定" not in str(error.value)


def test_a_bad_certificate_is_called_a_bad_certificate(monkeypatch, tmp_path):
    """目的: 証明書の失敗（自己署名・期限切れ）が、サイトが落ちているのと区別でき、検証を緩めて読まないこと。
    評価: 自己署名の証明書のサーバーへ、設定の入・切、読む・保存する・特許のページの道で同じ理由になり、要求は 1 件も届かない。"""
    import ssl

    from app.web_collector import data_api, save
    from tests.test_node_pair import _cert

    Site.hits = []
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*_cert(tmp_path)[:2])
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    monkeypatch.setattr(egress, "DEFAULT_POLICY", egress.Policy(ports=frozenset({port}), allow_networks=("127.0.0.1/32",), resolver_override={"tls.test": ["127.0.0.1"]}))
    says = "証明書を確かめられません（tls.test。期限切れ・自己署名など）"
    try:
        for on in (False, True):
            robots.set_read_disallowed(on)
            page = collect(f"https://tls.test:{port}/a")
            assert (page["status"], page["error"]) == ("http_error", says)
            with pytest.raises(save.SaveError) as error:
                asyncio.run(save.save_url(f"https://tls.test:{port}/a.pdf", tmp_path, max_bytes=10))
            assert (error.value.status, str(error.value)) == ("http_error", says)
        robots.set_read_disallowed(False)
        with pytest.raises(data_api.DataApiError, match="証明書を確かめられません"):
            asyncio.run(data_api.google_patent_document(f"https://tls.test:{port}/patent/x", {}, None, check_robots=True, policy=egress.DEFAULT_POLICY, timeout=5))
        assert Site.hits == []
    finally:
        httpd.shutdown()


def test_urls_that_do_not_parse_are_refused_not_raised(site):
    """目的: 形のおかしい URL（移動先も）で、例外のまま止まらないこと。"""
    Site.routes["/go"] = (302, {"Location": "http://[::1"}, "")
    for url in ("http://[::1", "http://site.test:abc/x", "http://site.test:99999/x", "ftp://site.test/x"):
        assert collect(url)["status"] == "security_rejected", url
    assert collect(site + "/go")["status"] == "http_error"


def test_a_slow_robots_txt_does_not_hold_up_the_page(site):
    """目的: robots.txt が返らないサイトで、ページの締め切りまで待たされないこと。"""
    Site.robots_delay = 1.5
    started = time.monotonic()
    ok, reason = asyncio.run(robots.check(site + "/open", timeout=0.3))
    assert not ok and "確かめられません" in reason and time.monotonic() - started < 1.2


def test_rules_are_matched_without_regular_expressions():
    """目的: 日本語のパス・`*`・`$` を正しく比べ、相手の書いた規則で計算が爆発しないこと。"""
    text = "User-agent: *\nDisallow: /資料/\nDisallow: /*.pdf$\nAllow: /open/*.pdf$\nDisallow: /q?*id="
    assert not robots.allowed(text, "/%E8%B3%87%E6%96%99/a") and not robots.allowed(text, "/資料/a")
    assert not robots.allowed(text, "/a.pdf") and robots.allowed(text, "/a.pdf?x") and robots.allowed(text, "/open/a.pdf")
    assert not robots.allowed(text, "/q?a=1&id=2") and robots.allowed(text, "/q?a=1")
    started = time.monotonic()
    assert robots.allowed("User-agent: *\nDisallow: /" + "*a" * 300 + "b$", "/" + "a" * 4000)
    assert time.monotonic() - started < 1


@pytest.mark.parametrize("path", ["/x/../private/a", "/./private/a", "/%70rivate/a", "/x/%2e%2E/private/a", "/private/a?q=1"])
def test_another_spelling_of_the_path_is_the_same_page(site, path):
    """目的: 同じページを指す別の書き方（.. と .・書かなくてよい %XX）で、断っているページを読めないこと。評価: 要求を送っていない。"""
    Site.routes["/private/a"] = (200, {}, BODY)
    assert collect(site + path)["status"] == "robots_denied" and Site.hits == ["/robots.txt"]


@pytest.mark.parametrize("text,path,ok", [
    ("User-agent: *\nDisallow: /%e8%b3%87/", "/%E8%B3%87/a", False), ("User-agent: *\nDisallow: /資/", "/%e8%b3%87/a", False),
    ("User-agent: *\nDisallow: /%70rivate/", "/private/a", False), ("User-agent: *\nDisallow: /a%2Fb", "/a/b", True),
    ("User-agent: *\nDisallow: /.", "/open", True), ("User-agent: *\nDisallow: /.", "/.git/config", False),
    # 同じ名前の組が分かれて書いてある（間に別の名前の組・自分の名前の組が 2 つ）
    ("User-agent: *\nDisallow: /a/\n\nUser-agent: other\nDisallow: /\n\nUser-agent: *\nDisallow: /b/", "/b/1", False),
    ("User-agent: controldeck-webcollector\nDisallow: /a/\n\nUser-agent: *\nDisallow: /c/\n\nUser-agent: ControlDeck-WebCollector\nDisallow: /b/", "/b/1", False),
    ("User-agent: controldeck-webcollector\nDisallow: /a/\n\nUser-agent: *\nDisallow: /c/", "/c/1", True),
    # 版・説明つきの名指し、名前の無い行
    ("User-agent: ControlDeck-WebCollector/1.0\nDisallow: /n/", "/n/1", False), ("User-agent: ControlDeck-WebCollector (+https://example.org)\nDisallow: /n/", "/n/1", False),
    ("User-agent:\nDisallow: /\n\nUser-agent: *\nDisallow: /q", "/n/1", True),
    # 名前の並びは、サイト全体の項目（Sitemap・Host）のほかの、どの行でも終わる（Protego と同じ。続くと見ると、ほかの名前への「全部だめ」がこちらにも効く）
    ("User-agent: *\nCrawl-delay: 10\n\nUser-agent: AhrefsBot\nDisallow: /", "/news/1", True), ("User-agent: *\nContent-Signal: search=yes\n\nUser-agent: GPTBot\nDisallow: /", "/news/1", True),
    ("User-agent: *\nSitemap: https://h/s.xml\nUser-agent: AhrefsBot\nDisallow: /", "/news/1", False), ("User-agent: *\n\nUser-agent: AhrefsBot\nDisallow: /", "/news/1", False),
    # 記号の %XX（区切りと規則の印だけは別の文字）
    ("User-agent: *\nDisallow: /wiki/Special:", "/wiki/Special%3ASearch", False), ("User-agent: *\nDisallow: /wiki/Special%3A", "/wiki/Special:Search", False),
    ("User-agent: *\nDisallow: /a%24b", "/a$b", True), ("User-agent: *\nDisallow: /a%3Fb", "/a?b", True), ("User-agent: *\nDisallow: /a%2A", "/a/b", True),
    # 綴り違い
    ("Useragent: *\nDisallow: /n/", "/n/1", False), ("User agent: *\nDissallow: /n/", "/n/1", False), ("User-agent *\nDisalow /n/", "/n/1", False),
    ("User-agent: ControlDeck*\nDisallow: /n/", "/n/1", False), ("User-agent: *\nDisallowed: /n/", "/n/1", True),
    ("\ufeffUser-agent: *\nDisallow: /n/", "/n/1", False),
], ids=["規則の16進が小文字", "規則が日本語", "規則が無用の%XX", "%2Fは/でない", "/.は全部ではない", "/.で始まる", "*の組が2つ", "自分の組が2つ",
        "自分の組があれば*を見ない", "版つきの名前", "説明つきの名前", "名前の無い行",
        "Crawl-delayで区切る", "知らない項目で区切る", "Sitemapは区切らない", "空行は区切らない", "規則が記号の:", "規則が%3A", "%24は$でない", "%3Fは?でない", "%2Aは*でない",
        "Useragent", "User agentとDissallow", "コロン無し", "名前の後ろの*", "似た別の項目", "先頭に BOM"])
def test_rules_are_read_the_way_sites_write_them(text, path, ok):
    """目的: 規則と path の %XX の書き方の違い・分かれた同じ名前の組・版つきの名指しで、断られていることを見落とさないこと。
    反対に、名前の一部や「/.」の書き始めを広く取りすぎて、許されたページを断らないこと。"""
    assert robots.allowed(text, path) is ok


def test_five_redirects_of_robots_txt_are_followed(site):
    """目的: robots.txt のリダイレクトを 5 段まで追い（Google と同じ）、その先は確かめられないとして進まないこと。"""
    Site.routes |= {"/robots.txt": (302, {"Location": "/r1"}, ""), **{f"/r{i}": (302, {"Location": f"/r{i + 1}"}, "") for i in range(1, 5)}, "/r5": (200, {}, DENY)}
    ok, reason = asyncio.run(robots.check(site + "/private/a"))
    assert not ok and "断っています" in reason and asyncio.run(robots.check(site + "/open"))[0]
    robots._cache.clear()  # noqa: SLF001
    Site.routes |= {"/r5": (302, {"Location": "/r6"}, ""), "/r6": (200, {}, "")}
    ok, reason = asyncio.run(robots.check(site + "/open"))
    assert not ok and "確かめられません" in reason


# ---- どの道も同じ関所 ----

def test_the_browser_node_and_the_page_node_stop_with_the_reason(site, monkeypatch):
    """目的: Workflow のブラウザ・スクレイピングも同じ関所で止まり、失敗の文に理由と設定の場所が出ること。ブラウザは起動もしない。"""
    def never(**_kw):
        raise AssertionError("断られたページのためにブラウザを起動した")
    monkeypatch.setattr(browser, "session", never)
    for call in (nodes.node_browser({"url": site + "/private/a", "action": "content"}, {}),
                 nodes.node_scrape({"url": site + "/private/a"}, {})):
        with pytest.raises(nodes.NodeError, match="断っています") as error:
            asyncio.run(call)
        assert robots.HOW_TO_ALLOW in str(error.value)
    assert Site.hits == ["/robots.txt"]


ESCAPES = {
    "/go": (302, {"Location": "/go2"}, ""), "/go2": (302, {"Location": "/private/a"}, ""),
    "/js": (200, {}, "<html><body>js<script>location.href='/private/a'</script></body></html>"),
    "/form": (200, {}, "<html><body><form id=f action='/private/a'></form><script>f.submit()</script></body></html>"),
    "/frame": (200, {}, "<html><body><p>外側の本文</p><iframe src='/private/a'></iframe><iframe src='/go'></iframe></body></html>"),
    "/private/a": (200, {}, BODY),
}


@asynccontextmanager
async def _one_chrome(monkeypatch):
    """中にいる間の browser.session を、1 つの本物の Chrome の使い回しにする（起こすのと閉じるのに、機械によっては 1 回 15 秒ほどかかる）。
    1 回ごとに、空のページへ戻して、止めた記録を捨てる。関所・中継・読み方は、製品の物のまま。時間切れも、製品と同じ長さを 1 回ごとに掛ける（全部の回の合計に掛けると、遅い機械で落ちる）。"""
    async with browser.session(policy=egress.DEFAULT_POLICY, timeout_s=browser.SESSION_TIMEOUT_S * 10) as chrome:
        @asynccontextmanager
        async def again(**_opts):
            for left in range(20, -1, -1):        # 止められた移動の、失敗の面がまだ開いている途中だと割り込まれるので、落ち着くまで
                try:
                    await chrome.page.goto("about:blank")
                    break
                except Exception:  # noqa: BLE001
                    if not left:
                        raise
                    await asyncio.sleep(0.2)
            chrome.refusal, chrome.refused_frames = "", 0
            chrome.proxy.events.clear()
            async with asyncio.timeout(browser.SESSION_TIMEOUT_S):
                yield chrome

        with monkeypatch.context() as patched:
            patched.setattr(browser, "session", again)
            yield


@needs_chrome
def test_the_browser_never_asks_for_a_refused_page(site, monkeypatch):
    """目的: ブラウザの中のリダイレクト・JavaScript の移動・フォーム・iframe の先が断っているページなら、**取りに行く前に**止まること。
    評価: 本物の Chrome で開き、サーバーに届いた要求の記録に断っているページが無い。iframe だけが断られたときは、外側の本文は渡す。
    設定を入にすれば、同じ道で読める（読めた時に記録へ残るので、上の「無い」は、見落としではない）。根拠: 以前は、取った後に捨てていた。"""
    Site.routes |= ESCAPES

    async def look():
        async with _one_chrome(monkeypatch):
            for path in ("/go", "/js", "/form"):
                out = await browser.render(site + path, policy=egress.DEFAULT_POLICY, timeout_s=15)
                assert out["status"] == "robots_denied" and "断っています" in out["error"] and out["html"] == "", (path, out)
                with pytest.raises(nodes.NodeError, match="断っています"):
                    await nodes.node_browser({"url": site + path, "action": "content", "timeout": 20}, {})
                assert Site.hits.count(path) == 2
            out = await browser.render(site + "/frame", policy=egress.DEFAULT_POLICY, timeout_s=15)
            assert out["status"] == "success" and "外側の本文" in out["html"] and "枠 2 件" in out["warnings"][-1], out
            assert "/go2" in Site.hits and not [hit for hit in Site.hits if hit.startswith("/private/")]
            robots.set_read_disallowed(True)
            assert "窒化" in (await browser.render(site + "/go", policy=egress.DEFAULT_POLICY, timeout_s=15))["html"]
            assert "/private/a" in Site.hits

    asyncio.run(look())


@pytest.fixture()
def folder():
    path = Path(str(_sandbox)) / f"shot-{uuid.uuid4().hex[:8]}"
    path.mkdir()
    yield path
    shutil.rmtree(path, ignore_errors=True)


def test_a_refused_screenshot_does_not_overwrite_the_old_file(site, folder, monkeypatch):
    """目的: 画面写真を撮っている間・撮った後に「断っています」で失敗したら、同じ名前の前のファイルを上書きしないこと。
    断られなければ、無いフォルダも作って書くこと。画像の形は名前に合わせ、知らない拡張子は書く前に断る。"""
    from types import SimpleNamespace

    asked = []

    @asynccontextmanager
    async def session(**_kw):
        class Page:
            async def goto(self, *_a, **_k):
                pass

            async def title(self):
                return "題"

            async def screenshot(self, **kw):
                asked.append(kw)
                sess.refusal = refusal
                return b"image"
        sess = SimpleNamespace(page=Page(), refusal="", proxy=SimpleNamespace(rejected=[]))
        yield sess
    monkeypatch.setattr(browser, "session", session)
    old = folder / "shot.png"
    old.write_bytes(b"before")

    def shoot(path):
        return asyncio.run(nodes.node_browser({"url": site + "/open", "action": "screenshot", "output_path": str(path)}, {}))
    refusal = "site.test は、このページの機械での読み取りを断っています（robots.txt）"
    with pytest.raises(nodes.NodeError, match="断っています"):
        shoot(old)
    assert old.read_bytes() == b"before" and len(asked) == 1
    refusal = ""
    assert shoot(old)["screenshot"] == str(old) and old.read_bytes() == b"image"
    assert shoot(folder / "new" / "a.JPG")["title"] == "題" and (folder / "new" / "a.JPG").read_bytes() == b"image"
    assert [kw["type"] for kw in asked] == ["png", "png", "jpeg"]
    with pytest.raises(nodes.NodeError, match=".png"):
        shoot(folder / "a.gif")
    assert len(asked) == 3 and not (folder / "a.gif").exists()


@needs_chrome
def test_a_real_screenshot_is_written(site, folder):
    """目的: 本物の Chrome の画面写真が、名前に合う形で書かれること（メモリで受けてから書く形にした後も）。"""
    Site.routes["/open"] = (200, {}, BODY)
    for name, sign in (("a.png", b"\x89PNG"), ("a.jpg", b"\xff\xd8\xff")):
        asyncio.run(nodes.node_browser({"url": site + "/open", "action": "screenshot", "output_path": str(folder / name), "timeout": 20}, {}))
        assert (folder / name).read_bytes().startswith(sign)


def test_a_page_the_browser_was_refused_is_reported_as_refused(site, monkeypatch):
    """目的: 描画の途中で関所が止めたページは、静的な取得の結果で代わりにせず、断られたとして返すこと。"""
    shell = '<html><body><div id="root"></div><noscript>You need to enable JavaScript to run this app.</noscript><script src="/static/js/main.js"></script></body></html>'
    Site.routes["/spa"] = (200, {}, shell)

    async def render(url, **_kw):
        return {"status": "robots_denied", "html": "", "final_url": url, "stats": {}, "error": f"断っています（robots.txt）。{robots.HOW_TO_ALLOW}"}
    monkeypatch.setattr(browser, "is_enabled", lambda: True)
    monkeypatch.setattr(browser, "render", render)
    page = collect(site + "/spa", render="auto")
    assert page["status"] == "robots_denied" and robots.HOW_TO_ALLOW in page["error"]


def test_the_news_picture_search_does_not_read_refused_articles(site, monkeypatch):
    """目的: ニュースの画像探し（記事の HTML を読む）も関所を通り、断っている記事（リダイレクトの先も）は読まず、画像なしのままにすること。
    画像の URL を見つけるだけで、画像そのものは取らない。"""
    from app.news import images

    real = egress.guarded_client
    monkeypatch.setattr(egress, "guarded_client", lambda **kw: real(**{"policy": egress.DEFAULT_POLICY, **kw}))       # 試験サーバーへつなぐ
    Site.routes |= {"/private/n": (200, {}, '<meta property="og:image" content="/p.png">'), "/n": (200, {}, '<meta property="og:image" content="/p.png">'),
                    "/moved": (302, {"Location": "/private/n"}, "")}
    assert asyncio.run(images.fetch_page_image(site + "/n")) == site + "/p.png"
    assert asyncio.run(images.fetch_page_image(site + "/private/n")) is None and asyncio.run(images.fetch_page_image(site + "/moved")) is None
    assert Site.hits == ["/robots.txt", "/n", "/moved"]


def test_reddit_and_forums_go_through_the_same_gate_but_the_official_api_does_not(monkeypatch):
    """目的: Reddit・Discourse の画面の裏の入口は関所を通り、断られたら要求を送らずに理由を言うこと。公式の API は対象外。
    評価: 送った要求の記録。断られた Reddit は、検索エンジンでの探し直しに回り、注記に理由が残る。"""
    import httpx

    sent, asked = [], []

    async def refuse(url, **_kw):
        asked.append(url)
        return False, f"断っています（robots.txt）。{robots.HOW_TO_ALLOW}"

    def answer(request):
        sent.append(str(request.url))
        return httpx.Response(200, json={"items": [], "hits": []})
    monkeypatch.setattr(robots, "check", refuse)
    monkeypatch.setattr(rt, "_client", lambda accept="application/json": httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    with pytest.raises(robots.RobotsDenied):
        asyncio.run(rt.read_reddit("https://www.reddit.com/r/LocalLLaMA/comments/abc/q/"))
    with pytest.raises(robots.RobotsDenied):
        asyncio.run(rt.read_discourse("https://discuss.example.org/t/topic/12"))
    with pytest.raises(robots.RobotsDenied):
        asyncio.run(rt.discourse_search("discuss.example.org", "q", "", 5))
    assert sent == [] and asked and all("q=" in url for url in asked if "search.json" in url)
    asyncio.run(rt.hn_search("gan", "", 5))
    assert len(sent) == 1 and "hn.algolia.com" in sent[0]


def test_the_read_page_tool_tells_the_model_it_was_refused_and_how_to_change_it(site):
    """目的: チャットの read_page が、「資料が無い」ではなく、断られたことと設定で変えられることをモデルへ渡すこと。"""
    async def register(raw):
        return raw
    call = {"id": "1", "name": "read_page", "arguments": '{"url": "%s/private/a"}' % site}
    text, record, found = asyncio.run(rt.run_read_page_tool(call, register=register, max_chars=2000))
    assert record["error"] == "robots_denied" and found == []
    assert "断っています" in text and "資料が無いのではなく" in text and robots.HOW_TO_ALLOW in text


def test_research_reports_say_which_sites_refused(site):
    """目的: 調査の「集めるときに失敗した…」の所で、断ったサイトと設定の場所が分かり、「資料が無い」と読めないこと。"""
    from app.workflows import research_broad, research_intent

    reason = research_gather._reason(robots.RobotsDenied(asyncio.run(robots.check(site + "/private/a"))[1]))  # noqa: SLF001
    assert robots.HOW_TO_ALLOW in reason
    note = research_broad._lost_searches([f"本文取得「{site}/private/a」: {reason}", "学術の検索元 OpenAlex検索「x」: TimeoutError"])  # noqa: SLF001
    assert "資料が無いのではなく" in note and "site.test" in note and robots.HOW_TO_ALLOW in note and "OpenAlex" in note
    assert "robots" not in research_broad._lost_searches(["学術の検索元 OpenAlex検索「x」: TimeoutError"])  # noqa: SLF001

    async def refused(url, *_a, **_kw):
        return {"ok": False, "status": "robots_denied", "error": reason}
    judged = asyncio.run(research_intent.read_and_judge(
        [{"url": site + "/private/a", "title": "t", "snippet": "要約"}], window=None, today=dt.date(2026, 12, 26), focus="", limit=1, read=refused))
    assert judged[0]["denied"] is True and judged[0]["status"] == "unread"


# ---- 設定 ----

def test_the_setting_is_off_by_default_and_when_the_file_is_broken(admin_client):
    """目的: 無い・壊れている・true 以外の値は、すべて切として扱うこと（読めないときに外す側へ倒さない）。"""
    path = robots._settings_path()  # noqa: SLF001
    assert admin_client.get(SETTINGS).json() == {"read_disallowed": False}
    path.parent.mkdir(parents=True, exist_ok=True)
    for broken in ("", "{", "[]", "null", '{"read_disallowed": "true"}', '{"read_disallowed": 1}', '{"other": true}', "\xff"):
        path.write_text(broken, encoding="latin-1")
        assert robots.read_disallowed() is False, broken
    path.write_text('{"read_disallowed": true}', encoding="utf-8")
    assert robots.read_disallowed() is True


def test_only_settings_managers_can_change_it_and_it_is_audited(admin_client):
    """目的: 変えられるのは settings.manage だけで、誰がどちらにしたかが監査に残ること。あいまいな値は受けない。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    for bad in ({"read_disallowed": "true"}, {"read_disallowed": 1}, {}, {"read_disallowed": True, "extra": 1}):
        assert admin_client.put(SETTINGS, json=bad, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put(SETTINGS, json={"read_disallowed": True}, headers=CSRF_HEADERS).json() == {"read_disallowed": True}
    assert admin_client.get(SETTINGS).json() == {"read_disallowed": True}
    with SessionLocal() as db:
        row = db.execute(select(AuditLog).where(AuditLog.action == "web_collector.settings").order_by(AuditLog.id.desc())).scalars().first()
        assert row is not None and "true" in str(row.metadata_json if hasattr(row, "metadata_json") else row.__dict__).lower()


def test_an_operator_can_see_but_not_change_it(client):
    """目的: Web を読む機能を使えるだけの人（operator）には、変えさせないこと。閲覧専用の人には見せもしない。"""
    for role, get_code in (("operator", 200), ("viewer", 403)):
        login_as(client, role)
        assert client.get(SETTINGS).status_code == get_code
        assert client.put(SETTINGS, json={"read_disallowed": True}, headers=CSRF_HEADERS).status_code == 403
    client.cookies.clear()
    assert robots.read_disallowed() is False


def login_as(client, role: str) -> int:
    """その役割の利用者を作って（あれば使って）ログインする。利用者の ID を返す。"""
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import Role, User
    from app.security.passwords import hash_password

    name = f"web-read-{role}"
    with SessionLocal() as db:
        user = db.execute(select(User).where(User.username == name)).scalar_one_or_none()
        if user is None:
            role_id = db.execute(select(Role).where(Role.name == role)).scalar_one().id
            user = User(username=name, password_hash=hash_password("web-read-pass-123"), role_id=role_id)
            db.add(user)
            db.commit()
        uid = user.id
    client.cookies.clear()
    assert client.post("/api/v1/auth/login", json={"username": name, "password": "web-read-pass-123"}, headers=CSRF_HEADERS).status_code == 200
    return uid
