"""目的: 一次資料指定を discovery の空の不足一覧だけで終了させない。
評価: 合成コールバックで実 Deep Research の検索・取得・報告を通す。外部通信なし。
対象: file:backend/app/workflows/research_flow.py, file:backend/app/workflows/research_sources.py
根拠: 2026-12-28 #1250。原典の版・観点の証明は別契約（この試験は認定しない）。
"""

import pytest

from app.workflows import external_search, research_budget as rb
from tests.research_fakes import QUESTION, FakeLlm, FakeWeb, outside, page_text, research


def secondary(url="https://synthetic.test/secondary"):
    return FakeWeb(urls=lambda _q: [url])


def extra(q):
    return "原典 公式資料" in q or "一次資料 原著" in q or q.endswith("original source") or q.endswith("original study")


def run(primary, web, **kw):
    return research(QUESTION, llm=FakeLlm(gaps=[]), web=web, primary_requested=primary,
                    max_search_calls=30, max_rounds=6, verify=False, **kw)


def test_empty_gaps_and_duplicate_secondary_still_seek_original_but_never_attest():
    normal = run(False, secondary())
    primary = run(True, secondary())
    first = [q for q in primary.web.queries if not extra(q)]
    second = [q for q in primary.web.queries if extra(q)]
    assert first == normal.web.queries
    assert len(second) == 4 and len(set(second)) == len(second)
    assert primary.research["search_calls"] == len(primary.web.queries) <= 30
    assert primary.research["rounds"] <= 6
    assert primary.research["coverage"]["gaps"] == []
    assert primary.research["primary_intent"] == {"status": "unverified"}
    assert "一次資料による充足は確認できていません" in primary.report


def test_extra_discovery_is_a_candidate_not_evidence_attestation():
    # Even if a synthetic provider calls a result "official" and the page
    # content is obtained, the report may not assert primary support.
    web = secondary()
    ordinary = web.search
    async def search(q, lim):
        rows = await ordinary(q, lim)
        if extra(q):
            rows[0].update(url="https://synthetic.test/original", kind="official", meta={"primary": True})
        return rows
    web.search = search
    out = run(True, web)
    assert any(extra(q) for q in web.queries)
    assert any(s["url"] == "https://synthetic.test/original" for s in out.result["sources"])
    assert out.research["primary_intent"] == {"status": "unverified"}


@pytest.mark.parametrize("cap,rounds", [(1, 6), (30, 1), (10, 3)])
def test_explicit_budget_and_round_bounds(cap, rounds):
    web = secondary()
    out = research(QUESTION, llm=FakeLlm(gaps=[]), web=web, primary_requested=True,
                   max_search_calls=cap, max_rounds=rounds, verify=False)
    assert out.research["search_calls"] == len(web.queries) <= cap
    assert out.research["rounds"] <= rounds
    if cap == 1 or rounds == 1:
        assert not any(extra(q) for q in web.queries)
    assert out.research["primary_intent"] == {"status": "unverified"}


def test_local_only_has_unchanged_queries_and_never_synthesizes_public_search(monkeypatch):
    monkeypatch.setattr(external_search, "search", outside)
    def one(primary):
        hits = []
        async def special(source, q, _lim):
            assert source == "knowledge"
            hits.append(q)
            return [{"title":"fixture content", "source":"Knowledge", "kind":"document",
                     "snippet":"Public synthetic facts. " * 30, "url":""}]
        out = research(QUESTION, llm=FakeLlm(gaps=[]), primary_requested=primary,
                       web_search=outside, page_fetch=outside, specialized_search=special,
                       requested_source_types=["knowledge"], budget=rb.LOCAL["thorough"], verify=False)
        return hits, out.research["search_calls"], out.research["stop"]
    assert one(False) == one(True)


def test_academic_only_never_sends_web_or_uses_japanese_index_query(monkeypatch):
    hit = []
    async def indexed(provider, query, _lim):
        hit.append((provider, query))
        return [{"title":"Index synthetic paper", "url":"https://synthetic.test/paper",
                 "snippet":page_text("https://synthetic.test/paper"), "source":"openalex", "kind":"paper"}]
    monkeypatch.setattr(external_search, "search", indexed)
    outline = {"kinds":["academic"], "aspects":[
        {"name":f"angle {i}", "query":q} for i,q in enumerate([
            "solar energy performance", "solar power design", "solar system reliability",
            "solar weather effect", "solar energy cost", "solar equipment quality"])]}
    out = research("Solar technologies", llm=FakeLlm(gaps=[], outline=outline),
                   primary_requested=True, requested_source_types=["academic"],
                   web_search=outside, max_search_calls=30, max_rounds=6, verify=False)
    assert len(hit) == out.research["search_calls"] <= 30
    assert all(provider in ("openalex","arxiv","europepmc") for provider, _ in hit)
    assert any(q.endswith("original study") for _, q in hit)
    assert out.research["primary_intent"] == {"status":"unverified"}
