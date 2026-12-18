"""Deep Research「求めていることのブレスト」（research_brainstorm・設定 dr_intent）の試験。

目的: 計画の前に意図の仮説（基準・前提・形・概念・聞きたいこと）を広げ、重要度の上位だけを計画へ流し込むこと。LLM は 2 回以内・検索は 2 本以内で、
空の返事は再試行すること。守る資料・秘密の会話・外部調査の禁止では検索しないこと。前提は計画の確認に出し、報告の冒頭に書くこと。切（既定）なら何も変わらないこと。
根拠: 2026-12-18 利用者「一旦ユーザが求めていることをブレストして、それに対して調査をかける」（docs/design-research-shape.md §2.5）。LLM・検索は偽物。
対象: file:backend/app/workflows/research_brainstorm.py, file:backend/app/workflows/research_llm.py, route:ext-research-search
"""
import asyncio
import json

from app.security import offline
from app.workflows import research_brainstorm as rb
from app.workflows import research_plan_confirm as rpc
from app.workflows.deep_research import revise_plan, run_deep_research
from tests.test_research_search_stage import _harness


def run(coro):
    return asyncio.run(coro)


HYP = {"topic": "家庭用エアコン", "candidates": [
    {"perspective": "初めて買う人", "goal": "寝室用を 1 台選ぶ", "criteria": [{"text": "電気代", "explicit": False}, {"text": "冷房能力", "explicit": True}],
     "assumptions": ["6〜8 畳の寝室・関東"], "shape": "compare", "concepts": ["APF"], "questions": ["予算は"], "importance": 5},
    {"perspective": "詳しい人", "goal": "性能差を知る", "criteria": [{"text": "電気代", "explicit": False}, {"text": "静かさ", "explicit": False}],
     "assumptions": ["標準工事込み 15 万円まで"], "shape": "dig", "concepts": ["ヒートポンプ"], "questions": [], "importance": 2}]}
CONCERN = {"points": [{"kind": "criteria", "text": "工事費", "importance": 4}, {"kind": "question", "text": "寒冷地か", "importance": 3}]}


def make(calls, hyp=HYP, empty_first=0):
    state = {"empty": empty_first}

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        name = (response_format or {}).get("name")
        calls.append((name, max_tokens))
        if name == "research_intent_hypotheses":
            if state["empty"] > 0:
                state["empty"] -= 1
                return ""
            return json.dumps(hyp)
        if name == "research_intent_concerns":
            return json.dumps(CONCERN)
        raise AssertionError(name)
    return complete


def searcher(log):
    async def web(q, limit):
        if q.endswith(rb.SEARCH_SUFFIXES):      # ブレストの検索だけ記録する（通常の調査の検索は数えない）
            log.append(q)
        return [{"title": f"{q} の記事", "url": "https://x.test/a", "snippet": "工事費が見落としがち"}]
    return web


def test_brainstorm_adopts_top_by_importance_and_stays_within_budget():
    calls, log = [], []
    rec = run(rb.brainstorm("家庭用エアコンを比べて", complete=make(calls), web_search=searcher(log)))
    assert rec["ok"] and rec["llm_calls"] == 2 and len(calls) == 2 and rec["search_calls"] == 2 and len(log) == 2
    assert log[0].startswith("家庭用エアコン")
    a = rec["adopted"]
    assert a["shape"] == "compare" and a["goal"] == "寝室用を 1 台選ぶ"
    crit = [x["text"] for x in a["criteria"]]
    assert crit[0] == "電気代" and "工事費" in crit                       # 2 つの立場が挙げた点が先頭・世の中の関心も入る
    assert a["assumptions"][0]["text"] == "6〜8 畳の寝室・関東" and any(x["text"] == "寒冷地か" for x in a["questions"])
    assert "電気代" in rb.plan_hint(a) and rb.plan_record(rec)["assumptions"]


def test_empty_reply_is_retried_with_larger_budget():
    calls = []
    rec = run(rb.brainstorm("q", complete=make(calls, empty_first=1), web_search=searcher([])))
    assert rec["ok"] and rec["llm_attempts"] == 3 and rec["llm_calls"] == 2
    assert calls[1][1] > calls[0][1] and calls[0][1] >= 12000


