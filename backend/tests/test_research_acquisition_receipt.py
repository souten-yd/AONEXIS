"""目的: Synthetic real route→collector→Gatherer regression, transport and LLM mocked.
根拠: #1250、実際の取得証跡と版・原典の認定を分離し、短い本文や代替取得による誤認を防ぐ回帰試験。
評価: 合成入力と実ルート、取得・LLMコールバックを模擬。外部への通信なし。
対象: file:backend/app/web_collector/fetch.py, file:backend/app/workflows/research_fetch.py, file:backend/app/workflows/research_gather.py
"""
import asyncio
import hashlib
import gzip

import httpx
import pytest

from app.web_collector import data_api, egress, robots
from app.workflows import chat_router as cr, research_gather as rg
from tests.research_fakes import FakeLlm
from tests.test_research_explicit_ledger import answered_by, pay_no_attention_to_vectors, stub


@pytest.mark.parametrize("admitted", [False, True])
def test_alternate_fetch_is_not_a_publisher_edition_receipt(monkeypatch, admitted):
    acquire = cr._page_acquisition
    stub(monkeypatch)
    monkeypatch.setattr(cr, "_page_acquisition", acquire)
    answered_by(monkeypatch, FakeLlm(outline={"kinds": ["academic"]}, verdict=lambda claim: "N"))
    pay_no_attention_to_vectors(monkeypatch)
    publisher = "https://publisher.test/v1"
    alternate = "https://archive.test/entry"
    final = "https://archive.test/v2?temporary=not-for-report"
    body = ("Research example with decoded café and synthetic evidence. " * 15).strip() if admitted else "Short café"
    raw = body.encode("latin-1")
    opened, checks, gathers = [], [], []
    class Observe(rg.Gatherer):
        async def __aenter__(self):
            gathers.append(self)
            return await super().__aenter__()
    monkeypatch.setattr(rg, "Gatherer", Observe)

    async def check(url, **kwargs):
        checks.append(url)
        return (url != publisher, "site refused")

    def transport(request):
        url = str(request.url)
        opened.append(url)
        if url == alternate:
            return httpx.Response(302, headers={"Location": final})
        assert url == final
        return httpx.Response(200, headers={"Content-Type": "text/plain; charset=iso-8859-1", "Content-Encoding": "gzip"}, content=gzip.compress(raw))

    async def no_data_api(*args, **kwargs):
        return None

    async def search(provider, query, limit, **kwargs):
        return [{"title": "Synthetic evidence research", "url": publisher, "snippet": "Abstract only",
                 "meta": {"oa_urls": [publisher, alternate], "doi": "10.5555/synthetic", "edition": "v1",
                          "content_sha256": "not-the-fetch-hash"}}]

    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    monkeypatch.setattr(robots, "check", check)
    monkeypatch.setattr(data_api, "fetch", no_data_api)
    monkeypatch.setattr(cr.ext, "search", search)
    result = asyncio.run(cr._deep_search(cr.SearchBody(
        query="Synthetic evidence research", mode="deep", base_url="http://127.0.0.1:9/v1", model="synthetic",
        source_types=["academic"], level="thorough", max_rounds=1, max_search_calls=1,
        plan_override=dict(objective="Synthetic evidence research", sub_questions=["evidence one", "evidence two"],
                           search_queries=["evidence alpha", "evidence beta"], source_types=["academic"]),
    )))
    gather, = gathers
    source, = gather.sources
    key = source["key"]
    assert checks == [publisher, alternate, final]
    assert opened == [alternate, final]
    refused, alternate_body = gather._fetch_attempts[key]
    assert (refused.status, refused.requested_url, refused.final_url) == ("robots_denied", publisher, None)
    assert (alternate_body.status, alternate_body.requested_url, alternate_body.final_url) == ("success", alternate, final)
    assert alternate_body.extraction_sha256 == hashlib.sha256(body.encode("utf-8")).hexdigest()
    assert alternate_body.extraction_sha256 != hashlib.sha256(raw).hexdigest()
    assert alternate_body.acquisition_path == "http"
    assert [(h.url, h.status_code) for h in alternate_body.http_observations] == [(alternate, 302), (final, 200)]
    assert not refused.http_observations
    assert alternate_body.entity_sha256 == hashlib.sha256(raw).hexdigest()
    assert refused.entity_sha256 is None and refused.acquisition_path == "unknown"
    assert alternate_body.entity_sha256 not in repr(result)
    assert "not-for-report" not in repr(alternate_body)
    assert alternate_body.chars == len(body)
    assert key in gather._admitted_bodies if admitted else key not in gather._admitted_bodies
    assert gather.rounds[0].pages == int(admitted)
    assert gather.texts.get(key) == (body if admitted else None)
    assert source.get("fulltext_from") == ("open_access" if admitted else None)
    assert source["meta"]["edition"] == "v1"       # search metadata is not rewritten as fetched proof
    assert "not-for-report" not in repr(result)
    assert alternate_body.extraction_sha256 not in repr(result)
    assert len(gather.searches) <= 1


