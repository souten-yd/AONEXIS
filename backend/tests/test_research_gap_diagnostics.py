"""目的: 自動の補足探索と管理者向けの内容なし診断をつなぐ。
評価: 合成検索の前後比較、探索回数、保護時・情報源別の制約。
対象: file:backend/app/workflows/research_gap_diagnostics.py
"""
import asyncio
import time
from unittest.mock import patch

import pytest

from app.diagnostics import research
from app.workflows.research_coverage_policy import Evidence, Facet, Gate, Support, evaluate
from app.workflows.research_gap_diagnostics import record_outcome
from app.workflows.research_gap_executor import Candidate, SupplementalPass
from app.workflows.research_verify import BudgetLedger, VERIFY_STAGES


@pytest.mark.parametrize("private", [False, True, None])
def test_gap_then_diagnostic_uses_only_authorized_callbacks_and_keeps_no_raw_data(private):
    asyncio.run(_exercise(private))


async def _exercise(private):
    facets = (Facet("required", 3, True), Facet("optional", 1))
    evidence = (Evidence("optional", "synthetic-primary", Support.DIRECT),)
    observed = []
    secret = "diagnostic-canary-not-a-real-document"

    async def fake_search(query, k):
        observed.append(query)
        return [{"text": secret, "url": "https://example.invalid/only-synthetic", "k": k}]

    budget = BudgetLedger(48)
    reserved_before = {kind: budget.left(kind) for kind in VERIFY_STAGES}
    result = await SupplementalPass().run(
        facets=facets, evidence=evidence,
        candidates=(Candidate("required", "web", secret), Candidate("required", "rag", "local lookup")),
        routes={"web": fake_search, "rag": fake_search},
        authorized_now=lambda _: True, private=private, seen=set(),
        external_allowed_now=lambda: True,
        deadline=time.monotonic() + 1, ledger=budget, cancelled=lambda: False,
    )
    expected = [secret, "local lookup"] if private is False else ["local lookup"]
    assert observed == expected
    assert {kind: budget.left(kind) for kind in VERIFY_STAGES} == reserved_before
    after = evaluate(facets, evidence + (Evidence("required", "new-primary", Support.DIRECT),), Gate())
    with patch.object(research.store, "record") as store:
        await record_outcome(result, public_clearance=(private is False), after=after, after_facets=facets, gap_kinds=("missing", secret))
        if private is not False:
            store.assert_not_called()
            return
        stored = store.call_args.kwargs
        assert (stored["before_percent"], stored["after_percent"]) == (25, 100)
        assert stored["required_gaps"] == 1 and stored["additional_calls"] == 2
        assert stored["gap_kinds"] == ["missing"]
        assert secret not in repr(stored) and "example.invalid" not in repr(stored)


    with patch.object(research.store, "record") as store:
        renamed = (Facet("different", 3, True), facets[1])
        await record_outcome(result, public_clearance=True, after=after, after_facets=renamed)
        assert store.call_args.kwargs["after_percent"] is None
        assert store.call_args.kwargs["disposition"] == "assessment_unavailable"
