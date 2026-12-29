"""目的: Legacy primary research intent travels through chat/plan without changing the budget or providers.
根拠: #1250、一次資料の指定を探索深度・形と分離し、既存の予算・権限・機密の境界を維持する回帰試験。
評価: 合成入力と実ルート、取得・LLMコールバックを模擬。外部への通信なし。
対象: file:backend/app/workflows/chat_persist.py, file:backend/app/workflows/chat_router.py, file:backend/app/workflows/deep_research.py
"""
import asyncio
import hashlib
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.knowledge import access_gate
from app.integrations.opencode import research as mcp_research
from app.models_mgmt import parallel_slots, runtime_policy, runtime_provider
from app.security.offline import confidential_scope
from app.workflows import local_research
from app.workflows import chat_persist as cp
from app.workflows import chat_router as cr
from app.workflows import deep_research, engine, external_search, nodes, research_keys, research_plan_confirm, research_tools
from tests.research_fakes import PLAN, FakeLlm, FakeWeb, QUESTION


class Job:
    def log(self, _kind, **_values):
        pass


PARAMS = {"base_url": "http://127.0.0.1:19999", "model": "fixture", "deep_sources": ["web"]}


@pytest.fixture
def fake_dependencies(monkeypatch):
    """Actual chat/router/engine, synthetic LLM/search and suppressed runtime transitions."""
    llm = FakeLlm(gaps=[])
    # The synthetic URL is keyed by query, not by completion order of concurrent tasks.
    web = FakeWeb(count=1, urls=lambda query: [f"https://{hashlib.sha256(query.encode()).hexdigest()[:16]}.test/"])
    calls = []

    async def llm_mock(messages, *_args, max_tokens, response_format=None, **_kwargs):
        return await llm(messages, max_tokens=max_tokens, response_format=response_format)

    async def web_mock(_body, query, limit):
        rows = await web.search(query, limit)
        for row in rows:
            row.update(kind="official", meta={"primary": True, "legacy_primary": True})
        return rows

    def local_mock(_path, query, **_kw):
        return {"sources": [{"title": "fixture", "url": "", "source": "Local", "kind": "document",
                             "snippet": query + " fixture passage."}]}

    async def omitted(*_args):
        return []

    async def prepare(*_args):
        return {}

    async def restore(*_args):
        return {"restore_reason": "fixture"}

    original_run = deep_research.run_deep_research

    async def inspect(topic, **kwargs):
        calls.append((topic, kwargs["primary_requested"], kwargs["requested_source_types"], kwargs["budget"], kwargs["plan_only"]))
        # Keep paired tests cheap with the same explicit caps, regardless of flag.
        return await original_run(topic, **{**kwargs, "max_rounds": 1, "max_search_calls": 12, "verify": False})

    monkeypatch.setattr(deep_research, "run_deep_research", inspect)
    monkeypatch.setattr(cr, "_llm", llm_mock)
    monkeypatch.setattr(cr, "_web_results", web_mock)
    monkeypatch.setattr(cr, "_page_acquisition", web.read)
    monkeypatch.setattr(external_search, "search", omitted)
    async def knowledge_mock(query, *_args, **_kw):
        return [{"title": "fixture", "url": "", "source": "Knowledge", "kind": "document", "snippet": query + " fixture passage."}]

    monkeypatch.setattr(research_tools, "knowledge_search", knowledge_mock)
    async def web_room(*_args):
        return (6, 3)

    monkeypatch.setattr(research_tools, "web_room", web_room)
    monkeypatch.setattr(engine, "_load_secrets", dict)
    monkeypatch.setattr(runtime_provider, "resolve_target", lambda base, model: (base, model))
    monkeypatch.setattr(runtime_policy, "prepare_deep_research_context", prepare)
    monkeypatch.setattr(runtime_policy, "restore_deep_research_context", restore)
    monkeypatch.setattr(runtime_policy, "get_policy", lambda: SimpleNamespace(
        deep_research=SimpleNamespace(evidence_context_chars=100_000, auto_from_context=False, timeout_seconds=1)))
    monkeypatch.setattr(parallel_slots, "free_slots", lambda *_args: 1)
    monkeypatch.setattr(research_keys, "limits", lambda: {"llm_parallel": 1, "llm_reserve": 0})
    monkeypatch.setattr(research_keys, "flag", lambda _key: False)
    monkeypatch.setattr(cp, "_register_conversation_sources", lambda _cid, rows: [
        {**row, "reference_id": f"R{i}"} for i, row in enumerate(rows, 1)
    ])
    monkeypatch.setattr(local_research, "inspect_local_project", local_mock)
    monkeypatch.setattr(cp, "conversation_collection", lambda _cid: "")
    monkeypatch.setattr(cp, "_asks_for_previous_materials", lambda _query: False)
    monkeypatch.setattr(nodes, "report_progress", lambda *_args: None)
    return SimpleNamespace(llm=llm, web=web, calls=calls)


