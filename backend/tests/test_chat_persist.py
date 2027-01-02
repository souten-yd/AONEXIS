"""永続チャットのテスト（DB保存・ジョブ継続・切断耐性）。

LLM は実在しない可能性があるため、chat_persist の生成ロジックは monkeypatch で置換し、
「サーバー側ジョブが assistant メッセージへ保存し、WS 接続と無関係に完結する」ことを検証する。
"""
import asyncio
import time

import pytest

from tests.conftest import CSRF_HEADERS
from tests.machine import linux_only


def test_conversation_crud(admin_client):
    r = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS)
    assert r.status_code == 201
    conv_id = r.json()["id"]
    assert any(c["id"] == conv_id for c in admin_client.get("/api/v1/chat/conversations").json())

    renamed = admin_client.patch(
        f"/api/v1/chat/conversations/{conv_id}", json={"title": "調査メモ"}, headers=CSRF_HEADERS,
    )
    assert renamed.status_code == 200 and renamed.json()["title"] == "調査メモ"
    # 空の会話メッセージ一覧
    r = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages")
    assert r.status_code == 200 and r.json()["messages"] == []
    assert admin_client.delete(f"/api/v1/chat/conversations/{conv_id}", headers=CSRF_HEADERS).status_code == 204


def test_send_creates_messages_and_job_persists(admin_client, monkeypatch):
    """送信で user+assistant が作られ、ジョブがサーバー側で assistant へ書き込み完了する。
    （WS を一切開かなくても＝ブラウザを閉じても）回答が DB に保存される。"""
    import app.workflows.chat_persist as cp

    async def fake_job(job, assistant_id, conv_id, history, params):
        # LLM の代わりに固定応答をチャンクで書く
        from app.database import SessionLocal
        from app.models import ChatMessage

        text = "こんにちは。テスト応答です。"
        db = SessionLocal()
        try:
            m = db.get(ChatMessage, assistant_id)
            m.content = text
            m.status = "completed"
            db.commit()
        finally:
            db.close()
        return {"assistant_message_id": assistant_id, "chars": len(text)}

    monkeypatch.setattr(cp, "_run_chat_job", fake_job)

    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send",
                          json={"content": "やあ", "model": "test", "base_url": "http://127.0.0.1:8123/v1"}, headers=CSRF_HEADERS)
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "generating" and body["job_id"]

    # ジョブ完了を待つ（WS は開かない = ブラウザを閉じた状態を模擬）
    aid = body["assistant_message_id"]
    for _ in range(50):
        time.sleep(0.05)
        msgs = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
        a = next((m for m in msgs if m["id"] == aid), None)
        if a and a["status"] == "completed":
            break
    assert a["status"] == "completed"
    assert a["content"] == "こんにちは。テスト応答です。"
    # user メッセージも保存されている
    assert any(m["role"] == "user" and m["content"] == "やあ" for m in msgs)
    # 会話タイトルは最初の発話から（この経路では fake なので title 更新は _maybe_title 未呼び出し。
    # 実経路では設定される）


def test_send_rejects_foreign_conversation(admin_client):
    r = admin_client.post("/api/v1/chat/conversations/nonexistent/send",
                          json={"content": "x"}, headers=CSRF_HEADERS)
    assert r.status_code == 404


def test_checkpoint_saves_partial_on_cancel(client, monkeypatch):
    """生成中にキャンセルされても、それまでの部分出力が DB に残る（切断で回答が消えない）。"""
    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, Conversation

    # 会話と assistant プレースホルダを直接作る
    db = SessionLocal()
    try:
        db.add(Conversation(id="cvx", owner_user_id=None))
        db.flush()
        db.add(ChatMessage(id="amx", conversation_id="cvx", role="assistant", status="generating"))
        db.commit()
    finally:
        db.close()

    async def slow_job(job, assistant_id, conv_id, history, params):
        # 部分出力を書いてから長く待つ（その間にキャンセル）
        from app.database import SessionLocal as SL

        db = SL()
        try:
            m = db.get(ChatMessage, assistant_id)
            m.content = "途中まで"
            db.commit()
        finally:
            db.close()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            db = SL()
            try:
                m = db.get(ChatMessage, assistant_id)
                m.status = "canceled"
                db.commit()
            finally:
                db.close()
            raise

    async def scenario():
        job = jobs.create("chat.completion", "t", lambda j: slow_job(j, "amx", "cvx", [], {"base_url": "", "model": "m", "mode": "chat"}))
        await asyncio.sleep(0.2)
        jobs.cancel(job.id)
        for _ in range(40):
            await asyncio.sleep(0.05)
            if job.status != "running":
                break
        return job.status

    status = asyncio.run(scenario())
    assert status == "canceled"
    db = SessionLocal()
    try:
        m = db.get(ChatMessage, "amx")
        assert m.content == "途中まで"  # 部分出力が残っている
        assert m.status == "canceled"
    finally:
        db.close()


def test_run_chat_job_emits_generation_stats(client, monkeypatch):
    """生成中に stats イベント（フェーズ/tok/s/コンテキスト）が流れ、最終値は実測usageで確定する。"""
    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, Conversation
    from app.models_mgmt.runtime_provider import RuntimeChunk

    db = SessionLocal()
    try:
        db.add(Conversation(id="cvs", owner_user_id=None))
        db.flush()
        db.add(ChatMessage(id="ams", conversation_id="cvs", role="assistant", status="generating"))
        db.commit()
    finally:
        db.close()

    class FakeProvider:
        async def stream_chat(self, request, request_id=None):
            yield RuntimeChunk("thinking", content="考")
            yield RuntimeChunk("content", content="答")
            yield RuntimeChunk("usage", usage={"prompt_tokens": 12, "completion_tokens": 2})

        async def cancel(self, request_id):
            return False

    monkeypatch.setattr(
        "app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: FakeProvider(),
    )

    async def fake_ctx(base_url, model):
        return 8192

    monkeypatch.setattr(cp, "_context_max", fake_ctx)

    async def scenario():
        job = jobs.create("chat.completion", "t", lambda j: cp._run_chat_job(
            j, "ams", "cvs", [{"role": "user", "content": "hi"}],
            {"base_url": "http://127.0.0.1:9/v1", "model": "m", "mode": "chat",
             "thinking": "off", "max_output_tokens": 128},
        ))
        for _ in range(100):
            await asyncio.sleep(0.05)
            if job.status not in ("queued", "running"):
                break
        return job

    job = asyncio.run(scenario())
    assert job.status == "succeeded", job.error
    stats = [e for e in job.events if e.get("message") == "stats"]
    assert stats, "statsイベントが流れていない"
    final = stats[-1]
    assert final["phase"] == "done"
    assert final["prompt_tokens"] == 12 and final["gen_tokens"] == 2  # usageの実測値で確定
    assert final["context_max"] == 8192
    assert final["tok_per_sec"] >= 0


