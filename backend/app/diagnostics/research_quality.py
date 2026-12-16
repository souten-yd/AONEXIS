"""Public, content-free research diagnostics contract; no runner/export transport."""
from __future__ import annotations

from collections.abc import Mapping

METRICS = (
    "required_facet_coverage", "primary_reach", "primary_support",
    "claim_support", "citation_match", "independent_corroboration",
    "contradiction_resolution",
)
COUNTS = (
    "search_calls", "citation_calls", "citation_rounds", "fetched_bodies",
    "primary_bodies_verified", "duplicates", "inapplicable", "fetch_failures",
    "new_eligible_sources", "new_supported_facets", "elapsed_ms",
)
LIMITS = ("search_calls", "citation_calls", "citation_rounds", "elapsed_ms")
STOPS = (
    "satisfied", "no_new_candidates", "no_gain", "call_limit", "round_limit",
    "deadline", "cancelled", "provider_error", "policy_denied", "unknown",
)
_MAX = 2**31 - 1


def _int(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX


def _counts(values: Mapping, keys: tuple) -> dict:
    return {key: values[key] if _int(values.get(key)) else None for key in keys}


def _score(value: object) -> dict:
    if (type(value) not in (list, tuple) or len(value) != 2
            or not all(_int(v) for v in value) or value[0] > value[1]):
        value = (None, None)
    passed, eligible = value
    return {"passed": passed, "eligible": eligible,
            "percent": round(100 * passed / eligible, 1) if eligible else None}


def build_snapshot(
    *, locked: bool, all_inputs_public: bool, profile: int, stop: str,
    metrics: Mapping, counters: Mapping, limits: Mapping,
) -> dict | None:
    """Call only with trusted clearance (not a client flag), never with raw records."""
    if locked is not False or all_inputs_public is not True:
        return None
    return {
        "schema_version": 1,
        "profile": profile if type(profile) is int and 1 <= profile <= 5 else None,
        "stop": stop if type(stop) is str and stop in STOPS else "unknown",
        "metrics": {key: _score(metrics.get(key)) for key in METRICS},
        "observed": _counts(counters, COUNTS),
        "limits": _counts(limits, LIMITS),
    }


def compare_metrics(before: Mapping, after: Mapping, *, same_frozen_items: bool) -> dict:
    """Only for repeated evaluation over identical frozen evaluation items.

    Caller verifies fixture/item identity locally, rather than exporting it.
    Different/unknown denominators cannot be mistaken for a gain.
    """
    result = {}
    for key in METRICS:
        rows = []
        for source in (before, after):
            metrics = source.get("metrics")
            row = metrics.get(key) if isinstance(metrics, Mapping) else None
            rows.append(_score((row.get("passed"), row.get("eligible")))
                        if isinstance(row, Mapping) else _score(None))
        a, b = rows
        gain = None
        if same_frozen_items is True and a["eligible"] and a["eligible"] == b["eligible"]:
            gain = round(100 * (b["passed"] - a["passed"]) / a["eligible"], 1)
        result[key] = {"before": a, "after": b, "change_pp": gain}
    return result
