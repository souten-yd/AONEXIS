"""秘密の会話と OpenCode の境界を合成データだけで確かめる。

目的: 既存サーバーの再利用・キュー・許可・再開でも、最新の機密状態と所有者を照合し、新しい本文を送らない。
根拠: 利用者はローカル処理が保証できる場合だけ許可。既存 OpenCode は未隔離。本番への問い合わせをせず拒否を確認する。
評価: HTTP 409/404、サーバーとキューへの送信ゼロ、明示拒否だけ送る。
対象: file:backend/app/integrations/opencode/chat_server.py, file:backend/app/workflows/chat_persist.py, file:backend/app/workflows/chat_queue.py
"""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fastapi import HTTPException

import app.integrations.opencode.chat_server as server
import app.workflows.chat_persist as cp
from app.database import SessionLocal
from app.models import ChatMessage, ChatQueuedRequest, Conversation
from app.security import offline
from tests.conftest import CSRF_HEADERS


def _unexpected(*args, **kwargs):
    pytest.fail("must not touch server lookup, HTTP, or callbacks")


@pytest.mark.parametrize("network", ["none", "host", "pasta"])
def test_unsupported_network_rejected_before_existing_server_lookup(network, monkeypatch):
    monkeypatch.setattr(server, "server_key", _unexpected)
    monkeypatch.setattr(server, "load", _unexpected)
    with pytest.raises(server.ChatServerError, match="network"):
        asyncio.run(server.ensure(Path("/synthetic/project"), 1, network=network))


def test_confidential_ensure_checks_before_workspace_lookup(monkeypatch):
    monkeypatch.setattr(server, "workspace_box", _unexpected)
    with offline.confidential_scope(), pytest.raises(server.ChatServerError, match="秘密"):
        asyncio.run(server.ensure(Path("/synthetic/project"), 1))


@pytest.mark.parametrize("operation", ["session", "steer", "turn", "events"])
def test_secret_transport_never_creates_http_client(operation, monkeypatch):
    monkeypatch.setattr(server.httpx, "AsyncClient", _unexpected)
    # Deliberately omit endpoint/password: policy must run before either is read.
    class Dummy:
        project = "/synthetic/project"

    async def exercise():
        if operation == "session":
            await server.create_session(Dummy(), "synthetic-title")
        elif operation == "steer":
            await server.steer_turn(Dummy(), "ses_fixture", "synthetic-followup")
        elif operation == "turn":
            await server.run_turn(Dummy(), "ses_fixture", "synthetic-prompt", on_text=_unexpected,
                                  on_reasoning=_unexpected, on_tool=_unexpected, on_permission=_unexpected)
        else:
            await anext(server.events(Dummy()))

    with offline.confidential_scope(), pytest.raises(server.ChatServerError, match="秘密"):
        asyncio.run(exercise())


@pytest.fixture
def pending(admin_client):
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    mid, qid = f"m{conv_id}", f"q{conv_id}"
    with SessionLocal() as db:
        owner = db.get(Conversation, conv_id).owner_user_id
        meta = {"mode": "code", "server_key": "synthetic", "opencode_session": "ses_fixture",
                "project_path": "/synthetic/project", "opencode_message": "message",
                "permissions": [{"id": "pending", "status": "pending"}]}
        db.add(ChatMessage(id=mid, conversation_id=conv_id, role="assistant", status="generating",
                           content="synthetic", meta_json=json.dumps(meta)))
        db.add(ChatQueuedRequest(id=qid, conversation_id=conv_id, status="queued", content="synthetic",
                                 body_json=json.dumps({"mode": "code"})))
        db.commit()
    return conv_id, owner, mid, qid


def mark(conv_id):
    with SessionLocal() as db:
        db.get(Conversation, conv_id).confidential_at = cp.utcnow()
        db.commit()


def test_transition_after_server_lookup_denies_approval_but_permits_rejection(pending, monkeypatch):
    conv, owner, mid, _ = pending
    actions = []

    def load(_key):
        mark(conv)  # DB changed on another request after checking metadata.
        return SimpleNamespace(owner=owner)

    async def reply(obj, session, request_id, decision):
        actions.append(decision)

    monkeypatch.setattr(server, "load", load)
    monkeypatch.setattr(server, "reply_permission", reply)
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(cp.reply_opencode_permission(conv, mid, "pending", "once", owner))
    assert refusal.value.status_code == 409
    assert actions == []
    asyncio.run(cp.reply_opencode_permission(conv, mid, "pending", "reject", owner))
    assert actions == ["reject"]


