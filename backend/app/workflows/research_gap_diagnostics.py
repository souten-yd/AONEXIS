"""Connect the guarded supplement result to content-free admin diagnostics."""
import asyncio

from app.diagnostics import research

from .research_coverage_policy import Decision, Facet
from .research_gap_executor import RunOutcome


async def record_outcome(
    outcome: RunOutcome, *, public_clearance: bool, after: Decision | None,
    after_facets: tuple[Facet, ...] | None = None, gap_kinds: tuple[str, ...] = (),
) -> None:
    """Caller must affirm all contributing data are cleared, not just the chat mode."""
    if public_clearance is not True:
        return
    before = outcome.decision
    # Private output cannot be accidentally drawn from raw records, candidates or
    # error details: only bounded scalar fields and registry categories travel.
    disposition = outcome.disposition
    if after_facets != outcome.facets or (after is not None and before.possible != after.possible):
        after = None
    if disposition == "completed":
        if after is None:
            disposition = "assessment_unavailable"
        elif (after.earned <= before.earned
              and len(after.essential_gaps) >= len(before.essential_gaps)
              and len(after.conflicts) >= len(before.conflicts)):
            disposition = "no_gain"
    sources = tuple(kind for kind in outcome.source_kinds if kind in research.SOURCE_KINDS)
    safe_gaps = tuple(kind for kind in gap_kinds if kind in research.GAP_KINDS)
    await asyncio.to_thread(
        research.record, private=False, disposition=disposition,
        before_percent=before.displayed_percent,
        after_percent=after.displayed_percent if after is not None else None,
        required_gaps=len(before.essential_gaps), conflicts=len(before.conflicts),
        additional_calls=outcome.calls, source_kinds=sources,
        gap_kinds=safe_gaps,
    )
