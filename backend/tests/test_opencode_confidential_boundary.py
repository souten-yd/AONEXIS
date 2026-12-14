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