def test_permission_foreign_db_owner_or_foreign_server_never_replies(pending, monkeypatch):
    conv, owner, mid, _ = pending
    monkeypatch.setattr(server, "reply_permission", _unexpected)
    monkeypatch.setattr(server, "load", _unexpected)
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(cp.reply_opencode_permission(conv, mid, "pending", "reject", owner + 1))
    assert refusal.value.status_code == 404
    monkeypatch.setattr(server, "load", lambda key: SimpleNamespace(owner=owner + 1))
    with pytest.raises(HTTPException) as wrong_server:
        asyncio.run(cp.reply_opencode_permission(conv, mid, "pending", "once", owner))
    assert wrong_server.value.status_code == 404


def test_confidential_auxiliary_routes_do_not_restart_or_send_existing_queue(admin_client, pending, monkeypatch):
    conv, _, mid, qid = pending
    mark(conv)
    base = f"/api/v1/chat/conversations/{conv}"
    monkeypatch.setattr(server, "ensure", _unexpected)
    monkeypatch.setattr(server, "load", _unexpected)
    monkeypatch.setitem(cp._steer_targets, mid, _unexpected)
    for path, payload in (
        ("/opencode/revert", {"message_id": mid}),
        ("/opencode/resume", {"message_id": mid}),
        (f"/queue/{qid}/steer", {}),
        ("/queue", {"content": "synthetic", "mode": "code", "hold": True}),
    ):
        result = admin_client.post(base + path, json=payload, headers=CSRF_HEADERS)
        assert result.status_code == 409 and "秘密" in result.json()["detail"]
    result = admin_client.get(base + "/opencode/changes", params={"message_id": mid})
    assert result.status_code == 409 and "秘密" in result.json()["detail"]
    with SessionLocal() as db:
        assert db.get(ChatQueuedRequest, qid).status == "queued"


def test_durable_lock_during_turn_preparation_prevents_prompt(pending, monkeypatch):
    conv, owner, _, _ = pending

    async def events(_server):
        yield {"type": "server.connected", "data": {}}
        await asyncio.Event().wait()

    async def switch_agent(*_):
        mark(conv)  # another request protected the conversation while setup awaited

    async def check():
        await asyncio.to_thread(cp._check_opencode_conversation, conv, owner)

    monkeypatch.setattr(server, "events", events)
    monkeypatch.setattr(server, "switch_agent", switch_agent)
    monkeypatch.setattr(server, "_call", _unexpected)
    monkeypatch.setattr(server, "touch", lambda _: None)
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(server.run_turn(SimpleNamespace(key="synthetic"), "ses_fixture", "synthetic-prompt",
                                   on_text=_unexpected, on_reasoning=_unexpected, on_tool=_unexpected,
                                   on_permission=_unexpected, context_max=512, before_prompt=check))
    assert refusal.value.status_code == 409


def test_pdf_explicit_ids_only_and_no_cross_conversation_copy(admin_client, pending, monkeypatch, tmp_path):
    from app.workflows import chat_attachments, pdf_import

    conv, owner, _, _ = pending
    other = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    current_dir, foreign_dir = chat_attachments._documents_dir(conv), chat_attachments._documents_dir(other)
    old = pdf_import.save(current_dir, "OLD.pdf", b"old fixture", "old body", 1)
    chosen = pdf_import.save(current_dir, "SELECTED.pdf", b"current fixture", "not part of planner metadata", 1)
    foreign = pdf_import.save(foreign_dir, "FOREIGN.pdf", b"foreign fixture", "another conversation", 1)
    monkeypatch.setattr(pdf_import, "render", lambda *args: [])
    guard = lambda: cp._check_opencode_conversation(conv, owner)
    assert chat_attachments._install_documents(conv, tmp_path, True, ids=[], before_access=guard) == ("", [])
    assert chat_attachments._document_names(conv, [old, foreign], guard) == "- OLD.pdf"
    assert chat_attachments._document_names(conv, [chosen], guard) == "- SELECTED.pdf"
    note, placed = chat_attachments._install_documents(
        conv, tmp_path, True, ids=[foreign, "f"*16, chosen], before_access=guard)
    assert [item["name"] for item in placed] == ["SELECTED.pdf"]
    assert "OLD.pdf" not in note and "FOREIGN.pdf" not in note
    assert len(list(tmp_path.rglob("source.pdf"))) == 1


