"""Exact v0.456 isolated delayed side-write regressions, synthetic only."""
from contextlib import closing
from hashlib import sha256
from types import SimpleNamespace
import pytest
from app.knowledge import store, intake, access_gate, ingest, docview, storage

@pytest.fixture
def env(monkeypatch,tmp_path):
    monkeypatch.setattr(store,"shard_path",lambda shard:tmp_path/(shard+".sqlite"))
    monkeypatch.setattr(store,"_schema_ready",set())
    monkeypatch.setattr(access_gate,"override_path",lambda:tmp_path/"unused-rules.json")
    monkeypatch.setattr(access_gate,"_state",{"rules":None,"override":None,"problems":[]})
    monkeypatch.setattr("app.knowledge.search_index.after_write",lambda _shard:None)
    monkeypatch.setattr(storage,"blob_target_for",lambda role:storage.LOCAL)
    monkeypatch.setattr(storage,"blob_dir",lambda target:tmp_path/"blobs")
    for name in ("fixture-old","fixture-other"):
        intake.create_collection(name,shard="general",kind="book",policy_kind="book")
    return "general"

def write(name,text):
    a=intake.admit_for_assets(name,kind="book",public=False)
    return intake.write(a,[store.NewChunk(text)],title=text,body=text,
        ext_id="synthetic",sha256=sha256(text.encode()).hexdigest())["doc_id"]

def assets(shard,doc_id):
    with closing(store.connect(shard)) as c:
        row=c.execute("SELECT d.title,c.name FROM documents d JOIN collections c ON c.id=d.collection_id WHERE d.id=?",(doc_id,)).fetchone()
        return tuple(row),[tuple(x) for x in c.execute("SELECT role,sha256 FROM document_assets WHERE doc_id=? ORDER BY role",(doc_id,))]

import asyncio
from dataclasses import replace
from zipfile import ZipFile

