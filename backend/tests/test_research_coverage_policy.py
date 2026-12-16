"""目的: 追加探索の純粋判定を検証する。
評価: 証拠の有効性、境界値、探索枠、許可、停止条件を合成入力で確認。
対象: file:backend/app/workflows/research_coverage_policy.py
根拠: 2026-12-16 利用者依頼。運用前に概念検証し、際限のない追加調査を防ぐ。
"""
from dataclasses import replace
import unittest

from app.workflows.research_coverage_policy import Evidence, Facet, Gate, Stop, Support, evaluate


PLAN = (Facet("required", 4, True), Facet("optional", 1))
GATE = Gate(automatic_enabled=True, scope_authorized=True, exploration_calls_left=7, fresh_candidate=True)
DIRECT = Evidence("required", "original", Support.DIRECT)


class Coverage(unittest.TestCase):
    def test_exact_threshold_and_no_document_floor(self):
        verdict = evaluate(PLAN, (DIRECT,), GATE)
        self.assertEqual((verdict.earned, verdict.possible), (8, 10))
        self.assertEqual(verdict.displayed_percent, 80)
        self.assertEqual(verdict.reason, Stop.SATISFIED)
        self.assertEqual(verdict.gaps, ("optional",))

    def test_partial_and_duplicate_never_complete(self):
        ev = Evidence("required", "origin", Support.PARTIAL)
        result = evaluate(PLAN, (ev,) * 100, GATE)
        self.assertEqual(result.displayed_percent, 40)
        self.assertEqual(result.essential_gaps, ("required",))
        self.assertEqual(result.reason, Stop.PROPOSE)

    def test_essential_gap_even_when_aggregate_suffices(self):
        plan = (Facet("required", 1, True), Facet("optional", 8))
        result = evaluate(plan, (Evidence("optional", "first", Support.DIRECT),), GATE)
        self.assertEqual(result.displayed_percent, 88)
        self.assertEqual(result.reason, Stop.PROPOSE)

    def test_conflict_does_not_disappear_with_copies(self):
        contradictory = Evidence("optional", "conflicting", Support.NONE, conflict=True)
        supportive = Evidence("optional", "copy", Support.DIRECT)
        result = evaluate(PLAN, (DIRECT, contradictory, *([supportive] * 50)), GATE)
        self.assertEqual(result.displayed_percent, 80)
        self.assertEqual(result.conflicts, ("optional",))
        self.assertEqual(result.reason, Stop.PROPOSE)

    def test_hard_stops_no_calls(self):
        variants = (
            ({"automatic_enabled": False}, Stop.AUTOMATIC_DISABLED),
            ({"scope_authorized": False}, Stop.NOT_AUTHORIZED),
            ({"scope_authorized": 1}, Stop.NOT_AUTHORIZED),
            ({"cancelled": True}, Stop.CANCELLED),
            ({"deadline_reached": True}, Stop.DEADLINE),
            ({"extra_rounds_used": 1}, Stop.BUDGET),
            ({"extra_calls_used": 3}, Stop.BUDGET),
            ({"exploration_calls_left": 0}, Stop.BUDGET),
            ({"fresh_candidate": False}, Stop.NO_NEW_CANDIDATE),
        )
        for changes, reason in variants:
            with self.subTest(changes=changes):
                r = evaluate(PLAN, (), replace(GATE, **changes))
                self.assertEqual((r.reason, r.max_ledger_calls), (reason, 0))

    def test_calls_bounded_by_round_and_exploration_ledger(self):
        for remaining, used, cap in [(20, 0, 3), (20, 2, 1), (2, 0, 2)]:
            with self.subTest(remaining=remaining, used=used):
                gate = replace(GATE, exploration_calls_left=remaining, extra_calls_used=used)
                self.assertEqual(evaluate(PLAN, (), gate).max_ledger_calls, cap)

    def test_invalid_inputs_fail(self):
        for plan, evidence, gate in [
            ((), (), GATE), (PLAN + PLAN, (), GATE),
            (PLAN, (replace(DIRECT, facet_id="added_later"),), GATE),
            (PLAN, (replace(DIRECT, support=2),), GATE),
            (PLAN, (), replace(GATE, exploration_calls_left=-1)),
        ]:
            with self.subTest(plan=plan, evidence=evidence):
                with self.assertRaises(ValueError):
                    evaluate(plan, evidence, gate)