def test_lock_during_render_discards_staging_without_copying(admin_client, pending, monkeypatch, tmp_path):
    from app.workflows import chat_attachments, pdf_import

    conv, owner, _, _ = pending
    doc = pdf_import.save(chat_attachments._documents_dir(conv), "SELECTED.pdf", b"fixture", "fixture", 1)

    def render(*args):
        mark(conv)
        return []

    monkeypatch.setattr(pdf_import, "render", render)
    monkeypatch.setattr(pdf_import, "_copy_into", _unexpected)
    guard = lambda: cp._check_opencode_conversation(conv, owner)
    with pytest.raises(HTTPException) as refusal:
        chat_attachments._install_documents(conv, tmp_path, True, ids=[doc], before_access=guard)
    assert refusal.value.status_code == 409
    assert not list(tmp_path.rglob("source.pdf")) and not list(tmp_path.rglob(".tmp-*"))


def test_research_stops_at_actual_egress_if_conversation_became_secret(pending, monkeypatch):
    from app.workflows import assistant_planner

    conv, owner, _, _ = pending
    contacted = []

    async def decide(*args, **kwargs):
        return assistant_planner.AssistantPlan(mode="web", reason="fixture", decided_by="rule")

    async def research(*args, **kwargs):
        mark(conv)
        offline.ensure_external_allowed("synthetic research")
        contacted.append(True)

    monkeypatch.setattr(assistant_planner, "decide", decide)
    monkeypatch.setattr(cp, "_server_research", research)
    job = SimpleNamespace(log=lambda *args, **kwargs: None)
    with pytest.raises(HTTPException) as refusal:
        asyncio.run(cp._research_for_code(job, {"meta": {"mode": "code"}}, conv, "synthetic",
                                         {"base_url": "unused", "model": "unused"},
                                         before_access=lambda: cp._check_opencode_conversation(conv, owner)))
    assert refusal.value.status_code == 409 and not contacted


def test_preflight_receives_only_selected_names_never_pdf_text(admin_client, pending, monkeypatch):
    from app.workflows import chat_attachments, pdf_import

    conv, _, _, _ = pending
    docs = chat_attachments._documents_dir(conv)
    pdf_import.save(docs, "PAST.pdf", b"other bytes", "past-body", 1)
    chosen = pdf_import.save(docs, "SELECTED.pdf", b"selected bytes", "selected-private-fixture-body", 1)
    notes = []

    async def route(body, brief, user):
        notes.append(await asyncio.to_thread(brief))
        return {"mode": "chat"}

    monkeypatch.setattr(cp, "_route_plan", route)
    for ids in ([], [chosen, "f"*16]):
        result = admin_client.post("/api/v1/chat/route", headers=CSRF_HEADERS,
                                   json={"conversation_id": conv, "content": "synthetic", "attachments": ids})
        assert result.status_code == 200
    assert notes == ["", "- SELECTED.pdf"]


@pytest.mark.parametrize("url", ["http://127.0.0.1:9/v1", "https://llm.example.invalid/v1"])
@pytest.mark.parametrize("selected", ["empty", "pdf", "txt"])
def test_ordinary_chat_does_not_inject_unselected_rag(admin_client, pending, monkeypatch, url, selected):
    from app.jobs import service as jobs
    from app.models_mgmt import runtime_provider as rp
    from app.workflows import chat_attachments, pdf_import, rag

    conv, owner, mid, _ = pending
    docs = chat_attachments._documents_dir(conv)
    pdf_import.save(docs, "old.pdf", b"old", "OLD_PRIVATE_CANARY", 1)
    selected_id = pdf_import.save(docs, "chosen.pdf", b"chosen", "CURRENT_PUBLIC_FIXTURE", 1)
    if selected == "txt":
        async def index(*args):
            return {"added_chunks": 1}

        monkeypatch.setattr(cp, "register_chat_document", index)
        uploaded = admin_client.post(f"/api/v1/chat/conversations/{conv}/attachments",
                                     files={"file": ("chosen.txt", b"CURRENT_PUBLIC_FIXTURE", "text/plain")},
                                     headers=CSRF_HEADERS)
        assert uploaded.status_code == 201
        selected_id = uploaded.json()["id"]
    captured = []

    class Fake:
        async def stream_chat(self, request, **kwargs):
            captured.append(json.dumps(request.messages))
            yield rp.RuntimeChunk("content", content="fixture")

    monkeypatch.setattr(rp, "provider_for_base_url", lambda base: Fake())
    monkeypatch.setattr(rag, "collection_exists", lambda name: True)
    monkeypatch.setattr(rag, "collection_materials", _unexpected)
    monkeypatch.setattr(rag, "search", _unexpected)

    async def run():
        job = jobs.create("chat.completion", "fixture", lambda task: cp._run_chat_job(
            task, mid, conv, [{"role": "user", "content":
                               "以前に添付した資料を検索して" if selected != "empty" else "今回の資料を確認してください"}], {
                "mode": "chat", "base_url": url, "model": "fixture", "max_output_tokens": 32,
                "owner_user_id": owner, "attachments": [selected_id] if selected != "empty" else [],
            }), owner_user_id=owner)
        for _ in range(200):
            if job.status not in ("queued", "running"):
                break
            await asyncio.sleep(0.01)
        return job

    job = asyncio.run(run())
    assert job.status == "succeeded", job.error
    body = "".join(captured)
    assert body and "OLD_PRIVATE_CANARY" not in body
    assert ("CURRENT_PUBLIC_FIXTURE" in body) == (selected != "empty")