def run_ingest(kind, tmp_path, monkeypatch, *, admission=None, job=None):
    path=tmp_path/f"input.{kind}"
    if kind=="epub":
        with ZipFile(path,"w") as z:
            z.writestr("mimetype","application/epub+zip")
            z.writestr("META-INF/container.xml",'<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
            z.writestr("book.opf",'<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Receipt</dc:title></metadata><manifest><item id="c" href="c.xhtml"/></manifest><spine><itemref idref="c"/></spine></package>')
            z.writestr("c.xhtml","<html><body><p>Only synthetic source content.</p></body></html>")
        Ingest=ingest.ingest_epub
        kw={}
    else:
        path.write_bytes(b"%PDF synthetic source")
        async def extract(p, **kw):
            return SimpleNamespace(sha256=sha256(p.read_bytes()).hexdigest(), images=[{"png":b"figure","page":1}],
                                   notices=[], page_count=1, pages=[], figure_pages=[1], text="Synthetic PDF paragraph.", chunks=[])
        async def layout(*a, **kw):
            return SimpleNamespace(figures={}, layout={"pages":[], "version":1}, stats={}),{}
        async def page(*a): return b"page"
        async def described(*a): return "Synthetic figure annotation."
        monkeypatch.setattr(ingest.pdf_ingest,"extract",extract)
        monkeypatch.setattr(ingest.pdf_ingest,"render_page",page)
        monkeypatch.setattr(ingest.pdf_ingest,"describe_page",described)
        monkeypatch.setattr(ingest,"_extract_layout",layout)
        monkeypatch.setattr(ingest,"_light_image",lambda bytes_: (bytes_,"image/png"))
        Ingest=ingest.ingest_pdf
        kw={"profile":"general","quality":"standard","vlm_tables":False}
    async def no_embed(*a): return "",False
    monkeypatch.setattr(ingest,"_embed",no_embed)
    return asyncio.run(Ingest("fixture-old",path,admission=admission,job=job,**kw))

@pytest.mark.parametrize("kind",["pdf","epub"])
@pytest.mark.parametrize("replacement",["none","other_collection","identical"])
def test_actual_ingest(env, tmp_path, monkeypatch, kind, replacement):
    put=store.put_blob
    replaced=[]
    def put_then_switch(shard,data,mime,role="original"):
        digest=put(shard,data,mime,role)
        if replacement!="none" and role=="original" and not replaced:
            with closing(store.connect(shard)) as c:
                doc=c.execute("SELECT d.* FROM documents d ORDER BY d.id DESC").fetchone()
            assert store.delete_document("fixture-old",doc["id"])
            name="fixture-old" if replacement=="identical" else "fixture-other"
            r,_=intake.write_for_assets(intake.admit_for_assets(name,kind="book"),[store.NewChunk("Replacement")],
                                        title="Replacement",body="Replacement",sha256=doc["sha256"],ext_id=doc["ext_id"])
            assert r["doc_id"]==doc["id"]
            replaced.append(r["doc_id"])
        return digest
    monkeypatch.setattr(store,"put_blob",put_then_switch)
    if replacement!="none":
        with pytest.raises(store.KnowledgeError, match="文書が変わった"):
            run_ingest(kind,tmp_path,monkeypatch)
        row, linked=assets(env,replaced[0])
        assert row[0]=="Replacement" and linked==[]
        with closing(store.connect(env)) as c:
            assert c.execute("SELECT COUNT(*) FROM annotations").fetchone()[0]==0
    else:
        result=run_ingest(kind,tmp_path,monkeypatch)
        assert "_asset_incarnation" not in result
        _, linked=assets(env,result["doc_id"])
        assert {x[0] for x in linked}==({"original"} if kind=="epub" else {"original","figure","page","layout"})
        if kind=="pdf":
            with closing(store.connect(env)) as c:
                assert c.execute("SELECT COUNT(*) FROM annotations WHERE doc_id=?",(result["doc_id"],)).fetchone()[0]==1

def test_pdf_layout_rechecks_after_original(env,tmp_path,monkeypatch):
    put=store.put_blob
    created=[]
    def put_then_switch(shard,data,mime,role="original"):
        digest=put(shard,data,mime,role)
        if role=="extraction":
            with closing(store.connect(shard)) as c:
                doc=c.execute("SELECT * FROM documents").fetchone()
            assert assets(shard,doc["id"])[1]  # original/figure rows really published first
            assert store.delete_document("fixture-old",doc["id"])
            assert write("fixture-other","Replacement")==doc["id"]
            created.append(doc["id"])
            with closing(store.connect(shard)) as c:
                c.execute("INSERT INTO document_assets(doc_id,sha256,role) VALUES(?,?,'layout')",(doc["id"],"prior"))
                c.commit()
        return digest
    monkeypatch.setattr(store,"put_blob",put_then_switch)
    with pytest.raises(store.KnowledgeError,match="文書が変わった"):
        run_ingest("pdf",tmp_path,monkeypatch)
    assert assets(env,created[0])[1]==[("layout","prior")]

def test_old_unchanged_copy_and_missing_policy(env):
    a=intake.admit_for_assets("fixture-old",kind="book")
    chunks=[store.NewChunk("Synthetic",locator={"kind":"metadata"})]
    digest="f"*64
    legacy=intake.write(a,chunks,sha256=digest,ext_id="same")
    r,none=intake.write_for_assets(a,chunks,sha256=digest,ext_id="same")
    assert r["unchanged"] and r["doc_id"]==legacy["doc_id"] and none is None
    r,one=intake.write_for_assets(a,chunks,sha256=digest,ext_id="same",force=True)
    assert one is not None and one.doc_id==r["doc_id"]
    assert store.copy_collection("fixture-old","fixture-copy")
    copied=store.list_documents("fixture-copy")[0]
    dst=store.require_collection("fixture-copy")
    with pytest.raises(store.KnowledgeError):
        with store.asset_publication(replace(one,collection=dst.name,collection_id=dst.id,doc_id=copied["id"])):
            pytest.fail("copy must not inherit source receipt")
    with closing(store.connect(env)) as c:
        c.execute("UPDATE documents SET meta='{}' WHERE id=?",(one.doc_id,))
        c.commit()
    with pytest.raises(store.KnowledgeError):
        with store.asset_publication(one):
            pytest.fail("material metadata change must invalidate delayed work")
    no_text=replace(a,store_fulltext=False)
    r,none=intake.write_for_assets(no_text,chunks,sha256=digest,ext_id="metadata-only",body="withheld")
    assert none is None and not assets(env,r["doc_id"])[1]

@pytest.mark.parametrize("kind",["pdf","epub"])
def test_metadata_only_actual_ingest_never_places_blobs(env,tmp_path,monkeypatch,kind):
    a=replace(intake.admit("fixture-old",kind="book"),store_fulltext=False)
    monkeypatch.setattr(store,"put_blob",lambda *args,**kwargs: pytest.fail("metadata-only must not place assets"))
    r=run_ingest(kind,tmp_path,monkeypatch,admission=a)
    assert "_asset_incarnation" not in r
    with closing(store.connect(env)) as c:
        assert c.execute("SELECT COUNT(*) FROM bodies WHERE doc_id=?",(r["doc_id"],)).fetchone()[0]==0
        assert c.execute("SELECT 1 FROM sqlite_master WHERE name='asset_incarnations'").fetchone() is None
    assert not assets(env,r["doc_id"])[1]

def test_publication_exception_rolls_back_asset_links(env):
    a=intake.admit_for_assets("fixture-old",kind="book")
    _,receipt=intake.write_for_assets(a,[store.NewChunk("Synthetic")],sha256="f"*64)
    with pytest.raises(RuntimeError,match="fixture rollback"):
        with store.asset_publication(receipt) as c:
            c.execute("INSERT INTO document_assets(doc_id,sha256,role) VALUES(?,?,'original')",(receipt.doc_id,"test"))
            raise RuntimeError("fixture rollback")
    assert assets(env,receipt.doc_id)[1]==[]

@pytest.mark.parametrize("change",["rules","collection_kind","collection_config","collection_sensitivity"])
@pytest.mark.parametrize("aba",[False,True])
def test_policy_and_collection_epoch_revokes(env,change,aba):
    a=intake.admit_for_assets("fixture-old",kind="book")
    r,receipt=intake.write_for_assets(a,[store.NewChunk("Synthetic")],sha256="f"*64)
    if change=="rules":
        table=access_gate.default_rules()
        assert access_gate.action_for("protected","human")=="allow"
        table["rules"]["protected"]["human"]="deny"
        assert access_gate.save_override(table)==[]
        if aba:
            access_gate.reset_override()
    else:
        with closing(store.connect(env)) as c:
            col={"collection_kind":"kind","collection_config":"config","collection_sensitivity":"sensitivity"}[change]
            before=c.execute(f"SELECT {col} FROM collections WHERE name='fixture-old'").fetchone()[0]
            new={"kind":"paper","config":'{"fixture_revision":2}',"sensitivity":"public"}[col]
            c.execute(f"UPDATE collections SET {col}=? WHERE name='fixture-old'",(new,))
            if aba:
                c.execute(f"UPDATE collections SET {col}=? WHERE name='fixture-old'",(before,))
            c.commit()
    with pytest.raises(store.KnowledgeError):
        with store.asset_publication(receipt):
            pytest.fail("policy/collection epoch was revoked")
    assert assets(env,r["doc_id"])[1]==[]

@pytest.mark.parametrize("restriction",["processing","store"])
def test_fresh_policy_denial_on_previous_admission(env,restriction):
    # Admission was made before a restrictive policy was published.
    prior=intake.admit_for_assets("fixture-old",kind="book")
    assert prior.store_fulltext
    table=access_gate.default_rules()
    if restriction=="processing":
        table["presets"]["protected"]["store_fulltext"]=False
        for row in table["categories"]:
            if row["class"]=="protected":
                row.setdefault("processing",{})["store_fulltext"]=False
    else:
        table["rules"]["protected"]["human"]="deny"
    assert access_gate.save_override(table)==[]
    with pytest.raises(store.KnowledgeError,match="資料の規則が変わった"):
        intake.write_for_assets(prior,[store.NewChunk("Synthetic")],body="Synthetic",sha256="f"*64)
    with closing(store.connect(env)) as c:
        for name in ("documents","bodies","chunks","chunks_fts","vectors"):
            assert c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]==0

