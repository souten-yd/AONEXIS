"""目的: 正常な公開規格ウォッチの件数と要約の重複防止。
根拠: 同一原本は新規件数に数えず、完了要約を繰り返さない。
評価: 合成公開資料の認証済み手動・定期 Job、通常取消、初回要約失敗の再試行、
新版・人の要約修正の保持。実外部通信やモデルは使わない。
対象: feature:knowledge, file:backend/app/knowledge/standards.py, file:backend/app/knowledge/public_standards.py
"""
import asyncio
import hashlib
import json
import shutil
import threading
import pytest

from app.config import data_dir
from app.jobs import service as jobs
from app.knowledge import documents, ingest, pdf_ingest, public_standards, store, docview
from app.web_collector import public_standards as wire
from tests.conftest import CSRF_HEADERS
from tests.test_docextract import _pdf, _text

@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    from app.knowledge import storage
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    async def no_embed(*args, **kwargs): return "", False
    async def no_describe(*args, **kwargs): return ""
    monkeypatch.setattr(ingest, "_embed", no_embed)
    monkeypatch.setattr(pdf_ingest, "describe_page", no_describe)
    monkeypatch.setenv("CONTROL_DECK_PDF_VLM_TABLES", "0")
    yield
    store._schema_ready.clear()

def setup(monkeypatch, source, hold=None, control=None):
    if control is None:
        control = {}
    designation, rev, publisher, distribution = (
        ("AC 20-115D", "D", "FAA", "") if source == "faa" else ("MIL-STD-810H", "H", "DoD", "A"))
    text = "SYNTHETIC " + source.upper() + " ORDINARY FIXTURE ONLY"
    data = _pdf([_text(60,780,18,"1 Synthetic Overview","F2") + _text(60,740,12,text),
                 _text(60,780,18,"2 Synthetic Scope","F2") + _text(60,740,12,"Fictional typography test.")])
    doc = wire.StdDoc(publisher=publisher, source=source, designation=designation,
        title="Synthetic typography fixture", revision=rev, status="current", distribution=distribution,
        source_url="https://fixture.invalid/public-metadata", pdf_url="https://fixture.invalid/public-pdf", pdf=data)
    control.update(doc=doc, text=text)
    calls, summaries = [], []
    async def find(session, query, limit):
        calls.append((source,"find",query))
        return [{"number": designation, "ident": "fixture"}]
    async def download(session, row, **kwargs):
        calls.append((source,"document"))
        if hold:
            entered, released = hold
            entered.set()
            assert await asyncio.to_thread(released.wait, 5)
        return control["doc"]
    if source == "faa":
        monkeypatch.setattr(wire, "faa_find", find)
        monkeypatch.setattr(wire, "faa_document", download)
    else:
        monkeypatch.setattr(wire, "assist_search", find)
        monkeypatch.setattr(wire, "assist_document", download)
    async def summary(prompt, job=None):
        assert control["text"] in prompt
        summaries.append(job.kind if job else None)
        if control.get("fail_once") and len(summaries) == 1:
            raise RuntimeError("fixture summary temporarily unavailable")
        return json.dumps({"summary":"Synthetic local summary.", "scope":"Fictional.", "title_ja":"Synthetic"}), "fixture-model"
    monkeypatch.setattr(public_standards,"_complete_local",summary)
    return designation, data, text, calls, summaries

def watch_create(client, source):
    case=client.post("/api/v1/patents/cases",json={"title":"Synthetic document layout watcher"},headers=CSRF_HEADERS)
    assert case.status_code==201, case.text
    cid=case.json()["id"]
    watch=client.post(f"/api/v1/patents/cases/{cid}/watches",json={"source":source,"query":"synthetic fixture layout","interval_hours":24},headers=CSRF_HEADERS)
    assert watch.status_code==201,watch.text
    return cid,watch.json()["id"]

def start(client,cid,wid):
    run=client.post(f"/api/v1/patents/cases/{cid}/watches/{wid}/run",headers=CSRF_HEADERS)
    assert run.status_code==201,run.text
    job=jobs.get(run.json()["job_id"])
    assert job is not None and job.kind=="patents.watch" and job.owner_user_id is not None
    return job

def wait(client,job):
    async def done():
        for _ in range(3000):
            if job.status not in ("queued","running"): break
            await asyncio.sleep(.005)
    client.portal.call(done)

