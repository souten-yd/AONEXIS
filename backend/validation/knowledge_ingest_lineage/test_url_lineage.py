"""Exact v0.457 synthetic URL/PDF identity and stale admission behavior."""
import asyncio
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace
import pytest
from app.knowledge import store, intake, access_gate, ingest, docview, storage, upload, documents

URL="https://example.invalid/synthetic.pdf"
DATA=b"%PDF-SYNTHETIC-VERSION-A"
ALT=b"%PDF-SYNTHETIC-VERSION-B"
A_SHA=sha256(DATA).hexdigest()
B_SHA=sha256(ALT).hexdigest()

@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(store,"shard_path",lambda shard:tmp_path/(shard+".sqlite"))
    monkeypatch.setattr(store,"_schema_ready",set())
    monkeypatch.setattr(access_gate,"override_path",lambda:tmp_path/"rules.json")
    monkeypatch.setattr(access_gate,"_state",{"rules":None,"override":None,"problems":[]})
    monkeypatch.setattr("app.knowledge.search_index.after_write",lambda _shard:None)
    monkeypatch.setattr(storage,"blob_target_for",lambda role:storage.LOCAL)
    monkeypatch.setattr(storage,"blob_dir",lambda target:tmp_path/"blobs")
    monkeypatch.setattr(upload,"root",lambda:tmp_path/"uploads")
    intake.create_collection("fixture-old",shard="general",kind="book",policy_kind="book")
    intake.create_collection("fixture-other",shard="general",kind="book",policy_kind="book")
    return "general"

def read_row(shard):
    with closing(store.connect(shard)) as c:
        row=c.execute("SELECT * FROM documents").fetchone()
        body=c.execute("SELECT text FROM bodies WHERE doc_id=?",(row["id"],)).fetchone()
        return dict(row),body[0] if body else ""

def stub_boundaries(monkeypatch, *, revoke_after_admission=None):
    from app.web_collector import save
    from app.workflows import scrape_tools
    from app.knowledge.reader import book_front, profiles
    async def fake_web_document(url,*,stop_at_pdf=False):
        assert url==URL and stop_at_pdf
        return None
    async def fake_web_save(url,folder,**kwargs):
        assert url==URL
        folder.mkdir(parents=True)
        path=folder/"source.pdf"
        path.write_bytes(DATA)
        return SimpleNamespace(path=path,size=len(DATA),url=URL)
    async def fake_extract(path,**kwargs):
        if revoke_after_admission:
            revoke_after_admission()
        return SimpleNamespace(sha256=sha256(path.read_bytes()).hexdigest(),images=[],notices=[],
                               page_count=1,pages=[],figure_pages=[],text="Synthetic version A text.",chunks=[])
    async def layout(*args,**kwargs):
        return SimpleNamespace(figures={},layout={"pages":[],"engine":"fixture","version":1,"fixture":"A"},stats={}),{}
    async def noop(*args,**kwargs):
        return {}
    async def no_embed(*args,**kwargs):
        return "",False
    monkeypatch.setattr(save,"save_url",fake_web_save)
    monkeypatch.setattr(scrape_tools,"fetch_document",fake_web_document)
    monkeypatch.setattr(ingest.pdf_ingest,"extract",fake_extract)
    monkeypatch.setattr(ingest,"_extract_layout",layout)
    monkeypatch.setattr(ingest,"_embed",no_embed)
    monkeypatch.setattr(profiles,"profile_for",lambda *a,**k:profiles.PROFILES["general"])
    monkeypatch.setattr(book_front,"after_ingest",noop)

def registered_actor(monkeypatch):
    from app.database import Base, SessionLocal, engine
    from app.models import User, Role
    from app.jobs import service as jobs
    import json,uuid
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        role=Role(name="fixture-"+uuid.uuid4().hex,permissions_json=json.dumps(["workflows.edit"]))
        db.add(role); db.flush()
        user=User(username="fixture-"+uuid.uuid4().hex,password_hash="fixture",role_id=role.id,totp_enabled=True)
        db.add(user); db.commit(); uid=user.id
    job=jobs.Job(id=uuid.uuid4().hex,kind="rag.ingest_url",title="Synthetic",status="running",owner_user_id=uid)
    monkeypatch.setitem(jobs._jobs,job.id,job)
    monkeypatch.setattr(job,"set_progress",lambda *a,**k:None)
    return SimpleNamespace(id=uid),job