def test_unrelated_collection_change_does_not_revoke(env):
    a=intake.admit_for_assets("fixture-old",kind="book")
    _,receipt=intake.write_for_assets(a,[store.NewChunk("Synthetic")],sha256="f"*64)
    store.set_collection_config("fixture-other",{"revision":2})
    with store.asset_publication(receipt):
        pass

def test_differing_source_digest_is_refused_before_publication(env):
    a=intake.admit_for_assets("fixture-old",kind="book")
    r,receipt=intake.write_for_assets(a,[store.NewChunk("Synthetic")],sha256="f"*64)
    assert ingest._require_asset_source(receipt,"f"*64) is receipt
    with pytest.raises(store.KnowledgeError,match="原本が取り込み時の文書と一致しません"):
        ingest._require_asset_source(receipt,"e"*64)
    assert assets(env,r["doc_id"])[1]==[]

@pytest.mark.parametrize("kind",["pdf","epub"])
@pytest.mark.parametrize("when",["before_blob","during_blob"])
def test_actual_ingest_policy_change_before_publication(env,tmp_path,monkeypatch,kind,when):
    write=intake.write_for_assets
    put=store.put_blob
    calls=[]
    def revoke():
        table=access_gate.default_rules()
        table["rules"]["protected"]["human"]="deny"
        access_gate.save_override(table)
    def write_then_revoke(*args,**kwargs):
        result=write(*args,**kwargs)
        if when=="before_blob":
            revoke()
        return result
    def put_then_revoke(shard,data,mime,role="original"):
        calls.append(role)
        if when=="during_blob" and role=="original":
            revoke()
        return put(shard,data,mime,role)
    monkeypatch.setattr(intake,"write_for_assets",write_then_revoke)
    monkeypatch.setattr(store,"put_blob",put_then_revoke)
    with pytest.raises(store.KnowledgeError,match="資料の規則が変わった"):
        run_ingest(kind,tmp_path,monkeypatch)
    assert bool(calls)==(when=="during_blob")
    with closing(store.connect(env)) as c:
        assert c.execute("SELECT COUNT(*) FROM document_assets").fetchone()[0]==0

