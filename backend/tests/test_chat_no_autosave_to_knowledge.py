"""会話の答え・検索の資料・Deep のレポートを、知識の会話コレクション（chat-<会話ID>）へ自動で入れないこと。

目的:
- 普通の会話・web/academic の答え・Deep のレポートで、会話コレクションへの登録（register_chat_document）が 1 回も呼ばれない。
  利用者が会話に添付したファイルの登録は今までどおり増える（会話の中で読むのに要る）。
- 知識の検索（store.search_all・documents.search_documents・串刺し検索 GET /search）に他の会話の資料が出ない。
  今の会話の添付だけは、その会話の collection を bound に渡したときに引ける（会話の中でだけ）。include_conversations を付けても横断検索には出ない。
- 既に溜まった自動登録の文書の掃除（knowledge/chat_autosave_cleanup）の dry-run は、自動の書式（deep: / 〜検索: / 〜回答: / 参照文献:）の物だけを数え、
  添付（ファイル名）は数えない。何も書かない。--apply で自動の物だけがごみ箱へ移る。
根拠: 2026-12-05 利用者「チャットの結果とか入ってて検索対象とすると精度が落ちる気がする。会話などは不要としたはず」。
実際の LLM・埋め込み・外部へは通信しない（すべてモック）。"""
from __future__ import annotations

import asyncio

from tests.conftest import CSRF_HEADERS

UID = 4343


def _setup(conv, msg):
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation

    with SessionLocal() as db:
        db.add(Conversation(id=conv, owner_user_id=None))
        db.flush()
        db.add(ChatMessage(id=msg, conversation_id=conv, role="assistant", status="generating"))
        db.commit()


def _run(cp, conv, msg, params, text="横浜の天気を調べて"):
    from app.jobs import service as jobs

    async def scenario():
        job = jobs.create("chat.completion", "t", lambda j: cp._run_chat_job(
            j, msg, conv, [{"role": "user", "content": text}],
            {"base_url": "http://127.0.0.1:9/v1", "model": "m", "thinking": "off", "max_output_tokens": 128,
             "owner_user_id": UID, **params}))
        for _ in range(300):
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        return job

    return asyncio.run(scenario())


def _provider(monkeypatch, cp):
    from app.models_mgmt.runtime_provider import RuntimeChunk
    from app.workflows import rag

    class Provider:
        tools_verified = False

        async def stream_chat(self, request, request_id=None):
            yield RuntimeChunk("content", content="答え" * 100)

        async def cancel(self, request_id):
            return False

    async def fake_ctx(base_url, model):
        return 32768

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: Provider())
    monkeypatch.setattr(cp, "_context_max", fake_ctx)
    monkeypatch.setattr(rag, "collection_exists", lambda name: False)


def _recorder(monkeypatch, cp):
    calls = []

    async def record(conv_id, text, source, **kw):
        calls.append(source)
        return {"added_chunks": 1}

    monkeypatch.setattr(cp, "register_chat_document", record)
    return calls


def test_plain_chat_registers_nothing(client, monkeypatch):
    import app.workflows.chat_persist as cp

    calls = _recorder(monkeypatch, cp)
    _provider(monkeypatch, cp)
    _setup("na-cv-chat", "na-am-chat")
    job = _run(cp, "na-cv-chat", "na-am-chat", {"mode": "chat"}, text="こんにちは")
    assert job.status == "succeeded", job.error
    assert calls == []


def test_web_answer_and_search_excerpt_register_nothing(client, monkeypatch):
    import app.workflows.chat_persist as cp

    calls = _recorder(monkeypatch, cp)
    _provider(monkeypatch, cp)

    async def fake_search(job, buf, conv_id, mode, query, params, checkpoint, recent=""):
        buf.setdefault("meta", {})["sources"] = [{"reference_id": 1, "title": "t", "url": "https://x/1"}]
        return [{"role": "system", "content": "検索資料" * 50}, {"role": "user", "content": query}]

    monkeypatch.setattr(cp, "_server_search", fake_search)
    _setup("na-cv-web", "na-am-web")
    job = _run(cp, "na-cv-web", "na-am-web", {"mode": "web"})
    assert job.status == "succeeded", job.error
    assert calls == []                                         # 検索の抜粋・答え・参照文献のどれも入れない


def test_deep_report_registers_nothing_in_conversation_collection(client, monkeypatch):
    import app.workflows.chat_persist as cp

    calls = _recorder(monkeypatch, cp)
    _provider(monkeypatch, cp)
    saved = []

    async def fake_search(job, buf, conv_id, mode, query, params, checkpoint, recent=""):
        buf["content"] = "調査レポート" * 100
        return None                                             # deep はここで完結

    monkeypatch.setattr(cp, "_server_search", fake_search)
    monkeypatch.setattr(cp, "_save_deep_research", lambda conv_id, query, buf: saved.append(query))
    _setup("na-cv-deep", "na-am-deep")
    job = _run(cp, "na-cv-deep", "na-am-deep", {"mode": "deep"}, text="Deep で調べて")
    assert job.status == "succeeded", job.error
    assert calls == []
    assert saved == ["Deep で調べて"]                           # 「調査」への保存の道は残る