def route(monkeypatch, *, user=None, job=None, collection="fixture-old"):
    from app.workflows import knowledge_router
    if job is None:
        user,job=registered_actor(monkeypatch)
    return asyncio.run(knowledge_router._ingest_body(
        collection,knowledge_router.DocumentAdd(url=URL,source="Version A"),user,job=job))

def roles(ref):
    return {x["role"]:x["sha256"] for x in documents.document_assets(ref)}

def replacement(shard, source_doc):
    # Same registered URL, ordinary intake replaces the current row in the same collection.
    current=intake.admit("fixture-old",kind="book")
    out=intake.write(current,[store.NewChunk("Synthetic version B text.")],body="Synthetic version B text.",
                     ext_id=source_doc["ext_id"],sha256=B_SHA,title="Version B",source=URL,url=URL)
    assert out["doc_id"]==source_doc["id"]  # exercise actual SQLite row-id reuse
    return out["doc_id"]

@pytest.mark.parametrize("window",["no_change","original","extraction"])
def test_actual_new_url_pdf_writer(env,monkeypatch,window):
    stub_boundaries(monkeypatch)
    put=store.put_blob
    changed=[]
    def place_blob(shard,data,mime,role="original"):
        digest=put(shard,data,mime,role)
        if role==window and not changed:
            doc,_=read_row(shard)
            assert doc["sha256"]==A_SHA and doc["ext_id"].startswith("web-hmac256:")
            new_id=replacement(shard,doc);changed.append(new_id)
            if window=="extraction":
                # Existing B layout should not be erased by A's late publication.
                prior=put(shard,b'{"pages":[],"fixture":"B"}',"application/json",role="extraction")
                with closing(store.connect(shard)) as c:
                    c.execute("INSERT INTO document_assets(doc_id,sha256,role) VALUES(?,?,'layout')",(new_id,prior))
                    c.commit()
        return digest
    monkeypatch.setattr(store,"put_blob",place_blob)
    if window=="no_change":
        result,source=route(monkeypatch)
        ref=f"general:{result['doc_id']}"
        doc,body=read_row(env)
        assert doc["url"]=="https://example.invalid/" and doc["source"]=="https://example.invalid/" and doc["ext_id"].startswith("web-hmac256:")
        assert doc["sha256"]==A_SHA and body=="Synthetic version A text."
        assert roles(ref)["original"]==A_SHA
    else:
        from app.workflows import rag
        with pytest.raises(rag.RagError,match="文書が変わった"):
            route(monkeypatch)
        doc,body=read_row(env)
        ref=f"general:{doc['id']}"
        assert changed and doc["sha256"]==B_SHA and body=="Synthetic version B text."
        if window=="original":
            assert not roles(ref)
        else:
            layout,_=docview.load_layout(ref,shared=True)
            assert layout["fixture"]=="B" and "original" not in roles(ref)

@pytest.mark.parametrize("aba",[False,True])
def test_actual_new_url_stale_admission_storage(env,monkeypatch,aba):
    previous=intake.admit("fixture-old",kind="book")
    assert previous.store_fulltext
    def revoke():
        table=access_gate.default_rules()
        table["presets"]["protected"]["store_fulltext"]=False
        for row in table["categories"]:
            if row["class"]=="protected":
                row.setdefault("processing",{})["store_fulltext"]=False
        assert access_gate.save_override(table)==[]
        assert not intake.admit("fixture-old",kind="book").store_fulltext
        if aba:
            access_gate.reset_override()
            assert intake.admit("fixture-old",kind="book").store_fulltext
    stub_boundaries(monkeypatch,revoke_after_admission=revoke)
    from app.workflows import rag
    with pytest.raises(rag.RagError,match="資料の規則が変わった"):
        route(monkeypatch)
    with closing(store.connect(env)) as c:
        for table in ("documents","bodies","chunks","chunks_fts","vectors","document_assets"):
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]==0