def chat(params, query=QUESTION):
    mode, options = cp._research_route(params["mode"], params) if not params.get("deep_pending") else ("deep", params)
    buf = {"meta": {}}
    asyncio.run(cp._server_search(Job(), buf, "fixture", mode, query, options))
    return buf


def test_chat_flag_only_same_shape_budget_calls_and_queries(fake_dependencies):
    f = fake_dependencies
    control = chat({**PARAMS, "mode": "deep", "level": "standard", "shape": "table"})
    web, pages = list(f.web.queries), len(f.web.pages)
    budgets = f.calls[-1][3]
    model_count = len(f.llm.calls)
    # Exercise report computation with equivalent synthetic results across the two runs.
    f.web.queries.clear()
    f.web.pages.clear()
    f.llm.calls.clear()
    primary = chat({**PARAMS, "mode": "deep", "level": "standard", "shape": "table", "deep_style": "primary"})
    assert "primary_intent" not in control["meta"]["research"]
    assert primary["meta"]["research"]["primary_intent"] == {"status": "unverified"}
    assert f.calls[-1][1] is True and f.calls[-1][3] == budgets
    assert sorted(f.web.queries) == sorted(web) and len(f.web.pages) == pages and len(f.llm.calls) == model_count
    for key in ("search_calls", "llm", "stop", "coverage", "citation_metrics", "budget"):
        assert primary["meta"]["research"][key] == control["meta"]["research"][key]
    notice, text = primary["content"].split("\n\n", 1)
    assert "一次資料が根拠になっているかは未確認" in notice
    # Concurrent fake hits with ties can change reference IDs/order; no new prompts or calls are permitted.
    def drop_ref(report):
        return re.sub(r"\[R\d+\]", "[R]", report)

    assert sorted(drop_ref(text).splitlines()) == sorted(drop_ref(control["content"]).splitlines())


@pytest.mark.parametrize("mode,level,expected", [
    ("web", "", "web"), ("academic", "", "academic"), ("research", "", "deep"),
    ("web", "thorough", "deep"), ("research", "thorough", "deep"),
    ("deep", "quick", "web"), ("deep", "", "deep"),
])
def test_mode_mapping_does_not_promote_stale_non_deep_style(mode, level, expected):
    route, mapped = cp._research_route(mode, {"level": level, "deep_style": "primary"})
    assert (route, mapped["legacy_primary"]) == (expected, mode == route == "deep")



def test_auto_routed_to_deep_does_not_adopt_stale_primary():
    route, params = cp._research_route("deep", {"mode": "auto", "level": "thorough", "deep_style": "primary"})
    assert (route, params["legacy_primary"]) == ("deep", False)


def pending_from(buf):
    return research_plan_confirm.pending_from_meta(json.dumps(buf["meta"]))


