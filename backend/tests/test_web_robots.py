"""機械で取ってよいかの判定（web_collector/robots）と、サイトごとの設定（site_policy）。

目的:
- robots.txt を RFC 9309 のとおりに読むこと（同じ名前のグループの合算・最長一致・同じ長さは Allow・%エンコード・4xx/5xx）。
- robots.txt のほかの断りの印（Content-Signal の ai-input=no・X-Robots-Tag・meta robots）も断りとして扱うこと。
- 断られたサイトは既定で取らず、サイトごとの設定（allow / deny）でだけ変わること。

根拠: 2026-12-26 利用者「bot禁止されているページは規定設定が巡回OFFとし、設定を変更できるようにして」。RFC 9309 §2.2、
https://blog.cloudflare.com/content-signals-policy/、Google の robots meta の説明。前の版は同じ名前のグループの 2 つ目を読まず、
後ろに書かれた禁止を見落としていた。
対象: app/web_collector/robots.py、app/web_collector/site_policy.py。外へは出ない（get を差し替える）。
"""
from __future__ import annotations

import asyncio

import pytest

from app.web_collector import robots, site_policy


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(site_policy, "db_path", lambda: tmp_path / "crawl.sqlite3")
    monkeypatch.setattr(site_policy, "_loaded", None)
    robots.forget()
    yield
    robots.forget()


def ask(url: str, status: int = 200, body: str = "", calls: list | None = None, **options) -> robots.Verdict:
    async def get(target: str):
        if calls is not None:
            calls.append(target)
        if status == 0:
            raise OSError("つながらない")
        return status, {}, body.encode()

    return asyncio.run(robots.verdict(url, get=get, **options))


@pytest.mark.parametrize("text, path, expected", [
    ("User-agent: *\nDisallow: /a\n\nUser-agent: x\nDisallow: /\n\nUser-agent: *\nDisallow: /b", "/b/1", False),   # 同じ名前の 2 つ目のグループ
    ("User-agent: *\nCrawl-delay: 5\n\nUser-agent: BadBot\nDisallow: /", "/a", True),       # 他の bot の禁止を自分の禁止にしない
    ("User-agent: other\nUser-agent: *\nDisallow: /a", "/a", False),                        # 名前を 2 つ並べたグループ
    ("User-agent: *\nDisallow: /\n\nUser-agent: ControlDeck-WebCollector\nDisallow: /x", "/y", True),    # 自分の名前のグループだけを使う
    ("User-agent: *\nDisallow: /\n\nUser-agent: controldeck/1.0\nAllow: /", "/y", True),
    ("User-agent: *\nDisallow: /p\nAllow: /p/ok", "/p/ok/1", True),
    ("User-agent: *\nDisallow: /p\nAllow: /p", "/p", True),                                 # 同じ長さは Allow
    ("User-agent: *\nDisallow: /*.php$", "/a/b.php", False),
    ("User-agent: *\nDisallow: /*.php$", "/a/b.php?x=1", True),
    ("User-agent: *\nDisallow: /*?sort=", "/list?sort=1", False),
    ("User-agent: *\nDisallow: /日本", "/%e6%97%a5%e6%9c%ac/a", False),                     # 書き方の違うエンコード
    ("User-agent: *\nDisallow: /~joe", "/%7Ejoe/a", False),
    ("User-agent: *\nDisallow: /", "/robots.txt", True),
    ("User-agent: *\nDisallow:", "/a", True),
    ("Disallow: /", "/a", True),                                                            # どの bot 宛てでもない行
])
def test_rules_follow_rfc9309(text, path, expected):
    assert robots.allowed(text, path) is expected


def test_delay_rate_and_sitemaps():
    assert robots.parse("User-agent: *\nCrawl-delay: 7\nDisallow: /d\n\nUser-agent: ControlDeck-WebCollector\nCrawl-delay: 3").delay == 3
    assert robots.parse("User-agent: *\nRequest-rate: 1/2m").delay == 120
    assert robots.parse("User-agent: other\nCrawl-delay: 9").delay == 0
    assert robots.parse("User-agent: *\nCrawl-delay: abc").delay == 0
    assert robots.parse("Sitemap: https://a.test/s.xml\nUser-agent: *\nDisallow: /x").sitemaps == ("https://a.test/s.xml",)