def test_upload_attachment_image_and_document(admin_client, monkeypatch):
    """📎添付: 画像は保存されID返却、文書は会話コレクションへRAG登録される。"""
    import app.workflows.chat_persist as cp
    from tests.conftest import CSRF_HEADERS

    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()

    # 画像（1x1 PNG 相当のダミーバイト列でも保存経路は同じ）
    r = admin_client.post(
        f"/api/v1/chat/conversations/{conv['id']}/attachments",
        files={"file": ("photo.png", b"\x89PNG-fake-bytes", "image/png")},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 201, r.text
    image = r.json()
    assert image["kind"] == "image" and image["id"].endswith(".png")
    assert (cp._attachment_dir(conv["id"]) / image["id"]).is_file()

    # 文書（埋め込みAPIはモック）
    async def fake_register(conv_id, text, source):
        assert "テスト本文" in text
        return {"added_chunks": 3}

    monkeypatch.setattr(cp, "register_chat_document", fake_register)
    r = admin_client.post(
        f"/api/v1/chat/conversations/{conv['id']}/attachments",
        files={"file": ("notes.md", ("テスト本文" * 30).encode(), "text/markdown")},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["kind"] == "document" and doc["chunks"] == 3
    assert doc["collection"] == f"chat-{conv['id']}"


def test_rag_ingest_job_endpoint(admin_client, monkeypatch):
    """RAG取り込みはサーバー側ジョブとして開始される（未存在コレクションは404）。"""
    from tests.conftest import CSRF_HEADERS

    r = admin_client.post(
        "/api/v1/knowledge/collections/no-such-collection/ingest-jobs",
        json={"text": "テスト"}, headers=CSRF_HEADERS,
    )
    assert r.status_code == 404


def test_sent_image_is_kept_on_the_message_served_and_removed_with_the_conversation(admin_client, monkeypatch):
    """送った画像は発言の meta に残り、本人だけが取得でき、会話を消すと一緒に消える。"""
    import app.workflows.chat_persist as cp

    async def fake_job(job, assistant_id, conv_id, history, params):
        # 画像は最後の user 発言へ content 配列として渡る（ここでは受け取ったことだけ確かめる）
        assert params["attachments"]
        return {"assistant_message_id": assistant_id}

    monkeypatch.setattr(cp, "_run_chat_job", fake_job)
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    png = b"\x89PNG\r\n\x1a\nfake"
    image_id = admin_client.post(
        f"/api/v1/chat/conversations/{conv_id}/attachments",
        files={"file": ("貼り付け.png", png, "image/png")}, headers=CSRF_HEADERS,
    ).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send",
                          json={"content": "これは何？", "model": "test", "base_url": "http://127.0.0.1:8123/v1", "attachments": [image_id, "../evil"]},
                          headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    msgs = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
    user = next(m for m in msgs if m["role"] == "user")
    assert user["meta"]["attachments"] == [image_id]          # 形の正しい ID だけ残す

    got = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/attachments/{image_id}")
    assert got.status_code == 200 and got.content == png and got.headers["content-type"] == "image/png"
    assert admin_client.get(f"/api/v1/chat/conversations/{conv_id}/attachments/..%2Fx.png").status_code == 404
    assert admin_client.get(f"/api/v1/chat/conversations/{conv_id}/attachments/0000000000000000.png").status_code == 404
    assert admin_client.get(f"/api/v1/chat/conversations/nope/attachments/{image_id}").status_code == 404

    folder = cp._attachment_root(conv_id)
    assert folder.is_dir()
    assert admin_client.delete(f"/api/v1/chat/conversations/{conv_id}", headers=CSRF_HEADERS).status_code == 204
    assert not folder.exists()


def test_unsupported_image_type_is_rejected_clearly(admin_client):
    """HEIC など対応していない画像は、文書として読もうとせず理由を返す。"""
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/attachments",
                          files={"file": ("IMG_0001.HEIC", b"heic-bytes", "image/heic")}, headers=CSRF_HEADERS)
    assert r.status_code == 415 and "PNG" in r.json()["detail"]


def test_document_upload_says_when_the_embedding_model_is_unreachable(admin_client, monkeypatch):
    """文書は読めたのに埋め込みモデルへ届かないときは、「読めない」ではなく接続できないと伝える。"""
    import httpx

    import app.workflows.chat_persist as cp

    async def unreachable(conv_id, text, source):
        raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(cp, "register_chat_document", unreachable)
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/attachments",
                          files={"file": ("note.md", ("本文" * 60).encode(), "text/markdown")}, headers=CSRF_HEADERS)
    assert r.status_code == 503 and "埋め込みモデル" in r.json()["detail"]


def _seed_conversation(admin_client):
    """user → assistant（OpenCode・画像つき）→ user → assistant の会話を DB に直接作る。"""
    import json as _json
    from datetime import timedelta

    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.models import ChatMessage, utcnow

    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    image_id = admin_client.post(
        f"/api/v1/chat/conversations/{conv_id}/attachments",
        files={"file": ("a.png", b"\x89PNG\r\n\x1a\nx", "image/png")}, headers=CSRF_HEADERS,
    ).json()["id"]
    base = utcnow()
    rows = [
        ("u1", "user", "最初の質問", {"attachments": [image_id]}),
        ("a1", "assistant", "最初の回答", {"mode": "code", "opencode_session": "ses_x", "server_key": "abc"}),
        ("u2", "user", "次の質問", {}),
        ("a2", "assistant", "次の回答", {}),
    ]
    ids = {}
    with SessionLocal() as db:
        for i, (key, role, content, meta) in enumerate(rows):
            mid = cp._new_id()
            ids[key] = mid
            db.add(ChatMessage(id=mid, conversation_id=conv_id, role=role, content=content, status="completed",
                               meta_json=_json.dumps(meta), created_at=base + timedelta(seconds=i)))
        db.commit()
    return conv_id, ids, image_id


def test_fork_copies_up_to_the_message_and_keeps_the_original(admin_client):
    import app.workflows.chat_persist as cp

    conv_id, ids, image_id = _seed_conversation(admin_client)
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": ids["a1"]}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    fork_id = r.json()["id"]
    msgs = admin_client.get(f"/api/v1/chat/conversations/{fork_id}/messages").json()["messages"]
    assert [m["content"] for m in msgs] == ["最初の質問", "最初の回答"]
    assert "opencode_session" not in msgs[1]["meta"] and msgs[1]["meta"]["mode"] == "code"   # 別のセッションにする
    assert msgs[0]["meta"]["attachments"] == [image_id]
    assert (cp._attachment_root(fork_id) / image_id).is_file()                                # 画像も写す
    original = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
    assert len(original) == 4                                                                   # 元は残る

    # 編集して送り直す: その発言の手前まで
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork",
                          json={"message_id": ids["u2"], "include": False}, headers=CSRF_HEADERS)
    edit_msgs = admin_client.get(f"/api/v1/chat/conversations/{r.json()['id']}/messages").json()["messages"]
    assert [m["content"] for m in edit_msgs] == ["最初の質問", "最初の回答"]

    assert admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": "nope"},
                             headers=CSRF_HEADERS).status_code == 404
    assert admin_client.post("/api/v1/chat/conversations/nope/fork", json={"message_id": ids["u1"]},
                             headers=CSRF_HEADERS).status_code == 404


