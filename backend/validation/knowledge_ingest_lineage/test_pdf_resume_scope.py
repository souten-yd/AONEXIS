"""Synthetic actual Job queue, restart and PDF/EPUB registration; no real documents."""
import asyncio
import json
from contextlib import closing
from hashlib import sha256
from zipfile import ZipFile

import pytest
from test_url_lineage import env, registered_actor, stub_boundaries
from app.jobs import service as jobs
from app.knowledge import ingest_resume, store, access_gate, upload
from app.knowledge.reader import register
from app.database import SessionLocal
from app.models import User


def stage(owner, kind):
    id_ = "a" * 32
    folder = upload.root() / id_
    folder.mkdir(parents=True)
    path = folder / f"book.{kind}"
    if kind == "pdf":
        path.write_bytes(b"%PDF synthetic first revision")
    else:
        with ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/epub+zip")
            z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="book.opf"/></rootfiles></container>')
            z.writestr("book.opf", '<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>Fixture</dc:title></metadata><manifest><item id="c" href="c.xhtml"/></manifest><spine><itemref idref="c"/></spine></package>')
            z.writestr("c.xhtml", "<html><body><p>Only synthetic source content.</p></body></html>")
    (folder / ".meta.json").write_text(json.dumps({"user_id":owner,"name":path.name,"kind":kind}))
    return id_, path


@pytest.fixture
def queue(env, monkeypatch, tmp_path):
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "_pending", [])
    monkeypatch.setattr(jobs, "_running_count", 0)
    monkeypatch.setattr(jobs, "_shutdown_started", False)
    root=tmp_path / "resume"
    root.mkdir()
    monkeypatch.setattr(jobs, "_resume_dir", lambda:root)
    user,_=registered_actor(monkeypatch)
    jobs._jobs.clear()
    stub_boundaries(monkeypatch)
    return user,root


async def wait_done(job):
    await asyncio.wait_for(job.task, timeout=5)


@pytest.mark.parametrize("kind", ["pdf", "epub"])
@pytest.mark.parametrize("change", ["none", "source", "collection", "rules", "owner", "missing_seal", "forged_id"])
def test_real_resume(queue, monkeypatch, kind, change):
    user,root=queue
    upload_id,path=stage(user.id,kind)
    original_hash=sha256(path.read_bytes()).hexdigest()
    params=ingest_resume.pdf_params(collection="fixture-old", path=path, upload_id=upload_id,
                                  user_id=user.id,title="",describe_figures=False,quality="fast",exclusive=False)
    actual=register.ingest_file
    entered=asyncio.Event()
    calls=[]
    async def block_first(*args, **kwargs):
        calls.append((args,kwargs))
        assert kwargs["expected_source_sha"]==original_hash
        if len(calls)==1:
            entered.set(); await asyncio.Future()
        return await actual(*args,**kwargs)
    monkeypatch.setattr(register,"ingest_file",block_first)

    async def scenario():
        job=jobs.create(ingest_resume.KIND_PDF,"fixture",ingest_resume.pdf_runner(params),owner_user_id=user.id,resume=params)
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert params["sealed_job_id"]==job.id
        monkeypatch.setattr(jobs,"_shutdown_started",True)
        job.task.cancel()
        await asyncio.gather(job.task,return_exceptions=True)
        assert path.exists()
        jobs._jobs.clear()
        # Re-open persisted key, generation schema and rules rather than
        # relying on the import-time caches of the previous logical process.
        from app.security.crypto import _fernet_material
        _fernet_material.cache_clear()
        store._schema_ready.clear()
        monkeypatch.setattr(access_gate,"_state",{"rules":None,"override":None,"problems":[]})
        monkeypatch.setattr(jobs,"_shutdown_started",False)
        assert jobs.recover_on_startup()>=1
        record=root/f"{job.id}.json"
        if change=="source":
            path.write_bytes(b"%PDF synthetic changed")
        elif change=="collection":
            with closing(store.connect("general")) as c:
                c.execute("UPDATE collections SET sensitivity='public' WHERE name='fixture-old'")
                c.execute("UPDATE collections SET sensitivity='confidential' WHERE name='fixture-old'")
                c.commit()
        elif change=="rules":
            access_gate.reset_override()
        elif change=="owner":
            with SessionLocal() as db:
                db.get(User,user.id).is_active=False; db.commit()
        elif change in ("missing_seal","forged_id"):
            raw=json.loads(record.read_text())
            if change=="missing_seal":raw["params"].pop("resume_mac")
            else:raw["params"]["sealed_job_id"]="bad"
            record.write_text(json.dumps(raw))
        resumed=await jobs.resume_after_startup()
        if change in ("missing_seal","forged_id"):
            assert resumed==[]
            assert len(calls)==1 and path.exists()
        else:
            assert len(resumed)==1
            successor=jobs.get(resumed[0])
            assert successor.id!=job.id and successor.owner_user_id==user.id
            await wait_done(successor)
            assert successor.status==("succeeded" if change=="none" else "failed"), successor.error
            if change=="none":
                assert len(calls)==2 and not path.exists()
                docs=store.list_documents("fixture-old")
                assert len(docs)==1
                with closing(store.connect("general")) as c:
                    assert c.execute("SELECT COUNT(*) FROM document_assets WHERE role='original'").fetchone()[0]==1
                    assert c.execute("SELECT sha256 FROM documents").fetchone()[0]==original_hash
            else:
                assert len(calls)==1 and path.exists()
        if change!="none":assert not store.list_documents("fixture-old")
    asyncio.run(scenario())

