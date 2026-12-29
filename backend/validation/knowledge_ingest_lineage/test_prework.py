"""Synthetic in-process boundaries: no network, model, or user content."""
import asyncio
from contextlib import closing
from types import SimpleNamespace
import pytest
from test_url_lineage import env, registered_actor, stub_boundaries, route
from app.knowledge import store, intake, access_gate, ingest, upload
from app.workflows import rag, scrape_tools, knowledge_router
from app.database import SessionLocal
from app.models import User

def revoke(user,job,kind):
    if kind=="cancel":
        job.cancel_requested=True
    elif kind=="pause":
        job.pause_requested=True
    elif kind=="scope":
        with closing(store.connect("general")) as c:
            c.execute("UPDATE collections SET sensitivity='public' WHERE name='fixture-old'")
            c.execute("UPDATE collections SET sensitivity='confidential' WHERE name='fixture-old'")
            c.commit()
    elif kind=="rules":
        access_gate.reset_override()
    else:
        with SessionLocal() as db:
            db.get(User,user.id).is_active=False
            db.commit()

def deny(*a,**k):
    pytest.fail("stale job initiated a new processing stage")

async def deny_async(*a,**k):
    deny()

@pytest.mark.parametrize("kind",["cancel","pause","user"])
def test_before_first_fetch(env,monkeypatch,kind):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    revoke(user,job,kind)
    monkeypatch.setattr(scrape_tools,"fetch_document",deny_async)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job)

@pytest.mark.parametrize("kind",["cancel","pause","user","scope","rules"])
def test_after_discovery_before_download(env,monkeypatch,kind):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    async def discovery(*a,**k):
        revoke(user,job,kind)
        return None
    monkeypatch.setattr(scrape_tools,"fetch_document",discovery)
    monkeypatch.setattr(upload,"save_url",deny_async)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job)

@pytest.mark.parametrize("kind",["cancel","pause","user","scope","rules"])
def test_after_text_before_layout_embed_or_blob(env,monkeypatch,kind):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch,revoke_after_admission=lambda:revoke(user,job,kind))
    monkeypatch.setattr(ingest,"_extract_layout",deny_async)
    monkeypatch.setattr(ingest,"_embed",deny_async)
    monkeypatch.setattr(ingest.pdf_ingest,"render_page",deny_async)
    monkeypatch.setattr(store,"put_blob",deny)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job)

@pytest.mark.parametrize("kind",["cancel","rules"])
def test_actual_layout_after_decoder_before_first_figure_blob(env,monkeypatch,kind):
    user,job=registered_actor(monkeypatch)
    real_layout=ingest._extract_layout
    stub_boundaries(monkeypatch)
    monkeypatch.setattr(ingest,"_extract_layout",real_layout)
    monkeypatch.setattr(ingest.docextract,"available",lambda:True)
    def decoder(*a,**k):
        revoke(user,job,kind)
        return SimpleNamespace(figures={"fixture":b"synthetic-figure"},layout={"pages":[]},stats={"tables":0})
    monkeypatch.setattr(ingest.docextract,"extract",decoder)
    monkeypatch.setattr(store,"put_blob",deny)
    monkeypatch.setattr(ingest.reader_graph,"refine_graphs",deny_async)
    monkeypatch.setattr(ingest,"_embed",deny_async)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job)

def test_initial_metadata_only_no_layout_checkpoint_model(env,monkeypatch):
    table=access_gate.default_rules()
    table["presets"]["protected"]["store_fulltext"]=False
    for row in table["categories"]:
        if row["class"]=="protected":
            row.setdefault("processing",{})["store_fulltext"]=False
    assert access_gate.save_override(table)==[]
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    extract=ingest.pdf_ingest.extract
    async def observed(*a,**k):
        assert k["checkpoint_dir"] is None
        assert k["images"] is False
        return await extract(*a,**k)
    monkeypatch.setattr(ingest.pdf_ingest,"extract",observed)
    monkeypatch.setattr(ingest,"_extract_layout",deny_async)
    monkeypatch.setattr(ingest,"_embed",deny_async)
    monkeypatch.setattr(store,"put_blob",deny)
    out,_=route(monkeypatch,user=user,job=job)
    assert out["pdf"]["fulltext_stored"] is False and out["pdf"]["page_count"]==1
    with closing(store.connect(env)) as c:
        assert c.execute("SELECT COUNT(*) FROM bodies").fetchone()[0]==0

def test_route_robots_preflight_denied_by_live_user(env,monkeypatch):
    from app.web_collector import router as web
    user,job=registered_actor(monkeypatch)
    revoke(user,job,"user")
    monkeypatch.setattr(rag,"collection_exists",lambda n:True)
    monkeypatch.setattr(web,"refuse_closed_site",deny_async)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as caught:
        asyncio.run(knowledge_router.ingest_job("fixture-old",knowledge_router.DocumentAdd(url="https://example.invalid/x.pdf"),SimpleNamespace(headers={}),user=user,db=None))
    assert caught.value.status_code==422