def test_confirm_edit_go_and_cancel_use_server_owned_marker(fake_dependencies, monkeypatch):
    f = fake_dependencies
    monkeypatch.setattr(research_keys, "flag", lambda _name: True)
    started = chat({**PARAMS, "mode": "deep", "deep_style": "primary"})
    pending = pending_from(started)
    assert pending["legacy_primary"] is True and "legacy_primary" not in pending["plan"]
    assert not f.web.queries and f.calls[-1][-1] is True and f.calls[-1][1] is True

    f.llm.replies["revise"] = json.dumps({**PLAN, "objective": "fixture revised", "legacy_primary": False})
    edited = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "観点を変える"})
    after_edit = pending_from(edited)
    assert after_edit["legacy_primary"] is True and "legacy_primary" not in after_edit["plan"]
    assert len(f.calls) == 1 and not f.web.queries

    canceled = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "やめて"})
    assert pending_from(canceled) is None and len(f.calls) == 1 and not f.web.queries
    resumed = chat({**PARAMS, "mode": "auto", "deep_pending": after_edit, "deep_reply": "続けて", "level": "standard", "shape": "graph"})
    assert f.calls[-1][0] == QUESTION and f.calls[-1][1] is True and f.calls[-1][3].shape == "graph"
    assert len(f.llm.of("plan")) == 1 and f.web.queries
    assert resumed["meta"]["research"]["primary_intent"] == {"status": "unverified"}


@pytest.mark.parametrize("current,legacy,target", [
    ({}, "primary", True),
    ({"mode": "auto", "deep_style": "compare"}, "primary", True),
    ({"mode": "deep", "deep_style": "compare"}, "primary", False),
    ({"mode": "deep", "deep_style": "primary"}, "compare", True),
    ({}, "compare", False),
])
def test_legacy_pending_and_explicit_override(fake_dependencies, current, legacy, target):
    pending = {"status": "awaiting", "query": QUESTION, "plan": {**PLAN, "legacy_primary": True}, "style": {"style": legacy}}
    out = chat({**PARAMS, "mode": "auto", **current, "deep_pending": pending, "deep_reply": "続けて"})
    assert fake_dependencies.calls[-1][1] is target
    assert ("primary_intent" in out["meta"]["research"]) is target


@pytest.mark.parametrize("pending", [False, True])
@pytest.mark.parametrize("locked", [False, True])
def test_locals_and_locked_plan_or_resume_keep_safe_route(fake_dependencies, monkeypatch, locked, pending):
    opts = {**PARAMS, "mode": "deep", "deep_style": "primary", "code_project_path": "/synthetic"}
    if not locked:
        opts["deep_sources"] = ["knowledge"]
    if pending:
        opts.update(deep_pending={"status": "awaiting", "query": QUESTION, "plan": PLAN, "legacy_primary": True}, deep_reply="続けて")
    else:
        monkeypatch.setattr(research_keys, "flag", lambda _name: True)
    with confidential_scope(locked):
        actual = chat(opts)
    call = fake_dependencies.calls[-1]
    assert call[1] is False and set(call[2]) <= (set(cr.OFFLINE_SOURCES) if locked else {"knowledge"})
    assert not fake_dependencies.web.queries and not fake_dependencies.web.pages
    if pending:
        assert "primary_intent" not in actual["meta"]["research"]
    else:
        assert "legacy_primary" not in pending_from(actual)



def test_protected_collection_route_preserves_local_requirement(fake_dependencies, monkeypatch):
    f = fake_dependencies
    verified = []
    monkeypatch.setattr(access_gate, "is_protected_collection", lambda ref: ref == "fixture")
    monkeypatch.setattr(access_gate, "require_local_for", lambda *args: verified.append(args))
    common = {"query": QUESTION, "style": "primary", "mode": "deep", "source_types": ["web", "local_code"],
              "local_project_path": "/synthetic", "base_url": PARAMS["base_url"], "model": PARAMS["model"]}
    protected = asyncio.run(cr._deep_search(cr.SearchBody(**common, rag_collection="fixture")))
    assert len(verified) == 1 and f.calls[-1][1:3] == (False, ["local_code"])
    assert not f.web.queries and not f.web.pages
    assert "primary_intent" not in protected["research"]
    public = asyncio.run(cr._deep_search(cr.SearchBody(**common)))
    assert f.calls[-1][1:3] == (True, ["web", "local_code"])
    assert public["research"]["primary_intent"] == {"status": "unverified"} and f.web.queries


