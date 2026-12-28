"""
目的: PDF/EPUB の登録済み Job の原本・認可・読み取りの同一性。
根拠: ライセンス検査と抽出間の原本変更による別資料の誤登録を防ぐ。
評価: 合成PDFを原本判定と抽出の間で差し替え、通常登録とライセンス・ハッシュ・画像が同一のままか検査する。EPUBのアドミッション後変更と上限も検査する。 合成資料のみ。
対象: feature:knowledge, api:POST /api/v1/knowledge/collections/{name}/pdf-jobs, file:backend/app/knowledge/source_snapshot.py
"""
from __future__ import annotations
import asyncio
import hashlib
import json
import shutil
from contextlib import closing
import pytest

from app.config import data_dir
from app.knowledge import documents, docview, ingest, intake, pdf_ingest, public_standards, source_snapshot, store, upload
from app.knowledge.reader import book_front
from tests.conftest import CSRF_HEADERS
from tests.test_docextract import _pdf, _text
from tests.test_reader_harness import _epub

@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    store._schema_ready.clear()
    async def no_model(*a, **kw):
        return "", False
    async def no_front(*a, **kw):
        return {}
    monkeypatch.setattr(ingest, "_embed", no_model)
    monkeypatch.setattr(book_front, "after_ingest", no_front)
    monkeypatch.setenv("CONTROL_DECK_PDF_VLM_TABLES", "0")
    yield
    store._schema_ready.clear()

def queue(admin_client, up, name):
    from app.jobs import service as jobs
    resp = admin_client.post(f"/api/v1/knowledge/collections/{name}/pdf-jobs",
        json={"upload_id": up["upload_id"], "title": "Synthetic", "quality":"fast", "describe_figures":False}, headers=CSRF_HEADERS)
    assert resp.status_code == 201, resp.text
    job = jobs.get(resp.json()["job_id"])
    async def wait():
        await asyncio.wait_for(job.task, 15)
    admin_client.portal.call(wait)
    assert job.status == "succeeded", job.error
    return job.result

def post(admin_client, name, data):
    resp = admin_client.post("/api/v1/knowledge/uploads",
        files={"file":(name,data,"application/octet-stream")},headers=CSRF_HEADERS)
    assert resp.status_code == 201, resp.text
    up=resp.json()
    return up, upload.root()/up["upload_id"]/up["name"]

@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="real Poppler required")
@pytest.mark.parametrize("licensed", [False, True])
@pytest.mark.parametrize("swap_read", [False, True])
def test_paper_snapshot_across_actual_queued_policy_and_read(admin_client, monkeypatch, licensed, swap_read):
    intake.create_collection("synthetic-papers",shard="general",kind="paper",policy_kind="paper")
    original = _pdf([_text(60,780,14,"ORIGINAL SYNTHETIC PAPER. First revision only.")+_text(60,750,12,"CC BY 4.0" if licensed else "Copyright retained.")+_text(60,700,12,"Figure 1: ORIGINAL FIGURE")])
    replacement = _pdf([_text(60,780,14,"REPLACEMENT REVISION ONLY.")+_text(60,750,12,"Copyright retained." if licensed else "CC BY 4.0")+_text(60,700,12,"Figure 1: REPLACEMENT FIGURE")])
    up,path = post(admin_client,"paper.pdf",original)
    expected=hashlib.sha256(original).hexdigest()
    page_png=asyncio.run(pdf_ingest.render_page(path,1))
    page_expected=hashlib.sha256(ingest._light_image(page_png)[0]).hexdigest()
    old_front=public_standards.pdf_front_text
    def swap_front(source,pages):
        path.write_bytes(replacement)
        try:
            return old_front(source,pages)
        finally:
            path.write_bytes(original)
    monkeypatch.setattr(public_standards,"pdf_front_text",swap_front)
    old_extract=pdf_ingest.extract
    async def swap_extract(source,**kw):
        path.write_bytes(replacement)
        # Entire later layout/profile stage also sees the replacement pathname.
        return await old_extract(source,**kw)
    if swap_read:
        monkeypatch.setattr(pdf_ingest,"extract",swap_extract)
    result=queue(admin_client,up,"synthetic-papers")
    ref=f"general:{result['doc_id']}"
    doc=documents.get_document(ref)
    with closing(store.connect("general")) as con:
        assert con.execute("SELECT sha256 FROM documents WHERE id=?",(result["doc_id"],)).fetchone()[0]==expected
    assert (doc["sensitivity"],doc["ai_use"]) == (("public","allowed") if licensed else ("confidential","local_only"))
    assert "ORIGINAL" in doc["meta"]["paper"]["title"] and "REPLACEMENT" not in doc["meta"]["paper"]["title"]
    with closing(store.connect("general")) as con:
        body=con.execute("SELECT text FROM bodies WHERE doc_id=?",(result["doc_id"],)).fetchone()[0]
    assert "ORIGINAL" in body and "REPLACEMENT" not in body
    assets=documents.document_assets(ref)
    assert {a["sha256"] for a in assets if a["role"]=="original"} == {expected}
    assert {a["sha256"] for a in assets if a["role"]=="page"} == {page_expected}
    layout,_=docview.load_layout(ref,shared=True)
    assert "ORIGINAL" in json.dumps(layout) and "REPLACEMENT" not in json.dumps(layout)

def test_epub_snapshot_survives_path_change_after_admission(admin_client, monkeypatch, tmp_path):
    intake.create_collection("synthetic-books",shard="general",kind="book",policy_kind="book")
    original=_epub(tmp_path).read_bytes()
    up,path=post(admin_client,"book.epub",original)
    digest=hashlib.sha256(original).hexdigest()
    old=ingest.ingest_epub
    async def swap(coll,source,**kw):
        path.write_bytes(b"not the EPUB")
        return await old(coll,source,**kw)
    monkeypatch.setattr(ingest,"ingest_epub",swap)
    out=queue(admin_client,up,"synthetic-books")
    ref=f"general:{out['doc_id']}"
    doc=documents.get_document(ref)
    with closing(store.connect("general")) as con:
        assert con.execute("SELECT sha256 FROM documents WHERE id=?",(out["doc_id"],)).fetchone()[0]==digest
    assert doc["meta"]["book"]["title"]=="Test Book"
    assert {a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original"} == {digest}

def test_source_capture_bound_and_expected_hash(tmp_path,monkeypatch):
    path=tmp_path/"small.epub"
    path.write_bytes(b"12345")
    monkeypatch.setattr(upload,"max_bytes",lambda:4)
    with pytest.raises(store.KnowledgeError):
        source_snapshot.capture(path)
    monkeypatch.setattr(upload,"max_bytes",lambda:5)
    with pytest.raises(store.KnowledgeError):
        source_snapshot.capture(path,expected_sha="0"*64)
    snap=source_snapshot.capture(path)
    path.write_bytes(b"99999")
    assert snap.read_bytes()==b"12345" and snap.name=="small.epub"
