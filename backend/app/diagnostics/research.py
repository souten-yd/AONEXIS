"""Bounded, content-free Deep Research diagnostics for the existing admin report."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from app.diagnostics import store

KIND = "deep_research_coverage"
DISPOSITIONS = frozenset({
    "satisfied", "not_authorized", "automatic_disabled", "budget", "no_new_candidate",
    "cancelled", "deadline", "completed", "no_gain", "error", "assessment_unavailable",
})
SOURCE_KINDS = frozenset({"web", "academic", "local", "knowledge", "github", "paper", "rag", "local_code", "patent", "market"})
GAP_KINDS = frozenset({"missing", "partial", "wrong_scope", "stale", "conflicting", "unverified", "unknown"})


def _number(value: object, maximum: int) -> bool:
    return type(value) is int and 0 <= value <= maximum


def _choices(value: object, choices: frozenset[str]) -> list[str] | None:
    if not isinstance(value, (tuple, list)) or len(value) > len(choices):
        return None
    if any(type(item) is not str or item not in choices for item in value):
        return None
    return sorted(set(value))


def _fields(*, disposition: object, before_percent: object, after_percent: object,
            required_gaps: object, conflicts: object, additional_calls: object,
            source_kinds: object, gap_kinds: object) -> dict | None:
    if (type(disposition) is not str or disposition not in DISPOSITIONS
            or not _number(before_percent, 100)
            or (after_percent is not None and not _number(after_percent, 100))
            or not _number(required_gaps, 32) or not _number(conflicts, 32)
            or not _number(additional_calls, 3)):
        return None
    sources = _choices(source_kinds, SOURCE_KINDS)
    gaps = _choices(gap_kinds, GAP_KINDS)
    if sources is None or gaps is None:
        return None
    return {"disposition": disposition, "before_percent": before_percent, "after_percent": after_percent,
            "required_gaps": required_gaps, "conflicts": conflicts, "additional_calls": additional_calls,
            "source_kinds": sources, "gap_kinds": gaps}


def record(*, private: bool, disposition: str, before_percent: int, after_percent: int | None,
           required_gaps: int, conflicts: int, additional_calls: int,
           source_kinds: tuple[str, ...] = (), gap_kinds: tuple[str, ...] = ()) -> None:
    """No data from private/unknown sessions. Call from a worker thread, not the event loop."""
    if private is not False:
        return
    fields = _fields(disposition=disposition, before_percent=before_percent, after_percent=after_percent,
                     required_gaps=required_gaps, conflicts=conflicts, additional_calls=additional_calls,
                     source_kinds=source_kinds, gap_kinds=gap_kinds)
    if fields is not None:
        store.record(KIND, rate_key=KIND, **fields)


def summarize(events: Iterable[dict]) -> dict:
    """Re-allowlist persisted records; report neither event IDs nor exact timestamps."""
    samples = []
    dispositions: Counter = Counter()
    source_kinds: Counter = Counter()
    gap_kinds: Counter = Counter()
    total = added_calls = improved = 0
    keys = ("disposition", "before_percent", "after_percent", "required_gaps", "conflicts",
            "additional_calls", "source_kinds", "gap_kinds")
    for event in events:
        if event.get("kind") != KIND:
            continue
        row = _fields(**{k: event.get(k) for k in keys})
        if row is None:
            continue
        total += 1
        added_calls += row["additional_calls"]
        if row["after_percent"] is not None and row["after_percent"] > row["before_percent"]:
            improved += 1
        dispositions[row["disposition"]] += 1
        source_kinds.update(row["source_kinds"])
        gap_kinds.update(row["gap_kinds"])
        if len(samples) < 50:
            samples.append(row)
    return {"schema_version": 1, "records": total, "additional_calls": added_calls,
            "improved_runs": improved, "dispositions": dict(dispositions),
            "source_kinds": dict(source_kinds), "gap_kinds": dict(gap_kinds), "recent": samples}