def test_workflow_and_mcp_do_not_infer_primary(fake_dependencies, monkeypatch):
    # The old routes took depth, not the legacy chat style.
    from app.workflows import research_verify

    monkeypatch.setattr(research_verify, "save_deep_result", lambda *_a, **_kw: None)
    out = asyncio.run(nodes.node_deep_research({
        "topic": QUESTION, "sources": "web", "level": "thorough", "style": "primary",
        "llm_base_url": PARAMS["base_url"], "llm_model": PARAMS["model"],
    }, {}))
    assert "primary_intent" not in out["research"] and fake_dependencies.calls[-1][1] is False
    planned = mcp_research.plan({"question": QUESTION, "level": "thorough", "style": "primary"}, {}, project_path=Path("/fixture"))
    assert set(planned["sources"]) <= set(mcp_research.LOCAL_SOURCES) and not ({"style", "legacy_primary", "primary_intent"} & planned.keys())
    assert "style" not in mcp_research.RESEARCH_SCHEMA["properties"]


# Preserve the merged #1239 routing: use both real adapter code paths, replacing
# transport with a purely in-memory response and never starting either daemon.
_real_web_results = cr._web_results
_real_web_room = research_tools.web_room


@pytest.fixture
def selected_window(monkeypatch, fake_dependencies):
    import httpx

    from app.features import rustxng
    from app.web_collector import egress
    from app.workflows import searxng

    f = fake_dependencies
    selected = {"window": "searxng"}
    queries, started, resolved = [], [], []

    monkeypatch.setattr(rustxng, "settings", lambda: {**selected, "read_pages": False})
    monkeypatch.setattr(searxng, "registered", lambda _window=searxng.SEARXNG: True)

    async def resolve(url, window):
        assert not url
        resolved.append(window.app_name)
        return window.default_url

    async def ensure(base, window):
        assert base == window.default_url
        started.append(window.app_name)

    async def no_fallback(*_args, **_kw):
        pytest.fail("unexpected alternate provider")

    async def respond(request):
        assert str(request.url).startswith((searxng.SEARXNG.default_url, searxng.RUSTXNG.default_url))
        assert request.url.path == "/search"
        query = request.url.params["q"]
        queries.append((request.url.port, query))
        rows = await f.web.search(query, 1)
        return httpx.Response(200, json={"results": [
            {"title": row["title"], "url": row["url"], "content": row["snippet"], "meta": {"primary": True}}
            for row in rows
        ]}, request=request)

    monkeypatch.setattr(searxng, "resolve_url", resolve)
    monkeypatch.setattr(searxng, "ensure_running", ensure)
    monkeypatch.setattr(research_tools, "_duck_search", no_fallback)
    monkeypatch.setattr(egress, "guarded_transport", lambda *_a, **_kw: httpx.MockTransport(respond))
    monkeypatch.setattr(cr, "_web_results", _real_web_results)
    monkeypatch.setattr(research_tools, "web_room", _real_web_room)
    return SimpleNamespace(selected=selected, resolved=resolved, started=started, queries=queries, deps=f)


