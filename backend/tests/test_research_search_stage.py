"""Deep Research 段 2（検索）の回帰試験。

目的: 資料の質の印・単独の出典の印・関連の順・検索語の重複の除去・論文の open access 本文が働くこと、
search_mode=False（手元だけの調べ）では従来の挙動のままであること。
根拠: docs/PLAN-deepresearch-product-level.md 段 2（OSS 4・5、コミュニティ 3・8・9、製品 5）。模擬だけを使い、外へは出ない。
2026-12-25: 下見の検索・目的つきの検索語・学術の検索を問いの語で外すことは search_extras に分けた（どの入口からも使っていない。docs/design-research-renewal.md）。
リンクの生死の確認の部品（research_links）は、呼び出し元が無くなったので消した。
"""
import asyncio
import json

from app.workflows import research_source_quality as q
from app.workflows.deep_research import run_deep_research


def run(coro):
    return asyncio.run(coro)


def test_classify_primary_secondary_low():
    assert q.classify({"url": "https://arxiv.org/abs/1", "title": "x"}) == "primary"
    assert q.classify({"url": "https://docs.vendor.com/a", "title": "x"}) == "primary"
    assert q.classify({"url": "https://www.nist.gov/a", "title": "x"}) == "primary"
    assert q.classify({"url": "https://medium.com/x", "title": "x"}) == "low"
    assert q.classify({"url": "https://blog.example.com/p", "title": "Top 10 best widgets 2026"}) == "low"
    assert q.classify({"url": "https://news.example.com/p", "title": "Widget launched"}) == "secondary"
    assert q.classify({"url": "https://news.example.com/x?utm_source=a", "title": "x"}) == "low"


def test_mark_single_source_only_in_key_sections_and_only_when_one_organisation():
    sources = [{"url": "https://a.example.com/1"}, {"url": "https://b.example.com/2"}, {"url": "https://other.org/3"}]
    report = ("## エグゼクティブサマリー\n\n同じ組織だけが支持する。[1][2]独立した 2 組織が支持する。[1][3]引用の無い文。\n\n"
              "## 主要分析\n\n本文の単独の主張。[1]\n")
    out, flagged = q.mark_single_source(report, sources)
    assert out.count(q.SINGLE_MARK) == 1 and len(flagged) == 1 and flagged[0]["cited"] == [1, 2]
    assert "本文の単独の主張。[1]\n" in out                  # 要約・結論以外は触らない