def test_current_license_document_denial(env):
    from app.knowledge import standards_license
    intake.create_collection("fixture-standard",policy_kind="standard",shard="standards",kind="standard")
    record=standards_license.LicenseRecord(designation="Synthetic",instrument="user_authored")
    a=intake.admit_for_assets("fixture-standard",record,kind="standard")
    assert a.store_fulltext
    chunks=[store.NewChunk("Synthetic")]
    _,ok=intake.write_for_assets(a,chunks,sha256="f"*64)
    with store.asset_publication(ok):
        pass
    # Malformed historical record at the current document; storage authority is independently checked.
    stale_meta={**a.meta,"license_input":{"instrument":"unknown"}}
    with pytest.raises(store.KnowledgeError,match="取り込み前の許可"):
        intake.write_for_assets(replace(a,meta=stale_meta),chunks,sha256="e"*64)
    assert len(store.list_documents("fixture-standard"))==1

def test_policy_writer_waits_for_inflight_commit(env):
    import threading
    a=intake.admit_for_assets("fixture-old",kind="book")
    _,receipt=intake.write_for_assets(a,[store.NewChunk("Synthetic")],sha256="f"*64)
    start=threading.Event()
    done=threading.Event()
    errors=[]
    def writer():
        try:
            table=access_gate.default_rules()
            table["rules"]["protected"]["human"]="deny"
            start.set()
            access_gate.save_override(table)
        except BaseException as exc:
            errors.append(exc)
        finally:
            done.set()
    with store.asset_publication(receipt):
        worker=threading.Thread(target=writer)
        worker.start()
        assert start.wait(1)
        assert not done.wait(.1)
    worker.join(timeout=2)
    assert done.is_set() and not errors
    with pytest.raises(store.KnowledgeError):
        with store.asset_publication(receipt):
            pytest.fail("writer invalidated the receipt")

def row_counts(shard):
    with closing(store.connect(shard)) as c:
        return tuple(c.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in
                     ("documents","bodies","chunks","chunks_fts","vectors","document_assets"))