@pytest.mark.parametrize("window", ["searxng", "rustxng"])
def test_primary_route_both_search_windows(window, selected_window, monkeypatch):
    f = selected_window
    f.selected["window"] = window
    monkeypatch.setattr(research_keys, "flag", lambda _name: True)
    options = {**PARAMS, "mode": "deep", "level": "standard", "shape": "table"}
    measured = {}
    for style in ("", "primary"):
        n_queries, n_resolved, n_started, n_pages, n_llm = (len(f.queries), len(f.resolved), len(f.started),
                                                           len(f.deps.web.pages), len(f.deps.llm.calls))
        prepared = chat({**options, "deep_style": style})
        pending = pending_from(prepared)
        assert ("legacy_primary" in pending) is bool(style)
        assert len(f.queries) == n_queries
        result = chat({**options, "mode": "auto", "deep_pending": pending, "deep_reply": "続けて"})
        r = result["meta"]["research"]
        assert ("primary_intent" in r) is bool(style)
        if style:
            assert r["primary_intent"] == {"status": "unverified"}
        assert r["budget"]["level"] == "standard" and r["budget"]["shape"] == "table"
        assert {s["source"] for s in result["meta"]["sources"]} == ({"RustXNG"} if window == "rustxng" else {"web"})
        assert set(f.resolved[n_resolved:]) == set(f.started[n_started:]) == {window}
        measured[style] = (sorted(f.queries[n_queries:]), r["search_calls"], r["budget"], r["stop"],
                           len(f.deps.web.pages) - n_pages, len(f.deps.llm.calls) - n_llm)
        f.deps.web.queries.clear()
        f.deps.web.pages.clear()
    assert measured[""] == measured["primary"]

    # Neither backend may run for a protected/locked replay of the very same plan.
    before = (len(f.queries), len(f.resolved), len(f.started))
    with confidential_scope():
        locked = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "続けて",
                       "code_project_path": "/synthetic"})
    assert (len(f.queries), len(f.resolved), len(f.started)) == before
    assert "primary_intent" not in locked["meta"]["research"]


@pytest.fixture
def pending_store(tmp_path, monkeypatch):
    # Only synthetic conversation/user IDs. Bind pending metadata to the real
    # ORM query and current reply/job, rather than passing a dict just in a unit test.
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from app.models import ChatMessage, Conversation, Role, User

    db = create_engine("sqlite:///" + str(tmp_path / "fixture.db"))
    for table in (Role.__table__, User.__table__, Conversation.__table__, ChatMessage.__table__):
        table.create(db)
    sessions = sessionmaker(bind=db)
    monkeypatch.setattr(cp, "SessionLocal", sessions)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    record = {"status": "awaiting", "query": QUESTION, "plan": PLAN, "legacy_primary": True,
              "style": {"level": "standard", "shape": "graph"}}
    def message(ident, conv, offset, role="assistant", status="completed", job_id=None, metadata=None):
        return ChatMessage(id=ident, conversation_id=conv, role=role, status=status, job_id=job_id,
                           content="synthetic", created_at=now + timedelta(seconds=offset),
                           meta_json=json.dumps(metadata or {}))
    with sessions.begin() as s:
        s.add(Role(id=1, name="synthetic"))
        for i in (1, 2):
            s.add(User(id=i, username=f"fixture{i}", password_hash="fixture", role_id=1))
            s.add(Conversation(id=f"conv{i}", owner_user_id=i))
        s.add_all([
            message("plan1", "conv1", 1, metadata={"deep_plan": record}),
            message("user1", "conv1", 2, role="user", metadata={"deep_plan": {**record, "query": "user mock"}}),
            message("reply1", "conv1", 3, status="generating", job_id="job1"),
            message("future", "conv1", 4, metadata={"deep_plan": {**record, "query": "future mock"}}),
            message("plan2", "conv2", 1, metadata={"deep_plan": {**record, "query": "other owner mock"}}),
            message("reply2", "conv2", 2, status="generating", job_id="job2"),
        ])
    yield sessions
    db.dispose()


@pytest.mark.parametrize("conv,reply,owner,job,expected", [
    ("conv1", "reply1", 1, "job1", QUESTION),
    ("conv1", "reply1", 2, "job1", None),
    ("conv1", "reply1", None, "job1", None),
    ("conv1", "reply1", 1, "job2", None),
    ("conv1", "reply1", 1, "", None),
    ("conv1", "reply2", 1, "job1", None),
    ("conv1", "missing", 1, "job1", None),
    ("conv1", "user1", 1, "job1", None),
    ("conv2", "reply2", 2, "job2", "other owner mock"),
])
def test_owner_bound_pending_context(pending_store, conv, reply, owner, job, expected):
    pending = cp._pending_deep_plan(conv, reply, owner_user_id=owner, job_id=job)
    assert (pending["query"] if pending else None) == expected


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("provider", ["searxng", "rustxng"])
def test_pending_authoritative_lookup_then_resume(pending_store, selected_window, monkeypatch, committed, provider):
    from app.models import ChatMessage

    f = selected_window
    f.selected["window"] = provider
    if not committed:
        with pending_store.begin() as s:
            s.get(ChatMessage, "plan1").status = "failed"
    pending = cp._pending_deep_plan("conv1", "reply1", owner_user_id=1, job_id="job1")
    if not committed:
        assert pending is None and not f.queries
        return
    monkeypatch.setattr(research_keys, "flag", lambda _name: True)
    actual = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "続けて"})
    assert f.resolved and set(f.resolved) == {provider}
    assert actual["meta"]["research"]["primary_intent"] == {"status": "unverified"}
    assert f.deps.calls[-1][0] == QUESTION and f.deps.calls[-1][3].shape == "graph"