def test_delete_message_removes_its_reply_and_refuses_while_generating(admin_client, monkeypatch):
    from types import SimpleNamespace

    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.models import ChatMessage

    monkeypatch.setattr(cp.jobs, "get", lambda job_id: SimpleNamespace(status="running") if job_id == "live" else None)

    conv_id, ids, _ = _seed_conversation(admin_client)
    r = admin_client.delete(f"/api/v1/chat/conversations/{conv_id}/messages/{ids['u1']}", headers=CSRF_HEADERS)
    assert r.status_code == 204
    left = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
    assert [m["content"] for m in left] == ["次の質問", "次の回答"]                               # 回答も消える

    with SessionLocal() as db:
        m = db.get(ChatMessage, ids["a2"])
        m.status, m.job_id = "generating", "live"
        db.commit()
    assert admin_client.delete(f"/api/v1/chat/conversations/{conv_id}/messages/{ids['u2']}",
                               headers=CSRF_HEADERS).status_code == 409
    assert admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": ids["a2"]},
                             headers=CSRF_HEADERS).status_code == 409
    # 回答だけを消す
    with SessionLocal() as db:
        db.get(ChatMessage, ids["a2"]).status = "completed"
        db.commit()
    assert admin_client.delete(f"/api/v1/chat/conversations/{conv_id}/messages/{ids['a2']}",
                               headers=CSRF_HEADERS).status_code == 204
    left = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
    assert [m["content"] for m in left] == ["次の質問"]


def test_fork_remaps_compaction_carries_edit_images_and_copies_documents(admin_client):
    import json as _json

    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import rag

    conv_id, ids, image_id = _seed_conversation(admin_client)
    with SessionLocal() as db:
        a2 = db.get(ChatMessage, ids["a2"])
        a2.meta_json = _json.dumps({"compaction": {"summary": "要約", "covers_until": ids["a1"]},
                                    "permissions": [{"id": "p1", "status": "pending"}]})
        db.commit()
    rag.set_config(cp.conversation_collection(conv_id), {})
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": ids["a2"]}, headers=CSRF_HEADERS)
    body = r.json()
    assert body["documents_copied"] is True and rag.collection_exists(cp.conversation_collection(body["id"]))
    assert body["opencode_context_reset"] is True
    msgs = admin_client.get(f"/api/v1/chat/conversations/{body['id']}/messages").json()["messages"]
    assert msgs[3]["meta"]["compaction"]["covers_until"] == msgs[1]["id"]          # 分岐先の ID に付け替え
    assert msgs[3]["meta"]["permissions"][0]["status"] == "expired"

    # 編集して送り直す: 書き直す発言の画像を分岐先へ写して返す
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork",
                          json={"message_id": ids["u1"], "include": False}, headers=CSRF_HEADERS)
    assert r.json()["attachments"] == [image_id]
    assert (cp._attachment_root(r.json()["id"]) / image_id).is_file()


def test_stale_generating_message_can_be_deleted(admin_client):
    """再起動でジョブが消え「generating」のまま残った発言も消せる・分岐できる。"""
    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.models import ChatMessage

    conv_id, ids, image_id = _seed_conversation(admin_client)
    with SessionLocal() as db:
        m = db.get(ChatMessage, ids["a1"])
        m.status, m.job_id = "generating", "gone-job"
        db.commit()
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": ids["a1"]}, headers=CSRF_HEADERS)
    assert r.status_code == 201
    forked = admin_client.get(f"/api/v1/chat/conversations/{r.json()['id']}/messages").json()["messages"]
    assert forked[1]["status"] == "interrupted"
    assert admin_client.delete(f"/api/v1/chat/conversations/{conv_id}/messages/{ids['u1']}",
                               headers=CSRF_HEADERS).status_code == 204
    assert not (cp._attachment_root(conv_id) / image_id).exists()                     # 画像も消える