@pytest.mark.parametrize("format", ["empty", "pdf", "csv"])
def test_queue_dispatch_does_not_reactivate_unselected_rag(admin_client, pending, monkeypatch, format):
    from app.models_mgmt import runtime_provider as rp
    from app.workflows import chat_attachments, pdf_import, rag
    from time import sleep

    conv, _, mid, existing_qid = pending
    with SessionLocal() as db:
        db.get(ChatMessage, mid).status = "completed"
        db.get(ChatQueuedRequest, existing_qid).status = "deleted"
        db.commit()
    docs = chat_attachments._documents_dir(conv)
    pdf_import.save(docs, "discard.pdf", b"old", "QUEUE_OLD_PRIVATE_CANARY", 1)
    chosen = pdf_import.save(docs, "selected.pdf", b"new", "QUEUE_SELECTED_FIXTURE", 1)
    if format == "csv":
        async def index(*args):
            return {"added_chunks": 1}

        monkeypatch.setattr(cp, "register_chat_document", index)
        uploaded = admin_client.post(f"/api/v1/chat/conversations/{conv}/attachments",
                                     files={"file": ("chosen.csv", b"name,value\na,QUEUE_SELECTED_FIXTURE", "text/csv")},
                                     headers=CSRF_HEADERS)
        assert uploaded.status_code == 201
        chosen = uploaded.json()["id"]
    captured = []

    class Fake:
        async def stream_chat(self, request, **kwargs):
            captured.append(json.dumps(request.messages))
            yield rp.RuntimeChunk("content", content="fixture")

    monkeypatch.setattr(rp, "provider_for_base_url", lambda base: Fake())
    monkeypatch.setattr(rp, "resolve_target", lambda base, model: (base, model))
    monkeypatch.setattr(rag, "collection_exists", lambda name: True)
    monkeypatch.setattr(rag, "collection_materials", _unexpected)
    monkeypatch.setattr(rag, "search", _unexpected)
    base = f"/api/v1/chat/conversations/{conv}"
    queued = admin_client.post(base + "/queue", headers=CSRF_HEADERS, json={
        "mode": "chat", "content": "今回の資料を確認", "hold": True, "attachments": [chosen] if format != "empty" else [],
        "base_url": "https://llm.example.invalid/v1", "model": "fixture",
    })
    assert queued.status_code == 201
    dispatched = admin_client.post(base + "/queue/dispatch", headers=CSRF_HEADERS)
    assert dispatched.status_code == 200
    for _ in range(200):
        if captured:
            break
        sleep(0.01)
    body = "".join(captured)
    assert body and ("QUEUE_SELECTED_FIXTURE" in body) == (format != "empty")
    assert "QUEUE_OLD_PRIVATE_CANARY" not in body