def test_attachment_still_registers_into_the_conversation(admin_client, monkeypatch):
    import app.workflows.chat_persist as cp

    seen = []

    async def fake_register(conv_id, text, source):
        seen.append((conv_id, source))
        return {"added_chunks": 2}

    monkeypatch.setattr(cp, "register_chat_document", fake_register)
    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()
    r = admin_client.post(f"/api/v1/chat/conversations/{conv['id']}/attachments",
                          files={"file": ("memo.md", ("添付の本文" * 30).encode(), "text/markdown")}, headers=CSRF_HEADERS)
    assert r.status_code == 201, r.text
    assert seen == [(conv["id"], "memo.md")]


# ---- 検索の範囲 ----

WORD = "ゼータ磁束密度"


def _seed_collections():
    from app.knowledge import store

    store.create_collection("na-general", shard="general", kind="general", sensitivity="public")
    store.add_document("na-general", [store.NewChunk(f"{WORD} の一般の資料")], title="一般の資料", source="general.md")
    for conv, source in (("na-other", "web回答: x"), ("na-mine", "memo.md")):
        store.create_collection(f"chat-{conv}", shard="general", kind="conversation", sensitivity="confidential")
        store.add_document(f"chat-{conv}", [store.NewChunk(f"{WORD} の会話の資料 {conv}")], title=source, source=source)


def test_searches_exclude_conversation_collections_except_the_bound_one(admin_client):
    from app.knowledge import documents, store

    _seed_collections()
    refs = lambda hits: {h["collection"] for h in hits}   # noqa: E731
    # 知識の検索（アシスタントの道具の下）: bound に渡した今の会話だけ引ける
    assert refs(store.search_all(WORD, consumer="local", mode="fulltext")) == {"na-general"}
    assert refs(store.search_all(WORD, consumer="local", bound=["chat-na-mine"], mode="fulltext")) == {"na-general", "chat-na-mine"}
    docs = documents.search_documents(WORD, consumer="local", bound=["chat-na-mine"], mode="fulltext")
    assert {d["collection"] for d in docs} == {"na-general", "chat-na-mine"}
    assert {d["collection"] for d in documents.search_documents(WORD, consumer="local", mode="fulltext")} == {"na-general"}
    # 串刺し検索（GET /search）: 会話の資料は出ない
    body = admin_client.get("/api/v1/search", params={"q": WORD, "source": "local"}).json()
    got = {r.get("collection") for r in body["items"]}
    assert not any(str(c).startswith("chat-") for c in got), got


# ---- 掃除 ----

def test_cleanup_dry_run_counts_only_auto_documents_and_apply_trashes_them(admin_client):
    from app.knowledge import chat_autosave_cleanup as cleanup
    from app.knowledge import store

    for source in ("deep: 調べもの", "web検索: a", "academic検索: b", "web回答: c", "research回答: d", "参照文献: e"):
        assert cleanup.classify_source(source) is not None
    for source in ("memo.md", "報告書.pdf", "参照文献.pdf", "回答: x"):
        assert cleanup.classify_source(source) is None

    store.create_collection("chat-na-clean", shard="general", kind="conversation", sensitivity="confidential")
    for source in ("deep: レポート", "web検索: 天気", "web回答: 天気", "参照文献: 天気", "attach.pdf"):
        store.add_document("chat-na-clean", [store.NewChunk(f"本文 {source}")], title=source, source=source)
    before = len(store.list_documents("chat-na-clean"))

    dry = cleanup.move_to_trash()
    mine = [i for i in dry["items"] if i["collection"] == "chat-na-clean"]
    assert dry["applied"] is False and len(mine) == 4
    assert {i["kind"] for i in mine} == {"deep レポート", "検索の抜粋", "答え", "参照文献"}
    assert len(store.list_documents("chat-na-clean")) == before          # dry-run は何も動かさない

    done = cleanup.move_to_trash(apply=True)
    assert done["applied"] is True and done["trashed"] >= 4
    assert [d["source"] for d in store.list_documents("chat-na-clean")] == ["attach.pdf"]   # 添付は残る


def test_conversation_collections_are_kind_conversation_even_when_made_by_rag_and_old_ones_are_fixed():
    """実機では rag の _ensure が種類を渡さず、chat-* が general で作られていた（他の会話の資料が一般の検索へ混ざる原因）。"""
    from app.knowledge import store
    from app.workflows import rag

    rag.set_config("chat-na-ragmade", {})
    assert store.find_collection("chat-na-ragmade").kind == "conversation"
    # 以前に general で作られた物（実機の chat-*）は、DB を開き直したときに conversation へ直る
    conn = store.connect("general")
    try:
        conn.execute("UPDATE collections SET kind='general' WHERE name='chat-na-ragmade'")
        conn.commit()
        store._add_missing_columns(conn)   # noqa: SLF001
        conn.commit()
    finally:
        conn.close()
    assert store.find_collection("chat-na-ragmade").kind == "conversation"