@pytest.mark.parametrize("how", ["rule","rule_aba","kind_aba","config_aba","scope_aba","tampered","unstamped"])
def test_stale_admission_never_writes_or_replaces_body(env,how):
    import numpy as np
    legacy=intake.admit("fixture-old",kind="book")
    old=intake.write(legacy,[store.NewChunk("Original")],body="Original",sha256="a"*64,ext_id="existing")
    a=intake.admit_for_assets("fixture-old",kind="book")
    before=row_counts(env)
    if how.startswith("rule"):
        table=access_gate.default_rules()
        table["rules"]["protected"]["human"]="deny"
        access_gate.save_override(table)
        if how=="rule_aba":
            access_gate.reset_override()
    elif how in ("kind_aba","config_aba","scope_aba"):
        col={"kind_aba":"kind","config_aba":"config","scope_aba":"sensitivity"}[how]
        change={"kind":"paper","config":'{"changed":true}',"sensitivity":"public"}[col]
        with closing(store.connect(env)) as c:
            current=c.execute(f"SELECT {col} FROM collections WHERE name='fixture-old'").fetchone()[0]
            c.execute(f"UPDATE collections SET {col}=? WHERE name='fixture-old'",(change,))
            c.execute(f"UPDATE collections SET {col}=? WHERE name='fixture-old'",(current,))
            c.commit()
    elif how=="tampered":
        a=replace(a,sensitivity="public")
    elif how=="unstamped":
        a=legacy
    with pytest.raises(store.KnowledgeError):
        intake.write_for_assets(a,[store.NewChunk("Must not persist",vector=np.array([1,2],np.float32))],
                                body="Must not persist",sha256="b"*64,ext_id="existing",force=True,model="test")
    assert row_counts(env)==before
    with closing(store.connect(env)) as c:
        assert c.execute("SELECT text FROM bodies WHERE doc_id=?",(old["doc_id"],)).fetchone()[0]=="Original"

@pytest.mark.parametrize("kind",["pdf","epub"])
def test_ingest_rule_change_before_body_write(env,tmp_path,monkeypatch,kind):
    prior=intake.admit_for_assets("fixture-old",kind="book")
    table=access_gate.default_rules()
    table["rules"]["protected"]["human"]="deny"
    access_gate.save_override(table)
    monkeypatch.setattr(store,"put_blob",lambda *a,**k: pytest.fail("no original blob"))
    with pytest.raises(store.KnowledgeError):
        run_ingest(kind,tmp_path,monkeypatch,admission=prior)
    assert row_counts(env)==(0,0,0,0,0,0)

def test_pdf_digest_mismatch_before_body(env,tmp_path,monkeypatch):
    original=ingest.pdf_ingest.extract
    async def bad_extract(path,**kw):
        return SimpleNamespace(sha256="f"*64,notices=[],page_count=1,pages=[],figure_pages=[],text="wrong",images=[],chunks=[])
    monkeypatch.setattr(ingest.pdf_ingest,"extract",bad_extract)
    path=tmp_path/"input.pdf"
    path.write_bytes(b"%PDF synthetic actual")
    with pytest.raises(store.KnowledgeError,match="原本"):
        asyncio.run(ingest.ingest_pdf("fixture-old",path))
    assert row_counts(env)==(0,0,0,0,0,0)

@pytest.mark.parametrize("failure",["none","different_owner","inactive","revoke_regrant","missing_edit"])
def test_live_job_actor_is_rechecked(env,monkeypatch,failure):
    from app.database import Base, SessionLocal, engine
    from app.models import User, Role
    from app.jobs import service as jobs
    import json, uuid
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        role=Role(name="fixture-"+uuid.uuid4().hex,permissions_json=json.dumps(["workflows.edit"]))
        db.add(role); db.flush()
        user=User(username="fixture-"+uuid.uuid4().hex,password_hash="fixture",role_id=role.id,totp_enabled=True)
        other=User(username="fixture-"+uuid.uuid4().hex,password_hash="fixture",role_id=role.id,totp_enabled=True)
        db.add_all([user,other]); db.commit(); owner_id=user.id; other_id=other.id; role_id=role.id
    job=jobs.Job(id="synthetic-job",kind="knowledge.pdf",title="Synthetic",status="running",owner_user_id=owner_id)
    monkeypatch.setattr(jobs,"get",lambda id_: job if id_==job.id else None)
    admission=intake.admit_for_assets("fixture-old",kind="book",job=job)
    with SessionLocal() as db:
        if failure=="none":
            pass
        elif failure=="different_owner":
            job.owner_user_id=other_id
        elif failure=="missing_edit":
            db.get(Role,role_id).permissions_json="[]"
        else:
            db.get(User,owner_id).is_active=False
        db.commit()
        if failure=="revoke_regrant":
            db.get(User,owner_id).is_active=True
            db.commit()
    if failure=="none":
        result,receipt=intake.write_for_assets(admission,[store.NewChunk("Synthetic")],job=job,body="Synthetic",sha256="f"*64)
        assert result["doc_id"]==receipt.doc_id
        assert row_counts(env)==(1,1,1,1,0,0)
    else:
        with pytest.raises(store.KnowledgeError):
            intake.write_for_assets(admission,[store.NewChunk("Synthetic")],job=job,body="Synthetic",sha256="f"*64)
        assert row_counts(env)==(0,0,0,0,0,0)

