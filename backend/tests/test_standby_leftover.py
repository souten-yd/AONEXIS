"""目的: 入れ替えで退けた古い DB から、写せていなかった会話だけを見つけ、選んだ物を、いまの会話を変えずに取り込むこと（standby/leftover.py）。
評価: 写した後に作った会話（new）と、足した発言のある会話（more）だけが出る。写せていた物・ほかの利用者の物は出ない。取り込むと new は同じ番号、more は別の会話になり、秘密の印・添付・文献が付いてくる。
2 回取り込んでも増えない。途中だった発言は「中断」になる。
対象: feature:standby, file:backend/app/standby/leftover.py
根拠: 2026-12-28 の依頼「取り残された会話の一覧と取り込み」。docs/design-standby.md の「戻す」。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

import pytest

from app.config import data_dir
from app.database import SessionLocal, engine
from app.models import ChatMessage, ChatReference, Conversation, User
from tests.conftest import CSRF_HEADERS

KEPT = "20261228-120000"
SHARED = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 28, 4, 0, tzinfo=timezone.utc)


@pytest.fixture
def kept(admin_client):
    """いまの DB に会話 same（発言 1 つ）を置き、退けた DB には、その写しに書き足した物を置く。"""
    folder = data_dir() / "standby/kept" / KEPT
    folder.mkdir(parents=True)
    with SessionLocal() as db:
        owner = db.query(User).filter_by(username="admin").one().id
        for row in db.query(Conversation).filter(Conversation.id.in_(["same", "copied", "lost", "others"])):
            db.delete(row)
        for name in ("same", "copied"):
            db.add(Conversation(id=name, title=name, owner_user_id=owner, created_at=SHARED, updated_at=SHARED))
        db.flush()
        db.add(ChatMessage(id="m1", conversation_id="same", role="user", content="写せていた", created_at=SHARED))
        db.commit()
    with closing(engine.raw_connection()) as raw, closing(sqlite3.connect(folder / "control-deck.db")) as copy:
        raw.driver_connection.backup(copy)
    with closing(sqlite3.connect(folder / "control-deck.db")) as db:
        stamp = LATER.strftime("%Y-%m-%d %H:%M:%S.%f")
        db.execute("CREATE TEMP TABLE one AS SELECT * FROM users LIMIT 1")
        other = db.execute("SELECT max(id) + 1 FROM users").fetchone()[0]          # 同じ DB に、ほかの試験の利用者も居る
        db.execute("UPDATE one SET id = ?, username = 'kept-someone'", (other,))
        db.execute("INSERT INTO users SELECT * FROM one")
        db.execute("UPDATE conversations SET updated_at = ? WHERE id = 'same'", (stamp,))
        for name, who, secret in (("lost", owner, stamp), ("others", other, None)):
            db.execute("INSERT INTO conversations (id, title, owner_user_id, created_at, updated_at, confidential_at, code_team) VALUES (?, ?, ?, ?, ?, ?, 0)", (name, name, who, stamp, stamp, secret))
        for number, (conversation, status) in enumerate((("same", "completed"), ("lost", "completed"), ("lost", "generating"), ("others", "completed"))):
            db.execute("INSERT INTO chat_messages (id, conversation_id, role, content, thinking, status, job_id, model, error, meta_json, created_at, updated_at) "
                       "VALUES (?, ?, 'user', '本文', '', ?, 'job', '', '', '{}', ?, ?)", (f"n{number}", conversation, status, stamp, stamp))
        db.execute("INSERT INTO chat_references (conversation_id, sequence, short_id, canonical_key, kind, title, url, provider, excerpt, metadata_json, created_at, updated_at) "
                   "VALUES ('lost', 1, 'R1', 'k', 'page', 't', '', '', '', '{}', ?, ?)", (stamp, stamp))
        db.commit()
    (folder / "kept.json").write_text(json.dumps({"at": 1, "from": "推論 PC", "shared_until": SHARED.timestamp() + 60}))
    (folder / "chat-uploads/lost").mkdir(parents=True)
    (folder / "chat-uploads/lost/a.txt").write_text("添付")
    yield folder
    shutil.rmtree(data_dir() / "standby", ignore_errors=True)
    shutil.rmtree(data_dir() / "chat-uploads/lost", ignore_errors=True)
    with SessionLocal() as db:
        mine = [row.id for row in db.query(Conversation) if row.id in ("same", "copied", "lost") or row.title.endswith("（取り残し）")]
        for model in (ChatMessage, ChatReference):
            db.query(model).filter(model.conversation_id.in_(mine)).delete()
        db.query(Conversation).filter(Conversation.id.in_(mine)).delete()
        db.commit()


def test_only_what_was_left_behind_is_listed_and_taken(kept, admin_client):
    """一覧 → 選ぶ → 取り込む。いまの会話は変わらず、もう一度押しても増えない。"""
    path = f"/api/v1/standby/kept/{KEPT}/conversations"
    found = {row["id"]: row for row in admin_client.get(path).json()["conversations"]}
    assert {name: (row["kind"], row["messages"]) for name, row in found.items()} == {"same": ("more", 1), "lost": ("new", 2)}
    taken = admin_client.post(path, json={"ids": ["same", "lost", "others"]}, headers=CSRF_HEADERS).json()
    assert taken == {"taken": 2, "conversations": []}
    with SessionLocal() as db:
        lost = db.get(Conversation, "lost")
        assert lost.confidential_at is not None and db.get(Conversation, "others") is None
        assert sorted((row.status, row.job_id) for row in db.query(ChatMessage).filter_by(conversation_id="lost")) == [("completed", None), ("interrupted", None)]
        assert db.query(ChatReference).filter_by(conversation_id="lost").one().short_id == "R1"
        assert [row.id for row in db.query(ChatMessage).filter_by(conversation_id="same")] == ["m1"]
        again = db.query(Conversation).filter_by(title="same（取り残し）").one()
        assert db.query(ChatMessage).filter_by(conversation_id=again.id).count() == 2
    assert (data_dir() / "chat-uploads/lost/a.txt").read_text() == "添付"
    assert admin_client.post(path, json={"ids": ["same", "lost"]}, headers=CSRF_HEADERS).json()["taken"] == 0


def test_unknown_or_removed_data_is_refused(kept, admin_client):
    """外の道や、もう無いデータの名前は断る。消すと一覧からも無くなる。"""
    assert admin_client.get("/api/v1/standby/kept/..%2f..%2fx/conversations").status_code == 404
    assert admin_client.get("/api/v1/standby/kept/nothing/conversations").status_code == 404
    assert [row["name"] for row in admin_client.get("/api/v1/standby").json()["kept"]] == [KEPT]
    assert admin_client.delete(f"/api/v1/standby/kept/{KEPT}", headers=CSRF_HEADERS).json()["kept"] == [] and not kept.exists()