def _harness(plan_inputs):
    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            plan_inputs.append((messages[-1]["content"], response_format["schema"]))
            body = {"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["alpha query", "beta query"],
                    "evaluation_criteria": [], "source_types": ["web", "academic"]}
            if "query_purposes" in response_format["schema"]["properties"]:
                body["query_purposes"] = ["概観を知る", "数値を知る"]
            return json.dumps(body)
        if name == "deep_research_assessment":
            body = {"answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 9)], "gaps": [], "contradictions": [], "next_queries": []}
            if "next_purposes" in response_format["schema"]["properties"]:
                body["next_purposes"] = []
            return json.dumps(body)
        if name == "deep_research_notes":
            return json.dumps({"notes": []})
        return "## エグゼクティブサマリー\n\n結論。[1]\n\n## 主要分析\n\n分析。[1][2]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def web(query, limit):
        return [{"title": "Top 10 best tools 2026" if i == 0 else f"T{i}", "url": f"https://site{i}.test/a", "snippet": "本文 " * 80} for i in range(5)]

    async def academic(query, limit):
        return [{"title": "Paper", "url": "https://doi.org/10.1234/abc", "snippet": "abstract " * 40, "source": "openalex"}]

    async def fetch(url, limit):
        return ("論文の本文 " * 400)[:limit] if "pdf" in url else ("page " * 200)[:limit]

    return complete, web, academic, fetch


def test_search_mode_preview_purposes_quality_oa_and_links():
    plan_inputs = []
    complete, web, academic, fetch = _harness(plan_inputs)
    resolved, checked = [], []

    async def resolve_oa(url):
        resolved.append(url)
        return "https://oa.test/paper.pdf"

    async def links(urls):
        checked.extend(urls)
        return {u: ("dead" if "site1" in u else "alive") for u in urls}

    result = run(run_deep_research("topic の論文", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, search_mode=True, search_extras=True, resolve_oa=resolve_oa, check_links=links, max_rounds=2))
    r = result["research"]
    assert "下見の検索結果" in plan_inputs[0][0] and "query_purposes" in plan_inputs[0][1]["properties"]   # 計画の前に下見
    assert r["query_purposes"]["alpha query"] == "概観を知る"
    assert r["source_quality"]["low"] >= 1 and r["source_quality"]["primary"] >= 1
    assert resolved == ["https://doi.org/10.1234/abc"]                                                    # DOI から本文の URL を引く
    assert any(s.get("fulltext_from") == "open_access" for s in result["sources"])
    assert r["links"]["checked"] == len(checked) and r["links"]["checked"] >= 1
    assert r["search_calls"] >= 5                                                                         # 下見の 1 回を数える


def test_search_mode_alone_keeps_the_plan_and_every_source_type():
    """会話・Workflow・MCP の調べ方（search_mode だけ）: 質の印と論文の本文は付き、計画の前の検索・目的の欄は無く、学術の検索は問いの語で外さない。"""
    plan_inputs, resolved = [], []
    complete, web, academic, fetch = _harness(plan_inputs)

    async def resolve_oa(url):
        resolved.append(url)
        return "https://oa.test/paper.pdf"

    r = run(run_deep_research("uv と pip の違い", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                              verify=False, search_mode=True, resolve_oa=resolve_oa, max_rounds=2))["research"]
    assert "下見" not in plan_inputs[0][0] and "query_purposes" not in plan_inputs[0][1]["properties"]
    assert resolved and r["source_quality"]["primary"] >= 1 and r["academic_gated"] is False


def test_legacy_search_mode_off_changes_nothing():
    plan_inputs = []
    complete, web, academic, fetch = _harness(plan_inputs)
    result = run(run_deep_research("topic", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, search_mode=False, max_rounds=2))
    assert "下見" not in plan_inputs[0][0] and "query_purposes" not in plan_inputs[0][1]["properties"]
    assert "source_quality" not in result["research"] and all("quality" not in s for s in result["sources"])


# ---- 2026-12-06 直し: 学術系の切り分け・質×関連の並び・検索語の重複 ----

def test_academic_search_only_for_academic_questions():
    from app.workflows import research_relevance as rr

    assert rr.is_academic_question("MXene の遮蔽に関する論文の動向") and rr.is_academic_question("meta-analysis of statins")
    assert not rr.is_academic_question("uv・pip・Poetry・conda の比較") and not rr.is_academic_question("研究開発の進め方")
    for query, expect_academic_calls in (("uv と pip の違い", False), ("AI コーディング支援の生産性の論文", True)):
        calls = []
        plan_inputs = []
        complete, web, academic, fetch = _harness(plan_inputs)

        async def tracking_academic(q, limit, _calls=calls):
            _calls.append(q)
            return await academic(q, limit)

        result = run(run_deep_research(query, complete=complete, web_search=web, academic_search=tracking_academic, page_fetch=fetch,
                                       verify=False, search_mode=True, search_extras=True, max_rounds=2))
        assert bool(calls) is expect_academic_calls
        assert result["research"]["academic_gated"] is (not expect_academic_calls)


def test_ranking_is_quality_times_relevance_not_quality_alone():
    from app.workflows import research_relevance as rr

    sources = [{"title": "METR: Image Watermarking", "url": "https://arxiv.org/abs/1", "source": "arxiv", "snippet": "watermark " * 30},
               {"title": "uv vs pip speed benchmark", "url": "https://docs.example.com/uv", "snippet": "uv pip install benchmark speed " * 10},
               {"title": "uv pip", "url": "https://medium.com/x", "snippet": "uv pip install benchmark speed " * 10}]

    async def ranker(query, texts, keep):   # reranker の模擬: 語が重なる物ほど高い
        return [float(sum(w in t.lower() for w in ("uv", "pip", "benchmark"))) for t in texts]

    method = run(rr.rank("uv pip benchmark", sources, ranker=ranker))
    assert method == "reranker"
    order = sorted(sources, key=lambda s: -rr.rank_key(s))
    assert order[0]["url"].startswith("https://docs.example.com") and order[-1]["url"].startswith("https://arxiv.org")   # 無関係な一次は先頭に出ない
    assert sources[2]["quality"] == "low" and rr.rank_key(sources[2]) < rr.rank_key(sources[1])


def test_relevance_falls_back_to_embedding_then_lexical():
    from app.workflows import research_relevance as rr

    async def none_ranker(query, texts, keep):
        return None

    async def embed(texts):
        return [[1.0, 0.0] if "uv" in t else [0.0, 1.0] for t in texts]

    srcs = [{"title": "uv guide", "snippet": "uv"}, {"title": "other", "snippet": "zzz"}]
    scores, method = run(rr.relevance("uv", srcs, embed, none_ranker))
    assert method == "embedding" and scores[0] > scores[1]
    scores, method = run(rr.relevance("uv guide", srcs, None, none_ranker))
    assert method == "lexical" and scores[0] > scores[1]


def test_dedupe_queries_by_embedding_and_lexical():
    from app.workflows import research_relevance as rr

    async def embed(texts):
        return [[1.0, 0.0, 0.0] if "uv" in t else [0.0, 1.0, 0.0] if "conda" in t else [0.0, 0.0, 1.0] for t in texts]

    hist: list = []
    kept, dropped = run(rr.dedupe_queries(["uv speed", "uv install time", "conda env"], hist, embed))
    assert kept == ["uv speed", "conda env"] and dropped == 1
    kept2, dropped2 = run(rr.dedupe_queries(["conda env", "poetry lock"], hist, embed))
    assert kept2 == ["poetry lock"] and dropped2 == 1
    hist2: list = []
    kept3, _ = run(rr.dedupe_queries(["python package manager comparison", "python package manager comparison"], hist2, None))
    assert len(kept3) == 1


def test_a_japanese_query_and_its_translation_are_both_searched():
    """目的: 日本語の検索語とその英訳を、意味が近いからと 1 つにまとめないこと。同じ言語の言い換えの重なりは、今までどおり落とす。
    根拠: 2026-12-25 の実測。手元の埋め込み（bge-m3）で日英の 6 組中 1 組が類似 0.917 で、しきい値 0.9 を超えて捨てられていた。日英の結果はほぼ重ならない（71 → 130 ドメイン）。
    対象: research_relevance.dedupe_queries。評価: どれも同じ向きのベクトルでも日英は両方残り、日本語どうしは 1 つになる。"""
    from app.workflows import research_relevance as rr

    async def embed(texts):
        return [[1.0, 0.0] for _ in texts]

    for used in (embed, None):
        kept, dropped = run(rr.dedupe_queries(["AIエージェント 決済 認証", "AI agent payment authentication", "AIエージェント 決済 認証"], [], used))
        assert kept == ["AIエージェント 決済 認証", "AI agent payment authentication"] and dropped == 1


def test_user_selected_academic_only_is_not_removed_by_query_heuristic():
    # This public question is scholarly despite not matching the built-in
    # words, and the owner explicitly selected the academic-only source.
    query = "Empirical studies comparing cross-company and within-company software effort and Web cost estimation"
    from app.workflows.research_relevance import is_academic_question

    assert not is_academic_question(query)
    complete, _, academic, fetch = _harness([])
    web_calls = []

    async def unavailable_web(q, limit):
        web_calls.append(q)
        return []

    result = run(run_deep_research(query, complete=complete, web_search=unavailable_web, academic_search=academic,
                                  page_fetch=fetch, verify=False, search_mode=True, search_extras=True,
                                  requested_source_types=["academic"], preserve_academic_only=True, max_rounds=2))
    assert result["research"]["academic_gated"] is False
    assert result["research"]["plan"]["source_types"] == ["academic"]
    assert result["sources"] and {row["source"] for row in result["sources"]} == {"openalex"}
    assert not web_calls



def test_noninteractive_source_list_does_not_override_the_heuristic():
    query = "Empirical studies comparing cross-company and within-company software effort"
    complete, web, _, fetch = _harness([])
    academic_calls = []

    async def forbidden_academic(q, limit):
        academic_calls.append(q)
        return []

    result = run(run_deep_research(query, complete=complete, web_search=web, academic_search=forbidden_academic,
                                  page_fetch=fetch, verify=False, search_mode=True, search_extras=True,
                                  requested_source_types=["academic"], max_rounds=2))
    assert result["research"]["academic_gated"] is True
    assert not academic_calls
