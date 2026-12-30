"""Public academic selection observations only; no acquisition or facet attestation."""
from __future__ import annotations
import hashlib

def enabled(allowed, sources):
    from app.security.offline import in_confidential_scope
    return (not in_confidential_scope() and set(allowed) == {"academic"}
            and bool(sources)
            and all(s.get("own") is False and type(s.get("round")) is int and s["round"] > 0 for s in sources))

def final_report(allowed, gather, usable, selected, final_sources):
    # Recheck the current scope AND existing dynamic policy guard at the only new emission.
    # It may reject or transition the context to confidential after the writer ran.
    if usable is None or selected is None or not enabled(allowed, gather.sources):
        return {}
    if not enabled(allowed, final_sources):
        return {}
    from app.security.offline import check_external_guard
    try:
        check_external_guard()
    except Exception:
        # Diagnostics are optional; leave the existing response/error path unchanged.
        return {}
    if not enabled(allowed, gather.sources) or not enabled(allowed, final_sources):
        return {}
    return {"evidence_stages": report(gather, usable, selected, snapshot(gather, final_sources))}

def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

def snapshot(gather, sources):
    # Only known, in-process gather keys are comparable; not canonical identity.
    keys, body_bound, seen = {}, set(), set()
    for source in sources:
        key = source.get("key")
        if not isinstance(key, str) or key not in gather.by_key:
            continue
        if key in seen:  # ambiguous duplicate: never present as retained/bound
            keys.pop(key, None)
            body_bound.discard(key)
            continue
        seen.add(key)
        snippet = str(source.get("snippet") or "")
        try:
            keys[key] = _sha(snippet)
        except UnicodeEncodeError:
            continue
        text = gather.texts.get(key)
        # Current main stores accepted text, not a fetch receipt. This is only prefix equality.
        if text and snippet and text.startswith(snippet):
            body_bound.add(key)
    return keys, body_bound, len(sources)

def stage(snap):
    keys, bound, total = snap
    return {"rows": total, "known_gather_keys": len(keys),
            "unidentified_or_duplicate_rows": total-len(keys),
            "admitted_text_prefix_rows": len(bound)}

def compare(before, after):
    old, old_bound, _ = before
    new, new_bound, _ = after
    retained = old.keys() & new.keys()
    return {"retained_keys": len(retained),
            "removed_keys": len(old.keys()-new.keys()),
            "added_keys": len(new.keys()-old.keys()),
            "retained_keys_changed_snippet": sum(old[k] != new[k] for k in retained),
            "retained_keys_lost_admitted_prefix": len((old_bound-new_bound) & retained),
            "removed_keys_with_admitted_prefix": len(old_bound-new.keys()),
            "added_keys_with_admitted_prefix": len(new_bound-old.keys())}

def report(gather, usable, selected, final):
    # Internal keys and hashes die here; only aggregate numeric counts or fixed statuses leave.
    return {"discovered_rows": len(gather.sources), "read_scheduled_sources": len(gather._tried),
            "admitted_text_sources": len(gather.texts), "receipt_attestation": "not_available",
            "usable": stage(usable), "selected": stage(selected), "final": stage(final),
            "usable_to_selected": compare(usable, selected), "selected_to_final": compare(selected, final),
            "edition_attestation": "not_measured", "facet_attestation": "not_measured"}