@pytest.mark.parametrize("changed",[False,True])
def test_request_to_real_job_preflight(env,monkeypatch,changed):
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    preflight=intake.capture_processing_scope("fixture-old",request_user_id=user.id)
    if changed:
        revoke(user,job,"rules")
        monkeypatch.setattr(scrape_tools,"fetch_document",deny_async)
    async def execute():
        return await knowledge_router._ingest_body("fixture-old",knowledge_router.DocumentAdd(url="https://example.invalid/synthetic.pdf"),user,job=job,preflight=preflight)
    if changed:
        with pytest.raises(rag.RagError):
            asyncio.run(execute())
    else:
        result,_=asyncio.run(execute())
        assert result["pdf"]["fulltext_stored"]

def test_actual_vlm_after_target_resolution_no_counter_or_dispatch(env,monkeypatch):
    from app.models_mgmt import ai_gateway
    from app.addon_runtime import ai
    user,job=registered_actor(monkeypatch)
    admission=intake.admit_for_assets("fixture-old",kind="book",job=job)
    async def choose(*a,**k):
        revoke(user,job,"cancel")
        return SimpleNamespace()
    monkeypatch.setattr(ai_gateway,"resolve_ai_target",choose)
    monkeypatch.setattr(ai_gateway,"require_local_target",lambda *_:None)
    monkeypatch.setattr(ai,"_complete_with_host_admission",deny_async)
    async def run():
        counter=ingest.pdf_ingest.start_vlm_counter()
        with ingest.pdf_ingest.processing_guard(lambda:intake.verify_asset_stage(admission,job=job)):
            with pytest.raises(store.KnowledgeError):
                await ingest.pdf_ingest.vlm_ask("synthetic",b"fixture",job)
        assert counter["n"]==0
        assert ingest.pdf_ingest._PROCESSING_GUARD.get() is None
    asyncio.run(run())

def test_actual_embed_batched_no_new_batch_after_cancel(env,monkeypatch):
    user,job=registered_actor(monkeypatch)
    admission=intake.admit_for_assets("fixture-old",kind="book",job=job)
    monkeypatch.setattr(rag,"EMBED_BATCH",1)
    calls=[]
    async def model_stub(*a,**k):
        calls.append(True)
        revoke(user,job,"cancel")
        return [None]
    monkeypatch.setattr(rag,"embed",model_stub)
    async def run():
        with ingest.pdf_ingest.processing_guard(lambda:intake.verify_asset_stage(admission,job=job)):
            with pytest.raises(store.KnowledgeError):
                await rag._embed_batched(["one","two"],{"embed_base_url":"fixture","embed_model":"fixture"},"")
        assert len(calls)==1
        assert ingest.pdf_ingest._PROCESSING_GUARD.get() is None
    asyncio.run(run())

def metadata_policy():
    table=access_gate.default_rules()
    for preset in table["presets"].values():
        preset["store_fulltext"]=False
    for row in table["categories"]:
        row.setdefault("processing",{})["store_fulltext"]=False
    assert access_gate.save_override(table)==[]

@pytest.mark.parametrize("kind",["standards","epub","pdf"])
@pytest.mark.parametrize("upgrade",[False,True])
def test_direct_job_metadata_cannot_upgrade_between_preview_and_locked_decision(env,monkeypatch,tmp_path,kind,upgrade):
    from app.knowledge import standards
    from test_asset_lineage import run_ingest
    user,job=registered_actor(monkeypatch)
    job.kind="knowledge.standard" if kind=="standards" else "knowledge.pdf"
    metadata_policy()
    calls=[]
    original=intake.admit
    def admission(*a,**k):
        result=original(*a,**k)
        if "_ref" not in k and not calls:
            assert not result.store_fulltext
            calls.append(True)
            if upgrade:
                access_gate.reset_override()
                assert original(*a,**k).store_fulltext
        return result
    monkeypatch.setattr(intake,"admit",admission)
    # Any persistent data placement must remain denied.
    monkeypatch.setattr(store,"put_blob",deny)
    def execute():
        if kind=="standards":
            path=tmp_path/"synthetic.pdf";path.write_bytes(b"%PDF fixture")
            monkeypatch.setattr(ingest.pdf_ingest,"extract",deny_async)
            return asyncio.run(standards.register(designation="IEC 61000-4-2",title="Synthetic fixture",instrument="user_authored",pdf_path=str(path),job=job))
        return run_ingest(kind,tmp_path,monkeypatch,job=job)
    if upgrade:
        with pytest.raises(store.KnowledgeError,match="規則が変わった"):
            execute()
    else:
        out=execute()
        if kind=="standards":
            assert out["fulltext_stored"] is False
        else:
            assert out["pdf" if kind=="pdf" else "epub"]
    shard="standards" if kind=="standards" else env
    with closing(store.connect(shard)) as c:
        assert c.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == (0 if upgrade else 1)
        assert c.execute("SELECT COUNT(*) FROM bodies").fetchone()[0]==0
        assert c.execute("SELECT COUNT(*) FROM document_assets").fetchone()[0]==0
    assert calls
