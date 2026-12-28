"""目的: 公開規格取得 Job の要約は今回保存した原本・文書・権限に限定する。
対象: feature:knowledge, api:POST /api/v1/patents/sources/{source}/fetch
評価: synthetic PDF + real queue, mocked source and model; cancel/authority/source changes.
根拠: 旧Jobの要約を別資料へ付けない。
"""
import asyncio
from types import SimpleNamespace
import pytest

from app.knowledge import access_gate, pdf_ingest, public_standards, sources, standards, store, documents, docview
from app.jobs import service as jobs
from tests.test_knowledge_source_snapshot import isolated
from tests.test_docextract import _pdf, _text
from tests.conftest import CSRF_HEADERS


@pytest.mark.parametrize("change", ["none", "before_cancel", "before_generation", "before_body", "before_layout", "during_cancel", "generation", "policy", "body", "layout", "owner", "unchanged", "unchanged_missing", "retry_cancel", "retry_layout", "retry_existing_edit", "retry_policy", "retry_during_edit", "retry_original_missing", "retry_existing_translation"])
def test_public_source_summary_receipt(admin_client, monkeypatch, change):
    data = _pdf([_text(60, 780, 14, "SYNTHETIC SOURCE DOCUMENT")])
    source = SimpleNamespace(source="faa", designation="AC 20-115D", title="Synthetic fixture", revision="D",
        status="current", distribution="A", publisher="FAA", source_url="https://fixture.invalid/source",
        issue_date="", description="", pdf_url="https://fixture.invalid/pdf", pdf=data)
    monkeypatch.setattr(sources, "fetch", lambda *args: [{"kind":"standard", "title":"Synthetic fixture", "doc":source}])
    async def no_describe(*args, **kwargs):
        return ""
    monkeypatch.setattr(pdf_ingest, "describe_page", no_describe)
    retry = change in ("unchanged_missing", "retry_cancel", "retry_layout", "retry_existing_edit", "retry_policy", "retry_during_edit", "retry_original_missing", "retry_existing_translation")
    original_register = standards.register
    def current_job():
        return next(j for j in jobs._jobs.values() if j.kind == "patents.fetch" and j.status == "running")
    def revise_layout():
        ref = f"standards:{store.list_documents('standards')[0]['id']}"
        layout, _ = docview.load_layout(ref)
        # An ordinary layout correction, no prompt text change.
        layout["test_revision"] = "fixture revision"
        docview.write_layout(ref, layout)

    async def register(*args, **kwargs):
        if change == "retry_existing_translation":
            kwargs["extra_meta"] = {**kwargs["extra_meta"], "title_ja": "manual translation", "scope": "manual scope"}
        out = await original_register(*args, **kwargs)
        if change == "before_cancel":
            current_job().cancel_requested = True
        if change == "before_generation":
            conn = store.connect("standards")
            try:
                conn.execute("UPDATE asset_incarnations SET generation=randomblob(16)")
                conn.commit()
            finally:
                conn.close()
        if change == "before_body":
            conn = store.connect("standards")
            try:
                conn.execute("UPDATE bodies SET text='SYNTHETIC CORRECTED BODY'")
                conn.commit()
            finally:
                conn.close()
        if change == "before_layout":
            revise_layout()
        return out
    monkeypatch.setattr(standards, "register", register)
    calls = []
    async def complete(prompt, job=None):
        calls.append(prompt)
        if change == "during_cancel":
            job.cancel_requested = True
        if change == "policy":
            access_gate.reset_override()
        if change == "owner":
            from app.database import SessionLocal
            from app.models import User
            with SessionLocal() as db:
                db.get(User, job.owner_user_id).is_active = False
                db.commit()
        if change in ("generation", "body"):
            conn = store.connect("standards")
            try:
                if change == "generation":
                    conn.execute("UPDATE asset_incarnations SET generation=randomblob(16)")
                else:
                    conn.execute("UPDATE bodies SET text='SYNTHETIC NEW BODY'")
                conn.commit()
            finally:
                conn.close()
        if change == "layout":
            revise_layout()
        if retry and len(calls) == 1:
            raise RuntimeError("fixture unavailable")
        if change == "retry_cancel":
            job.cancel_requested = True
        if change == "retry_policy":
            access_gate.reset_override()
        if change == "retry_during_edit":
            public_standards.merge_meta(f"standards:{store.list_documents('standards')[0]['id']}",
                                        {"summary": "manual summary"})
        return '{"summary":"fixture summary","scope":"","title_ja":"fixture"}', "fixture"
    monkeypatch.setattr(public_standards, "_complete_local", complete)
    resp = admin_client.post("/api/v1/patents/sources/faa/fetch", json={"query":"synthetic fixture","limit":1}, headers=CSRF_HEADERS)
    assert resp.status_code == 201, resp.text
    job = jobs.get(resp.json()["job_id"])
    async def wait():
        await asyncio.wait_for(job.task, 15)
    try:
        admin_client.portal.call(wait)
    finally:
        if change == "owner":
            from app.database import SessionLocal
            from app.models import User
            with SessionLocal() as db:
                db.get(User, job.owner_user_id).is_active = True
                db.commit()
    docs = store.list_documents("standards")
    assert len(docs) == 1
    meta = documents.get_document(f"standards:{docs[0]['id']}")["meta"]
    assert bool(calls) == (change not in ("before_cancel", "before_generation", "before_body", "before_layout"))
    assert (meta.get("summary") == "fixture summary") == (change in ("none", "unchanged"))
    if change == "unchanged" or retry:
        # Ordinary user corrections before a repeat should not be overwritten.
        if change == "retry_layout":
            revise_layout()
        if change == "retry_original_missing":
            import hashlib
            store.blob_path(hashlib.sha256(data).hexdigest()).unlink()
        if change == "retry_existing_edit":
            public_standards.merge_meta(f"standards:{docs[0]['id']}", {"title_ja": "manual title"})
        again = admin_client.post("/api/v1/patents/sources/faa/fetch", json={"query":"synthetic fixture","limit":1}, headers=CSRF_HEADERS)
        assert again.status_code == 201
        job = jobs.get(again.json()["job_id"])
        admin_client.portal.call(wait)
        expected_calls = 2 if change in ("unchanged_missing", "retry_cancel", "retry_policy", "retry_during_edit", "retry_existing_translation") else 1
        assert len(calls) == expected_calls
        result = str(job.result)
        if change not in ("retry_cancel",):
            assert job.result["added"] == 0
            assert job.result["unchanged"] == 1
            assert not job.result["documents"][0]["new"]
        if change == "unchanged_missing":
            assert job.result["documents"][0]["summary_repaired"] is True
        if change in ("unchanged", "retry_existing_edit"):
            assert "unchanged_without_new_receipt" in result
            assert "summary_error" not in result
        elif change not in ("unchanged_missing", "retry_existing_translation"):
            assert "summary_error" in result
        current = documents.get_document(f"standards:{docs[0]['id']}")["meta"]
        expected = ("fixture summary" if change in ("unchanged", "unchanged_missing", "retry_existing_translation") else
                    "manual summary" if change == "retry_during_edit" else None)
        assert current.get("summary") == expected
        if change == "retry_existing_edit":
            assert current.get("title_ja") == "manual title"
        if change == "retry_existing_translation":
            assert current.get("title_ja") == "manual translation"
            assert current.get("scope") == "manual scope"
            assert job.result["documents"][0]["summary_repaired"] is True
        assert len(store.list_documents("standards")) == 1
        if change == "unchanged_missing":
            third = admin_client.post("/api/v1/patents/sources/faa/fetch", json={"query":"synthetic fixture","limit":1}, headers=CSRF_HEADERS)
            assert third.status_code == 201
            job = jobs.get(third.json()["job_id"])
            admin_client.portal.call(wait)
            assert len(calls) == 2
            assert documents.get_document(f"standards:{docs[0]['id']}")["meta"] == current