def test_preflight_late_lock_is_checked_at_actual_model_transport(admin_client, pending, monkeypatch):
    from app.models_mgmt import runtime_provider as rp

    conv, _, _, _ = pending
    prepared, externally_sent = [], []

    class Fake:
        tools_verified = False

        async def complete(self, request):
            prepared.append(True)
            mark(conv)  # after route metadata and after provider selection
            rp.check_destination(request)
            externally_sent.append(request.messages)
            return "{}"

    monkeypatch.setattr(rp, "provider_for_base_url", lambda _: Fake())
    monkeypatch.setattr(rp, "resolve_target", lambda base, model: (base, model))
    url = "/api/v1/chat/route"
    body = {"content": "synthetic ambiguous instruction", "conversation_id": conv,
            "base_url": "https://llm.example.invalid/v1", "model": "fixture"}
    declined = admin_client.post(url, headers=CSRF_HEADERS, json=body)
    assert declined.status_code == 409 and prepared == [True] and not externally_sent
    from app.security import chat_local

    def unavailable(*_args):
        raise offline.LocalModelUnavailable("no verified local runtime")

    monkeypatch.setattr(chat_local, "target", unavailable)
    local_body = {**body, "base_url": "http://127.0.0.1:9/v1"}
    assert admin_client.post(url, headers=CSRF_HEADERS, json=local_body).status_code == 409
    monkeypatch.setattr(chat_local, "target", lambda *args: ("http://127.0.0.1:9/v1", "fixture"))
    private = admin_client.post(url, headers=CSRF_HEADERS, json=local_body)
    assert private.status_code == 200 and private.json()["mode"] == "chat"
    assert prepared == [True] and not externally_sent


def test_automatic_opencode_final_prompt_contains_no_tool_or_older_text(pending, monkeypatch, tmp_path):
    from app.jobs import service as jobs
    from app.workflows import chat_tools, research_tools
    from tests.test_chat_tools import _auto_provider
    from tests.test_opencode_chat_timeline import _fake_opencode

    conv, owner, mid, _ = pending
    requests, prompts = [], []
    _fake_opencode(monkeypatch, tmp_path, [])

    async def final_prompt(srv, sid, text, *, on_text, **kwargs):
        await kwargs["before_prompt"]()
        prompts.append(text)
        await on_text("fixture")
        return {"status": "succeeded", "error": ""}

    monkeypatch.setattr(server, "run_turn", final_prompt)
    _auto_provider(monkeypatch, cp, [
        {"id": "public", "name": chat_tools.WEB_SEARCH, "arguments": '{"query":"synthetic"}'},
        {"id": "handoff", "name": chat_tools.HAND_OFF_OPENCODE, "arguments": '{"task":""}'},
    ], requests)
    monkeypatch.setattr(cp, "_opencode_hand_off_target", lambda *_: ("fixture", ""))
    monkeypatch.setattr(cp, "handoff_context", _unexpected)

    async def search(*args, **kwargs):
        return "MIXED_PRIVATE_TOOL_CANARY", {"name": chat_tools.WEB_SEARCH}, []

    monkeypatch.setattr(research_tools, "run_search_tool", search)

    async def run():
        job = jobs.create("chat.completion", "fixture", lambda task: cp._run_chat_job(
            task, mid, conv, [{"role": "user", "content": "OLDER_PRIVATE_CANARY"},
                              {"role": "user", "content": "この実装を更新してください"}], {
                "mode": "chat", "mode_choice": "auto", "base_url": "http://127.0.0.1:9/v1",
                "model": "fixture", "max_output_tokens": 32, "owner_user_id": owner,
            }), owner_user_id=owner)
        for _ in range(200):
            if job.status not in ("queued", "running"):
                break
            await asyncio.sleep(0.01)
        return job

    job = asyncio.run(run())
    assert job.status == "succeeded", job.error
    assert len(prompts) == 1 and "この実装を更新してください" in str(prompts[0])
    assert "MIXED_PRIVATE_TOOL_CANARY" not in str(prompts[0])
    assert "OLDER_PRIVATE_CANARY" not in str(prompts[0])


