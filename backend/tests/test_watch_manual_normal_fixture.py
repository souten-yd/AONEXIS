"""
目的: 手動ウォッチを正規の認証済み API と Job から起動できることを確かめる。
根拠: 同期ルートから非同期 Job を起動すると実行ループが無い。
評価: 合成資料の通常実行・重複防止・入庫前の取消。
対象: feature:patents, file:backend/app/patents/router.py, file:backend/app/patents/watch.py
"""
import asyncio
from app.knowledge import ingest, sources
from app.jobs import service as jobs
from tests.conftest import CSRF_HEADERS
from tests.test_patent_watch import fresh, EPO

def test_manual_watch_actual_api_normal(admin_client, monkeypatch):
    calls = []
    async def no_embed(*a, **kw): return "", False
    def fetch(source, query, limit):
        calls.append((source,query))
        return sources.epo_docs(EPO)
    monkeypatch.setattr(ingest,"_embed",no_embed)
    monkeypatch.setattr(sources,"fetch",fetch)
    case = admin_client.post("/api/v1/patents/cases", json={"title":"Fictional fixture"}, headers=CSRF_HEADERS)
    assert case.status_code==201,case.text
    cid = case.json()["id"]
    watch = admin_client.post(f"/api/v1/patents/cases/{cid}/watches",json={"source":"epo","query":"fixture"},headers=CSRF_HEADERS)
    assert watch.status_code==201,watch.text
    wid=watch.json()["id"]
    for expected in [1,0]:
        run=admin_client.post(f"/api/v1/patents/cases/{cid}/watches/{wid}/run",headers=CSRF_HEADERS)
        assert run.status_code==201,run.text
        job=jobs.get(run.json()["job_id"])
        assert job is not None and job.owner_user_id is not None
        async def wait():
            for _ in range(2000):
                if job.status not in ("queued","running"):break
                await asyncio.sleep(.005)
        admin_client.portal.call(wait)
        assert job.status=="succeeded",job.error
        assert job.result["new"]==expected
    assert len(calls)==2
    listed=admin_client.get(f"/api/v1/patents/cases/{cid}/watches")
    assert listed.status_code==200
    assert len(listed.json()["hits"])==1


def test_manual_watch_actual_api_cancel_before_ingest(admin_client, monkeypatch):
    import threading
    entered=threading.Event()
    release=threading.Event()
    intake_calls=[]
    def fetch(*args):
        entered.set()
        assert release.wait(5)
        return sources.epo_docs(EPO)
    async def observe(*args, **kwargs):
        intake_calls.append(True)
        return {"documents":[]}
    monkeypatch.setattr(sources, "fetch", fetch)
    monkeypatch.setattr(sources, "ingest", observe)
    cid=admin_client.post("/api/v1/patents/cases", json={"title":"Fictional cancel fixture"},headers=CSRF_HEADERS).json()["id"]
    wid=admin_client.post(f"/api/v1/patents/cases/{cid}/watches",json={"source":"epo","query":"fixture"},headers=CSRF_HEADERS).json()["id"]
    run=admin_client.post(f"/api/v1/patents/cases/{cid}/watches/{wid}/run",headers=CSRF_HEADERS)
    assert run.status_code==201,run.text
    job=jobs.get(run.json()["job_id"])
    try:
        assert entered.wait(3)
        stop=admin_client.post(f"/api/v1/jobs/{job.id}/cancel",headers=CSRF_HEADERS)
        assert stop.status_code==200,stop.text
    finally:
        release.set()
    async def wait():
        for _ in range(100):
            if job.status=="canceled":break
            await asyncio.sleep(.01)
        await asyncio.sleep(.05)
    admin_client.portal.call(wait)
    assert job.status=="canceled"
    assert not intake_calls
    assert not admin_client.get(f"/api/v1/patents/cases/{cid}/watches").json()["hits"]
