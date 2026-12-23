"""会話の添付の置き場（chat-<会話ID>）を、会話の持ち主だけに限ること（knowledge/chat_space.py）。

目的: 他の人の会話の添付を、置き場の名前や文書の参照（general:12）を直に書いて読む・変える・消す事ができない。
根拠: 2026-12-23 の安全の点検で再現した（一覧では題名を伏せているのに、GET /knowledge/documents/{ref} で本文が読めた。
  参照は連番なので順に試せる）。ナレッジのほかの置き場は全員で共有する作りで、変えない。
対象: api:/api/v1/knowledge, api:/api/v1/search, api:/api/v1/patents, api:/api/v1/chat, file:backend/app/knowledge/chat_space.py
評価: 隔離した data に、自分・他の人・持ち主なし・消えた会話の置き場を作り、入口の全数へ名前と参照を入れて応答を見る。LLM・埋め込みは呼ばない。
"""
from __future__ import annotations

import shutil

import pytest
from sqlalchemy import func

from app.config import data_dir
from app.database import SessionLocal
from app.knowledge import chat_space
from app.main import app
from app.models import AuditLog, Conversation, User
from tests.conftest import CSRF_HEADERS

API = "/api/v1"
MINE, OTHERS, SHARED, GONE = "a" * 32, "b" * 32, "c" * 32, "d" * 32
SECRET = "他の人の会話の添付の本文"


@pytest.fixture()
def spaces(admin_client):
    from app.knowledge import search_index, storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    db = SessionLocal()
    last_audit = db.query(func.max(AuditLog.id)).scalar() or 0
    admin = db.query(User).filter(User.username == "admin").one()
    other = User(username="chat-space-other", password_hash="x", role_id=admin.role_id)
    db.add(other)
    db.flush()
    db.add_all([Conversation(id=MINE, title="自分", owner_user_id=admin.id), Conversation(id=OTHERS, title="他人", owner_user_id=other.id),
                Conversation(id=SHARED, title="持ち主なし", owner_user_id=None)])
    db.commit()
    refs = {}
    for conv in (MINE, OTHERS, SHARED, GONE):
        name = f"chat-{conv}"
        store.create_collection(name)
        body = SECRET if conv == OTHERS else "本文"
        shard = store.find_collection(name).shard
        refs[conv] = f"{shard}:{store.add_document(name, [store.NewChunk(body)], title='添付', body=body)['doc_id']}"
    yield refs
    for timer in list(search_index._pending.values()):
        timer.cancel()
    search_index._pending.clear()
    db.query(Conversation).filter(Conversation.id.in_([MINE, OTHERS, SHARED])).delete()
    db.query(User).filter(User.username == "chat-space-other").delete()
    # 監査の件数を数える試験（test_knowledge_collection_trash）へ残さない
    db.query(AuditLog).filter(AuditLog.id > last_audit, AuditLog.action.like("knowledge.%")).delete()
    db.commit()
    db.close()
    store._schema_ready.clear()


def test_the_leak_is_real_without_the_guard_and_closed_with_it(spaces, admin_client, monkeypatch):
    url = f"{API}/knowledge/documents/{spaces[OTHERS]}"
    refused = admin_client.get(url)
    assert refused.status_code == 404 and SECRET not in refused.text
    monkeypatch.setattr(chat_space, "foreign", lambda *a: False)
    assert SECRET in admin_client.get(url).text


def _guarded_routes():
    """名前か参照をパスに取る入口の全部（knowledge・patents）。"""
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith((f"{API}/knowledge/", f"{API}/patents/")):
            continue
        for method in methods:
            if "/collections/{name}" in path or "{ref}" in path:
                yield method.upper(), path


def test_every_route_taking_a_collection_or_a_document_refuses_others_conversations(spaces, admin_client):
    """全数: 入口を足しても、名前か参照をパスに取るなら 404 になる（router に付けた関所を通るため）。"""
    routes = list(_guarded_routes())
    assert len(routes) > 45, "入口を数えられていない"
    leaked = []
    for method, path in routes:
        if any(method == m and path.endswith(tail) for m, tail in chat_space._CLEANUP):
            continue
        url = path.replace("{name}", f"chat-{OTHERS}").replace("{ref}", spaces[OTHERS])
        for param in ("doc_id", "page", "note_id"):
            url = url.replace("{" + param + "}", "1")
        url = url.replace("{table_id}", "t1").replace("{block_id}", "b1")
        assert "{" not in url, url
        response = admin_client.request(method, url, headers=CSRF_HEADERS, **({} if method in ("GET", "DELETE") else {"json": {}}))
        if response.status_code != 404 or response.json()["detail"] != "見つかりません":
            leaked.append((method, path, response.status_code))
    assert not leaked


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/knowledge/documents/delete", {"refs": ["{ref}"]}), ("POST", "/knowledge/documents/restore", {"refs": ["{ref}"]}),
    ("POST", "/chat", {"message": "x", "rag_collection": "{name}"}),
])
def test_a_reference_in_the_body_is_checked_too(spaces, admin_client, method, path, body):
    def fill(value):
        if isinstance(value, list):
            return [fill(v) for v in value]
        return value.replace("{ref}", spaces[OTHERS]).replace("{name}", f"chat-{OTHERS}")

    assert admin_client.request(method, API + path, headers=CSRF_HEADERS, json={k: fill(v) for k, v in body.items()}).status_code == 404
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == "admin").one()
        assert chat_space.foreign(db, admin, [spaces[OTHERS]]) and chat_space.foreign(db, admin, [f"chat-{OTHERS}"])
    finally:
        db.close()


@pytest.mark.parametrize("conv", [MINE, SHARED, GONE])
def test_own_ownerless_and_gone_conversations_stay_readable(spaces, admin_client, conv):
    assert admin_client.get(f"{API}/knowledge/documents/{spaces[conv]}").status_code == 200
    assert admin_client.get(f"{API}/knowledge/collections/chat-{conv}").status_code == 200


def test_trash_hides_others_attachments_and_admin_can_still_clean_up(spaces, admin_client):
    from app.knowledge import trash

    trash.trash([spaces[OTHERS], spaces[MINE]])
    listed = {item["ref"] for item in admin_client.get(f"{API}/knowledge/trash").json()["items"]}
    assert spaces[MINE] in listed and spaces[OTHERS] not in listed
    assert admin_client.post(f"{API}/knowledge/documents/restore", json={"refs": [spaces[OTHERS]]}, headers=CSRF_HEADERS).status_code == 404
    assert admin_client.get(f"{API}/knowledge/collections/chat-{OTHERS}/delete-preview").status_code == 200
    assert admin_client.delete(f"{API}/knowledge/collections/chat-{OTHERS}", headers=CSRF_HEADERS).status_code == 200