@pytest.mark.parametrize("historical", [False, True])
def test_verified_knowledge_second_prompt_excludes_unbound_conversations(pending, monkeypatch, tmp_path, historical):
    from app.jobs import service as jobs
    from app.knowledge import context, store
    from app.security import chat_local
    from app.models_mgmt import runtime_provider as rp
    from app.workflows import chat_tools, rag

    conv, owner, mid, _ = pending
    bound_name = f"chat-{conv}"
    other = "chat-other-owner"
    shared = "shared-general"
    canaries = {shared: "ALLOWED_GENERAL_CANARY", bound_name: "THIS_CONVERSATION_CANARY",
                other: "OTHER_CONVERSATION_CANARY"}
    names_read, messages = [], []
    monkeypatch.setattr(store, "shard_path", lambda shard: tmp_path / f"knowledge-{shard}.sqlite3")
    for name, canary in canaries.items():
        store.create_collection(name, shard="general",
                                kind="generic" if name == shared else "conversation", sensitivity="public")
        store.add_document(name, [store.NewChunk(f"fixture {canary}")], title=name, ai_use="allowed")
    actual_search = store.search

    async def no_vector(_):
        return None, ""

    def overbroad_search(names, *args, **kwargs):
        names_read.append(set(names))
        # Return genuine ranked snapshots, including an out-of-scope canary that the caller must discard.
        return actual_search(list(canaries), *args, **kwargs)

    class Fake:
        tools_verified = True

        async def stream_chat(self, request, **kwargs):
            rp.check_destination(request)
            messages.append(json.dumps(request.messages))
            if len(messages) == 1:
                yield rp.RuntimeChunk("tool_call", tool_calls=[
                    {"id": "d1", "name": chat_tools.SEARCH_KNOWLEDGE, "arguments": '{"query":"fixture"}'}
                ])
            else:
                yield rp.RuntimeChunk("content", content="fixture")

    monkeypatch.setattr(rp, "provider_for_base_url", lambda base: Fake())
    monkeypatch.setattr(rag, "collection_exists", lambda name: False)
    monkeypatch.setattr(store, "has_shared_collections", lambda: True)
    monkeypatch.setattr(store, "search", overbroad_search)
    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(chat_local, "registered", lambda base, model: (base, model) == ("http://127.0.0.1:9/v1", "fixture"))
    monkeypatch.setattr(chat_local, "serving", lambda base, model: (base, model) == ("http://127.0.0.1:9/v1", "fixture"))

    async def run():
        message = "前に添付した資料から検索してください" if historical else "標準のナレッジで調べてください"
        job = jobs.create("chat.completion", "fixture", lambda task: cp._run_chat_job(
            task, mid, conv, [{"role": "user", "content": message}], {
                "mode": "chat", "base_url": "http://127.0.0.1:9/v1", "model": "fixture",
                "max_output_tokens": 32, "owner_user_id": owner, "attachments": [],
            }), owner_user_id=owner)
        for _ in range(200):
            if job.status not in ("queued", "running"):
                break
            await asyncio.sleep(0.01)
        return job

    job = asyncio.run(run())
    assert job.status == "succeeded", job.error
    assert len(messages) == 2 and "ALLOWED_GENERAL_CANARY" in messages[1]
    assert ("THIS_CONVERSATION_CANARY" in messages[1]) == historical
    assert "OTHER_CONVERSATION_CANARY" not in messages[1]
    assert names_read == [{shared, bound_name} if historical else {shared}]


def test_text_upload_has_conversation_local_id_and_only_explicit_ids_read(admin_client, pending, monkeypatch):
    from app.workflows import chat_attachments

    conv, owner, _, _ = pending
    foreign = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]

    async def local_index(*args):
        return {"added_chunks": 1}

    monkeypatch.setattr(cp, "register_chat_document", local_index)

    def upload(conv_id, name, data, mime="text/plain"):
        return admin_client.post(f"/api/v1/chat/conversations/{conv_id}/attachments",
                                 headers=CSRF_HEADERS, files={"file": (name, data, mime)})

    csv = upload(conv, "chosen.csv", b"item,value\na,SELECTED_CSV_CANARY", "text/csv")
    txt = upload(foreign, "foreign.txt", b"OTHER_CONV_TEXT_CANARY")
    assert csv.status_code == txt.status_code == 201
    key, foreign_key = csv.json()["id"], txt.json()["id"]
    assert key.endswith(".text") and key != "chosen.csv"
    assert upload(conv, "bad.docx", b"not supported").status_code == 415
    assert upload(conv, "bad.txt", b"\xff").status_code == 422
    guard = lambda: cp._check_opencode_conversation(conv, owner)
    assert chat_attachments._document_brief(conv, ids=[], before_access=guard) == ""
    assert chat_attachments._document_names(conv, [key, foreign_key], guard) == "- chosen.csv"
    body = chat_attachments._document_brief(conv, ids=[key, foreign_key], before_access=guard)
    assert "SELECTED_CSV_CANARY" in body and "OTHER_CONV_TEXT_CANARY" not in body
    with pytest.raises(HTTPException):
        chat_attachments._document_brief(conv, ids=[key], before_access=lambda: cp._check_opencode_conversation(conv, owner + 1))