def test_archive_hides_from_list_and_restores(admin_client):
    """会話のアーカイブ（2026-11-17 の依頼: 履歴を左右のスワイプでアーカイブか削除）。消さずに一覧から外し、戻せる。"""
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    r = admin_client.patch(f"/api/v1/chat/conversations/{conv_id}", json={"archived": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["archived"] is True
    assert conv_id not in [c["id"] for c in admin_client.get("/api/v1/chat/conversations").json()]
    archived = admin_client.get("/api/v1/chat/conversations?archived=true").json()
    assert [c["id"] for c in archived] == [conv_id] and archived[0]["archived"] is True
    assert admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").status_code == 200   # 中身は残る
    admin_client.patch(f"/api/v1/chat/conversations/{conv_id}", json={"archived": False}, headers=CSRF_HEADERS)
    assert conv_id in [c["id"] for c in admin_client.get("/api/v1/chat/conversations").json()]
    assert admin_client.patch(f"/api/v1/chat/conversations/{conv_id}", json={}, headers=CSRF_HEADERS).status_code == 422


def test_japanese_questions_get_a_final_language_instruction():
    """日本語の質問には、生成の直前に「日本語で」を足す（2026-11-17: DS-XS が検索資料に引かれて中国語で答えた）。"""
    from app.workflows.chat_persist import language_guard

    history = [{"role": "system", "content": "資料: 特朗普政府…"}, {"role": "user", "content": "トランプ大統領の近況を調査して"}]
    guarded = language_guard(history, "トランプ大統領の近況を調査して")
    assert guarded[0] == history[0] and len(guarded) == 2              # 途中に system を足さない（テンプレートが嫌う）
    assert guarded[-1]["role"] == "user" and guarded[-1]["content"].startswith("トランプ大統領の近況を調査して")
    assert "日本語" in guarded[-1]["content"] and history[-1]["content"] == "トランプ大統領の近況を調査して"  # 元は変えない
    assert language_guard(history, "What is new with Trump?") == history     # かなの無い質問には足さない


def test_voice_conversation_gets_spoken_rules_and_the_chosen_style(admin_client):
    """会話モードの発言には、話し言葉の決まり（絵文字・箇条書きなし、短く、相手の言語で）と選んだ回答傾向を最後に足す。
    文字の会話には足さない。会話モードは思考を切って待たせない（2026-11-19 利用者「会話モードに即した回答に。回答傾向を選べるように」）。"""
    from app.workflows.chat_persist import SendBody
    from app.workflows.voice_style import STYLES, voice_guard

    history = [{"role": "system", "content": "s"}, {"role": "user", "content": "明日の天気は？"}]
    assert voice_guard(history, "") == history
    spoken = voice_guard(history, "teacher")[-1]["content"]
    assert spoken.startswith("明日の天気は？") and "絵文字" in spoken and "箇条書き" in spoken and "英語で話されたら英語で" in spoken
    assert STYLES["teacher"][1] in spoken and history[-1]["content"] == "明日の天気は？"
    assert STYLES["friendly"][1] in voice_guard(history, "unknown")[-1]["content"]   # 知らない傾向は既定
    image = [{"role": "user", "content": [{"type": "text", "text": "これは何？"}, {"type": "image_url", "image_url": {"url": "x"}}]}]
    assert "絵文字" in voice_guard(image, "polite")[-1]["content"][0]["text"]
    assert SendBody(content="x", voice_style="friendly").voice_style == "friendly"


@linux_only("Mac では選べない音声のエンジン（Whisper・Supertonic・Irodori の GPU 版）を使う")
def test_voice_conversation_speaks_as_the_chosen_voice_gender(admin_client, monkeypatch, tmp_path):
    """会話モードの話し方を、Models の TTS で選んだ声の性別に合わせる（F1〜F5 は女性、M1〜M5 は男性）。
    根拠: 2026-11-20 利用者「女性の声なのに男っぽい話し方をすることがあった。選んだ性別を会話の傾向に効かせて」。"""
    from app.speech import settings
    from app.workflows import voice_style

    history = [{"role": "user", "content": "こんにちは"}]
    monkeypatch.setattr(settings, "data_dir", lambda: tmp_path)
    # 旧設定は音声を変えず、Irodori で Supertonic の性別を引き継がない。
    (tmp_path / "speech-engines.json").write_text('{"tts":"irodori-mf","tts_voice":"F3"}')
    path = "/api/v1/speech/engines"

    def check(gender):
        content = voice_style.voice_guard(history, "friendly")[-1]["content"]
        for name, rule in voice_style.GENDER_RULES.items():
            assert (rule in content) == (name == gender)
        assert voice_style.voice_guard(history, "") == history  # 文字の会話は変えない

    def save_and_check(gender, **change):
        response = admin_client.put(path, json=change, headers=CSRF_HEADERS)
        assert response.status_code == 200, response.text
        assert response.json()["selected"] == admin_client.get(path).json()["selected"]
        check(gender)

    check(None)
    save_and_check("male", irodori_gender="male")
    save_and_check(None, tts="irodori-cpu")
    save_and_check("female", irodori_cpu_gender="female")
    save_and_check("female", tts="supertonic-3")
    save_and_check("male", tts_voice="M2")
    save_and_check("male", tts="irodori-mf")
    save_and_check(None, irodori_gender="unspecified")
    save_and_check("female", tts="irodori-cpu")
    for key in ("irodori_gender", "irodori_cpu_gender"):
        assert admin_client.put(path, json={key: "M1"}, headers=CSRF_HEADERS).status_code == 422
        check("female")
    monkeypatch.setattr(settings, "load", lambda: (_ for _ in ()).throw(OSError("x")))
    assert "話し手は" not in voice_style.voice_guard(history, "friendly")[-1]["content"]   # 読めなければ足さない


def test_fork_to_a_vault_locks_only_the_new_conversation(admin_client):
    """「金庫の会話」: 分岐先だけをロック（秘密の印）にして、元の会話はロックしない。守るデータを全範囲で調べても、
    元の会話はクラウドのモデルで続けられる（2026-11-29 利用者「不用意に会話のロックを防ぐ仕組みを」）。監査に vault を残す。"""
    from app.database import SessionLocal
    from app.models import AuditLog

    conv_id, ids, _image = _seed_conversation(admin_client)
    r = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/fork", json={"message_id": ids["a1"], "confidential": True},
                          headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    vault = r.json()
    assert vault["confidential"] is True and vault["title"].startswith("🔒")
    data = admin_client.get("/api/v1/chat/conversations").json()
    listing = {c["id"]: c for c in (data if isinstance(data, list) else data.get("conversations", []))}
    assert listing[conv_id]["confidential"] is False                       # 元はロックしない
    with SessionLocal() as db:
        rows = [r for r in db.query(AuditLog).filter(AuditLog.action == "chat.conversation.fork").all()
                if r.resource_id == vault["id"]]
        assert rows and '"vault": true' in rows[-1].metadata_json


def test_assistant_output_image_lifecycle(admin_client):
    """出力は正しい完了済み返答からだけ読め、分岐で保持され、発言削除で消える。"""
    import json
    from io import BytesIO

    import pytest
    from PIL import Image

    from fastapi.testclient import TestClient

    from app.bootstrap import create_admin
    from app.database import SessionLocal
    from app.main import app
    from app.models import ChatMessage, Conversation
    from app.workflows import assistant_image_sources, assistant_images

    root = "/api/v1/chat/conversations"
    conv = admin_client.post(root, headers=CSRF_HEADERS).json()["id"]
    other = admin_client.post(root, headers=CSRF_HEADERS).json()["id"]
    message_id = "7f1234567890abcd"
    image = BytesIO()
    Image.new("RGBA", (2, 3), "#123456").save(image, format="PNG")
    with pytest.raises(OSError):
        assistant_images.save(conv, message_id, "web", b"<svg></svg>")
    refs = [assistant_images.save(conv, message_id, source, image.getvalue())
            for source in ("web", "capture", "mediaforge")]
    assert len({ref["id"] for ref in refs}) == 1
    ref = refs[0]
    path = f"/messages/{message_id}/images/{ref['id']}"
    assert admin_client.get(f"{root}/{conv}{path}").status_code == 404
    with SessionLocal() as db:
        db.add(ChatMessage(id=message_id, conversation_id=conv, role="assistant", content="画像",
                           status="generating", meta_json=json.dumps({"output_images": [ref]})))
        db.commit()
    assert admin_client.get(f"{root}/{conv}{path}").status_code == 404
    with SessionLocal() as db:
        db.get(ChatMessage, message_id).status = "completed"
        db.commit()
    result = admin_client.get(f"{root}/{conv}{path}")
    assert result.status_code == 200 and result.headers["content-type"] == "image/png"
    assert result.headers["cache-control"] == "private, no-store"
    ws_path = f"/api/v1/chat/messages/{message_id}/stream"
    with admin_client.websocket_connect(ws_path) as websocket:
        assert websocket.receive_json()["type"] == "snapshot"
        done = websocket.receive_json()
        assert done["type"] == "done" and done["output_images"] == [ref]
        assert done["reply_completed"] is True
    with SessionLocal() as db:
        db.get(ChatMessage, message_id).status = "failed"
        db.commit()
    with admin_client.websocket_connect(ws_path) as websocket:
        websocket.receive_json()
        done = websocket.receive_json()
        assert done["type"] == "done" and done["output_images"] == []
        assert done["reply_completed"] is False
    with SessionLocal() as db:
        db.get(ChatMessage, message_id).status = "completed"
        db.commit()

    with SessionLocal() as db:
        create_admin(db, "foreign_image_user", "separate-test-password")
    foreign = TestClient(app)
    try:
        assert foreign.post("/api/v1/auth/login", headers=CSRF_HEADERS, json={
            "username": "foreign_image_user", "password": "separate-test-password",
        }).status_code == 200
        assert foreign.get(f"{root}/{conv}{path}").status_code == 404
    finally:
        foreign.close()

    assert admin_client.get(f"{root}/{other}{path}").status_code == 404
    with SessionLocal() as db:
        row = db.get(Conversation, conv)
        owner = row.owner_user_id
        row.owner_user_id = None
        db.commit()
    assert admin_client.get(f"{root}/{conv}{path}").status_code == 404
    with SessionLocal() as db:
        db.get(Conversation, conv).owner_user_id = owner
        db.commit()
    capture = assistant_images.save(conv, message_id, "capture", image.getvalue())
    current = "8f1234567890abcd"
    with SessionLocal() as db:
        prior = db.get(ChatMessage, message_id)
        prior.meta_json = json.dumps({"output_images": [ref, capture]})
        db.add(ChatMessage(id=current, conversation_id=conv, role="assistant", content="", status="generating"))
        db.commit()
    repeated = []
    assert not assistant_image_sources.retain_prior_capture(conv, current, owner, "普通の会話", repeated)
    assert not assistant_image_sources.retain_prior_capture(other, current, owner, "前のスクショを見せて", repeated)
    assert not assistant_image_sources.retain_prior_capture(conv, current, owner + 123, "前のスクショを見せて", repeated)
    assert assistant_image_sources.retain_prior_capture(conv, current, owner, "前のスクショを見せて", repeated)
    assert repeated == [capture]

    fork = admin_client.post(f"{root}/{conv}/fork", headers=CSRF_HEADERS, json={"message_id": message_id})
    assert fork.status_code == 201
    new_conv = fork.json()["id"]
    cloned = admin_client.get(f"{root}/{new_conv}/messages").json()["messages"][0]
    clone_path = f"{root}/{new_conv}/messages/{cloned['id']}/images/{ref['id']}"
    assert admin_client.delete(f"{root}/{conv}/messages/{message_id}", headers=CSRF_HEADERS).status_code == 204
    assert admin_client.get(f"{root}/{conv}{path}").status_code == 404
    assert not assistant_images._folder(conv, message_id).exists()
    assert admin_client.get(clone_path).content == result.content
    assert admin_client.delete(f"{root}/{new_conv}", headers=CSRF_HEADERS).status_code == 204
    assert not assistant_images._folder(new_conv, cloned["id"]).exists()
    assert admin_client.get(clone_path).status_code == 404


def test_diagram_readiness_comes_from_owned_reply_not_job(admin_client, monkeypatch):
    import json
    from types import SimpleNamespace
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    fake_job = SimpleNamespace(status="succeeded", error="", event_offset=0, event_sequence=0,
                               events_since=lambda _: ([], 0, False))
    monkeypatch.setattr(chat_persist.jobs, "get", lambda _: fake_job)

    async def wait_events(*_, **__):
        return 0

    monkeypatch.setattr(chat_persist.jobs, "wait_events", wait_events)
    for i, (reply_state, expected) in enumerate([
        ("completed", True), ("canceled", False), ("unknown-state", False),
        ("generating", False), ("switched-job", False), (None, False),
    ]):
        monkeypatch.setattr(chat_persist.jobs, "wait_events", wait_events)
        source = {"reference_id": "D1", "title": "isolated fixture"}
        message_id = f"{0x248FE7A00000000 + i:016x}"
        with SessionLocal() as db:
            db.add(ChatMessage(id=message_id, conversation_id=conv, role="assistant",
                               content="iz", status="completed" if reply_state in (None, "switched-job") else reply_state,
                               job_id="diagram-job", meta_json=json.dumps({"knowledge_sources": [source]})))
            db.commit()
        if reply_state == "switched-job":
            async def switch_job(*_, **__):
                with SessionLocal() as db:
                    db.get(ChatMessage, message_id).job_id = "replacement-job"
                    db.commit()
                return 0
            monkeypatch.setattr(chat_persist.jobs, "wait_events", switch_job)
        if reply_state is None:
            async def remove_reply(*_, **__):
                with SessionLocal() as db:
                    db.delete(db.get(ChatMessage, message_id))
                    db.commit()
                return 0

            monkeypatch.setattr(chat_persist.jobs, "wait_events", remove_reply)

        with admin_client.websocket_connect(f"/api/v1/chat/messages/{message_id}/stream") as ws:
            assert ws.receive_json()["type"] == "snapshot"
            event = ws.receive_json()
            if reply_state is not None:
                assert event["type"] == "snapshot"
                event = ws.receive_json()
            assert event["type"] == "done"
            assert event["status"] == "succeeded"  # legacy UI state remains unchanged
            assert event["reply_completed"] is expected
            assert event["knowledge_sources"] == ([source] if expected else [])


@pytest.mark.parametrize("mode, job_state", [("web", "gone"), ("web", "live"), ("web", "truncated"), ("code", "gone"), ("web", "replaced")])
def test_reconnected_stream_restores_records_sent_only_once(admin_client, monkeypatch, mode, job_state):
    """目的: 切れている間に 1 度だけ流れた引用元（OpenCode は道具・許可・予定も）が、つなぎ直した画面へ届く。
    根拠: 2026-12-26 の不具合（iPhone が眠り、つなぎ直した後の本文に [R1] だけが残った）。
    対象: file:backend/app/workflows/chat_persist.py
    評価: 終わった後・生成中・記録が追い越された後のどれでも snapshot に載る。別の回へ差し替わった発言の分は最後の snapshot に載せない。"""
    import json
    import secrets
    from types import SimpleNamespace

    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    message_id = secrets.token_hex(8)
    sources = [{"reference_id": "R1", "title": "架空の資料", "url": "https://example.invalid/a"}]
    code = {"tools": [{"id": "t1", "name": "bash", "status": "completed"}],
            "permissions": [{"id": "p1", "status": "pending"}], "todos": [{"content": "架空の作業", "status": "pending"}]}
    with SessionLocal() as db:
        db.add(ChatMessage(id=message_id, conversation_id=conv, role="assistant", content="晴れです。[R1]", job_id="resume-job",
                           status="completed", meta_json=json.dumps({"mode": mode, "sources": sources, **code})))
        db.commit()

    reads = iter([([], 5, True), ([], 5, False)] if job_state == "truncated" else [([], 5, False)])
    job = SimpleNamespace(status="succeeded", error="", event_offset=0, event_sequence=5, events_since=lambda _: next(reads))

    async def wait_events(*_, **__):
        if job_state == "replaced":
            with SessionLocal() as db:
                db.get(ChatMessage, message_id).job_id = "other-job"
                db.commit()

    monkeypatch.setattr(chat_persist.jobs, "get", lambda _: None if job_state == "gone" else job)
    monkeypatch.setattr(chat_persist.jobs, "wait_events", wait_events)
    packets = []
    with admin_client.websocket_connect(f"/api/v1/chat/messages/{message_id}/stream") as ws:
        while not packets or packets[-1]["type"] != "done":
            packets.append(ws.receive_json())
    snapshots = packets[:-1]
    assert len(snapshots) == {"gone": 1, "live": 2, "truncated": 3, "replaced": 2}[job_state]
    assert {p["type"] for p in snapshots} == {"snapshot"}
    kept = snapshots[:-1] if job_state == "replaced" else snapshots
    for packet in kept:
        assert packet["content"] == "晴れです。[R1]" and packet["sources"] == sources
        # 通常の回答の道具の記録は、画面が開くときと同じ読み口でだけ出す
        assert {key: packet[key] for key in code if key in packet} == (code if mode == "code" else {})
    if job_state == "replaced":
        assert not {"sources", "research_progress", *code} & set(snapshots[-1])


@pytest.mark.parametrize("route", ["local", "cloud", "denied", "failed", "stopped"])
def test_real_chat_search_numbers_only_completed_authorized_knowledge(admin_client, monkeypatch, route):
    """Send, search real synthetic book index twice, then check owner WS and persisted reply."""
    import json
    from fastapi.testclient import TestClient
    from app.bootstrap import create_admin
    from app.database import SessionLocal
    from app.knowledge import context, store
    from app.main import app
    from app.models import ChatMessage
    from app.models_mgmt.runtime_provider import RuntimeChunk
    from app.security import chat_local
    from app.workflows import chat_persist as cp

    public_set = f"citation-test-public-{route}"
    book_set = f"citation-test-books-{route}"
    query = f"BuckAlphacanary{route}"
    store.create_collection(public_set, shard="general", kind="general", sensitivity="public")
    store.add_document(public_set, [store.NewChunk(f"{query} Chapter one public evidence")],
                       title="Synthetic Buck Alpha Rectifiers", sensitivity="public")
    store.create_collection(book_set, shard="general", kind="book")
    title = f"Synthetic Photon Resonator Guide {route}"
    store.add_document(book_set, [store.NewChunk("DO_NOT_READ_A_FULL_BOOK")], title=title,
        ai_use="local_only", sensitivity="confidential", meta={"book": {"title": title, "toc": [
            {"title": "Chapter two protected evidence", "page": 8}]}})

    async def reject_embedding(*_):
        return None, ""      # 合成の模型。実際の外部の埋め込みは使わない（R1: ローカルの呼び手も意味検索を使えるが、この試験は全文だけで確かめる）

    async def context_limit(*_):
        return 32768

    requests = []
    during = []
    class Provider:
        tools_verified = True
        async def stream_chat(self, req, request_id=None):
            calls = [m for m in req.messages if m["role"] == "tool"]
            requests.append((req.local_only, calls))
            n = len(calls)
            if n:
                with SessionLocal() as db:
                    row = db.query(ChatMessage).filter_by(conversation_id=conv, role="assistant").one()
                    during.append("knowledge_sources" in json.loads(row.meta_json))

            if n < 2:
                target = [query, f"『{title}』の目次"][n]
                yield RuntimeChunk("tool_call", tool_calls=[{"id": f"fixture-{n}", "name": "search_knowledge",
                    "arguments": f'{{"query":"{target}"}}'}])
            else:
                if route == "failed":
                    raise RuntimeError("synthetic transport returned failure after both results")
                if route == "stopped":
                    raise asyncio.CancelledError()
                yield RuntimeChunk("content", content="章構成です。[D1] [D2] [D99]")
        async def cancel(self, request_id):
            return False

    monkeypatch.setattr(context, "query_vector", reject_embedding)
    monkeypatch.setattr(cp, "_context_max", context_limit)
    monkeypatch.setattr(chat_local, "registered", lambda *_: route != "cloud")
    monkeypatch.setattr(chat_local, "serving", lambda *_: route != "denied")
    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda *_: Provider())
    api = "/api/v1/chat/conversations"
    conv = admin_client.post(api, headers=CSRF_HEADERS).json()["id"]
    sent = admin_client.post(f"{api}/{conv}/send", headers=CSRF_HEADERS,
        json={"content":"合成図書の目次を確認", "mode":"chat", "thinking":"off",
              "base_url":"http://127.0.0.1:9/v1","model":"citation-fixture"})
    assert sent.status_code == 201, sent.text
    msg = sent.json()["assistant_message_id"]
    endpoint = f"/api/v1/chat/messages/{msg}/stream"
    with admin_client.websocket_connect(endpoint) as ws:
        events = []
        while True:
            event = ws.receive_json()
            events.append(event)
            if event["type"] == "done":
                break
    assert during and not any(during)
    if route in {"denied", "failed", "stopped"}:
        assert event["status"] == ("interrupted" if route == "stopped" else "failed")
        assert event["reply_completed"] is False
        assert event["knowledge_sources"] == []
        restored = admin_client.get(f"{api}/{conv}/messages").json()["messages"][-1]
        assert "knowledge_sources" not in restored["meta"]
        with SessionLocal() as db:
            assert "knowledge_sources" not in json.loads(db.get(ChatMessage, msg).meta_json)
        received_protected = any("Chapter two protected evidence" in c["content"] for _, calls in requests for c in calls)
        assert received_protected is (route != "denied")
        return
    if route == "cloud":
        assert event["status"] == "succeeded"
        assert [s["reference_id"] for s in event["knowledge_sources"]] == ["D1"]
        assert all(not auth and all("Chapter two protected evidence" not in c["content"] for c in calls)
                   for auth, calls in requests)
        assert not admin_client.get(f"{api}/{conv}/messages").json()["conversation"]["confidential"]
        return
    assert event["reply_completed"] is True and event["status"] == "succeeded", (event, requests)
    assert [s["reference_id"] for s in event["knowledge_sources"]] == ["D1", "D2"]
    assert not [ev for ev in events if ev["type"] == "sources"]
    assert [auth for auth, _ in requests] == [False, False, True], requests
    assert "[D1] Synthetic Buck Alpha Rectifiers" in requests[-1][1][0]["content"]
    assert f"[D2] {title}" in requests[-1][1][1]["content"]
    assert all("DO_NOT_READ_A_FULL_BOOK" not in c["content"] for c in requests[-1][1])
    history = admin_client.get(f"{api}/{conv}/messages").json()
    assert history["conversation"]["confidential"]
    reply = next(m for m in history["messages"] if m["id"] == msg)
    assert reply["status"] == "completed" and reply["meta"]["knowledge_sources"] == event["knowledge_sources"]
    assert not reply["meta"].get("sources")
    first, second = reply["meta"]["knowledge_sources"]
    assert "Chapter one public evidence" in first["excerpt"] and not first["protected_doc"]
    assert "Chapter two protected evidence" in second["excerpt"] and second["protected_doc"]
    assert not any("doc_ref" in d or d["url"] for d in (first, second))
    assert all("_reply_excerpts" not in rec for rec in reply["meta"]["tools"])
    with SessionLocal() as db:
        create_admin(db, "citation-second", "synthetic-cite-pass-123")
    with TestClient(app) as other:
        assert other.post("/api/v1/auth/login", headers=CSRF_HEADERS,
            json={"username":"citation-second","password":"synthetic-cite-pass-123"}).status_code == 200
        assert other.get(f"{api}/{conv}/messages").status_code == 404
        with other.websocket_connect(endpoint) as ws:
            assert ws.receive_json()["type"] == "error"
    monkeypatch.setattr(cp.jobs, "get", lambda _: None)
    with admin_client.websocket_connect(endpoint) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        assert ws.receive_json()["knowledge_sources"] == reply["meta"]["knowledge_sources"]


@pytest.mark.parametrize("used, prompt, generated, limit", [
    (54000, 54000, 80000, 66000),  # long tool run: cumulative output is not context
    (64000, 63000, 1000, 66000),  # real near-limit usage keeps its numerator
    (None, 2300, 400, 66000),     # ordinary chat uses prompt + generated
])
def test_context_usage_survives_live_websocket_events(admin_client, monkeypatch, used, prompt, generated, limit):
    from types import SimpleNamespace
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.workflows import chat_persist

    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    message_id = f"d11800abc456{generated:04x}"
    with SessionLocal() as db:
        db.add(ChatMessage(id=message_id, conversation_id=conv, role="assistant",
                           content="", status="generating", job_id="context-meter-job"))
        db.commit()

    stats = dict(phase="thinking", detail="", tok_per_sec=26.8,
                 gen_tokens=generated, prompt_tokens=prompt, context_max=limit, used_tokens=used)
    job = SimpleNamespace(status="succeeded", error="", event_offset=0, event_sequence=1,
                          events_since=lambda _: ([dict(message="stats", **stats)], 1, False))
    monkeypatch.setattr(chat_persist.jobs, "get", lambda _: job)

    async def wait_events(*_, **__):
        return 1

    monkeypatch.setattr(chat_persist.jobs, "wait_events", wait_events)
    monkeypatch.setitem(chat_persist._latest_stats, message_id, dict(type="stats", **stats))
    with admin_client.websocket_connect(f"/api/v1/chat/messages/{message_id}/stream") as ws:
        # The snapshot used after reopening must not be correct only until the next live event.
        assert ws.receive_json() == dict(type="stats", **stats)
        assert ws.receive_json() == dict(type="stats", **stats)

    with SessionLocal() as db:
        db.delete(db.get(ChatMessage, message_id))
        db.commit()


def test_deep_progress_available_in_message_snapshot_without_socket(admin_client, monkeypatch):
    from app.workflows import chat_router
    import threading

    release = threading.Event()
    expected = {"stage": "collection", "unit": "search_calls", "completed": 2, "total": 8}

    async def fake_report(_body, progress=None):
        progress("search", "資料を調査中", 1, {"research_progress": expected, "query": "synthetic-raw-detail"})
        await asyncio.to_thread(release.wait, 3)
        return {"sources": [], "report": "架空の調査結果"}

    monkeypatch.setattr(chat_router, "_deep_search", fake_report)
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    sent = admin_client.post(f"/api/v1/chat/conversations/{conv_id}/send", headers=CSRF_HEADERS,
                             json={"content": "架空の話題", "mode": "deep", "model": "test", "base_url": "http://127.0.0.1:8123/v1"})
    assert sent.status_code == 201, sent.text
    try:
        for _ in range(30):
            rows = admin_client.get(f"/api/v1/chat/conversations/{conv_id}/messages").json()["messages"]
            row = next(r for r in rows if r["id"] == sent.json()["assistant_message_id"])
            events = (row.get("meta") or {}).get("progress", [])
            if events:
                break
            time.sleep(.03)
        assert row["status"] == "generating", row
        assert events[-1]["details"]["research_progress"] == {**expected, "revision": 1}
        with admin_client.websocket_connect(f"/api/v1/chat/messages/{row['id']}/stream") as ws:
            packet = ws.receive_json()
            assert packet["type"] == "snapshot"
            assert "synthetic-raw-detail" not in str(packet)
            assert packet["research_progress"] == [{
                "phase": "collection", "label": "", "iteration": 0,
                "details": {"research_progress": {**expected, "revision": 1}},
            }]
            release.set()
    finally:
        release.set()


def test_a_reply_cut_by_a_game_on_another_machine_is_made_again_once(client, monkeypatch):
    """目的: 返事を作っていた別の機械が途中で止まったとき（ゲームが始まった・切れた）、会話を失敗で終わらせず、その 1 回分だけを作り直す。
      途中まで出した文は残さず（2 つの返事が混ざらない）、作り直しは 1 回だけ。
    評価: 1 回目に途中まで流してから node_aborted で落ちる偽の LLM。保存された返事・画面へ流れた出来事（rewind）・LLM を呼んだ回数を見る。
      2 回とも落ちるなら、失敗で終わる（何度も回さない）。
    対象: feature:ai-chat, file:backend/app/workflows/chat_persist.py（_run_chat_job の handed_over・stream_message の rewind）。
    根拠: 2026-12-28 利用者「ゲーム開始されたらすぐに明け渡して、できてない仕事に関しては他の PC が受け継ぐ」。
      それまでは、送り始めた後の中断は「中断」で終わり、だれも続きを始めなかった（docs/design-power-and-handover.md 4.2）。"""
    import asyncio

    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, Conversation
    from app.models_mgmt.runtime_provider import RuntimeChunk, RuntimeProviderError
    from app.workflows import rag

    calls = {"n": 0, "always": False}

    class Provider:
        tools_verified = False

        async def stream_chat(self, request, request_id=None):
            calls["n"] += 1
            if calls["n"] == 1 or calls["always"]:
                yield RuntimeChunk("thinking", content="考え中")
                yield RuntimeChunk("content", content="途中まで")
                raise RuntimeProviderError("中断・ゲーム中", upstream={"code": "node_aborted", "message": "中断・ゲーム中"})
            yield RuntimeChunk("content", content="作り直した答え")

        async def cancel(self, request_id):
            return False

    async def fake_ctx(base_url, model):
        return 32768

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: Provider())
    monkeypatch.setattr(cp, "_context_max", fake_ctx)
    monkeypatch.setattr(rag, "collection_exists", lambda name: False)

    def run(conv, msg):
        with SessionLocal() as db:
            db.add(Conversation(id=conv, owner_user_id=None))
            db.flush()
            db.add(ChatMessage(id=msg, conversation_id=conv, role="assistant", status="generating"))
            db.commit()

        async def scenario():
            job = jobs.create("chat.completion", "t", lambda j: cp._run_chat_job(
                j, msg, conv, [{"role": "user", "content": "こんにちは"}],
                {"base_url": "http://127.0.0.1:9/v1", "model": "m", "thinking": "off", "max_output_tokens": 128, "owner_user_id": 4344, "mode": "chat"}))
            for _ in range(300):
                await asyncio.sleep(0.02)
                if job.status not in ("queued", "running"):
                    break
            return job

        job = asyncio.run(scenario())
        with SessionLocal() as db:
            return job, db.get(ChatMessage, msg)

    job, saved = run("ho-cv-1", "ho-am-1")
    assert job.status == "succeeded", job.error
    assert calls["n"] == 2 and saved.content == "作り直した答え" and "途中まで" not in (saved.content or "")
    rewinds = [ev for ev in job.events if ev.get("message") == "rewind"]
    assert len(rewinds) == 1 and rewinds[0]["content"] == "" and rewinds[0]["thinking"] == ""
    assert [ev["detail"] for ev in job.events if ev.get("phase") == "retry"] == ["中断・ゲーム中。同じ質問に、もう一度答えています"]      # 黙って作り直さない
    calls.update(n=0, always=True)
    job, saved = run("ho-cv-2", "ho-am-2")
    assert job.status == "failed" and calls["n"] == 2


