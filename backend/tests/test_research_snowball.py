"""Deep Research 段 2b（引用のたどり・飽和の判定）の試験。

目的: dr_snowball（snowball_mode）が、学術の問いか DOI つきの資料があるときだけ動き、守る資料・秘密の会話では切れ、
関連判定で無関係な候補を落とし、上限・飽和で止まり、OpenAlex の失敗で調査全体が落ちないこと。既定（snowball_mode=False）では何も変わらないこと。
2026-12-16: 参考文献の先頭50件に入らない原典を、呼び出し増加なしで候補にできること。
根拠: ~/ControlDeck-評価/DeepResearch-物差し/2026-12-06-Imozuru-分析.md §4（Imozuru の考え方・MIT）。OpenAlex・関連判定は模擬（外へ出ない）。
"""
import asyncio

import httpx
import pytest

from app.workflows import external_search

from app.workflows import research_relevance as rr
from app.workflows import research_snowball as rsn
from app.workflows import research_tools as rt
from app.workflows.deep_research import run_deep_research, _source_key
from tests.test_research_search_stage import _harness


def run(coro):
    return asyncio.run(coro)


async def fake_ranker(query, texts, n):
    """題名に relevant を含む物だけ高く（模擬の関連判定）。"""
    return [1.0 if "relevant" in t.lower() else 0.0 for t in texts]


def _item(i, side="b", relevant=True, doi=True):
    return {"title": f"{'relevant' if relevant else 'unrelated'} {side}{i}", "snippet": f"abstract {side}{i}",
            "url": f"https://doi.org/10.9999/{side}{i}" if doi else f"https://x.test/{side}{i}", "meta": {"cited_by": 100}}


def _seeds(n=3):
    return [{"title": f"relevant seed{i}", "url": f"https://doi.org/10.1001/s{i}", "snippet": "seed", "source": "academic"} for i in range(n)]


@pytest.fixture(autouse=True)
def _mock_rank(monkeypatch):
    monkeypatch.setattr(rt, "rerank_scores", fake_ranker)


def _once(sources, links, state=None, **kw):
    state = state or rsn.new_state()
    return state, run(rsn.run_once("relevant topic", sources, state, links=links, key_of=_source_key, ranker=fake_ranker, **kw))


def test_doi_of_and_eligibility():
    assert rsn.doi_of({"url": "https://doi.org/10.1234/ABC."}) == "10.1234/abc"
    assert rsn.doi_of({"url": "https://x.test", "meta": {"doi": "10.5555/x"}}) == "10.5555/x"
    assert rsn.doi_of({"url": "https://x.test/a"}) == ""
    assert rsn.is_eligible(True, True, []) and not rsn.is_eligible(True, False, [{"url": "https://x.test"}])
    assert rsn.is_eligible(False, False, _seeds(1))          # 学術の問いでなくても DOI つきの資料があれば


def test_adds_only_relevant_and_respects_cap_and_seed_limit():
    called = []

    async def links(doi, n):
        called.append(doi)
        i = len(called)
        return {"backward": [_item(f"{i}{k}", "b") for k in range(5)] + [_item(f"{i}x", "b", relevant=False)],
                "forward": [_item(f"{i}{k}", "f") for k in range(5)]}

    state, added = _once(_seeds(8), links)
    assert len(called) == rsn.SEEDS                          # 起点は 5 件まで
    assert len(added) == rsn.MAX_ADD                         # 加えるのは 6 件まで
    assert all("unrelated" not in a["title"] for a in added)  # 関連判定で落ちる
    assert state["added"] == 6 and state["backward"] > 0 and state["forward"] > 0 and state["ran"]
    assert {a["meta"]["snowball"] for a in added} <= {"backward", "forward"}


def test_unrelated_candidates_are_dropped_even_when_all_are_unrelated():
    async def links(doi, n):
        return {"backward": [_item(i, "b", relevant=False) for i in range(4)], "forward": []}

    state, added = _once(_seeds(2), links)
    assert added == [] and state["added"] == 0 and state["ran"]


@pytest.mark.parametrize("relevant", [True, False])
def test_saturation_screens_last_new_candidate_then_stops(relevant):
    seeds = _seeds(2)
    known = [{"title": f"relevant k{i}", "url": f"https://doi.org/10.9999/k{i}", "snippet": "k"} for i in range(8)]

    async def fresh(doi, n):
        return {"backward": [_item(i, "n") for i in range(3)], "forward": []}

    state, added = _once(seeds + known, fresh)
    assert len(added) == 3 and state["overlap"] == 0.0 and not state["saturated"]

    async def mostly_known(doi, n):
        return {"backward": [{"title": f"relevant k{i}", "url": f"https://doi.org/10.9999/k{i}", "snippet": "", "meta": {}} for i in range(8)]
                + [_item(99, "z", relevant=relevant)], "forward": []}

    more = [{"title": "relevant seed9", "url": "https://doi.org/10.1001/s9", "snippet": ""}]
    state, added2 = _once(seeds + known + more, mostly_known, state=state)    # 2 回目: 既知 8/9 ≥ 0.7
    assert [item["url"] for item in added2] == ([_item(99, "z")["url"]] if relevant else [])
    assert state["saturated"] and state["overlap"] > 0.7
    async def must_not_call(doi, n):
        pytest.fail("citation expansion attempted after saturation")

    state, added3 = _once(seeds + known + more, must_not_call, state=state)
    assert added3 == [] and state["runs"] == 2