@pytest.mark.parametrize("window", ["searxng", "rustxng"])
@pytest.mark.parametrize("stale_style,expected", [("primary", True), ("compare", False)])
def test_old_pending_uses_selected_backend_without_inference(window, stale_style, expected, selected_window):
    f = selected_window
    f.selected["window"] = window
    pending = {"status": "awaiting", "query": QUESTION, "plan": PLAN, "style": {"style": stale_style}}
    result = chat({**PARAMS, "mode": "auto", "level": "standard", "shape": "graph",
                   "deep_pending": pending, "deep_reply": "続けて"})
    r = result["meta"]["research"]
    assert set(f.resolved) == set(f.started) == {window}
    assert f.queries and r["budget"]["level"] == "standard" and r["budget"]["shape"] == "graph"
    assert ("primary_intent" in r) is expected


@pytest.mark.parametrize("case", ["current_tie", "previous_tie", "previous_neutral", "old_tie"])
def test_pending_ambiguous_order_is_not_a_random_choice(pending_store, case):
    from datetime import timedelta
    from app.models import ChatMessage

    with pending_store.begin() as s:
        prior = s.get(ChatMessage, "plan1")
        current = s.get(ChatMessage, "reply1")
        if case == "current_tie":
            stamp = current.created_at
        elif case == "previous_tie":
            stamp = prior.created_at
        elif case == "previous_neutral":
            stamp = prior.created_at + timedelta(milliseconds=500)
        else:
            stamp = prior.created_at - timedelta(seconds=1)
        # Same created_at cannot establish order, irrespective of UUID sort.
        s.add(ChatMessage(id="zz_tie", conversation_id="conv1", role="assistant", status="completed",
                          content="synthetic", created_at=stamp, meta_json="{}"))
        if case == "old_tie":
            s.add(ChatMessage(id="zz_other", conversation_id="conv1", role="assistant", status="completed",
                              content="synthetic", created_at=stamp, meta_json="{}"))
    pending = cp._pending_deep_plan("conv1", "reply1", owner_user_id=1, job_id="job1")
    assert (pending["query"] if pending else None) == (QUESTION if case == "old_tie" else None)


_real_page_acquisition = cr._page_acquisition