def test_sent_document_names_survive_reload_in_selection_order(admin_client, monkeypatch):
    """画像と混在した PDF・同名テキストを履歴に残し、未選択と別会話の名前を含めない。"""
    from app.workflows import chat_persist as cp, pdf_import

    async def register(*args, **kwargs):
        return {}

    async def fake_job(job, assistant_id, conv_id, history, params):
        return {"assistant_message_id": assistant_id}

    monkeypatch.setattr(cp, "register_chat_document", register)
    monkeypatch.setattr(cp, "_run_chat_job", fake_job)
    api = "/api/v1/chat/conversations"
    conv, other = [admin_client.post(api, headers=CSRF_HEADERS).json()["id"] for _ in range(2)]

    def upload(name, data, mime="text/plain"):
        result = admin_client.post(f"{api}/{conv}/attachments", headers=CSRF_HEADERS,
                                   files={"file": (name, data, mime)})
        assert result.is_success, result.text
        return result.json()["id"]

    a = upload("一覧.txt", b"first")
    b = upload("一覧.txt", b"second")
    upload("対象外.txt", b"not selected")
    image = upload("写真.png", b"\x89PNG\r\n\x1a\nfake", "image/png")
    pdf = pdf_import.save(cp._documents_dir(conv), "仕様.pdf", b"pdf", "abc", 1)
    foreign = pdf_import.save(cp._documents_dir(other), "別の会話.pdf", b"other", "xyz", 1)
    sent = admin_client.post(f"{api}/{conv}/send", headers=CSRF_HEADERS, json={
        "content": "確認", "model": "test", "base_url": "http://127.0.0.1:8123/v1",
        "attachments": [a, image, pdf, b, foreign, "../invalid", pdf],
    })
    assert sent.status_code == 201, sent.text
    messages = admin_client.get(f"{api}/{conv}/messages").json()["messages"]
    meta = next(m for m in messages if m["role"] == "user")["meta"]
    assert meta["documents"] == ["一覧.txt", "仕様.pdf", "一覧.txt"]
    assert meta["attachments"] == [image]


