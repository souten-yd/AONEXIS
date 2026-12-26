"""Actual synthetic route/runner, registered DB-backed actor and sealed upload."""
import asyncio
from copy import deepcopy
from types import SimpleNamespace
import json
import pytest
from test_url_lineage import env, registered_actor, stub_boundaries, route, URL, DATA
from test_prework import deny_async, deny, revoke
from app.knowledge import upload, ingest_resume, ingest, intake, store, url_origin
from app.workflows import rag, knowledge_router

@pytest.mark.parametrize("change",["missing","wrong_job","wrong_generation","wrong_bytes","missing_manifest","ordinary_downgrade","path_downgrade","wrong_owner","legacy"])
def test_url_sealed_handoff(env,monkeypatch,change):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    original_runner=ingest_resume.pdf_runner
    seen=[]
    def wrapper(params,*,processing_scope=None):
        assert "url_origin" in params and "url" not in params and URL not in repr(params)
        manifest=upload.root()/params["upload_id"]/".meta.json"
        recorded=json.loads(manifest.read_text())
        assert recorded["url_origin"]==params["url_origin"] and recorded["name"]=="document.pdf"
        seen.append(True)
        params=deepcopy(params)
        if change=="missing":
            params.pop("url_origin")
        elif change=="wrong_job":
            params["url_origin"]["job_id"]="another"
        elif change=="wrong_generation":
            revoke(user,job,"scope")
        elif change=="wrong_bytes":
            (manifest.parent/"document.pdf").write_bytes(b"%PDF-changed-synthetic")
        elif change=="missing_manifest":
            recorded.pop("url_origin");manifest.write_text(json.dumps(recorded))
        elif change=="ordinary_downgrade":
            params.pop("url_origin");job.kind=ingest_resume.KIND_PDF
            processing_scope=None
        elif change=="path_downgrade":
            params.pop("url_origin");params["upload_id"]="";params["path"]=str(manifest.parent/"document.pdf")
            job.kind=ingest_resume.KIND_PDF
            processing_scope=None
        elif change=="wrong_owner":
            params["user_id"]+=1
        elif change=="legacy":
            params["url"]=URL
        return original_runner(params,processing_scope=processing_scope)
    monkeypatch.setattr(ingest_resume,"pdf_runner",wrapper)
    monkeypatch.setattr(ingest.pdf_ingest,"extract",deny_async)
    monkeypatch.setattr(store,"put_blob",deny)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job)
    assert seen and not list(upload.root().iterdir())

def test_linked_upload_proof_rejects_plain_resolve_and_missing_runtime_scope(env,monkeypatch):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    original=ingest_resume.pdf_runner
    def wrapped(params,*,processing_scope=None):
        with pytest.raises(upload.UploadError):
            upload.resolve(params["upload_id"],user.id,kinds=("pdf",))
        async def denied(j):
            with pytest.raises(ValueError):
                await original(params)(j)
            return await original(params,processing_scope=processing_scope)(j)
        return denied
    monkeypatch.setattr(ingest_resume,"pdf_runner",wrapped)
    result,display=route(monkeypatch,user=user,job=job)
    assert display=="https://example.invalid/" and result["pdf"]["source_sha256"]
    assert not list(upload.root().iterdir())

def test_pdf_late_legacy_alias_checked_in_current_body_transaction(env,monkeypatch):
    from app.web_collector import save
    from contextlib import closing
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    alias="https://redirect.invalid/fixture.pdf?sig=synthetic"
    async def download(url, folder, **kw):
        folder.mkdir(parents=True)
        path=folder/"fixture.pdf"
        path.write_bytes(DATA)
        return SimpleNamespace(path=path,size=len(DATA),url=alias)
    monkeypatch.setattr(save,"save_url",download)
    extract=ingest.pdf_ingest.extract
    def old_import():
        # Independent legacy import committed after the initial URL check.
        adm=intake.admit("fixture-old",kind="book")
        intake.write(adm,[store.NewChunk("legacy fixture")],body="legacy fixture",ext_id="web:"+alias,source="legacy")
    async def after_download(*a,**kw):
        out=await extract(*a,**kw)
        old_import()
        return out
    monkeypatch.setattr(ingest.pdf_ingest,"extract",after_download)
    with pytest.raises(rag.RagError) as caught:
        route(monkeypatch,user=user,job=job)
    assert alias not in str(caught.value)
    with closing(store.connect(env)) as c:
        rows=c.execute("SELECT ext_id FROM documents").fetchall()
        assert [r[0] for r in rows]==["web:"+alias]
        assert c.execute("SELECT COUNT(*) FROM document_assets").fetchone()[0]==0
    assert not list(upload.root().iterdir())

def test_ordinary_pdf_upload_keeps_ordinary_identity(env,monkeypatch,tmp_path):
    user,job=registered_actor(monkeypatch);job.kind=ingest_resume.KIND_PDF
    stub_boundaries(monkeypatch)
    uid="f"*32
    folder=upload.root()/uid;folder.mkdir(parents=True)
    path=folder/"ordinary.pdf";path.write_bytes(DATA)
    upload._keep(folder,user.id,path.name,"pdf")
    params=ingest_resume.pdf_params(collection="fixture-old",path=path,upload_id=uid,user_id=user.id,
                                    title="Synthetic ordinary",describe_figures=False,quality=None,exclusive=False)
    assert "url_origin" not in params
    ingest_resume._bind_pdf_resume(params,job,None)
    result=asyncio.run(ingest_resume.pdf_runner(params)(job))
    assert result["pdf"]["source_sha256"]
    rows=store.list_documents("fixture-old")
    assert len(rows)==1 and rows[0]["ext_id"].startswith("pdf:") and not folder.exists()