def test_wildcards_do_not_get_slow():
    """相手の書いた規則で遅くならない（正規表現なら指数・多項式に遅くなる形）。"""
    import time

    began = time.perf_counter()
    assert robots.allowed("User-agent: *\nDisallow: /" + "*a" * 200 + "*b$", "/" + "a" * 2000)
    assert time.perf_counter() - began < 0.5


@pytest.mark.parametrize("status, state, allowed", [(404, "allowed", True), (410, "allowed", True), (401, "unknown", False),
                                                    (403, "unknown", False), (429, "unknown", False), (503, "unknown", False), (0, "unknown", False)])
def test_missing_robots_allows_but_unreadable_does_not(status, state, allowed):
    seen = ask("https://a.test/x", status)
    assert (seen.robots, seen.allowed) == (state, allowed) and bool(seen.reason) is not allowed


def test_ai_input_no_and_too_long_delay_are_refusals():
    seen = ask("https://a.test/x", body="User-agent: *\nContent-Signal: search=yes, ai-input=no\nAllow: /")
    assert not seen.allowed and "AI" in seen.reason
    assert ask("https://b.test/x", body="User-agent: *\nContent-Signal: search=yes, ai-train=no\nAllow: /").allowed     # 学習の断りだけなら読める
    assert not ask("https://c.test/x", body="User-agent: *\nCrawl-delay: 600").allowed


def test_site_setting_changes_only_that_site():
    refuse = "User-agent: *\nDisallow: /"
    assert not ask("https://a.test/x", body=refuse).allowed                                  # 既定は取らない
    assert site_policy.set_mode("A.test", "allow", by="u") == "default"
    seen = ask("https://a.test/x", body=refuse)
    assert seen.allowed and seen.robots == "denied" and seen.reason and seen.delay >= robots.FORCED_DELAY_S
    assert not ask("https://b.test/x", body=refuse).allowed                                  # 別のサイトは変わらない
    robots.forget()
    assert ask("https://a.test/x", 503).allowed                                              # 確かめられないサイトも、許せば取る
    calls: list = []
    site_policy.set_mode("c.test", "deny", by="u")
    assert not ask("https://c.test/x", calls=calls).allowed and calls == []                  # deny は robots.txt も読みに行かない
    assert {r["host"]: r["mode"] for r in site_policy.rules()} == {"a.test": "allow", "c.test": "deny"}
    site_policy.set_mode("a.test", "default", by="u")
    robots.forget()
    assert not ask("https://a.test/x", body=refuse).allowed


@pytest.mark.parametrize("bad", ["", "a/b", "a b", "user@a.test", "a\\b"])
def test_bad_host_names_are_rejected(bad):
    with pytest.raises(ValueError):
        site_policy.set_mode(bad, "allow", by="u")


def test_robots_is_read_once_per_site():
    calls: list = []
    ask("https://a.test/1", body="", calls=calls)
    ask("https://a.test/2", body="", calls=calls)
    assert calls == ["https://a.test/robots.txt"]


@pytest.mark.parametrize("headers, html, expected", [
    (["noindex"], "", {"noindex"}),
    (["googlebot: noindex", "nofollow"], "", {"nofollow"}),                                  # 他の bot 宛ては見ない
    (["controldeck-webcollector: none"], "", {"noindex", "nofollow"}),
    (["unavailable_after: 25 Jun 2030 15:00:00 PST"], "", set()),
    ([], "<meta content='NoIndex, follow' name=robots>", {"noindex"}),
    ([], '<META NAME="ROBOTS" CONTENT="NONE">', {"noindex", "nofollow"}),
    ([], '<meta name="googlebot" content="noindex">', set()),
])
def test_page_marks(headers, html, expected):
    assert robots.page_marks(headers, html) == expected
