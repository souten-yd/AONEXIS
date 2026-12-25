"""Deep Research 一次資料への到達（第 1 弾）の回帰試験。

目的: 論文の本文の場所を OpenAlex の情報（連絡先なし）から選ぶこと・連絡先が空なら Unpaywall を呼ばず mailto も付けないこと・
本文を取る枠が深さで決まること・検索元の失敗が診断に残ること・OpenAlex の 429 を 1 回だけやり直すこと。
根拠: ~/ControlDeck-評価/2026-12-18-調査の一次資料到達と5段階.md（Unpaywall が架空の連絡先で 422・本文を取る枠が先頭 3 件だけ）。外へは出ない（模擬）。
"""
import asyncio
import dataclasses

import httpx
import pytest

from app.workflows import external_search as ext
from app.workflows import research_budget as rbud
from app.workflows import research_keys as rk
from app.workflows.deep_research import run_deep_research


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    rk.set_contact_email("")
    monkeypatch.setattr(ext, "RETRY_WAIT_S", 0)
    yield
    rk.set_contact_email("")


def _mock(monkeypatch, handler):
    sent = []

    def wrapped(request):
        sent.append(request)
        return handler(request)

    monkeypatch.setattr(ext, "_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(wrapped), **kw))
    return sent


# ---- 場所の選び方 ----

def test_oa_pdf_is_first_then_arxiv_then_html():
    w = {"doi": "https://doi.org/10.1234/x", "open_access": {"oa_url": "https://pub.test/landing"},
         "best_oa_location": {"is_oa": True, "pdf_url": "https://pub.test/a.pdf", "landing_page_url": "https://pub.test/a"},
         "locations": [{"is_oa": True, "pdf_url": "https://arxiv.org/pdf/2101.00001v2", "landing_page_url": "https://arxiv.org/abs/2101.00001v2"},
                       {"is_oa": False, "pdf_url": "https://paywall.test/z.pdf", "landing_page_url": "https://paywall.test/z"},
                       {"is_oa": True, "pdf_url": None, "landing_page_url": "https://repo.test/html"}]}
    urls = ext.oa_candidates(w)
    assert urls[0] == "https://pub.test/a.pdf"
    assert urls[1] == "https://arxiv.org/pdf/2101.00001"
    assert urls.index("https://repo.test/html") > 1 and "https://paywall.test/z.pdf" not in urls
    assert len(urls) == len(set(urls))


def test_html_only_oa_is_used():
    assert ext.oa_candidates({"open_access": {"oa_url": "https://repo.test/paper.html"}}) == ["https://repo.test/paper.html"]


def test_arxiv_doi_gives_arxiv_pdf():
    assert ext.oa_candidates({"doi": "https://doi.org/10.48550/arXiv.1706.03762"}) == ["https://arxiv.org/pdf/1706.03762"]


def test_nothing_when_no_location():
    assert ext.oa_candidates({"doi": "https://doi.org/10.1234/x", "locations": [{"is_oa": False, "landing_page_url": "https://p.test"}]}) == []
    assert ext.oa_candidates({}) == []


# ---- 連絡先 ----

def _openalex_handler(request):
    if request.url.host == "api.openalex.org":
        return httpx.Response(200, json={"results": [{"doi": "https://doi.org/10.1234/x", "title": "t",
                                                      "open_access": {"oa_url": "https://oa.test/x.pdf"}}]})
    return httpx.Response(200, json={"best_oa_location": {"url_for_pdf": "https://unpaywall.test/x.pdf"}})


def test_empty_contact_never_calls_unpaywall_and_sends_no_mailto(monkeypatch):
    sent = _mock(monkeypatch, _openalex_handler)
    urls = run(ext.oa_lookup("https://doi.org/10.1234/x"))
    assert urls == ["https://oa.test/x.pdf"]
    assert all(r.url.host != "api.unpaywall.org" for r in sent)
    assert all("mailto" not in r.url.params and "example" not in str(r.url) for r in sent)
    assert all("example" not in r.headers.get("user-agent", "") for r in sent)
    assert run(ext.unpaywall_pdf("10.1234/x")) == ""
    run(ext.openalex("q", 3))
    assert all("mailto" not in r.url.params for r in sent)


def test_contact_enables_unpaywall_and_mailto(monkeypatch):
    rk.set_contact_email("me@mydomain.test")
    sent = _mock(monkeypatch, _openalex_handler)
    urls = run(ext.oa_lookup("10.1234/x"))
    assert urls == ["https://oa.test/x.pdf", "https://unpaywall.test/x.pdf"]
    assert any(r.url.host == "api.unpaywall.org" and r.url.params["email"] == "me@mydomain.test" for r in sent)
    assert any(r.url.host == "api.openalex.org" and r.url.params.get("mailto") == "me@mydomain.test" for r in sent)


def test_fake_contact_is_rejected():
    for bad in ("research@example.com", "x@example.org", "not-an-address"):
        with pytest.raises(rk.ResearchKeyError):
            rk.set_contact_email(bad)
    assert rk.contact_email() == ""


# ---- 429 のやり直し・解析の失敗 ----

def test_openalex_429_retried_once(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429) if len(calls) == 1 else httpx.Response(200, json={"results": []})

    _mock(monkeypatch, handler)
    assert run(ext.openalex("q", 3)) == [] and len(calls) == 2


def test_openalex_429_twice_is_an_error(monkeypatch):
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(429)

    _mock(monkeypatch, handler)
    with pytest.raises(ext.SearchError):
        run(ext.openalex("q", 3))
    assert len(calls) == 2


def test_stopped_dblp_is_not_called_and_arxiv_bad_xml_is_a_search_error(monkeypatch):
    """DBLP はロボット確認の応答しか返らないのでやめた（2026-12-25）。保存済みの Workflow に残る選択には、通信せずに理由を返す。"""
    sent = _mock(monkeypatch, lambda request: httpx.Response(200, text="Rate exceeded. busy"))
    assert "dblp" not in ext.FEDERATED_SOURCES
    out = run(ext.federated("q", 3, ["dblp", "arxiv"]))
    assert "やめました" in out["errors"]["dblp"] and "XML でない" in out["errors"]["arxiv"] and all(r.url.host != "dblp.org" for r in sent)


# ---- 検索元ごとの頼み方（2026-12-25 の実測で決めた。docs/design-research-renewal.md §4） ----

def test_arxiv_is_asked_by_phrase_and_not_with_a_loose_string():
    """根拠: all: の後に語を続けると最初の語にしか掛からず、有用な論文は 40 件中 4 件だった（句では 25 件中 7 件）。"""
    assert ext.arxiv_query('"solid-state battery" "cycle life"') == '(ti:"solid-state battery" OR abs:"solid-state battery") AND (ti:"cycle life" OR abs:"cycle life")'
    assert ext.arxiv_query("the latest methods for heat pump defrost control") == "all:methods AND all:heat AND all:pump AND all:defrost"
    assert ext.arxiv_query("cat:cs.LG AND ti:routing") == "cat:cs.LG AND ti:routing" and ext.arxiv_query("固体電池の寿命") == ""


def test_arxiv_is_asked_one_at_a_time_with_a_gap(monkeypatch):
    """根拠: arXiv の利用の決まり（3 秒に 1 回・同時に 1 本）。評価: 同時に 3 本頼んでも重ならず、始まりの間が空く。英字の無い検索語は送らない。"""
    import time

    starts, running, most = [], [0], [0]

    async def slow(request):
        starts.append(time.monotonic())
        running[0] += 1
        most[0] = max(most[0], running[0])
        await asyncio.sleep(0.02)
        running[0] -= 1
        return httpx.Response(200, text='<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/2601.00001v2</id><title>t</title><summary>s</summary></entry></feed>')

    monkeypatch.setattr(ext, "_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(slow), **kw))
    monkeypatch.setattr(ext, "ARXIV_GAP_S", 0.1)
    monkeypatch.setattr(ext, "_arxiv_next", 0.0)

    async def go():
        return await asyncio.gather(*(ext.arxiv(q, 3) for q in ("alpha", "beta", "gamma", "日本語")))

    out = run(go())
    assert out[0][0]["url"] == "https://arxiv.org/abs/2601.00001" and out[3] == []
    assert most[0] == 1 and len(starts) == 3 and min(b - a for a, b in zip(starts, starts[1:])) >= 0.09


def test_recent_openalex_looks_in_title_and_abstract_within_a_year(monkeypatch):
    sent = _mock(monkeypatch, lambda request: httpx.Response(200, json={"results": []}))
    assert run(ext.search("openalex_recent", "heat pump, defrost|control", 5)) == []
    chosen = sent[0].url.params["filter"]
    assert chosen.startswith("title_and_abstract.search:heat pump defrost control,from_publication_date:") and "mailto" not in sent[0].url.params


def test_developer_sources_return_the_original_article(monkeypatch):
    def handler(request):
        if request.url.host == "api.github.com":
            return httpx.Response(200, json={"items": [{"full_name": "a/b", "html_url": "https://github.com/a/b", "description": "説明", "stargazers_count": 3}]})
        return httpx.Response(200, json={"hits": [{"objectID": "7", "title": "記事", "url": "https://blog.example/x"}, {"objectID": "8", "title": "質問", "story_text": "<p>本文"}]})

    _mock(monkeypatch, handler)
    assert run(ext.search("github", "q", 5))[0]["url"] == "https://github.com/a/b"
    assert [x["url"] for x in run(ext.search("hackernews", "q", 5))] == ["https://blog.example/x", "https://news.ycombinator.com/item?id=8"]


def test_sources_that_refuse_us_are_not_in_the_default_set():
    """根拠: DBLP はロボット確認、Crossref は中央 5.3 秒で OpenAlex より当たりが少なく、鍵なしの Semantic Scholar は 17 回中 16 回断られた。"""
    assert not {"dblp", "crossref", "semanticscholar"} & set(ext.FEDERATED_SOURCES)


# ---- 本文を取る枠 ----

def test_quota_is_decided_by_the_depth_not_by_a_setting():
    """設定 dr_oa_fetch はやめた。しっかりは 1 周 3 件（前の既定）、とことんは 6 件。"""
    assert "dr_oa_fetch" in rk.RETIRED and "dr_oa_fetch" not in rk.limits()
    assert (rbud.TABLE["standard", "auto"].papers, rbud.TABLE["thorough", "auto"].papers) == (3, 6)


def _research(n_papers, per_round, resolve=None, fetch=None, notes=None):
    async def complete(messages, *, max_tokens, response_format=None):
        import json
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({"objective": "o", "sub_questions": ["a"], "search_queries": ["alpha"], "evaluation_criteria": [], "source_types": ["academic"]})
        if name == "deep_research_assessment":
            return json.dumps({"answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 9)], "gaps": [], "contradictions": [], "next_queries": []})
        return "## 本文\nx [1]"

    async def web(q, n):
        return []

    async def academic(q, n):
        return [{"title": f"paper {i} alpha", "url": f"https://doi.org/10.1/p{i}", "snippet": "要旨",
                 "meta": {"oa_urls": [f"https://pub.test/{i}.pdf", f"https://arxiv.org/pdf/2101.{i:05d}"]}} for i in range(n_papers)]

    async def default_fetch(url, limit):
        return "本文 " * 300

    return run(run_deep_research("alpha の論文", complete=complete, web_search=web, academic_search=academic,
                                 page_fetch=fetch or default_fetch, verify=False, search_mode=True, resolve_oa=resolve,
                                 budget=dataclasses.replace(rbud.TABLE["standard", "auto"], papers=per_round), search_notes=notes))


async def _no_resolve(url):
    raise AssertionError("OpenAlex の場所を持つ論文では DOI の照会をしない")


@pytest.mark.parametrize("per_round", [3, 5, 0])
def test_oa_fetch_quota_follows_the_table(per_round):
    fetched = []

    async def fetch(url, limit):
        fetched.append(url)
        return "本文 " * 300

    _research(12, per_round, resolve=_no_resolve, fetch=fetch)
    assert len(fetched) == per_round * 2     # 2 周。1 周あたり表の件数まで（取った論文は取り直さない）


def test_falls_back_to_arxiv_when_publisher_fails():
    fetched = []

    async def fetch(url, limit):
        fetched.append(url)
        if "pub.test" in url:
            raise RuntimeError("403")
        return "本文 " * 300

    r = _research(1, 3, resolve=_no_resolve, fetch=fetch)
    assert fetched[:2] == ["https://pub.test/0.pdf", "https://arxiv.org/pdf/2101.00000"]
    assert any(s.get("fulltext_from") == "open_access" for s in r["sources"])
    assert any("論文本文" in x for x in r["research"]["coverage_limits"])


def test_search_notes_reach_coverage_limits_with_count():
    notes = ["学術の検索元 dblp: DBLP はロボット確認の応答（回避しない）"] * 3
    r = _research(1, 3, resolve=_no_resolve, notes=notes)
    assert any("dblp" in x and "3 回" in x for x in r["research"]["coverage_limits"])
