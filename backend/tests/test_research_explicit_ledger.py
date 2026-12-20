"""ワークフロー共通の Deep Research 検索予算の回帰試験。

目的: 指定した正の上限を調べ方の調整後も主台帳で守り、1 回なら下見でなく資料収集に使う。
評価: 検証の補完検索も台帳に記録し、1 予算単位が複数の提供元呼び出しを含み得ることを確認する。
対象: file:backend/app/workflows/chat_router.py, file:backend/app/workflows/deep_research.py
根拠: 2026-12-20、調べ方によって明示した主台帳上限が引き上げられることを再現。全提供元は模擬。
"""
import asyncio
import json

import pytest

from app.models_mgmt import runtime_policy as rp
from app.workflows import chat_router as cr, engine, nodes, research_keys, research_verify


def _run_workflow(monkeypatch, style, configured, *, verify_fixture=False):
    calls = []
    progress = []
    followups = []
    async def prepare(*_): return {}
    async def restore(*_): return {"restore_reason": "synthetic"}
    async def web(_, q, limit, *_args):
        calls.append(q)
        if limit == 4:
            followups.append(("web", q))
        return [{"title": "Synthetic source", "url": "https://example.test/item", "snippet": "Local fixture evidence."}]
    async def academic(q, limit, *_args):
        if limit == 3:
            followups.append(("academic", q))
        return {"results": []}
    async def page(*_): return "Local fixture evidence."
    async def embed(*_): raise RuntimeError("prefer lexical in fixture")
    async def llm(*_args, response_format=None, **_kw):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({"objective": "fixture", "sub_questions": ["scope"], "source_types": ["web"],
                               "search_queries": ["red", "green", "blue", "yellow", "silver", "bronze"]})
        if name == "deep_research_assessment":
            return json.dumps({"coverage_score":0,"sufficient":False,"next_queries":[]})
        if verify_fixture:
            claim = "複合膜は44.8 dBの遮蔽効果を示した。"
            if name == "claim_atoms":
                return json.dumps({"claims": [{"text": claim, "cited": [1]}]})
            if name:
                return json.dumps({"verdict": "not_found", "quote": "", "missing_conditions": [], "reason": ""})
            return claim + "[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
        return "Fixture conclusion.\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
    async def compare(*_a, **_kw): return {"skipped_reason": "fixture", "table": None}
    async def dig(*_a, **_kw): return {"skipped_reason": "fixture", "graph": None}
    async def links(*_): return {}
    from app.workflows import external_search, rag, research_compare, research_concepts, research_links
    current = rp.get_policy()
    limits = research_keys.limits()
    monkeypatch.setattr(research_keys, "limits", lambda: {**limits, "dr_style":style, "dr_compare_auto":0, "dr_dig_auto":0})
    monkeypatch.setattr(research_keys, "flag", lambda k: k == "dr_search")
    monkeypatch.setattr(rp, "get_policy", lambda: current.model_copy(update={
        "deep_research":current.deep_research.model_copy(update={"auto_from_context":False})}))
    monkeypatch.setattr(rp, "prepare_deep_research_context", prepare)
    monkeypatch.setattr(rp, "restore_deep_research_context", restore)
    monkeypatch.setattr("app.models_mgmt.runtime_provider.resolve_target", lambda b,m: (b,m))
    monkeypatch.setattr(engine, "_load_secrets", lambda: {})
    monkeypatch.setattr(cr, "_llm", llm)
    monkeypatch.setattr(cr, "_web_results", web)
    monkeypatch.setattr(cr, "_page_text", page)
    monkeypatch.setattr(external_search, "federated", academic)
    monkeypatch.setattr(rag, "_embed_batched", embed)
    monkeypatch.setattr(research_links, "check_links", links)
    monkeypatch.setattr(research_compare, "run_compare", compare)
    monkeypatch.setattr(research_concepts, "run_dig", dig)
    monkeypatch.setattr(research_verify, "save_deep_result", lambda *_a, **_kw: None)
    monkeypatch.setattr(nodes, "report_progress", lambda label, *_: progress.append(label))
    config = {"topic":"複合膜の実験論文" if verify_fixture else "fixture", "depth":"quick",
              "sources":"web,academic" if verify_fixture else "web", "max_search_calls":configured}
    result = asyncio.run(nodes.node_deep_research(config, {}))
    return result, calls, progress, followups


@pytest.mark.parametrize(("style", "configured", "expected"), [
    (1, 2, 2), (2, 2, 2), (3, 2, 2), (4, 2, 2), (5, 2, 2),
    (4, 1, 1), (4, 8, 8), (2, 24, 14), (4, 0, 10), (2, 0, 8),
])
def test_workflow_explicit_main_ledger_cap(monkeypatch, style, configured, expected):
    result, calls, progress, _ = _run_workflow(monkeypatch, style, configured)
    report = result["research"]
    assert report["budget"]["after"]["calls"] == expected
    assert report["search_budget"]["total"] == expected
    assert len(calls) == sum(report["search_budget"]["used"].values())
    assert len(calls) <= expected
    # The sole unit is reserved for evidence, not the optional pre-plan preview.
    assert any("下見の検索" in p for p in progress) is (configured != 1)
    assert result["count"] == 1
    if configured in (1, 2):
        assert len(calls) == configured

def test_workflow_real_verification_spends_main_ledger_and_can_call_both_providers(monkeypatch):
    result, _, _, followups = _run_workflow(monkeypatch, 4, 10, verify_fixture=True)
    ledger = result["research"]["search_budget"]
    assert ledger["total"] == 10
    assert ledger["used"]["gap_fill"] > 0
    assert 0 < sum(ledger["used"].values()) <= ledger["total"]
    assert followups and {kind for kind, _ in followups} == {"web", "academic"}
    assert len(followups) == 2 * ledger["used"]["gap_fill"]
    for q in {q for _, q in followups}:
        assert [(kind, query) for kind, query in followups if query == q] == [("web", q), ("academic", q)]