@pytest.mark.parametrize("change", ["none", "source", "rules"])
def test_manual_pause_resume(queue, monkeypatch, change):
    user,root=queue
    uid,path=stage(user.id,"pdf")
    params=ingest_resume.pdf_params(collection="fixture-old",path=path,upload_id=uid,user_id=user.id,
                                    title="",describe_figures=False,quality="fast",exclusive=False)
    entered=asyncio.Event()
    calls=[]
    async def fake(*args,**kwargs):
        calls.append(kwargs["expected_source_sha"])
        if len(calls)==1:
            entered.set()
            await asyncio.Future()
        return {"doc_id":1}
    monkeypatch.setattr(register,"ingest_file",fake)

    async def scenario():
        first=jobs.create(ingest_resume.KIND_PDF,"fixture",ingest_resume.pdf_runner(params),owner_user_id=user.id,resume=params)
        await asyncio.wait_for(entered.wait(),timeout=5)
        assert await jobs.stop(first.id)=="interrupted" and path.exists()
        if change=="source": path.write_bytes(b"%PDF mutated")
        if change=="rules": access_gate.reset_override()
        successor=await jobs.resume_stopped(first.id)
        await wait_done(successor)
        assert successor.id!=first.id
        assert successor.status==("succeeded" if change=="none" else "failed"),successor.error
        assert len(calls)==(2 if change=="none" else 1)
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["source", "rules"])
def test_initial_wait_cannot_refresh_authority(queue, monkeypatch, change):
    user,root=queue
    uid,path=stage(user.id,"pdf")
    params=ingest_resume.pdf_params(collection="fixture-old",path=path,upload_id=uid,user_id=user.id,
                                    title="",describe_figures=False,quality="fast",exclusive=False)
    calls=[]
    async def fake(*args,**kwargs):
        calls.append(kwargs)
        return {"doc_id":1}
    monkeypatch.setattr(register,"ingest_file",fake)

    async def scenario():
        monkeypatch.setattr(jobs,"MAX_CONCURRENT",0)
        first=jobs.create(ingest_resume.KIND_PDF,"fixture",ingest_resume.pdf_runner(params),owner_user_id=user.id,resume=params)
        assert first.status=="queued"
        if change=="source":path.write_bytes(b"%PDF mutated")
        else:access_gate.reset_override()
        monkeypatch.setattr(jobs,"MAX_CONCURRENT",1)
        jobs._dispatch()
        await wait_done(first)
        assert first.status=="failed" and not calls and path.exists()
    asyncio.run(scenario())
