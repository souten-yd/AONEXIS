"""Transport-free supplemental scheduler; callers supply guarded routes and trusted evidence."""
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import NamedTuple, Protocol
import time

from .research_coverage_policy import Decision, Evidence, Facet, Gate, Stop, evaluate


class Ledger(Protocol):
    def left(self, stage: str) -> int: ...
    def take(self, stage: str) -> bool: ...


Search = Callable[[str, int], Awaitable[list[dict]]]
_KINDS = frozenset({"web", "academic", "patent", "market", "rag", "local_code", "knowledge"})
_LOCAL = frozenset({"rag", "local_code", "knowledge"})
_MAX_FOLLOWUP_SECONDS = 30.0


@dataclass(frozen=True)
class Candidate:
    facet_id: str
    source_kind: str
    query: str


class RunOutcome(NamedTuple):
    decision: Decision
    records: list[dict]
    calls: int
    source_kinds: tuple[str, ...]
    disposition: str
    facets: tuple[Facet, ...]


class SupplementalPass:
    """One instance per job; no imports of providers, fetchers or embedding services."""

    def __init__(self) -> None:
        self.started = False

    async def run(
        self, *, facets: tuple[Facet, ...], evidence: tuple[Evidence, ...],
        candidates: tuple[Candidate, ...], routes: Mapping[str, Search],
        authorized_now: Callable[[str], bool], private: bool, seen: set[str],
        deadline: float, ledger: Ledger, cancelled: Callable[[], bool],
        external_allowed_now: Callable[[], bool] | None = None,
    ) -> RunOutcome:
        # Callable rights checks are invoked even after an earlier scope denial.
        # The supplied route must also enforce policy at its own outbound boundary.
        def eligible(kind: str) -> bool:
            if kind not in _KINDS or kind not in routes:
                return False
            if kind not in _LOCAL and (private is not False or external_allowed_now is None
                                      or external_allowed_now() is not True):
                return False
            return authorized_now(kind) is True

        deadline = min(time.monotonic() + _MAX_FOLLOWUP_SECONDS, deadline)
        available = ledger.left("origin")
        stopped = evaluate(facets, evidence, Gate(exploration_calls_left=available,
                                                 scope_authorized=True, automatic_enabled=True))
        pending: list[tuple[Candidate, str]] = []
        normalized_seen = {" ".join(q.split()).casefold() for q in seen}
        for candidate in candidates[:16]:
            query = candidate.query
            if (candidate.facet_id not in stopped.gaps or not 1 <= len(query) <= 300
                    or any(ord(c) < 32 for c in query) or "://" in query
                    or not eligible(candidate.source_kind)):
                continue
            key = " ".join(query.split()).casefold()
            if not key or key in normalized_seen:
                continue
            normalized_seen.add(key)
            pending.append((candidate, key))

        verdict = evaluate(facets, evidence, Gate(
            automatic_enabled=True, scope_authorized=any(eligible(kind) for kind in routes),
            cancelled=cancelled(), deadline_reached=time.monotonic() >= deadline,
            extra_rounds_used=int(self.started), exploration_calls_left=available,
            fresh_candidate=bool(pending),
        ))
        records: list[dict] = []
        calls = 0
        kinds: list[str] = []
        if verdict.reason is not Stop.PROPOSE:
            return RunOutcome(verdict, records, calls, tuple(kinds), verdict.reason.value, facets)
        # No await before consuming the one-attempt token: concurrent callers
        # on the single job event loop cannot both enter.
        self.started = True
        disposition = "completed"
        retained: list[tuple[str, dict]] = []
        for candidate, key in pending:
            remaining = deadline - time.monotonic()
            if cancelled():
                disposition = "cancelled"
                retained.clear()
                break
            if remaining <= 0:
                disposition = "deadline"
                break
            if calls >= verdict.max_ledger_calls:
                break
            if not eligible(candidate.source_kind):
                disposition = "not_authorized"
                continue
            if not ledger.take("origin"):
                disposition = "budget"
                break
            calls += 1
            kinds.append(candidate.source_kind)
            seen.add(key)
            try:
                batch = await asyncio.wait_for(routes[candidate.source_kind](candidate.query, 5), remaining)
                if cancelled():
                    disposition = "cancelled"
                    retained.clear()
                    break
                if not eligible(candidate.source_kind):
                    disposition = "not_authorized"
                    continue
                retained.extend((candidate.source_kind, row) for row in batch[:5])
            except asyncio.TimeoutError:
                disposition = "deadline"
                break
            except Exception:
                # No error/query strings leave this layer. An attempted call
                # does not refund its budget. CancelledError still propagates.
                disposition = "error"
                continue
        records = [row for kind, row in retained if eligible(kind)] if not cancelled() else []
        if disposition == "completed" and not records:
            disposition = "no_gain"
        return RunOutcome(verdict, records, calls, tuple(dict.fromkeys(kinds)), disposition, facets)


@dataclass(frozen=True)
class VisibleSource:
    ref: int
    lineage: str
    excerpt: str
    exact_primary: bool  # Derived by trusted caller; never supplied by the judge.
    # Eligibility is claim-specific. Missing, stale or wrong-version proof
    # must not be treated as secondary support or a real contradiction.
    applicable_facets: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Anchor:
    facet_id: str
    ref: int
    quote: str
    verdict: str


def anchored_evidence(
    facets: tuple[Facet, ...], sources: tuple[VisibleSource, ...], anchors: tuple[Anchor, ...],
) -> tuple[Evidence, ...] | None:
    """Accept only bounded verbatim anchors; no inferred evidence from source counts.

    The caller owns selection, route provenance, and any semantic adjudication.
    None means malformed/uncertain adjudication; never turn that into a trigger.
    """
    if len(sources) > 32 or len(anchors) > 64:
        return None
    by_ref = {s.ref: s for s in sources}
    expected = {f.id for f in facets}
    if (len(sources) != len(by_ref)
            or any(type(source.applicable_facets) is not frozenset
                   or not source.applicable_facets <= expected for source in sources)):
        return None
    output = []
    from .research_coverage_policy import Support

    for a in anchors:
        source = by_ref.get(a.ref)
        if (source is None or a.facet_id not in expected or not 8 <= len(a.quote.strip()) <= 300
                or a.quote not in source.excerpt[:6000] or not a.quote.strip()
                or a.verdict not in {"direct", "partial", "conflict"}):
            return None
        if a.facet_id not in source.applicable_facets:
            continue
        level = Support.DIRECT if a.verdict == "direct" and source.exact_primary is True else Support.PARTIAL
        output.append(Evidence(a.facet_id, source.lineage, level, a.verdict == "conflict"))
    return tuple(output)
