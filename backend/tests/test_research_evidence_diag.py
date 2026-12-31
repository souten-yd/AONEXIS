"""Aggregate selection diagnostics; synthetic routes and no external traffic."""
import asyncio
from types import SimpleNamespace

import pytest

from app.security.offline import confidential_scope, enter_confidential, external_guard, ExternalResearchBlocked
from app.workflows import chat_router as cr, research_evidence_diag as rd
from tests.research_fakes import FakeLlm
from tests.test_research_explicit_ledger import answered_by, pay_no_attention_to_vectors, stub

@pytest.mark.parametrize("mode", ["normal", "short", "late_lock", "guard_denied", "guard_locks", "mixed", "direct"])
def test_route_counts_and_final_gate(monkeypatch, mode):
    stub(monkeypatch)
    answered_by(monkeypatch, FakeLlm(outline={"kinds": ["academic"]}, verdict=lambda _claim: "N"))
    pay_no_attention_to_vectors(monkeypatch)
    url = "https://mock-paper.test/edition"
    text = ("Synthetic example to evaluate research pipeline accounting. " * 30).strip()
    final = False
    guard_after_final = []
    async def search(*args, **kwargs):
        return [{"title": "Synthetic paper", "url": url, "snippet": "Short abstract", "meta": {"oa_urls": [url]}}]
    async def page(*args, **kwargs):
        return "too short" if mode == "short" else text
    async def web(*args, **kwargs):
        return await search()
    monkeypatch.setattr(cr.ext, "search", search)
    monkeypatch.setattr(cr, "_page_text", page)
    monkeypatch.setattr(cr, "_web_results", web)
    def progress(phase, label, iteration, details):
        nonlocal final
        if phase == "verify":
            final = True
            if mode == "late_lock":
                enter_confidential()
    def guard():
        if final:
            guard_after_final.append(True)
            if mode == "guard_denied":
                raise ExternalResearchBlocked("synthetic late revocation")
            if mode == "guard_locks":
                enter_confidential()
    async def run():
        body = cr.SearchBody(
            query="Synthetic academic topic" + (" https://direct.test/example" if mode == "direct" else ""),
            mode="deep", base_url="http://127.0.0.1:9/v1", model="synthetic",
            source_types=["academic", "web"] if mode == "mixed" else ["academic"],
            level="thorough", shape="auto", max_rounds=1, max_search_calls=1,
            plan_override={"objective":"Synthetic academic topic", "sub_questions":["method", "result"],
                           "search_queries":["synthetic alpha", "synthetic beta"], "source_types":["academic"]},
        )
        with external_guard(guard):
            return await cr._deep_search(body, progress)
    result = asyncio.run(run())
    assert result["report"] and result["sources"]
    diag = result["research"].get("evidence_stages")
    if mode in ("normal", "short"):
        assert diag["discovered_rows"] == diag["read_scheduled_sources"] == 1
        assert diag["selected"]["rows"] == 1
        assert diag["selected"]["admitted_text_prefix_rows"] == int(mode == "normal")
        assert diag["admitted_text_sources"] == int(mode == "normal")
        assert diag["receipt_attestation"] == "not_available"
        assert diag["edition_attestation"] == diag["facet_attestation"] == "not_measured"
        assert url not in repr(diag) and text not in repr(diag) and "Short abstract" not in repr(diag)
    else:
        assert diag is None
    if mode in ("guard_denied", "guard_locks"):
        assert guard_after_final

def test_set_deltas_and_unverified_prefix():
    rows = [{"key": str(i), "round": 1, "own": False, "snippet": f"text {i}"} for i in range(4)]
    g = SimpleNamespace(sources=rows, by_key={r["key"]:r for r in rows},
                        texts={r["key"]:r["snippet"]+" more" for r in rows}, _tried=set())
    before = rd.snapshot(g, rows[:3])
    after = rd.snapshot(g, [rows[1], dict(rows[2], snippet="different"), rows[3]])
    assert rd.stage(before)["admitted_text_prefix_rows"] == 3
    assert rd.compare(before,after) == {
        "retained_keys": 2, "removed_keys": 1, "added_keys": 1, "retained_keys_changed_snippet": 1,
        "retained_keys_lost_admitted_prefix": 1, "removed_keys_with_admitted_prefix": 1, "added_keys_with_admitted_prefix": 1,
    }
    duplicate = rd.snapshot(g, [rows[0], rows[0]])
    assert rd.stage(duplicate)["known_gather_keys"] == rd.stage(duplicate)["admitted_text_prefix_rows"] == 0
    assert rd.stage(rd.snapshot(g, [{"key":"unknown", "snippet":"text"}]))["known_gather_keys"] == 0
    assert rd.enabled(["academic"], rows)
    with confidential_scope():
        assert not rd.final_report(["academic"], g, before, before, rows)
    assert not rd.enabled(["academic"], [dict(rows[0], own=True)])
    assert not rd.enabled(["academic"], [dict(rows[0], round=0)])