def test_protected_scope_does_not_search_but_still_hypothesizes(monkeypatch):
    monkeypatch.setattr(offline, "in_confidential_scope", lambda: True)
    calls, log = [], []
    rec = run(rb.brainstorm("q", complete=make(calls), web_search=searcher(log)))
    assert rec["ok"] and log == [] and rec["skipped_search"] == "protected" and rec["llm_calls"] == 1 and rec["search_calls"] == 0


def test_no_hypothesis_means_not_ok_and_falls_back():
    rec = run(rb.brainstorm("q", complete=make([], hyp={"topic": "x", "candidates": []}), web_search=None))
    assert not rec["ok"] and rb.plan_hint(rec["adopted"]) == "" if rec["adopted"] else True


def _deep(intent, allowed=True, plan_only=False, override=None):
    inputs, calls = [], []
    base, _w, academic, fetch = _harness(inputs)
    inner = make(calls)
    log = []

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        if (response_format or {}).get("name", "").startswith("research_intent"):
            return await inner(messages, max_tokens=max_tokens, response_format=response_format)
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out = run(run_deep_research("家庭用エアコンを比べて", complete=complete, web_search=searcher(log), academic_search=academic, page_fetch=fetch,
                                verify=False, intent_mode=intent, compare_allowed=allowed, plan_only=plan_only, plan_override=override))
    return out, inputs, calls, log


def test_default_off_changes_nothing():
    out, inputs, calls, log = _deep(False)
    assert calls == [] and log == [] and out["research"]["intent"] is None and "## 前提" not in out["report"]
    assert "求めていることの整理" not in inputs[0][0]


def test_on_flows_into_plan_report_and_outcome():
    out, inputs, calls, log = _deep(True)
    assert "求めていることの整理" in inputs[0][0] and "電気代" in inputs[0][0] and "6〜8 畳の寝室・関東" in inputs[0][0]
    assert out["report"].startswith("## 前提") and "6〜8 畳の寝室・関東" in out["report"].split("\n\n", 2)[1] + out["report"][:300]
    it = out["research"]["intent"]
    assert it["llm_calls"] == 2 and it["search_calls"] == 2 and it["searched"] and it["adopted"]["assumptions"]
    assert out["research"]["plan"]["intent"]["concepts"][0] == "APF"


def test_protected_on_run_skips_search():
    out, _i, calls, log = _deep(True, allowed=False)
    assert log == [] and out["research"]["intent"]["skipped_search"] == "no_search" and out["research"]["intent"]["llm_calls"] == 1


def test_plan_confirm_shows_assumptions_and_resume_does_not_redo_brainstorm():
    out, _i, calls, _l = _deep(True, plan_only=True)
    plan = out["plan"]
    text = rpc.render("q", plan, None)
    assert "**前提**" in text and "6〜8 畳の寝室・関東" in text and "**聞きたいこと**" in text and "予算は" in text
    n = len(calls)
    out2, _i2, calls2, log2 = _deep(True, override=plan)
    assert calls2 == [] and log2 == [] and out2["research"]["intent"]["resumed"] and out2["report"].startswith("## 前提")
    assert n == 2


def test_revise_plan_can_edit_assumptions_and_keeps_intent():
    plan = {"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y"], "evaluation_criteria": [], "source_types": ["web"],
            "query_purposes": [], "shape": "survey", "intent": {"assumptions": ["予算 15 万円"], "concepts": ["APF"]}}
    seen = {}

    async def complete(messages, *, max_tokens=0, response_format=None):
        seen["schema"] = response_format["schema"]
        return json.dumps({**{k: v for k, v in plan.items() if k != "intent"}, "assumptions": ["予算 20 万円"]})

    revised = run(revise_plan(plan, "予算は 20 万円", complete))
    assert "assumptions" in seen["schema"]["properties"] and revised["intent"]["assumptions"] == ["予算 20 万円"] and revised["intent"]["concepts"][0] == "APF"
