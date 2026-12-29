"""
目的: 手動公開規格取得 Job の現在の認可と取消の尊重。
根拠: 取得から保存の間に権限が失効した登録を防ぐ。
評価: 実APIを経由した手動取得Jobで、取得/印検査直後の取消や認可変更を注入し、文書が保存されないことを確かめる。 合成資料のみ。
対象: feature:knowledge, file:backend/app/knowledge/sources.py, file:backend/app/knowledge/public_standards.py
"""
import asyncio
from types import SimpleNamespace
import pytest
from app.knowledge import documents, pdf_ingest, public_standards, sources, store
from app.jobs import service as jobs
from tests.test_knowledge_source_snapshot import isolated
from tests.test_docextract import _pdf, _text
from tests.conftest import CSRF_HEADERS

@pytest.mark.parametrize("cancel", [False, True, "after_mark", "policy"])
def test_queued_public_standard_respects_cancel(admin_client, monkeypatch, cancel):
    data=_pdf([_text(60,780,14,"SYNTHETIC PUBLIC DOCUMENT")])
    doc=SimpleNamespace(source="faa",designation="AC 20-115D",title="Synthetic fixture",revision="D", status="current",
        distribution="A",publisher="FAA",source_url="https://fixture.invalid/source",issue_date="",description="",pdf_url="https://fixture.invalid/pdf",pdf=data)
    def fetch(*args):
        if cancel is True:
            job=next(j for j in jobs._jobs.values() if j.kind=="patents.fetch" and j.status=="running")
            job.cancel_requested=True
        return [{"kind":"standard","title":"Synthetic fixture","doc":doc}]
    if cancel in ("after_mark", "policy"):
        mark = public_standards.export_marked
        def observed(*a, **kw):
            result = mark(*a, **kw)
            if cancel == "after_mark":
                job=next(j for j in jobs._jobs.values() if j.kind=="patents.fetch" and j.status=="running")
                job.cancel_requested = True
            else:
                from app.knowledge import access_gate
                access_gate.reset_override()
            return result
        monkeypatch.setattr(public_standards, "export_marked", observed)
    async def no_describe(*a,**kw):return ""
    async def no_summary(*a,**kw):return {}
    monkeypatch.setattr(sources,"fetch",fetch)
    monkeypatch.setattr(pdf_ingest,"describe_page",no_describe)
    monkeypatch.setattr(public_standards,"summarize_document",no_summary)
    resp=admin_client.post("/api/v1/patents/sources/faa/fetch", json={"query":"synthetic fixture","limit":1},headers=CSRF_HEADERS)
    assert resp.status_code==201,resp.text
    job=jobs.get(resp.json()["job_id"])
    async def wait(): await asyncio.wait_for(job.task,15)
    admin_client.portal.call(wait)
    coll=store.find_collection("standards")
    docs=store.list_documents("standards") if coll else []
    if cancel:
        assert not docs,"Cancelled source job still published a standard"
    else:
        assert job.status=="succeeded",job.error
        assert len(docs)==1
