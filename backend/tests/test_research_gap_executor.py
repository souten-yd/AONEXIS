"""Synthetic guarded callbacks only; verify supplemental budget and routing gates."""
import asyncio
import time
import unittest

from app.workflows.research_coverage_policy import Facet, Stop
from app.workflows.research_gap_executor import Candidate, SupplementalPass
from app.workflows.research_verify import BudgetLedger, VERIFY_STAGES


class TestSupplemental(unittest.IsolatedAsyncioTestCase):
    async def test_private_and_budget_with_concurrency(self):
        calls = []

        async def mock(query, limit):
            calls.append(query)
            await asyncio.sleep(0)
            return [{"synthetic": query}] * (limit + 1)

        ledger = BudgetLedger(48)
        before = {phase: ledger.left(phase) for phase in VERIFY_STAGES}
        p = SupplementalPass()
        args = dict(
            facets=(Facet("one", 3, True),), evidence=(),
            candidates=(Candidate("one", "web", "never"),
                        Candidate("one", "knowledge", "duplicate"),
                        Candidate("two", "knowledge", "not a gap"),
                        *[Candidate("one", "knowledge", f"run {i}") for i in range(8)]),
            seen={"DuPliCAte"}, routes={"web": mock, "knowledge": mock},
            authorized_now=lambda _: True, private=True, deadline=time.monotonic() + 5,
            ledger=ledger, cancelled=lambda: False,
        )
        a, b = await asyncio.gather(p.run(**args), p.run(**args))
        self.assertEqual((a[0].reason, b[0].reason), (Stop.PROPOSE, Stop.BUDGET))
        self.assertEqual((a[2], b[2]), (3, 0))
        self.assertEqual(a[3], ("knowledge",))
        self.assertEqual(calls, ["run 0", "run 1", "run 2"])
        self.assertEqual(len(a[1]), 15)
        self.assertEqual(ledger.total_used, 3)
        self.assertEqual({phase: ledger.left(phase) for phase in VERIFY_STAGES}, before)

    async def test_revocation_mid_run(self):
        live = True

        async def mock(query, _):
            nonlocal live
            live = False
            return [{"synthetic": query}]

        p = SupplementalPass()
        result = await p.run(
            facets=(Facet("one", 3),), evidence=(),
            candidates=tuple(Candidate("one", "rag", f"q{i}") for i in range(5)),
            routes={"rag": mock}, authorized_now=lambda _: live,
            private=True, seen=set(), deadline=time.monotonic() + 5,
            cancelled=lambda: False, ledger=BudgetLedger(48),
        )
        self.assertEqual(result[1], [{"synthetic": "q0"}])
        self.assertEqual(result[2], 1)

    async def test_timeout_consumes_attempt_but_blocks_next(self):
        async def mock(*_):
            await asyncio.sleep(2)

        args = dict(
            facets=(Facet("one", 3),), evidence=(),
            candidates=(Candidate("one", "rag", "one"), Candidate("one", "rag", "two")),
            routes={"rag": mock}, authorized_now=lambda _: True,
            private=True, seen=set(), deadline=time.monotonic() + .03,
            ledger=BudgetLedger(48), cancelled=lambda: False,
        )
        started = time.monotonic()
        result = await SupplementalPass().run(**args)
        self.assertEqual(result[2], 1)
        self.assertLess(time.monotonic() - started, 1)

    async def test_missing_route_and_existing_cancellation(self):
        async def never(*_):
            self.fail("No route should execute")

        args = dict(
            facets=(Facet("one", 3),), evidence=(),
            candidates=(Candidate("one", "web", "one"),), routes={"web": never},
            authorized_now=lambda _: True, private=True, seen=set(),
            deadline=time.monotonic() + 5, ledger=BudgetLedger(48),
            cancelled=lambda: False,
        )
        verdict, *rest = await SupplementalPass().run(**args)
        self.assertEqual(verdict.reason, Stop.NOT_AUTHORIZED)
        self.assertEqual(rest[1], 0)
        args["cancelled"] = lambda: True
        verdict, *_ = await SupplementalPass().run(**args)
        self.assertEqual(verdict.reason, Stop.CANCELLED)


class TestAnchors(unittest.TestCase):
    def test_unknown_fabricated_or_secondary_anchor(self):
        from app.workflows.research_coverage_policy import Support
        from app.workflows.research_gap_executor import Anchor, VisibleSource, anchored_evidence

        facets = (Facet("one", 3, True),)
        quote = "The synthetic example matches."
        source = VisibleSource(1, "test-lineage", quote, False)
        self.assertIsNone(anchored_evidence(facets, (source,), (Anchor("one", 2, quote, "direct"),)))
        self.assertIsNone(anchored_evidence(facets, (source,), (Anchor("one", 1, "not in the source", "direct"),)))
        result = anchored_evidence(facets, (source,), (Anchor("one", 1, quote, "direct"),))
        self.assertEqual(result[0].support, Support.PARTIAL)