def test_real_site_deny_and_robots_before_redirect_body(monkeypatch):
    from app.web_collector import site_policy
    from app.security.offline import confidential_scope
    opened = []
    host = "https://allowed.test"
    alternate = "https://closed.test/forbidden"
    async def mode(name):
        return "deny" if name == "closed.test" else "default"
    async def no_data_api(*args, **kwargs):
        return None
    def transport(request):
        url = str(request.url)
        opened.append(url)
        if url == host + "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /prohibited\n")
        if url == host + "/entry":
            return httpx.Response(302, headers={"Location": alternate})
        raise AssertionError("Denied target must never be requested")
    monkeypatch.setattr(robots, "_cache", {})
    monkeypatch.setattr(robots, "_asking", {})
    monkeypatch.setattr(robots, "read_disallowed", lambda: False)
    monkeypatch.setattr(site_policy, "amode", mode)
    monkeypatch.setattr(data_api, "fetch", no_data_api)
    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    async def check():
        denied = await cr._page_acquisition(host + "/prohibited", 1000)
        assert denied.attempt.status == "robots_denied" and denied.attempt.final_url is None
        redirected = await cr._page_acquisition(host + "/entry", 1000)
        assert redirected.attempt.status == "robots_denied" and redirected.attempt.final_url is None
        assert not denied.text and not redirected.text
        assert not denied.attempt.http_observations
        assert [h.status_code for h in redirected.attempt.http_observations] == [302]
        with pytest.raises(robots.RobotsDenied):
            await cr._page_text(host + "/entry")
        assert opened == [host + "/robots.txt", host + "/entry", host + "/entry"]
        with confidential_scope():
            locked = await cr._page_acquisition(host + "/entry", 1000)
        assert locked.attempt.status == "security_rejected" and not locked.text
        assert opened == [host + "/robots.txt", host + "/entry", host + "/entry"]
    asyncio.run(check())


def test_data_api_extraction_is_not_an_http_entity_receipt(monkeypatch):
    async def api(*args, **kwargs):
        return {"status": "success", "markdown": "synthetic API output", "title": "", "links": [], "language": "",
                "metadata": {}, "warnings": [], "extractor": "fixture"}
    monkeypatch.setattr(data_api, "fetch", api)
    page = asyncio.run(cr._page_acquisition("https://api.example.test/record", 100))
    assert page.text == "synthetic API output"
    assert page.attempt.acquisition_path == "data_api"
    assert page.attempt.final_url is None and page.attempt.entity_sha256 is None
    assert page.attempt.http_observations == ()
    assert page.attempt.extraction_sha256 == hashlib.sha256(page.text.encode()).hexdigest()


@pytest.mark.parametrize("embedded", [False, True])
def test_html_extraction_paths_do_not_mix_browser_and_static_hash(monkeypatch, embedded):
    from types import SimpleNamespace
    from app.web_collector import browser, fetch, extract, js_detect

    raw = b"<html><body>static fixture</body></html>"
    async def no_api(*args, **kw): return None
    async def allowed(*args, **kw): return True, ""
    async def extracted(html, *args):
        return {"markdown": "longer browser DOM text" if "browser DOM" in html else "small"}
    async def rendered(*args):
        return {"status": "success", "html": "<html>browser DOM</html>", "final_url": "https://example.test/browser"}
    monkeypatch.setattr(data_api, "fetch", no_api)
    monkeypatch.setattr(robots, "check", allowed)
    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, content=raw, headers={"content-type": "text/html"}))))
    monkeypatch.setattr(extract, "extract", extracted)
    monkeypatch.setattr(browser, "is_enabled", lambda: True)
    monkeypatch.setattr(fetch, "_render", rendered)
    monkeypatch.setattr(js_detect, "assess", lambda *args: SimpleNamespace(
        json_text="embedded fixtures" if embedded else "", json_source="fixture", needs_js=True, as_dict=lambda: {}))
    page = asyncio.run(cr._page_acquisition("https://example.test/static", 1000))
    assert page.attempt.acquisition_path == ("embedded_json" if embedded else "browser")
    assert page.attempt.final_url == ("https://example.test/static" if embedded else "https://example.test/browser")
    assert page.attempt.entity_sha256 == (hashlib.sha256(raw).hexdigest() if embedded else None)
    assert page.attempt.extraction_sha256 == hashlib.sha256(page.text.encode()).hexdigest()


def test_blocked_actual_http_response_records_only_headers_not_body_proof(monkeypatch):
    async def no_api(*args, **kwargs): return None
    async def check(*args, **kwargs): return True, ""
    monkeypatch.setattr(data_api, "fetch", no_api)
    monkeypatch.setattr(robots, "check", check)
    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(403, text="rejected"))))
    page = asyncio.run(cr._page_acquisition("https://example.test/private?token=opaque-synthetic", 100))
    assert page.attempt.status == "blocked"
    assert not page.text and page.attempt.final_url is None and page.attempt.entity_sha256 is None
    assert [h.status_code for h in page.attempt.http_observations] == [403]
    assert "opaque-synthetic" not in repr(page)


