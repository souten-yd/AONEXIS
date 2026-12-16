"""Transport-free supplemental scheduler; callers supply guarded routes and trusted evidence."""
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
import time

from .research_coverage_policy import Decision, Evidence, Facet, Gate, Stop, evaluate


class Ledger(Protocol):
    def left(self, stage: str) -> int: ...
    def take(self, stage: str) -> bool: ...


Search = Callable[[str, int], Awaitable[list[dict]]]
_KINDS = frozenset({"web", "academic", "patent", "market", "rag", "local_code", "knowledge"})
_LOCAL = frozenset({"rag", "local_code", "knowledge"})


@dataclass(frozen=True)
class Candidate:
    facet_id: str
    source_kind: str
    query: str


class SupplementalPass:
    """One instance per job; no imports of providers, fetchers or embedding services."""

    def __init__(self) -> None:
        self.started = False

    async def run(
        self, *, facets: tuple[Facet, ...], evidence: tuple[Evidence, ...],
        candidates: tuple[Candidate, ...], routes: Mapping[str, Search],
        authorized_now: Callable[[str], bool], private: bool, seen: set[str],
        deadline: float, ledger: Ledger, cancelled: Callable[[], bool],
    ) -> tuple[Decision, list[dict], int, tuple[str, ...]]:
        # Callable rights checks are invoked even after an earlier scope denial.
        # The supplied route must also enforce policy at its own outbound boundary.
        def eligible(kind: str) -> bool:
            if kind not in _KINDS or private is not False and kind not in _LOCAL:
                return False
            return kind in routes and authorized_now(kind) is True

        available = ledger.left("origin")
        stopped = evaluate(facets, evidence, Gate(exploration_calls_left=available,
                                                 scope_authorized=True, opted_in=True))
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
            opted_in=True, scope_authorized=any(eligible(kind) for kind in routes),
            cancelled=cancelled(), deadline_reached=time.monotonic() >= deadline,
            extra_rounds_used=int(self.started), exploration_calls_left=available,
            fresh_candidate=bool(pending),
        ))
        records: list[dict] = []
        calls = 0
        kinds: list[str] = []
        if verdict.reason is not Stop.PROPOSE:
            return verdict, records, calls, tuple(kinds)
        # No await before consuming the one-attempt token: concurrent callers
        # on the single job event loop cannot both enter.
        self.started = True
        for candidate, key in pending:
            remaining = deadline - time.monotonic()
            if calls >= verdict.max_ledger_calls or remaining <= 0 or cancelled():
                break
            if not eligible(candidate.source_kind):
                continue
            if not ledger.take("origin"):
                break
            calls += 1
            kinds.append(candidate.source_kind)
            seen.add(key)
            try:
                batch = await asyncio.wait_for(routes[candidate.source_kind](candidate.query, 5), remaining)
                records.extend(batch[:5])
            except asyncio.TimeoutError:
                break
            except Exception:
                # No error/query strings leave this layer. An attempted call
                # does not refund its budget. CancelledError still propagates.
                continue
        return verdict, records, calls, tuple(dict.fromkeys(kinds))


@dataclass(frozen=True)
class VisibleSource:
    ref: int
    lineage: str
    excerpt: str
    exact_primary: bool  # Derived by trusted caller; never supplied by the judge.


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
    if len(sources) != len(by_ref):
        return None
    output = []
    from .research_coverage_policy import Support

    for a in anchors:
        source = by_ref.get(a.ref)
        if (source is None or a.facet_id not in expected or not 8 <= len(a.quote.strip()) <= 300
                or a.quote not in source.excerpt[:6000] or not a.quote.strip()
                or a.verdict not in {"direct", "partial", "conflict"}):
            return None
        level = Support.DIRECT if a.verdict == "direct" and source.exact_primary is True else Support.PARTIAL
        output.append(Evidence(a.facet_id, source.lineage, level, a.verdict == "conflict"))
    return tuple(output)