def test_direct_auto_rechecks_after_name_preparation(pending, monkeypatch):
    from app.jobs import service as jobs
    from app.models_mgmt import runtime_provider as rp

    conv, owner, mid, _ = pending
    transmitted = []

    class Fake:
        async def complete(self, request):
            mark(conv)
            rp.check_destination(request)
            transmitted.append(request.messages)
            return "{}"

    monkeypatch.setattr(rp, "provider_for_base_url", lambda url: Fake())
    monkeypatch.setattr(rp, "resolve_target", lambda base, model: (base, model))
    monkeypatch.setattr(cp, "_document_names", lambda *args: "SYNTHETIC_DOCUMENT_NAME")

    async def run():
        job = jobs.create("chat.completion", "fixture", lambda task: cp._run_chat_job(
            task, mid, conv, [{"role": "user", "content": "ambiguous synthetic query"}], {
                "mode": "auto", "base_url": "https://llm.example.invalid/v1", "model": "fixture",
                "max_output_tokens": 32, "owner_user_id": owner, "attachments": [],
            }), owner_user_id=owner)
        for _ in range(200):
            if job.status not in ("queued", "running"):
                break
            await asyncio.sleep(0.01)
        return job

    job = asyncio.run(run())
    assert job.status == "failed" and not transmitted
    assert cp._is_confidential_conv(conv)


def test_deep_keeps_shared_knowledge_and_requires_explicit_conversation_rag(pending, monkeypatch):
    from app.workflows import chat_router as cr

    conv, _, _, _ = pending
    planned = []

    async def plan(*args, **kwargs):
        return False

    async def search(body, **kwargs):
        planned.append((body.source_types, body.rag_collection))
        return {"report": "synthetic"}

    monkeypatch.setattr(cp, "_deep_plan_step", plan)
    monkeypatch.setattr(cr, "_deep_search", search)
    task = SimpleNamespace(log=lambda *args, **kwargs: None)
    fixtures = (
        (["knowledge"], [], False, "synthetic", (["knowledge"], "")),
        (["knowledge", "rag"], [], False, "synthetic", (["knowledge"], "")),
        (["knowledge", "rag"], [], True, "synthetic", (["knowledge", "rag"], f"chat-{conv}")),
        (["knowledge", "rag"], ["1234567890abcdef"], True, "synthetic", (["knowledge"], "")),
        (["knowledge"], [], False, "過去の添付資料を探して", (["knowledge", "rag"], f"chat-{conv}")),
    )
    for sources, attachments, explicit, query, _ in fixtures:
        asyncio.run(cp._server_search(task, {}, conv, "deep", query, {
            "base_url": "unused", "model": "unused", "deep_sources": sources,
            "attachments": attachments, "deep_conversation_materials": explicit,
        }))
    assert planned == [expected for *_, expected in fixtures]


@pytest.mark.parametrize("match", ["exact", "owner", "job"])
def test_preparation_failure_terminalizes_only_owned_job_row(pending, monkeypatch, match):
    conv, owner, mid, _ = pending
    with SessionLocal() as db:
        db.get(ChatMessage, mid).job_id = "assigned"
        db.commit()

    async def fail(*args):
        raise HTTPException(409, "synthetic preparation failure")

    monkeypatch.setattr(cp, "_run_chat_job_impl", fail)
    job = SimpleNamespace(id="wrong" if match == "job" else "assigned",
                          owner_user_id=owner + (match == "owner"))
    with pytest.raises(HTTPException):
        asyncio.run(cp._run_chat_job(job, mid, conv, [], {}))
    with SessionLocal() as db:
        row = db.get(ChatMessage, mid)
        assert row.status == ("failed" if match == "exact" else "generating")