@pytest.mark.parametrize("source",["faa","assist"])
def test_normal_standard_watch(admin_client,monkeypatch,source):
    designation,data,text,calls,summaries=setup(monkeypatch,source)
    cid,wid=watch_create(admin_client,source)
    first=start(admin_client,cid,wid)
    wait(admin_client,first)
    assert first.status=="succeeded",first.error
    assert first.result=={"fetched":1,"new":1}
    docs=store.list_documents("standards")
    assert len(docs)==1
    ref=f"standards:{docs[0]['id']}"
    original=hashlib.sha256(data).hexdigest()
    def verify():
        doc=documents.get_document(ref)
        assert doc["ai_use"]=="allowed" and doc["sensitivity"]=="public"
        assert doc["meta"]["standard"]["designation"]==designation
        assert doc["meta"]["summary"]=="Synthetic local summary."
        assert text in documents.document_text(ref)
        assert {a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original"}=={original}
        assert store.blob_path(original).read_bytes()==data
        layout,_=docview.load_layout(ref,shared=True)
        assert len(layout["pages"])==2 and text in json.dumps(layout)
        assert len(store.list_documents("standards"))==1
    verify()
    repeated=start(admin_client,cid,wid)
    wait(admin_client,repeated)
    assert repeated.status=="succeeded",repeated.error
    verify()
    listing=admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()
    assert len(listing["hits"])==1 and listing["hits"][0]["doc_ref"]==ref
    assert len(calls)==4
    print("NORMAL",source,"first",first.result,"repeat",repeated.result,"hits",len(listing["hits"]),
          "summary_calls",len(summaries),"summary_job_kinds",summaries,"original",original)
    # User-visible contract: only newly added documents are reported as new.
    assert repeated.result=={"fetched":1,"new":0}
    assert len(summaries)==1
    assert public_standards._legacy_summary_state(ref,original)=="unchanged_summary_current"

@pytest.mark.parametrize("source",["faa","assist"])
def test_normal_user_cancellation(admin_client,monkeypatch,source):
    entered,released=threading.Event(),threading.Event()
    _,_,_,calls,summaries=setup(monkeypatch,source,hold=(entered,released))
    cid,wid=watch_create(admin_client,source)
    job=start(admin_client,cid,wid)
    try:
        assert entered.wait(5)
        stop=admin_client.post(f"/api/v1/jobs/{job.id}/cancel",headers=CSRF_HEADERS)
        assert stop.status_code==200,stop.text
    finally:
        released.set()
    wait(admin_client,job)
    assert job.status=="canceled",job.error
    assert not summaries
    assert not admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()["hits"]
    assert store.find_collection("standards") is None or not store.list_documents("standards")
    print("CANCEL",source,"status",job.status,"no_summary_or_document_or_hit")

@pytest.mark.parametrize("source",["faa","assist"])
def test_existing_scheduler_normal(admin_client,monkeypatch,source):
    from types import SimpleNamespace
    from app.patents import watch as engine
    _,data,_,calls,summaries=setup(monkeypatch,source)
    cid,wid=watch_create(admin_client,source)
    # A clock advanced by 25 hours models the existing configured schedule
    # without modifying a job or watch table or waiting until tomorrow.
    # Far-future fixture hour, distinct by source, avoids existing idempotency keys.
    now=engine.time.time()+10*365*86400+(0 if source=="faa" else 5*86400)
    fixture_time=SimpleNamespace(time=lambda:now)
    monkeypatch.setattr(engine,"time",fixture_time)
    observed=[]
    for i in range(2):
        fixture_time.time=lambda i=i:now+i*25*3600
        previous={j.id for j in jobs._jobs.values()}
        launched=admin_client.portal.call(engine.tick)
        assert launched["watches"]==1,launched
        created=[j for j in jobs._jobs.values() if j.id not in previous and j.kind=="patents.watch"]
        assert len(created)==1
        job=created[0]
        assert job.owner_user_id is None
        wait(admin_client,job)
        assert job.status=="succeeded",job.error
        observed.append(job.result)
    listing=admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()
    assert len(listing["hits"])==1 and len(store.list_documents("standards"))==1
    assert len(calls)==4
    print("SCHEDULE",source,"result",observed,"hits",len(listing["hits"]),"summary_calls",len(summaries))
    assert observed==[{"fetched":1,"new":1},{"fetched":1,"new":0}]
    assert len(summaries)==1

@pytest.mark.parametrize("source",["faa","assist"])
def test_genuine_missing_summary_then_repeat(admin_client,monkeypatch,source):
    state={"fail_once":True}
    designation,data,text,calls,summaries=setup(monkeypatch,source,control=state)
    cid,wid=watch_create(admin_client,source)
    first=start(admin_client,cid,wid)
    wait(admin_client,first)
    assert first.status=="succeeded" and first.result=={"fetched":1,"new":1}
    ref=f"standards:{store.list_documents('standards')[0]['id']}"
    assert not documents.get_document(ref)["meta"].get("summary")
    again=start(admin_client,cid,wid)
    wait(admin_client,again)
    assert again.status=="succeeded" and again.result=={"fetched":1,"new":0}
    repaired=documents.get_document(ref)["meta"]
    assert repaired["summary"]=="Synthetic local summary."
    third=start(admin_client,cid,wid)
    wait(admin_client,third)
    assert third.status=="succeeded" and third.result=={"fetched":1,"new":0}
    assert documents.get_document(ref)["meta"]==repaired
    assert len(summaries)==2 and len(calls)==6
    assert len(admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()["hits"])==1
    print("MISSING",source,[j.result["new"] for j in (first,again,third)],"summary_calls",len(summaries))

@pytest.mark.parametrize("source",["faa","assist"])
def test_new_edition_then_repeat(admin_client,monkeypatch,source):
    from dataclasses import replace
    state={}
    old_designation,old_data,_,calls,summaries=setup(monkeypatch,source,control=state)
    cid,wid=watch_create(admin_client,source)
    first=start(admin_client,cid,wid)
    wait(admin_client,first)
    assert first.status=="succeeded" and first.result=={"fetched":1,"new":1}
    old_ref=f"standards:{store.list_documents('standards')[0]['id']}"
    new_rev,new_designation=("E","AC 20-115E") if source=="faa" else ("J","MIL-STD-810J")
    new_text="SYNTHETIC NEW " + source.upper() + " EDITION TYPOGRAPHY"
    new_data=_pdf([_text(60,780,18,"1 Synthetic Revision","F2") + _text(60,740,12,new_text)])
    state.update(doc=replace(state["doc"],designation=new_designation,revision=new_rev,pdf=new_data), text=new_text)
    second=start(admin_client,cid,wid)
    wait(admin_client,second)
    assert second.status=="succeeded" and second.result=={"fetched":1,"new":1}
    by_name={d["meta"]["standard"]["designation"]:d for d in (
        documents.get_document(f"standards:{row['id']}") for row in store.list_documents("standards"))}
    assert len(by_name)==2
    assert by_name[old_designation]["meta"]["standard"]["status"]=="superseded"
    assert by_name[new_designation]["meta"]["standard"]["status"]=="current"
    new_ref=by_name[new_designation]["ref"]
    for ref,data in ((old_ref,old_data),(new_ref,new_data)):
        assert {a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original"}=={hashlib.sha256(data).hexdigest()}
    assert new_text in documents.document_text(new_ref)
    third=start(admin_client,cid,wid)
    wait(admin_client,third)
    assert third.status=="succeeded" and third.result=={"fetched":1,"new":0}
    assert len(summaries)==2 and len(calls)==6
    assert len(store.list_documents("standards"))==2
    assert len(admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()["hits"])==2
    print("EDITION",source,[j.result["new"] for j in (first,second,third)],"summary_calls",len(summaries))

def test_existing_summary_manually_edited_is_preserved(admin_client,monkeypatch):
    _,_,_,_,summaries=setup(monkeypatch,"faa")
    cid,wid=watch_create(admin_client,"faa")
    first=start(admin_client,cid,wid)
    wait(admin_client,first)
    ref=f"standards:{store.list_documents('standards')[0]['id']}"
    # Ordinary correction of user-facing metadata, not a provenance/security
    # substitution. A repeated retrieval must not overwrite a reviewed summary.
    public_standards.merge_meta(ref,{"summary":"Manually reviewed summary."})
    again=start(admin_client,cid,wid)
    wait(admin_client,again)
    assert again.status=="succeeded" and again.result=={"fetched":1,"new":0}
    assert documents.get_document(ref)["meta"]["summary"]=="Manually reviewed summary."
    assert len(summaries)==1
    sha=next(a["sha256"] for a in documents.document_assets(ref) if a["role"]=="original")
    assert public_standards._legacy_summary_state(ref,sha)=="unchanged_summary_needs_review"
    print("EDITED SUMMARY retained")