def test_existing_evidence_read_rejects_replacement(env):
    a=intake.admit("fixture-old",kind="book")
    r=intake.write(a,[store.NewChunk("Synthetic yellow evidence.")],body="Synthetic yellow evidence.",
                   ext_id=f"web:{URL}",sha256=A_SHA,title="Version A",source=URL,url=URL)
    hits=documents.search_documents("yellow",names=["fixture-old"],consumer="human",mode="fulltext",
                                    limit=5,expand=False,evidence_snapshot=True)
    assert len(hits)==1
    material=documents.read_evidence_material(hits[0],consumer="human",bound=[],exclude_protected=False)
    assert material and "yellow" in material[1]
    doc,_=read_row(env)
    assert replacement(env,doc)==r["doc_id"]
    assert documents.read_evidence_material(hits[0],consumer="human",bound=[],exclude_protected=False) is None


@pytest.mark.parametrize("failure",["owner_mismatch","foreign_conversation","removed_edit"])
def test_real_url_job_authority_checked_before_pdf_upload(env,monkeypatch,failure):
    from app.database import SessionLocal
    from app.models import User, Conversation
    from app.workflows import rag
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    collection="fixture-old"
    if failure=="owner_mismatch":
        user=SimpleNamespace(id=user.id+1)
    elif failure=="foreign_conversation":
        cid=__import__("uuid").uuid4().hex
        import uuid
        with SessionLocal() as db:
            actor=db.get(User,user.id)
            other=User(username="fixture-other-"+uuid.uuid4().hex,password_hash="fixture",role_id=actor.role_id,totp_enabled=True)
            db.add(other);db.flush()
            db.add(Conversation(id=cid,owner_user_id=other.id));db.commit()
        collection=f"chat-{cid}"
        intake.create_collection(collection,kind="conversation")
    else:
        with SessionLocal() as db:
            db.get(User,user.id).role.permissions_json="[]";db.commit()
    async def never(*a,**k):
        pytest.fail("unauthorized URL job reached PDF download")
    monkeypatch.setattr(upload,"save_url",never)
    with pytest.raises(rag.RagError):
        route(monkeypatch,user=user,job=job,collection=collection)

def test_url_late_owner_revocation_denies_original_association(env,monkeypatch):
    from app.database import SessionLocal
    from app.models import User
    from app.workflows import rag
    user,job=registered_actor(monkeypatch)
    stub_boundaries(monkeypatch)
    put=store.put_blob
    changed=[]
    def late(shard,data,mime,role="original"):
        out=put(shard,data,mime,role)
        if role=="original" and not changed:
            with SessionLocal() as db:
                db.get(User,user.id).is_active=False
                db.commit()
            changed.append(True)
        return out
    monkeypatch.setattr(store,"put_blob",late)
    with pytest.raises(rag.RagError,match="権限"):
        route(monkeypatch,user=user,job=job)
    doc,_=read_row(env)
    assert changed and roles(f"general:{doc['id']}")=={}

def test_owned_conversation_url_retains_existing_allowed_flow(env,monkeypatch):
    from app.database import SessionLocal
    from app.models import Conversation
    import uuid
    user,job=registered_actor(monkeypatch)
    cid=uuid.uuid4().hex
    with SessionLocal() as db:
        db.add(Conversation(id=cid,owner_user_id=user.id));db.commit()
    name=f"chat-{cid}"
    intake.create_collection(name,kind="conversation")
    stub_boundaries(monkeypatch)
    result,_=route(monkeypatch,user=user,job=job,collection=name)
    doc,body=read_row(env)
    assert doc["sha256"]==A_SHA and body=="Synthetic version A text."
    assert roles(f"general:{result['doc_id']}")["original"]==A_SHA
