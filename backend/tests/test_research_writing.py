"""Deep Research 段 3（書き方）の回帰試験。

目的: 問いの種類の判定・種類ごとの章の指示・必須の章（限界と反対の見方・洞察）・構造の診断が働くこと、
writing_mode=False では従来の 6 章のままであること（物差しで入・切を比べるため）。
根拠: docs/PLAN-deepresearch-product-level.md 段 3（製品 7・8・9、コミュニティ 7、OSS 9）。模擬の LLM だけを使い、外へは出ない。
"""
import asyncio
import json

import pytest

from app.workflows import research_writing as rw
from app.workflows.deep_research import run_deep_research


def run(coro):
    return asyncio.run(coro)


@pytest.mark.parametrize("query,kind", [
    ("Strata と llama.cpp の違いを比較して", "compare"), ("AI の著作権は問題か、賛否を整理", "controversy"),
    ("銅箔の吸収損失は何dBか", "numeric"), ("主な電波吸収材の種類を一覧にして", "list"), ("量子コンピュータとは何か", "overview"),
])
def test_classify_question(query, kind):
    assert rw.classify_question(query) == kind


def test_section_specs_always_have_limits_insight_and_confidence():
    for kind in rw.KINDS:
        specs = dict(rw.section_specs(kind))
        assert rw.LIMITS_TITLE in specs and rw.INSIGHT_TITLE in specs and "確信度" in specs["エグゼクティブサマリー"]
        assert "反対" in specs[rw.LIMITS_TITLE]
    assert "表" in dict(rw.section_specs("compare"))["主要分析"] and "両方" in dict(rw.section_specs("controversy"))[rw.LIMITS_TITLE]


def test_structure_report_detects_gaps():
    good = ("## エグゼクティブサマリー\n\n結論。[1]\n確信度: 中。最大の不確かさ: 範囲。\n\n## 主要分析\n\n| 対象 | 軸 |\n|---|---|\n| A | 1[1] |\n\n"
            f"## {rw.INSIGHT_TITLE}\n\n" + "比較から言える。" * 20 + f"\n\n## {rw.LIMITS_TITLE}\n\n" + "反対の見方がある。[2][3]" * 10 + "\n")
    r = rw.structure_report(good, "compare")
    assert r["has_confidence"] and r["has_biggest_uncertainty"] and r["has_table"] and r["has_limits_section"] and r["has_insight_section"]
    assert r["limits_cited_sources"] == 2
    bad = rw.structure_report("## エグゼクティブサマリー\n\n結論のみ。[1]\n", "compare")
    assert not bad["has_confidence"] and not bad["has_table"] and not bad["has_limits_section"] and bad["table_expected"]


def _run(writing_mode, query):
    prompts = []

    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["q1", "q2"], "evaluation_criteria": [], "source_types": ["web"]})
        if name == "deep_research_assessment":
            return json.dumps({"answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 9)], "gaps": [], "contradictions": [], "next_queries": []})
        prompts.append(messages[-1]["content"])
        return "## 章\n\n本文である。[1][2]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def web(q, limit):
        return [{"title": f"T{i}", "url": f"https://s{i}.test/a", "snippet": "本文 " * 80} for i in range(4)]

    async def academic(q, limit):
        return []

    async def fetch(url, limit):
        return "page " * 100

    result = run(run_deep_research(query, complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                   verify=False, writing_mode=writing_mode, max_rounds=2))
    return result, prompts


def test_writing_mode_adds_sections_and_diagnostic_and_off_keeps_six():
    result, prompts = _run(True, "AとBを比較して")
    m = result["research"]["citation_metrics"]
    assert m["section_count"] == 7 and m["writing"]["kind"] == "compare"
    assert any("確信度" in p and "章だけを書いて" in p for p in prompts)
    off, _ = _run(False, "AとBを比較して")
    assert off["research"]["citation_metrics"]["section_count"] == 6 and "writing" not in off["research"]["citation_metrics"]