def test_first_run_is_not_cut_by_saturation():
    known = [{"title": f"relevant k{i}", "url": f"https://doi.org/10.9999/k{i}", "snippet": ""} for i in range(5)]

    async def links(doi, n):
        return {"backward": [{"title": f"relevant k{i}", "url": f"https://doi.org/10.9999/k{i}", "snippet": "", "meta": {}} for i in range(5)]
                + [_item(1, "n")], "forward": []}

    state, added = _once(_seeds(1) + known, links)
    assert len(added) == 1 and not state["saturated"]


def test_openalex_failure_is_recorded_not_raised():
    async def links(doi, n):
        raise RuntimeError("down")

    state, added = _once(_seeds(2), links)
    assert added == [] and state["skipped_reason"] == "openalex_failed" and not state["ran"]
    state, added = _once([{"title": "no doi", "url": "https://x.test/a", "snippet": ""}], links)
    assert state["skipped_reason"] == "no_seeds"


# ---- run_deep_research への組み込み ----

def _run(query="topic の論文", **kw):
    plan_inputs = []
    complete, web, academic, fetch = _harness(plan_inputs)
    return run(run_deep_research(query, complete=complete, web_search=web, academic_search=academic, page_fetch=fetch, verify=False,
                                 max_rounds=2, **kw))


def _links(calls):
    async def links(doi, n):
        calls.append(doi)
        return {"backward": [_item(1, "b"), _item(2, "b", relevant=False)], "forward": [_item(1, "f")]}
    return links


def test_integration_default_off_does_not_call_openalex():
    calls = []
    result = _run(snowball_links=_links(calls))
    assert calls == [] and result["research"]["snowball"] is None


def test_integration_on_adds_sources_and_records():
    calls = []
    result = _run(snowball_mode=True, snowball_links=_links(calls))
    sb = result["research"]["snowball"]
    assert calls and sb["ran"] and sb["added"] == 2 and sb["backward"] >= 1 and sb["forward"] >= 1
    assert set(sb) >= {"ran", "added", "backward", "forward", "saturated", "skipped_reason"}
    assert any(s["source"] == "academic:OpenAlex 引用" for s in result["sources"]) and not any("unrelated" in s["title"] for s in result["sources"])


def test_integration_skipped_in_confidential_scope():
    from app.security.offline import confidential_scope

    calls = []
    with confidential_scope():
        result = _run(snowball_mode=True, snowball_links=_links(calls))
    assert calls == [] and result["research"]["snowball"]["skipped_reason"] == "protected" and not result["research"]["snowball"]["ran"]


def test_integration_openalex_failure_does_not_fail_research():
    async def links(doi, n):
        raise OSError("boom")

    result = _run(snowball_mode=True, snowball_links=links)
    assert result["report"] and result["research"]["snowball"]["skipped_reason"] == "openalex_failed"


@pytest.mark.parametrize(("n_refs", "status", "want_filter"), [
    (0, 200, None), (50, 200, "openalex"), (65, 200, "cited_by"), (65, 429, "cited_by"),
])
def test_openalex_backward_top_is_selected_from_full_wide_relation(monkeypatch, n_refs, status, want_filter):
    requests = []
    refs = [f"https://openalex.org/W{i}" for i in range(1, n_refs + 1)]

    def respond(req: httpx.Request) -> httpx.Response:
        assert req.method == "GET" and req.url.scheme == "https"
        assert req.url.host == "api.openalex.org" and req.url.path == "/works"
        q = req.url.params
        flt = q["filter"]
        requests.append(flt)
        if flt.startswith("doi:"):
            return httpx.Response(200, json={"results": [{"id": "https://openalex.org/W99", "referenced_works": refs}]})
        assert q["per-page"] == "10" and q["sort"] == "cited_by_count:desc"
        assert "cursor" not in q and "page" not in q
        if flt == "cites:W99":
            return httpx.Response(200, json={"results": []})
        if status == 429:
            return httpx.Response(429)
        assert flt == ("cited_by:W99" if n_refs > 50
                       else "openalex:" + "|".join(f"W{i}" for i in range(1, n_refs + 1)))
        ids = range(n_refs, n_refs - 12, -1)
        return httpx.Response(200, json={"results": [
            {"title": f"Paper {i}", "doi": f"https://doi.org/10.1234/{i}"} for i in ids]})

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        return httpx.AsyncClient(transport=httpx.MockTransport(respond), **kwargs)

    monkeypatch.setattr(external_search, "_client", client)
    links = run(external_search.openalex_links("10.1001/seed"))
    assert [f.split(":")[0] for f in requests] == (["doi", want_filter, "cites"] if want_filter else ["doi", "cites"])
    assert len(links["backward"]) == (10 if want_filter and status == 200 else 0)
    if n_refs == 65 and status == 200:
        assert links["backward"][0]["url"] == "https://doi.org/10.1234/65"


def test_openalex_malformed_parent_id_does_not_become_a_filter(monkeypatch):
    requests = []
    def respond(req: httpx.Request) -> httpx.Response:
        requests.append(req.url.params["filter"])
        return httpx.Response(200, json={"results": [{
            "id": "https://openalex.org/W99|W100",
            "referenced_works": [f"https://openalex.org/W{i}" for i in range(65)],
        }]})

    monkeypatch.setattr(external_search, "_client", lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(respond), **kw))
    assert run(external_search.openalex_links("10.1001/seed")) == {"backward": [], "forward": []}
    assert requests == ["doi:https://doi.org/10.1001/seed"]
