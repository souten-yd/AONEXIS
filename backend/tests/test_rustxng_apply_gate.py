"""Synthetic actual settings/engine flow. No provider process or socket."""
import asyncio
import httpx
import pytest
from app.features import rustxng, registry
from app.workflows import searxng, research_tools
from app.web_collector import egress
from app.security.offline import confidential_scope, ExternalResearchBlocked

@pytest.mark.parametrize("failure", ["stop", "write", "still_alive", "start", "identity", "success", "stopped"])
def test_apply_gate(monkeypatch,tmp_path,failure):
    place=tmp_path/"rustxng"; place.mkdir()
    (place/"run.sh").write_text("#!/bin/sh\n")
    monkeypatch.setitem(registry.FEATURES["rustxng"],"install_dir",str(place))
    monkeypatch.setattr(registry,"data_dir",lambda:tmp_path/"data")
    monkeypatch.setattr(registry,"executable",lambda name:place/"run.sh")
    monkeypatch.setattr(searxng,"registered",lambda window=searxng.SEARXNG:window is searxng.RUSTXNG)
    monkeypatch.setattr(searxng.RUSTXNG,"url_cache",(10**20,"http://127.0.0.1:29483"))
    rustxng.save({"window":"rustxng","read_pages":True})
    state={"running":failure!="stopped","failure":failure,"pid":101,"started":"old"}; sent=[]; stops=[]; starts=[]
    async def alive(url): return state["running"]
    def manager(window):
        return ({"status":"RUNNING","pid":state["pid"],"started_at":state["started"]}
                if state["running"] else {"status":"STOPPED","pid":None,"started_at":None})
    def stop(window):
        stops.append(window)
        if state["failure"]=="stop":return "stop failed"
        if state["failure"]!="still_alive":state["running"]=False
        return None
    def start(window):
        starts.append(window)
        if state["failure"]=="start":return "start failed"
        if state["failure"]=="write":
            return "write failed"
        window.prepare()
        state["running"]=True
        if state["failure"]!="identity":
            state["pid"]+=1;state["started"]="new"
    async def wait(url): pass
    def mock_transport(policy):
        def respond(req):
            sent.append(str(req.url))
            return httpx.Response(200,json={"results":[{"title":"synthetic","url":"https://public.invalid/","content":"text"}]})
        return httpx.MockTransport(respond)
    monkeypatch.setattr(searxng,"_alive",alive)
    monkeypatch.setattr(searxng,"_managed_status",manager)
    monkeypatch.setattr(searxng,"_stop_registered_app",stop)
    monkeypatch.setattr(searxng,"_start_registered_app",start)
    monkeypatch.setattr(searxng,"_wait_alive",wait)
    monkeypatch.setattr(egress,"guarded_transport",mock_transport)
    if failure=="write":
        def fail(): raise OSError("write failed")
        monkeypatch.setattr(rustxng,"write_config",fail)
    def duck(*args,**kw):pytest.fail("no fallback")
    monkeypatch.setattr(research_tools,"_duck_search",duck)
    async def exercise():
        if failure in ("success","stopped"):
            await rustxng.apply({"read_pages":False})
            assert not rustxng.pending()
            if failure=="stopped":
                assert starts==[]
            assert (await research_tools.engine_search("searxng","synthetic",3))[0]["source"]=="RustXNG"
            assert len(sent)==1
        else:
            with pytest.raises(registry.FeatureError): await rustxng.apply({"read_pages":False})
            assert rustxng.settings()["read_pages"] is False
            for url in ("","http://127.0.0.1:29483"):
                with pytest.raises(research_tools.SearchEngineError):
                    await research_tools.engine_search("searxng","synthetic",3,searxng_url=url)
            assert not sent
            assert rustxng.pending()
            await searxng.ensure_running("http://127.0.0.1:29483",searxng.RUSTXNG)
            assert not sent
            if failure=="stop":
                state["failure"]="success"
                await rustxng.apply({"read_pages":False})
                assert not rustxng.pending()
                assert (await research_tools.engine_search("searxng","synthetic",3))[0]["source"]=="RustXNG"
                assert len(sent)==1
        n=len(sent)
        with confidential_scope():
            with pytest.raises(ExternalResearchBlocked):
                await research_tools.engine_search("searxng","private fixture",3)
        assert len(sent)==n
    asyncio.run(exercise())


def test_pending_does_not_switch_default_searxng(monkeypatch,tmp_path):
    monkeypatch.setattr(registry,"data_dir",lambda:tmp_path/"data")
    rustxng._mark_pending()
    assert rustxng.settings()["window"]=="searxng" and rustxng.pending()
    sent=[]
    monkeypatch.setattr(searxng.SEARXNG,"url_cache",(10**20,"http://127.0.0.1:8888"))
    async def alive(url):return True
    monkeypatch.setattr(searxng,"_alive",alive)
    def respond(req):
        sent.append(str(req.url))
        return httpx.Response(200,json={"results":[{"title":"synthetic","url":"https://public.invalid/","content":"text"}]})
    monkeypatch.setattr(egress,"guarded_transport",lambda policy:httpx.MockTransport(respond))
    def no_duck(*args,**kw):pytest.fail("no fallback")
    monkeypatch.setattr(research_tools,"_duck_search",no_duck)
    rows=asyncio.run(research_tools.engine_search("searxng","synthetic",3))
    assert rows and "source" not in rows[0]
    assert len(sent)==1 and sent[0].startswith("http://127.0.0.1:8888/search")


def test_dispatch_waits_for_transition_and_fails_if_apply_fails(monkeypatch,tmp_path):
    place=tmp_path/"rustxng";place.mkdir()
    monkeypatch.setitem(registry.FEATURES["rustxng"],"install_dir",str(place))
    monkeypatch.setattr(registry,"data_dir",lambda:tmp_path/"data")
    monkeypatch.setattr(registry,"executable",lambda name:place/"run.sh")
    rustxng.save({"window":"rustxng","read_pages":True})
    seen=[]
    monkeypatch.setattr(egress,"guarded_transport",lambda policy:pytest.fail("must not dispatch"))
    async def exercise():
        entered=asyncio.Event();release=asyncio.Event()
        async def restart(window):
            assert rustxng.pending()
            entered.set()
            await release.wait()
            return "simulated stop failure"
        monkeypatch.setattr(searxng,"restart",restart)
        apply=asyncio.create_task(rustxng.apply({"read_pages":False}))
        await entered.wait()
        search=asyncio.create_task(research_tools.engine_search("searxng","synthetic",3))
        await asyncio.sleep(.02)
        assert not search.done() # admission serialized while settings are in transition
        release.set()
        with pytest.raises(registry.FeatureError):await apply
        with pytest.raises(research_tools.SearchEngineError):await search
        assert rustxng.pending()
    asyncio.run(exercise())
