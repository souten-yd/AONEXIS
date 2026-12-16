"""目的: 架空の書庫で根拠評価・補足探索・診断の境界を検証。
対象: file:backend/app/workflows/research_gap_executor.py
"""
import asyncio
import time
from unittest.mock import patch

import pytest

from app.diagnostics import research
from app.workflows.research_coverage_policy import Facet, Gate, Stop, evaluate
from app.workflows.research_gap_diagnostics import record_outcome
from app.workflows.research_gap_executor import Anchor, Candidate, SupplementalPass, VisibleSource, anchored_evidence
from app.workflows.research_verify import BudgetLedger, VERIFY_STAGES

FACETS = (Facet("limit", 3, True), Facet("placement", 1))
OLD = VisibleSource(1, "manual-r1", "Revision 1 permits a seven-unit load.", False)
ABSTRACT = VisibleSource(2, "synopsis-r2", "The shield belongs on the inner bay.", False, frozenset({"placement"}))
MANUAL = VisibleSource(3, "manual-r2", "Revision 2 allows a five-unit load.", True, frozenset({"limit"}))
ERRATA = VisibleSource(4, "errata-r2", "Revision 2 permits only four units.", True, frozenset({"limit"}))


def selected(*docs):
    return tuple(Anchor("placement" if doc is ABSTRACT else "limit", doc.ref, doc.excerpt,
                        "conflict" if doc is ERRATA else "direct") for doc in docs)


@pytest.mark.parametrize(("docs", "percent", "required_gaps"), [
    ((ABSTRACT,), 12, ("limit",)),
    ((MANUAL, ABSTRACT), 87, ()),
    ((MANUAL, ERRATA, ABSTRACT), 12, ("limit",)),
])
def test_fixed_corpus(docs, percent, required_gaps):
    evidence = anchored_evidence(FACETS, docs, selected(*docs))
    assert evidence is not None
    decision = evaluate(FACETS, evidence, Gate())
    assert decision.displayed_percent == percent
    assert decision.essential_gaps == required_gaps
    assert bool(decision.conflicts) is (ERRATA in docs)


def test_wrong_or_unknown_version_does_not_earn_partial_credit_or_fake_conflict():
    assert anchored_evidence(FACETS, (MANUAL,), selected(OLD)) is None
    mismatch = anchored_evidence(FACETS, (OLD,), selected(OLD))
    assert mismatch is not None
    assert evaluate(FACETS, mismatch, Gate()).displayed_percent == 0
    contested = anchored_evidence(FACETS, (OLD, MANUAL), (
        Anchor("limit", OLD.ref, OLD.excerpt, "conflict"), *selected(MANUAL),
    ))
    assert contested is not None
    decision = evaluate(FACETS, contested, Gate())
    assert decision.displayed_percent == 75 and not decision.conflicts


@pytest.mark.parametrize(("case", "expected", "spent"), [
    ("public", Stop.PROPOSE, 1), ("locked", Stop.NOT_AUTHORIZED, 0),
    ("stale", Stop.NO_NEW_CANDIDATE, 0), ("expired", Stop.DEADLINE, 0),
])
def test_frozen_corpus_execution(case, expected, spent):
    async def run():
        calls = []

        async def search(q, _):
            calls.append(q)
            return [{"doc": MANUAL}]

        ledger = BudgetLedger(24)
        reserve = {stage: ledger.left(stage) for stage in VERIFY_STAGES}
        evidence = anchored_evidence(FACETS, (ABSTRACT,), selected(ABSTRACT))
        assert evidence is not None
        result = await SupplementalPass().run(
            facets=FACETS, evidence=evidence,
            candidates=(Candidate("limit", "web", "new revision load"),),
            routes={"web": search}, authorized_now=lambda _: True,
            external_allowed_now=lambda: True, private=case == "locked",
            seen={"NEW revision load"} if case == "stale" else set(),
            deadline=time.monotonic() + (-1 if case == "expired" else 2),
            ledger=ledger, cancelled=lambda: False,
        )
        assert result.decision.reason is expected
        assert len(calls) == result.calls == spent
        assert reserve == {stage: ledger.left(stage) for stage in VERIFY_STAGES}
        if result.records:
            found = result.records[0]["doc"]
            after_evidence = anchored_evidence(FACETS, (found, ABSTRACT), selected(found, ABSTRACT))
            assert after_evidence is not None
            after = evaluate(FACETS, after_evidence, Gate())
            with patch.object(research.store, "record") as record:
                await record_outcome(result, public_clearance=True, after=after, after_facets=FACETS)
                assert record.call_args.kwargs["after_percent"] == 87
                assert found.excerpt not in repr(record.call_args)
                assert calls[0] not in repr(record.call_args)
    asyncio.run(run())