def test_a_reply_cut_by_memory_pressure_on_this_machine_is_made_again_once(client, monkeypatch):
    """目的: この機械がメモリ不足（危険の段）で使用中のモデルを降ろしたとき、切れた会話を、ゲームで止まったときと同じ道で 1 回だけ作り直す。
      圧迫と関係のない失敗は、作り直さない（今までどおり失敗で終わる）。
    評価: 1 回目に途中まで流して落ちる偽の LLM。圧迫で切った直後（pressure.just_cut）なら 2 回呼ばれて作り直した答えが残り、
      そうでなければ 1 回で失敗する。
    対象: feature:ai-chat, file:backend/app/workflows/chat_persist.py, file:backend/app/resources/pressure.py
    根拠: 2026-12-28 利用者「Mac でも推論してよいが、メモリ不足を起こさない」。危険の段では使用中の会話も切ると決めた
      （docs/design-mac-memory-and-storage.md 2.2）。切った後の引き継ぎは、新しい仕組みを足さず、きっかけだけを足す。"""
    import asyncio

    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import ChatMessage, Conversation
    from app.models_mgmt.runtime_provider import RuntimeChunk, RuntimeProviderError
    from app.resources import pressure
    from app.workflows import rag

    calls = {"n": 0}

    class Provider:
        tools_verified = False

        async def stream_chat(self, request, request_id=None):
            calls["n"] += 1
            if calls["n"] == 1:
                yield RuntimeChunk("content", content="途中まで")
                raise RuntimeProviderError("LLM の返事が途中で止まりました")
            yield RuntimeChunk("content", content="作り直した答え")

        async def cancel(self, request_id):
            return False

    async def fake_ctx(base_url, model):
        return 32768

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: Provider())
    monkeypatch.setattr(cp, "_context_max", fake_ctx)
    monkeypatch.setattr(rag, "collection_exists", lambda name: False)

    def run(conv, msg):
        with SessionLocal() as db:
            db.add(Conversation(id=conv, owner_user_id=None))
            db.flush()
            db.add(ChatMessage(id=msg, conversation_id=conv, role="assistant", status="generating"))
            db.commit()

        async def scenario():
            job = jobs.create("chat.completion", "t", lambda j: cp._run_chat_job(
                j, msg, conv, [{"role": "user", "content": "こんにちは"}],
                {"base_url": "http://127.0.0.1:9/v1", "model": "m", "thinking": "off", "max_output_tokens": 128, "owner_user_id": 4344, "mode": "chat"}))
            for _ in range(300):
                await asyncio.sleep(0.02)
                if job.status not in ("queued", "running"):
                    break
            return job

        job = asyncio.run(scenario())
        with SessionLocal() as db:
            return job, db.get(ChatMessage, msg)

    monkeypatch.setattr(pressure, "just_cut", lambda now=None: False)
    job, saved = run("mp-cv-1", "mp-am-1")
    assert job.status == "failed" and calls["n"] == 1
    calls["n"] = 0
    monkeypatch.setattr(pressure, "just_cut", lambda now=None: True)
    job, saved = run("mp-cv-2", "mp-am-2")
    assert job.status == "succeeded", job.error
    assert calls["n"] == 2 and saved.content == "作り直した答え"