@pytest.mark.parametrize("kind",["pdf","standard"])
def test_resume_runner_rejects_mismatched_source_owner_before_ingest(env,tmp_path,kind):
    from app.knowledge import ingest_resume
    from app.jobs import service as jobs
    path=tmp_path/"synthetic.pdf"
    path.write_bytes(b"synthetic")
    jobkind=ingest_resume.KIND_PDF if kind=="pdf" else ingest_resume.KIND_STANDARD
    params={"collection":"fixture-old","path":str(path),"pdf_path":str(path),"user_id":12}
    runner=(ingest_resume.pdf_runner if kind=="pdf" else ingest_resume.standard_runner)(params)
    job=jobs.Job(id="synthetic-owner",kind=jobkind,title="fixture",status="running",owner_user_id=13)
    with pytest.raises(ValueError,match="取り込み元"):
        asyncio.run(runner(job))
    assert row_counts(env)==(0,0,0,0,0,0)

@pytest.mark.parametrize("kind", ["knowledge.reader_refresh", "knowledge.table_refine"])
@pytest.mark.parametrize("change", ["none", "unregistered", "canceled", "wrong_permission", "revoked", "wrapped_none", "forged_wrapper"])
def test_progress_wrapper_does_not_replace_registered_job(env, monkeypatch, kind, change):
    """Only the known progress adapter around a live settings-authorized Job is admitted."""
    import json
    import uuid
    from app.database import Base, SessionLocal, engine
    from app.models import User, Role
    from app.jobs import service as jobs
    from app.knowledge.reader.refresh import _Prefixed

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        role = Role(name="fixture-" + uuid.uuid4().hex,
                    permissions_json=json.dumps(["workflows.edit" if change == "wrong_permission" else "settings.manage"]))
        db.add(role)
        db.flush()
        user = User(username="fixture-" + uuid.uuid4().hex, password_hash="fixture",
                    role_id=role.id, totp_enabled=True)
        db.add(user)
        db.commit()
        owner_id = user.id
    job = jobs.Job(id=uuid.uuid4().hex, kind=kind, title="fixture", status="running", owner_user_id=owner_id)
    if change != "unregistered":
        monkeypatch.setitem(jobs._jobs, job.id, job)
    wrapped = _Prefixed(job, "test progress")
    if change == "wrapped_none":
        wrapped = _Prefixed(None, "test progress")
    if change == "forged_wrapper":
        wrapped = SimpleNamespace(_job=job, **vars(job))
    if change == "canceled":
        job.cancel_requested = True
    if change in ("none", "revoked"):
        admission = intake.admit_for_assets("fixture-old", kind="book", job=wrapped)
        if change == "none":
            result, receipt = intake.write_for_assets(admission, [store.NewChunk("fixture")], job=wrapped,
                                                      body="fixture", sha256="f" * 64)
            assert result["doc_id"] == receipt.doc_id
            return
        with SessionLocal() as db:
            db.get(User, owner_id).is_active = False
            db.commit()
        with pytest.raises(store.KnowledgeError):
            intake.write_for_assets(admission, [store.NewChunk("fixture")], job=wrapped,
                                    body="fixture", sha256="f" * 64)
    else:
        with pytest.raises(store.KnowledgeError):
            intake.admit_for_assets("fixture-old", kind="book", job=wrapped)
    assert row_counts(env) == (0, 0, 0, 0, 0, 0)
