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
@pytest.mark.parametrize("selected", [False, True])
def test_ordinary_chat_does_not_inject_unselected_rag(pending, monkeypatch, url, selected):
    from app.jobs import service as jobs
    from app.models_mgmt import runtime_provider as rp
    from app.workflows import chat_attachments, pdf_import, rag

    conv, owner, mid, _ = pending
    docs = chat_attachments._documents_dir(conv)
    pdf_import.save(docs, "old.pdf", b"old", "OLD_PRIVATE_CANARY", 1)
    selected_id = pdf_import.save(docs, "chosen.pdf", b"chosen", "CURRENT_PUBLIC_FIXTURE", 1)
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
                               "以前に添付した資料を検索して" if selected else "今回の資料を確認してください"}], {
                "mode": "chat", "base_url": url, "model": "fixture", "max_output_tokens": 32,
                "owner_user_id": owner, "attachments": [selected_id] if selected else [],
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
    assert ("CURRENT_PUBLIC_FIXTURE" in body) == selected


def test_queue_dispatch_does_not_reactivate_unselected_rag(admin_client, pending, monkeypatch):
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
        "mode": "chat", "content": "今回の資料を確認", "hold": True, "attachments": [chosen],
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
    assert "QUEUE_SELECTED_FIXTURE" in body and "QUEUE_OLD_PRIVATE_CANARY" not in body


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
    monkeypatch.setattr(offline, "local_target", lambda *args: ("http://127.0.0.1:9/v1", "fixture"))
    private = admin_client.post(url, headers=CSRF_HEADERS, json=body)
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
