"""AI アシスタント: 再起動（更新）で中断した回を、起動後に自動で再開する（2026-12-19 利用者の依頼）。

目的: 更新の後、動いていた AI アシスタントの回が止まったまま残っていた。設定（既定は入）が入なら起動後に再開し、
切なら interrupted のまま。副作用のある操作の途中は確認待ち、同じ回は自動で 2 回まで、済んだ道具は二重に実行しない
（OpenCode は続きから・チャットは読むだけの道具なので発言をもう一度実行）。
根拠: 実機の観察（更新の再起動で chat.completion の Job が消え、返答が interrupted / generating のまま残る）。
"""
import asyncio

import pytest
import json
import time

from tests.conftest import CSRF_HEADERS


def _fake_done(monkeypatch, seen: list):
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    async def fake(job, assistant_id, conv_id, history, params):
        seen.append({"assistant_id": assistant_id, "last": history[-1]["content"], "marker": params.get("resume_marker")})
        with SessionLocal() as db:
            row = db.get(ChatMessage, assistant_id)
            row.content, row.status = "再開の答え", "completed"
            if params.get("resume_marker"):
                row.meta_json = json.dumps({"auto_resume": params["resume_marker"]})
            db.commit()
        return {}

    monkeypatch.setattr(chat_persist, "_run_chat_job", fake)


def _owner_id(client) -> int:
    return client.get("/api/v1/auth/me").json()["id"]


def _make_turn(client, *, status="interrupted", meta=None, mode="chat", attempts=0):
    """再起動で中断した回（会話・発言・中断した返答・再開の記録）を作る。"""
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_resume

    conv = client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    with SessionLocal() as db:
        db.add(ChatMessage(id="u" + conv[:8], conversation_id=conv, role="user", content="調べて", status="completed"))
        db.flush()
        time.sleep(0.01)
        db.add(ChatMessage(id="a" + conv[:8], conversation_id=conv, role="assistant", content="途中", status=status,
                           meta_json=json.dumps(meta or {})))
        db.commit()
    from app.workflows.chat_persist import SendBody
    from app.jsonfile import write_json

    path = chat_resume._record_path("a" + conv[:8])  # noqa: SLF001
    write_json(path, {"assistant_id": "a" + conv[:8], "conv_id": conv, "user_message_id": "u" + conv[:8],
                      "owner_user_id": _owner_id(client), "chain": "a" + conv[:8], "attempts": attempts, "total": attempts,
                      "created_at": time.time(), "handled": False,
                      "body": SendBody(content="x", mode=mode, model="test").model_dump(exclude={"content", "system"})},
               make_parents=True, indent=None)
    return conv, "a" + conv[:8]


def _row(aid):
    from app.database import SessionLocal
    from app.models import ChatMessage

    with SessionLocal() as db:
        r = db.get(ChatMessage, aid)
        return r.status, json.loads(r.meta_json or "{}")


def _count(conv):
    from app.database import SessionLocal
    from app.models import ChatMessage

    with SessionLocal() as db:
        return db.query(ChatMessage).filter(ChatMessage.conversation_id == conv).count()


def _run(coro):
    return asyncio.run(coro)


def test_setting_defaults_on_and_is_saved(admin_client):
    assert admin_client.get("/api/v1/chat/auto-resume").json() == {"enabled": True}
    assert admin_client.put("/api/v1/chat/auto-resume", headers=CSRF_HEADERS, json={"enabled": False}).json() == {"enabled": False}
    assert admin_client.get("/api/v1/chat/auto-resume").json() == {"enabled": False}
    admin_client.put("/api/v1/chat/auto-resume", headers=CSRF_HEADERS, json={"enabled": True})


def test_record_kept_only_for_interrupted_run(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv}/send", headers=CSRF_HEADERS,
                          json={"content": "こんにちは", "mode": "chat", "model": "test"}).json()
    aid = r["assistant_message_id"]
    for _ in range(100):
        if _row(aid)[0] == "completed" and chat_resume.load_record(aid) is None:
            break
        time.sleep(0.05)
    assert chat_resume.load_record(aid) is None     # 普通に終われば記録は残らない


def test_enabled_reruns_same_request_without_duplicating_user_message(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv, aid = _make_turn(admin_client)
    before = _count(conv)
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "resumed"
    for _ in range(100):
        if _row(aid)[0] == "completed":
            break
        time.sleep(0.05)
    status, meta = _row(aid)
    assert status == "completed" and meta["auto_resume"]["state"] == "resumed" and meta["auto_resume"]["attempts"] == 1
    assert seen[0]["last"] == "調べて" and _count(conv) == before     # 発言を重ねて作らない


def test_disabled_leaves_interrupted(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    admin_client.put("/api/v1/chat/auto-resume", headers=CSRF_HEADERS, json={"enabled": False})
    try:
        conv, aid = _make_turn(admin_client)
        assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "off"
    finally:
        admin_client.put("/api/v1/chat/auto-resume", headers=CSRF_HEADERS, json={"enabled": True})
    assert _row(aid)[0] == "interrupted" and not seen and chat_resume.load_record(aid) is None


def test_generating_left_by_a_hard_kill_is_resumed(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv, aid = _make_turn(admin_client, status="generating")
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "resumed"


def test_side_effect_in_progress_waits_for_confirmation(admin_client, monkeypatch):
    from app.workflows import chat_resume, chat_persist

    called: list = []

    async def fake_resume(*a, **k):
        called.append(1)
        return {}

    monkeypatch.setattr(chat_persist, "resume_opencode_turn", fake_resume)
    conv, aid = _make_turn(admin_client, mode="code", meta={"mode": "code", "tools": [
        {"id": "t1", "name": "bash", "status": "running"}]})
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "needs_confirm"
    assert not called and _row(aid)[1]["auto_resume"]["state"] == "needs_confirm"
    # 読むだけの道具の途中なら、続きから再開する
    conv2, aid2 = _make_turn(admin_client, mode="code", meta={"mode": "code", "tools": [
        {"id": "t1", "name": "read", "status": "running"}, {"id": "t2", "name": "edit", "status": "completed"}]})
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid2] == "resumed" and called == [1]


def test_chat_turn_that_already_handed_off_waits(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv, aid = _make_turn(admin_client, meta={"tools": [{"name": "hand_off_to_opencode"}]})
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "needs_confirm" and not seen


def test_attempt_limit_gives_up_and_user_can_resume(admin_client, monkeypatch):
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv, aid = _make_turn(admin_client, attempts=2)
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "gave_up" and not seen
    assert _row(aid)[1]["auto_resume"]["state"] == "gave_up"
    # 利用者が確認して再開する（上限を越える）
    r = admin_client.post(f"/api/v1/chat/conversations/{conv}/resume-turn", headers=CSRF_HEADERS, json={"message_id": aid})
    assert r.status_code == 201, r.text
    for _ in range(100):
        if _row(aid)[0] == "completed":
            break
        time.sleep(0.05)
    assert _row(aid)[1]["auto_resume"]["manual"] is True


def test_later_conversation_is_not_resumed(admin_client, monkeypatch):
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_resume

    seen: list = []
    _fake_done(monkeypatch, seen)
    conv, aid = _make_turn(admin_client)
    time.sleep(0.01)
    with SessionLocal() as db:
        db.add(ChatMessage(id="z" + conv[:8], conversation_id=conv, role="user", content="次の話", status="completed"))
        db.commit()
    assert dict(_run(chat_resume.resume_after_startup(0)))[aid] == "needs_confirm" and not seen
pytestmark = pytest.mark.usefixtures("registered_default_model")
