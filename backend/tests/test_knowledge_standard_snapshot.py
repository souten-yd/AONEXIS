"""
目的: 規格・作り直しにおける同一原本の検査と登録。
根拠: 印の検査後の原本変更、原本 SHA 不一致に起因する許可の誤継承を防ぐ。
評価: 印付き/なしの合成規格と元のPDFを入れ替え、原本と印の整合・保存後の本文と再構築のSHA拒否を確認する。 合成資料のみ。
対象: feature:knowledge, file:backend/app/knowledge/public_standards.py, file:backend/app/knowledge/rebuild.py
"""
import asyncio
import hashlib
from types import SimpleNamespace
import pytest
from app.knowledge import documents, ingest, pdf_ingest, public_standards, source_snapshot, store
from tests.test_docextract import _pdf, _text
from tests.test_knowledge_source_snapshot import isolated

def test_public_standard_mark_bytes_are_not_bound(monkeypatch):
    original = _pdf([_text(60,780,14,"SYNTHETIC PUBLIC DOCUMENT")])
    marked = _pdf([_text(60,780,14,"DISTRIBUTION STATEMENT C: SYNTHETIC RESTRICTED DOCUMENT")])
    doc = SimpleNamespace(source="faa", designation="AC 20-115D", title="Synthetic fixture", revision="D", status="current",
                          distribution="A", publisher="FAA", source_url="https://fixture.invalid/source", issue_date="",
                          description="", pdf_url="https://fixture.invalid/pdf", pdf=original)
    original_count=public_standards._page_count
    def swap_after_mark(path):
        if not isinstance(path, source_snapshot.SourceSnapshot):
            path.write_bytes(marked)
        return original_count(path)
    monkeypatch.setattr(public_standards,"_page_count",swap_after_mark)
    async def no_describe(*a,**kw): return ""
    monkeypatch.setattr(pdf_ingest,"describe_page",no_describe)
    output=asyncio.run(public_standards.register_doc(doc, summarize=False))
    assert output["fulltext_stored"] and output["license"]["ai_use"]=="allowed"
    current=documents.get_document(output["ref"])
    assert current["sensitivity"]=="public"
    original_assets={a["sha256"] for a in documents.document_assets(output["ref"]) if a["role"]=="original"}
    assert original_assets=={hashlib.sha256(original).hexdigest()}
    assert "SYNTHETIC PUBLIC DOCUMENT" in documents.document_text(output["ref"])
    doc.pdf=marked
    denied=asyncio.run(public_standards.register_doc(doc, summarize=False))
    assert denied.get("skipped")

@pytest.mark.parametrize("change", ["cancel","scope"])
def test_capture_then_cancel_or_scope_revoked(admin_client, monkeypatch, change):
    from app.knowledge import access_gate, intake, upload
    from app.knowledge.reader import register
    from app.jobs import service as jobs
    from contextlib import closing
    from tests.test_knowledge_source_snapshot import post
    from tests.conftest import CSRF_HEADERS
    intake.create_collection("scope-paper",shard="general",kind="paper",policy_kind="paper")
    original=_pdf([_text(60,780,14,"SYNTHETIC ORIGINAL CC BY 4.0")])
    up,path=post(admin_client,"paper.pdf",original)
    actual=register.ingest_file
    capture=source_snapshot.capture
    saw_capture=[]
    def deny(*a, **kw):
        pytest.fail("revoked capture started license inspection or original processing")
    async def observed(*a,**kw):
        job=kw["job"]
        def wrapped(*a,**kw):
            snap=capture(*a,**kw)
            saw_capture.append(snap.sha256)
            if change=="cancel":
                job.cancel_requested=True
            else:
                access_gate.reset_override()
            return snap
        monkeypatch.setattr(source_snapshot,"capture",wrapped)
        return await actual(*a,**kw)
    monkeypatch.setattr(register,"ingest_file",observed)
    monkeypatch.setattr(register,"_license_hint",deny)
    response=admin_client.post("/api/v1/knowledge/collections/scope-paper/pdf-jobs",json={"upload_id":up["upload_id"],"title":"Synthetic","quality":"fast","describe_figures":False},headers=CSRF_HEADERS)
    assert response.status_code==201, response.text
    job=jobs.get(response.json()["job_id"])
    async def wait():
        await asyncio.wait_for(job.task,15)
    admin_client.portal.call(wait)
    assert saw_capture==[hashlib.sha256(original).hexdigest()]
    assert job.status!="succeeded"
    with closing(store.connect("general")) as con:
        assert con.execute("SELECT COUNT(*) FROM documents").fetchone()[0]==0

def test_rebuild_original_sha_is_not_rechecked(monkeypatch,tmp_path):
    from app.knowledge import intake,rebuild
    from app.knowledge.reader import register
    from contextlib import closing
    intake.create_collection("rebuild-paper",shard="general",kind="paper",policy_kind="paper")
    original=_pdf([_text(60,780,14,"SYNTHETIC CC BY 4.0 ORIGINAL")])
    replacement=_pdf([_text(60,780,14,"SYNTHETIC COPYRIGHT RETAINED REPLACEMENT")])
    path=tmp_path/"original.pdf"; path.write_bytes(original)
    first=asyncio.run(register.ingest_file("rebuild-paper",path,describe_figures=False,quality="fast"))
    ref=f"general:{first['doc_id']}"
    assert documents.get_document(ref)["sensitivity"]=="public"
    claimed=next(a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original")
    assert claimed==hashlib.sha256(original).hexdigest()
    store.blob_path(claimed).write_bytes(replacement)
    with pytest.raises(store.KnowledgeError):
        asyncio.run(rebuild._reingest(ref,False,force=True,quality="fast"))
    doc=documents.get_document(ref)
    assert doc["sensitivity"]=="public" and doc["ai_use"]=="allowed"
    assert "COPYRIGHT RETAINED REPLACEMENT" not in documents.document_text(ref)
    assert {a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original"}=={claimed}
    store.blob_path(claimed).write_bytes(original)
    assert asyncio.run(rebuild._reingest(ref,False,force=True,quality="fast")) == ref
