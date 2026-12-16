"""目的: Deep Research 診断の内容漏洩防止と一括抽出を確認する。
対象: file:backend/app/diagnostics/research.py
"""
from unittest.mock import patch

from app.diagnostics import research

PUBLIC = {"private": False, "disposition": "completed", "before_percent": 60, "after_percent": 90,
          "required_gaps": 2, "conflicts": 0, "additional_calls": 3,
          "source_kinds": ("web", "web", "paper"), "gap_kinds": ("missing",)}


def test_record_uses_existing_bounded_store_only_for_explicit_nonprivate():
    with patch.object(research.store, "record") as store:
        for private in (True, None, 0):
            research.record(**(PUBLIC | {"private": private}))
        for overwrite in ({"source_kinds": ("https://private.invalid/topic",)},
                          {"gap_kinds": ("source query",)}, {"before_percent": True},
                          {"additional_calls": 4}, {"disposition": "sensitive-text"}):
            research.record(**(PUBLIC | overwrite))
        store.assert_not_called()
        research.record(**PUBLIC)
        kind, = store.call_args.args
        assert kind == research.KIND
        assert store.call_args.kwargs["rate_key"] == research.KIND
        assert store.call_args.kwargs["source_kinds"] == ["paper", "web"]
        assert "private" not in store.call_args.kwargs


def test_report_summary_revalidates_each_event_drops_unexpected_fields_and_caps_samples():
    allowed = {k: v for k, v in PUBLIC.items() if k != "private"}
    event = {"kind": research.KIND, **allowed, "ts": 1, "query": "private canary", "url": "private URL"}
    summary = research.summarize([event] * 51 + [event | {"disposition": "illegal value"}])
    assert summary["records"] == 51
    assert summary["improved_runs"] == 51
    assert summary["additional_calls"] == 153
    assert summary["dispositions"] == {"completed": 51}
    assert summary["source_kinds"] == {"paper": 51, "web": 51}
    assert summary["gap_kinds"] == {"missing": 51}
    assert len(summary["recent"]) == 50
    assert "private" not in str(summary)
    assert "ts" not in summary["recent"][0]


def test_existing_admin_export_includes_redacted_research_json_and_markdown(admin_client, tmp_path, monkeypatch):
    from app.diagnostics import journal, selftest, store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(journal, "cached_summary", lambda hours=72.0: {
        "hours": hours, "restarts": [], "unit_failures": [], "oom_kills": []})
    monkeypatch.setattr(selftest, "_failed_units", lambda: (True, "なし"))
    research.record(**(PUBLIC | {"private": True}))
    research.record(**PUBLIC)
    r = admin_client.get("/api/v1/diagnostics/report?format=json")
    assert r.status_code == 200, r.text
    data = r.json()
    assert "version" in data
    assert data["deep_research"]["records"] == 1
    assert data["deep_research"]["recent"][0]["after_percent"] == 90
    md = admin_client.get("/api/v1/diagnostics/report?format=md")
    assert md.status_code == 200, md.text
    assert "Deep Research 追加探索（内容なし）" in md.text and "記録 1 件" in md.text