@pytest.mark.parametrize("options, explicit, attachments, permitted", [
    (["knowledge", "rag"], False, [], False), (["knowledge", "rag"], True, [], True),
    (["knowledge", "rag"], True, ["1234567890abcdef.text"], False), (["rag"], True, [], True), ([], True, [], True),
])
def test_deep_final_model_prompt_does_not_receive_implicit_conversation_rag(
    pending, monkeypatch, options, explicit, attachments, permitted,
):
    from app.models_mgmt import runtime_policy, runtime_provider
    from app.workflows import chat_router, deep_research, engine, rag, research_keys, research_tools

    conv, _, _, _ = pending
    sent = []
    rag_reads = []

    async def noop(*args, **kwargs):
        return {"restore_reason": "fixture"}

    async def fake_rag(collection, *args, **kwargs):
        assert collection == f"chat-{conv}"
        rag_reads.append(collection)
        return {"matches": [{"context": "HISTORY_BODY_CANARY"}]}

    async def shared(*args, **kwargs):
        return [{"title": "Shared", "snippet": "SHARED_KNOWLEDGE_CANARY", "source": "Knowledge"}]

    async def fake_model(messages, base, *args, **kwargs):
        assert base == "https://fixture.invalid/v1"
        sent.append(json.dumps(messages, ensure_ascii=False))
        return "検証結果。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"

    async def run(*args, complete, specialized_search, requested_source_types, **kwargs):
        if "knowledge" not in options:
            assert requested_source_types == ["rag"]
            # 通常の探索に加えて、検証の追加Web/学術検索やリンク本文も呼べないことを確認。
            assert await kwargs["web_search"]("query", 1) == []
            assert await kwargs["academic_search"]("query", 1) == []
            assert await kwargs["page_fetch"]("https://fixture.invalid/secret", 100) == ""
            assert await specialized_search("patent", "query", 1) == []
            assert not kwargs.get("snowball_mode") and kwargs.get("check_links") is None and not kwargs["search_mode"] and not kwargs["compare_allowed"]
        # 実際の Deep 情報源ハンドラーとレポート組み立てを使う。探索・外部通信だけを置換。
        sources = []
        for kind in requested_source_types:
            sources.extend(await specialized_search(kind, "fixture search", 2))
        report, _ = await deep_research._synthesize(
            "fixture", deep_research.DeepPlan(objective="fixture", sub_questions=["one", "two"],
                                              search_queries=["fixture", "evidence"]),
            sources, deep_research.DeepAssessment(sufficient=True), [], complete,
            max_context_chars=12000, max_report_tokens=8192,
        )
        return {"report": report, "research": {}}

    monkeypatch.setattr(engine, "_load_secrets", lambda: {})
    monkeypatch.setattr(cp, "_deep_plan_step", _skip_deep_plan)
    monkeypatch.setattr(runtime_provider, "resolve_target", lambda base, model: (base, model))
    monkeypatch.setattr(runtime_policy, "prepare_deep_research_context", noop)
    monkeypatch.setattr(runtime_policy, "restore_deep_research_context", noop)
    monkeypatch.setattr(runtime_policy, "get_policy", lambda: SimpleNamespace(deep_research=SimpleNamespace(
        auto_from_context=False, evidence_context_chars=12000, max_report_tokens=8192, timeout_seconds=3)))
    monkeypatch.setattr(research_keys, "flag", lambda *args: False)
    monkeypatch.setattr(rag, "collection_exists", lambda *_: True)
    monkeypatch.setattr(rag, "search", fake_rag)
    monkeypatch.setattr(research_tools, "knowledge_search", shared)
    monkeypatch.setattr(chat_router, "_llm", fake_model)
    monkeypatch.setattr(chat_router, "_web_results", _unexpected)
    monkeypatch.setattr(chat_router, "_page_text", _unexpected)
    monkeypatch.setattr(deep_research, "run_deep_research", run)

    asyncio.run(cp._server_search(SimpleNamespace(log=lambda *a, **kw: None), {}, conv, "deep", "fixture", {
        "base_url": "https://fixture.invalid/v1", "model": "fixture", "deep_sources": options,
        "deep_conversation_materials": explicit, "attachments": attachments,
    }))
    assert sent and (any("SHARED_KNOWLEDGE_CANARY" in prompt for prompt in sent) is ("knowledge" in options))
    assert bool(rag_reads) is permitted
    assert any("HISTORY_BODY_CANARY" in prompt for prompt in sent) is permitted


async def _skip_deep_plan(*args, **kwargs):
    return False



def test_deep_queue_does_not_merge_different_one_shot_history_consent():
    from app.workflows.chat_queue import _groups

    options = {"mode": "deep", "deep_sources": ["knowledge", "rag"]}
    ordinary = SimpleNamespace(content="通常の調査", body_json=json.dumps(options))
    explicit = SimpleNamespace(content="通常の調査", body_json=json.dumps({**options, "deep_conversation_materials": True}))
    requested = SimpleNamespace(content="過去の添付資料を探して", body_json=json.dumps(options))
    assert _groups([ordinary, explicit, requested]) == [[ordinary], [explicit], [requested]]
    assert _groups([ordinary, ordinary]) == [[ordinary, ordinary]]