@pytest.mark.parametrize("target,redirect,expected", [
    ("https://arxiv.org/pdf/1706.03762v1", None, 1),
    ("https://arxiv.org/pdf/1706.03762v2", None, 2),
    ("https://arxiv.org/pdf/1706.03762v1", "https://arxiv.org/pdf/1706.03762v2", None),
    ("https://arxiv.org/pdf/1706.03762v1", "https://archive.test/pdf/1706.03762v1", None),
    ("https://archive.test/pdf/1706.03762v1", "https://arxiv.org/pdf/1706.03762v1", None),
    ("https://arxiv.org/pdf/1706.03762", None, None),
])
def test_explicit_authority_version_delivery_not_metadata_edition(monkeypatch, target, redirect, expected):
    from app.web_collector import fetch
    async def no_api(*args, **kwargs): return None
    async def allowed(*args, **kwargs): return True, ""
    # Fixture parser, no external PDF tool or network.
    async def read_pdf(data, *args): return "extracted identical words", "fixture"
    def transport(request):
        if redirect and str(request.url) == target:
            return httpx.Response(302, headers={"Location": redirect})
        entity = b"%PDF-1.4\nsynthetic-" + str(request.url).encode()
        return httpx.Response(200, content=entity, headers={"Content-Type": "application/pdf"})
    monkeypatch.setattr(data_api, "fetch", no_api)
    monkeypatch.setattr(robots, "check", allowed)
    monkeypatch.setattr(fetch, "_pdf_text", read_pdf)
    monkeypatch.setattr(egress, "guarded_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    acquired = asyncio.run(cr._page_acquisition(target, 2000))
    assert acquired.attempt.status == "success" and acquired.attempt.entity_sha256
    delivery = acquired.attempt.versioned_delivery
    assert (delivery.version if delivery else None) == expected
    if expected:
        assert delivery.authority == "arxiv.org" and delivery.identifier == "1706.03762"


@pytest.mark.parametrize("first_chars,usable", [(10, True), (350, True), (10, False), (600, True)])
def test_paper_short_success_does_not_hide_later_body(monkeypatch, first_chars, usable):
    """Native route, real collector/acquisition receipts: no extra search or target budget."""
    acquire = cr._page_acquisition
    stub(monkeypatch)
    monkeypatch.setattr(cr, "_page_acquisition", acquire)
    answered_by(monkeypatch, FakeLlm(outline={"kinds": ["academic"]}, verdict=lambda claim: "N"))
    pay_no_attention_to_vectors(monkeypatch)
    addresses = [f"https://archive.test/{i}" for i in range(4)]
    opened, gathers = [], []
    class Observe(rg.Gatherer):
        async def __aenter__(self):
            gathers.append(self)
            return await super().__aenter__()
    monkeypatch.setattr(rg, "Gatherer", Observe)
    def transport(request):
        url = str(request.url)
        opened.append(url)
        if url == addresses[0]:
            return httpx.Response(200, content=b"a"*first_chars, headers={"Content-Type":"text/plain"})
        if url == addresses[1]:
            return httpx.Response(503, text="synthetic unavailable")
        if url == addresses[2]:
            return httpx.Response(200, content=b"b"*(1000 if usable else 20), headers={"Content-Type":"text/plain"})
        raise AssertionError("Fourth target must never be contacted")
    async def check(*a, **kw): return True, ""
    async def no_api(*a, **kw): return None
    async def search(provider, query, limit, **kwargs):
        return [{"title":"Synthetic evidence research", "url":"https://publisher.test/paper", "snippet":"x"*400,
                 "meta":{"oa_urls":addresses,"doi":"10.5555/synthetic"}}]
    monkeypatch.setattr(egress,"guarded_client",lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    monkeypatch.setattr(robots,"check",check)
    monkeypatch.setattr(data_api,"fetch",no_api)
    monkeypatch.setattr(cr.ext,"search",search)
    result = asyncio.run(cr._deep_search(cr.SearchBody(
        query="Synthetic evidence research", mode="deep", base_url="http://127.0.0.1:9/v1", model="synthetic",
        source_types=["academic"], level="thorough", max_rounds=1, max_search_calls=1,
        plan_override=dict(objective="Synthetic evidence research", sub_questions=["evidence one", "evidence two"],
                           search_queries=["evidence alpha", "evidence beta"], source_types=["academic"]),
    )))
    gather, = gathers
    source, = gather.sources
    key = source["key"]
    expect_first = first_chars > 400
    assert opened == addresses[:(1 if expect_first else 3)]
    assert len(gather._fetch_attempts[key]) == len(opened)
    assert len(gather.searches) <= 1
    assert gather.rounds[0].pages == int(usable)
    if usable:
        b = (b"a"*first_chars) if expect_first else (b"b"*1000)
        receipt=gather._admitted_bodies[key]
        assert receipt.requested_url == addresses[0 if expect_first else 2]
        assert receipt.entity_sha256 == hashlib.sha256(b).hexdigest()
        assert gather.texts[key] == b.decode()
    else:
        assert key not in gather._admitted_bodies and key not in gather.texts
        assert source.get("fulltext_from") is None
