"""Deep Research 段 2b（引用のたどり・飽和の判定）の試験。

目的: dr_snowball（snowball_mode）が、学術の問いか DOI つきの資料があるときだけ動き、守る資料・秘密の会話では切れ、
関連判定で無関係な候補を落とし、上限・飽和で止まり、OpenAlex の失敗で調査全体が落ちないこと。既定（snowball_mode=False）では何も変わらないこと。
根拠: ~/ControlDeck-評価/DeepResearch-物差し/2026-12-06-Imozuru-分析.md §4（Imozuru の考え方・MIT）。OpenAlex・関連判定は模擬（外へ出ない）。
"""
import asyncio

import pytest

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


def _policy(**overrides):
    return rsn.policy_from_limits({f"dr_snowball_{k}": v for k, v in overrides.items()})


def test_calibrated_profile_keeps_following_new_sources_even_with_high_overlap():
    initial = _seeds(3)
    known = _seeds(20)
    calls = []
    p = _policy(rounds=3, seeds=1, add=12, seed_budget=3, per_side=25)
    async def links(doi, n):
        calls.append((doi, n))
        return {"backward": known + [_item(len(calls), "x")], "forward": []}

    state = rsn.new_state()
    for step in range(1, 4):
        state, added = _once(known + initial, links, state, policy=p)
        assert len(added) == 1
        assert state["overlap"] > 0.7
        assert not state["saturated"]
        assert state["round_metrics"][-1]["added"] == 1
    state, added = _once(known + initial, links, state, policy=p)
    assert not added and state["skipped_reason"] == "round_budget"
    assert len(calls) == state["seed_attempts"] == 3
    assert all(n == 25 for _, n in calls)


def test_calibrated_does_not_call_private_or_initial_seed_even_if_same_public_key():
    calls = []
    private = _seeds(1)[0]
    result = _run(snowball_mode=True, snowball_policy=_policy(), snowball_links=_links(calls), initial_sources=[private])
    assert result["research"]["snowball"] is not None
    assert rsn.doi_of(private) not in calls
    from app.security.offline import confidential_scope
    with confidential_scope():
        guarded = _run(snowball_mode=True, snowball_policy=_policy(seed_budget=40), snowball_links=_links(calls), initial_sources=[private])
    assert guarded["research"]["snowball"]["skipped_reason"] == "protected"
    assert rsn.doi_of(private) not in calls


def test_calibrated_slow_branch_timeout_keeps_completed_results():
    async def links(doi, n):
        if doi.endswith("s0"):
            return {"backward": [_item(1)], "forward": []}
        await asyncio.sleep(5)
        return {"backward": [], "forward": []}

    p = rsn.Policy(3, 2, 10, 12, 15, 0.03)
    state, added = _once(_seeds(2), links, policy=p)
    assert len(added) == 1 and state["time_limited"] and state["seed_failures"] == 1
    assert not state["saturated"]
    state, added = _once(_seeds(2), links, state, policy=p)
    assert not added and state["skipped_reason"] == "time_budget"


def test_wider_range_is_bounded_and_override_takes_effect():
    assert _policy(rounds=999, per_side=999, add=-9) == rsn.Policy(8, 8, 50, 1, 15, 60)
    calls = []
    async def links(doi, n):
        calls.append(doi)
        return {"backward": [_item(i) for i in range(12)], "forward": []}
    state, added = _once(_seeds(9), links, policy=_policy(seeds=12, seed_budget=2, add=10))
    assert len(calls) == 2 and len(added) == 10
    state, added = _once(_seeds(9), links, state, policy=_policy(seeds=12, seed_budget=2, add=10))
    assert not added and state["skipped_reason"] == "seed_budget"


@pytest.mark.parametrize("url", [
    "https://news.example/a/10.1000/private",
    "https://doi.org.evil.example/10.1000/private",
    "https://doi.org/10.1000/private?from=local",
])
def test_calibrated_only_admits_canonical_doi(url):
    async def links(doi, n):
        pytest.fail("non-canonical DOI reached citation provider")
    state, added = _once([{"title": "x", "url": url}], links, policy=_policy())
    assert not added and state["skipped_reason"] == "no_seeds"


def test_calibrated_no_seed_from_web_or_preloaded_rows():
    async def search(*args):
        return [_item(42)]
    calls = []
    plan = {"objective": "topic", "search_queries": ["topic one", "topic two"], "sub_questions": ["one", "two"], "source_types": ["web"]}
    complete, _, academic, fetch = _harness([])
    result = run(run_deep_research(
        "topic", complete=complete, web_search=search, academic_search=academic, page_fetch=fetch,
        verify=False, snowball_mode=True, snowball_policy=_policy(), snowball_links=_links(calls),
        plan_override=plan,
    ))
    assert not calls and result["research"]["snowball"]["skipped_reason"] == "no_seeds"