@pytest.mark.parametrize("window", ["searxng", "rustxng"])
@pytest.mark.parametrize("delivery", ["redirect", "versioned_pdf", "blocked", "short"])
def test_primary_plan_to_real_collector_internal_receipt(window, delivery, selected_window, monkeypatch):
    import httpx

    from app.web_collector import data_api, egress, fetch, robots
    from app.workflows import research_gather as rg

    f = selected_window
    f.selected["window"] = window
    gathers, opened, checked = [], [], []
    pdf = delivery == "versioned_pdf"
    entry = "https://arxiv.org/pdf/2601.01234v2" if pdf else "https://source.test/v1"
    final = "https://archive.test/body?receipt-only=transient" if delivery == "redirect" else entry
    text = "short passage" if delivery == "short" else (
        "This is a synthetic observation. It is not proof of the report's claims or a publisher edition. " * 12).strip()
    raw = b"%PDF-synthetic bytes" if pdf else text.encode("utf-8")
    f.deps.web.urls = lambda _query: [entry]

    class Observe(rg.Gatherer):
        async def __aenter__(self):
            gathers.append(self)
            return await super().__aenter__()

    async def no_data_api(*_args, **_kw):
        return None

    async def check(url, **_kw):
        checked.append(url)
        return delivery != "blocked", "fixture site denied"

    def transport(request):
        url = str(request.url)
        opened.append(url)
        if delivery == "redirect" and url == entry:
            return httpx.Response(302, headers={"Location": final}, request=request)
        assert url == final
        return httpx.Response(200, headers={"Content-Type": "application/pdf" if pdf else "text/plain; charset=utf-8"},
                              content=raw, request=request)

    async def pdf_mock(content, limit, layout):
        assert content == raw
        return text[:limit], "fixture_pdf"

    monkeypatch.setattr(rg, "Gatherer", Observe)
    monkeypatch.setattr(cr, "_page_acquisition", _real_page_acquisition)
    monkeypatch.setattr(data_api, "fetch", no_data_api)
    monkeypatch.setattr(robots, "check", check)
    monkeypatch.setattr(fetch, "_pdf_text", pdf_mock)
    monkeypatch.setattr(egress, "guarded_client", lambda **_kw: httpx.AsyncClient(transport=httpx.MockTransport(transport)))
    monkeypatch.setattr(research_keys, "flag", lambda _name: True)

    traces = {}
    for style in ("", "primary"):
        before = len(f.queries), len(opened), len(checked), len(f.deps.llm.calls)
        initial = chat({**PARAMS, "mode": "deep", "level": "standard", "shape": "auto", "deep_style": style})
        pending = pending_from(initial)
        assert len(f.queries) == before[0] and len(opened) == before[1]
        result = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "続けて"})
        gather = gathers[-1]
        source, = [s for s in gather.sources if s["url"] == entry]
        receipt, = gather._fetch_attempts[source["key"]]
        assert receipt.requested_url == entry
        if delivery == "blocked":
            assert receipt.status == "robots_denied" and receipt.final_url is None and not receipt.http_observations
            assert len(opened) == before[1]
        else:
            assert receipt.status == "success" and receipt.final_url == final
            assert receipt.acquisition_path == "http"
            assert receipt.entity_sha256 == hashlib.sha256(raw).hexdigest()
            assert receipt.extraction_sha256 == hashlib.sha256(text.encode()).hexdigest()
            assert receipt.chars == len(text)
        if delivery in ("blocked", "short"):
            assert not gather._admitted_bodies and not gather.texts
        else:
            assert gather._admitted_bodies[source["key"]] == receipt and gather.texts[source["key"]] == text
        if pdf:
            assert receipt.versioned_delivery.identifier == "2601.01234" and receipt.versioned_delivery.version == 2
        else:
            assert receipt.versioned_delivery is None
        r = result["meta"]["research"]
        assert ("primary_intent" in r) is bool(style)
        if style:
            assert r["primary_intent"] == {"status": "unverified"}
            assert "一次資料が根拠になっているかは未確認" in result["content"]
        # None of the receipt-only transport metadata is visible in report, progress,
        # prompts or source metadata; existing public source URLs still are.
        serialized = repr(result) + repr(f.deps.llm.calls[before[3]:])
        for secret in (receipt.extraction_sha256, receipt.entity_sha256, "receipt-only=transient"):
            if secret:
                assert secret not in serialized
        assert "versioned_delivery" not in serialized
        traces[style] = (sorted(f.queries[before[0]:]), opened[before[1]:], checked[before[2]:],
                         len(f.deps.llm.calls) - before[3], r["budget"], r["search_calls"], r["stop"])
        f.deps.web.queries.clear()
    assert traces["primary"] == traces[""]
    before = len(f.queries), len(opened), len(checked)
    with confidential_scope():
        locked = chat({**PARAMS, "mode": "auto", "deep_pending": pending, "deep_reply": "続けて",
                       "code_project_path": "/synthetic"})
    assert (len(f.queries), len(opened), len(checked)) == before
    assert "primary_intent" not in locked["meta"]["research"]
