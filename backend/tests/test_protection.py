"""守るデータ（自分のアイデア・案件・規格）をローカル LLM だけに限る守り（knowledge/protection.py）。

目的:
- allowed_for / 横断検索: 規格・patents の分野の非公開の文書は、会話に結び付けた（bound）例外でもクラウドへ返さない。
  公開・一般の bound は今までどおり。
- G1: 守るコレクションを使う LLM の呼び出し（HyDE・グラフ構築・ワークフローの LLM ノードとエージェント・Deep Research の
  RAG 源）は、接続先がローカルでなければ LLM を呼ぶ前に断る。ローカルなら通る。守らないコレクションは今までどおり。
- G2: 会話で守るデータがモデルへ渡ったら、会話に秘密の印が自動で付き（監査つき）、次の送信でクラウドのモデルを選んでも
  ローカルへ替わる。守らない結果では付かない。
- G6: 機密の要求（confidential）は、外部 URL の直叩きも拒否する。
- G8: 守るデータを含むコレクションは、API・CLI のどちらでも書き出せない。
- G5: 案件の課題などの欄の 25 文字の連続一致で、検索語を外へ送る前に止める。

根拠: 2026-11-29 利用者「新しいアイデアは絶対に外に出してはいけない。…AI アシスタントがロックされた時はローカル LLM 以外は
使えない。規格データも外に出してはいけない」。docs/ISSUES.md の G1〜G8。
"""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from app.config import data_dir
from tests.conftest import CSRF_HEADERS

LOCAL = ("http://127.0.0.1:18080/v1", "local-llm")
EXTERNAL = ("https://api.example.invalid/v1", "gpt-x")


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import protection, storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    # 接続先がローカルかは URL で決める（実機の GGUF の登録に依らない）
    monkeypatch.setattr("app.knowledge.access_gate.is_local_endpoint", lambda base_url, model: base_url.startswith("http://127.0.0.1:18080"))
    yield
    store._schema_ready.clear()


def _collections():
    """守る 2 つ（patents・standards）と守らない 1 つ（general）。"""
    from app.knowledge import store

    store.create_collection("idea-lit", shard="patents", kind="patent")
    store.create_collection("std", shard="standards", kind="standard")
    store.create_collection("gen")
    for name in ("idea-lit", "std", "gen"):
        store.add_document(name, [store.NewChunk("インバータの静電気放電試験")], title=f"{name} 文書",
                           body="インバータの静電気放電試験")


def test_allowed_for_never_gives_protected_docs_to_cloud_even_when_bound():
    from app.knowledge import documents

    std = {"ref": "standards:1", "collection": "std", "sensitivity": "public", "ai_use": "allowed"}
    idea = {"ref": "patents:1", "collection": "mine", "sensitivity": "confidential", "ai_use": "allowed"}
    pub_patent = {"ref": "patents:2", "collection": "pub", "sensitivity": "public", "ai_use": "allowed"}
    general_conf = {"ref": "general:1", "collection": "chat-1", "sensitivity": "confidential", "ai_use": "allowed"}
    general_pub = {"ref": "general:2", "collection": "web", "sensitivity": "public", "ai_use": "allowed"}
    for doc in (std, idea):
        assert documents.allowed_for(doc, "cloud", bound=[doc["collection"]]) is False
        assert documents.allowed_for(doc, "local", bound=[doc["collection"]]) is True
    assert documents.allowed_for(pub_patent, "cloud") is True
    assert documents.allowed_for(general_pub, "cloud") is True
    assert documents.allowed_for(general_conf, "cloud") is False
    assert documents.allowed_for(general_conf, "cloud", bound=["chat-1"]) is True    # 従来の例外は守らないデータだけに残る


def test_cross_search_for_cloud_drops_protected_docs_in_bound_collections():
    from app.knowledge import store

    _collections()
    hits = store.search_all("インバータ", consumer="cloud", bound=["idea-lit", "std", "gen"], mode="fulltext")
    assert {h["collection"] for h in hits} <= {"gen"}
    local = store.search_all("インバータ", consumer="local", bound=["idea-lit", "std", "gen"], mode="fulltext")
    assert {h["collection"] for h in local} == {"idea-lit", "std", "gen"}


def test_protected_collection_definition():
    from app.knowledge import protection

    _collections()
    assert protection.is_protected_collection("idea-lit") and protection.is_protected_collection("std")
    assert not protection.is_protected_collection("gen") and not protection.is_protected_collection("nope")
    with pytest.raises(protection.ProtectedLocalOnly, match="ローカル LLM だけ"):
        protection.require_local_for(["gen", "std"], *EXTERNAL)
    protection.require_local_for(["gen", "std"], *LOCAL)
    protection.require_local_for(["gen"], *EXTERNAL)


def test_hyde_and_graph_refuse_before_calling_the_llm(monkeypatch):
    from app.workflows import rag, rag_graph

    _collections()

    async def boom(*a, **k):
        raise AssertionError("LLM を呼んだ")

    monkeypatch.setattr(rag, "_llm_complete", boom)
    monkeypatch.setattr(rag_graph, "_extract", boom)
    for name in ("idea-lit", "std"):
        with pytest.raises(rag.RagError, match="ローカル LLM だけ"):
            asyncio.run(rag.search_enhanced(name, "インバータ", 3, hyde=True, llm_base_url=EXTERNAL[0], llm_model=EXTERNAL[1]))
        with pytest.raises(rag.RagError, match="ローカル LLM だけ"):
            asyncio.run(rag.search_enhanced(name, "インバータ", 3, multi_query=2, llm_base_url="cloud:x", llm_model="cloud:m"))
        with pytest.raises(rag.RagError, match="ローカル LLM だけ"):
            asyncio.run(rag_graph.build_graph(name, EXTERNAL[0], EXTERNAL[1], ""))
    # ローカルなら断らない（LLM まで進む）。守らないコレクションは外部でも今までどおり
    with pytest.raises(AssertionError):
        asyncio.run(rag.search_enhanced("std", "インバータ", 3, hyde=True, llm_base_url=LOCAL[0], llm_model=LOCAL[1]))
    with pytest.raises(AssertionError):
        asyncio.run(rag.search_enhanced("gen", "インバータ", 3, hyde=True, llm_base_url=EXTERNAL[0], llm_model=EXTERNAL[1]))


def test_workflow_llm_node_and_agent_are_local_only_after_reading_protected_collection(monkeypatch):
    from app.models_mgmt import runtime_provider
    from app.workflows import nodes

    _collections()
    monkeypatch.setattr(runtime_provider, "resolve_target", lambda b, m: (b, m))

    async def fake_search(**k):
        return {"matches": [], "context": "規格の本文", "count": 1}

    monkeypatch.setattr("app.workflows.rag.search", lambda **k: fake_search(**k))
    out = asyncio.run(nodes.node_rag_query({"collection": "std", "question": "試験"}, {}))
    assert out["protected"] is True
    plain = asyncio.run(nodes.node_rag_query({"collection": "gen", "question": "試験"}, {}))
    assert "protected" not in plain
    ctx = {"n1": {"status": "SUCCEEDED", "output": out}}
    assert nodes.ctx_protected(ctx) and not nodes.ctx_protected({"n1": {"output": plain}})
    assert nodes.ctx_protected({"__vars__": {"v": out}})
    with pytest.raises(nodes.NodeError, match="ローカル LLM だけ"):
        asyncio.run(nodes.node_llm({"base_url": EXTERNAL[0], "model": EXTERNAL[1], "prompt": "{{n1.context}}"}, ctx))
    # エージェントの rag_query ツール: 外部の LLM には守るコレクションを引かせない
    refused = asyncio.run(nodes._agent_call_tool("rag_query", {"collection": "std", "question": "試験"},
                                                 {"__llm_endpoint__": EXTERNAL}))
    assert "ローカル LLM だけ" in refused
    allowed = asyncio.run(nodes._agent_call_tool("rag_query", {"collection": "std", "question": "試験"},
                                                 {"__llm_endpoint__": LOCAL}))
    assert "規格の本文" in allowed


def test_deep_research_rag_source_requires_local_llm_and_runs_without_external_sources(monkeypatch):
    from fastapi import HTTPException

    from app.security import offline
    from app.workflows import chat_router

    _collections()
    seen = []

    async def impl(body, progress=None):
        seen.append(offline.in_confidential_scope())
        return {"report": "x"}

    monkeypatch.setattr(chat_router, "_deep_search_impl", impl)

    def body(collection, endpoint):
        return chat_router.SearchBody(query="q", mode="deep", rag_collection=collection, base_url=endpoint[0], model=endpoint[1])

    with pytest.raises(HTTPException) as exc:
        asyncio.run(chat_router._deep_search(body("std", EXTERNAL)))
    assert exc.value.status_code == 409 and "ローカル LLM だけ" in exc.value.detail and seen == []
    asyncio.run(chat_router._deep_search(body("std", LOCAL)))
    asyncio.run(chat_router._deep_search(body("gen", EXTERNAL)))
    assert seen == [True, False]      # 守るときだけ外部の情報源を止めるスコープの中


def test_confidential_request_refuses_external_url_direct():
    from app.models_mgmt.runtime_provider import LlmRuntimeProvider, RuntimeChatRequest, RuntimeProviderError

    class P(LlmRuntimeProvider):
        async def _complete_impl(self, request): ...
        async def _stream_impl(self, request, cancel_event): ...

    request = RuntimeChatRequest(base_url=EXTERNAL[0], model="gpt-x", messages=[], confidential=True)
    with pytest.raises(RuntimeProviderError, match="この PC"):
        asyncio.run(P()._prepare(request))


def test_bulk_export_refuses_collections_with_protected_docs_api_and_cli(admin_client, tmp_path):
    from app.knowledge import bulk, bulk_cli, store

    store.create_collection("mine", shard="patents", kind="patent")
    store.add_document("mine", [store.NewChunk("未公開")], title="私の案", body="未公開", sensitivity="confidential")
    store.create_collection("pubpat", shard="patents", kind="patent")
    store.add_document("pubpat", [store.NewChunk("公開")], title="公報", body="公開", sensitivity="public")
    r = admin_client.get("/api/v1/knowledge/collections/mine/export?format=ndjson")
    assert r.status_code == 422 and "書き出しができません" in r.json()["detail"]
    with pytest.raises(bulk.BulkError, match="書き出しができません"):
        bulk_cli.export_file("mine", tmp_path / "o.ndjson")
    assert not (tmp_path / "o.ndjson").exists() and not (tmp_path / "o.ndjson.part").exists()
    assert admin_client.get("/api/v1/knowledge/collections/pubpat/export?format=ndjson").status_code == 200


def test_survey_source_covers_problem_solution_effect_embodiment_notes_title_and_idea():
    from app.patents import egress
    from app.patents import store as pstore

    sentence = "インバータの冷却風路を二重化して故障時にも運転を継続する構造"
    for field in ("problem", "solution", "effect", "embodiment", "notes"):
        case = pstore.create_case(f"案件{field}", data={field: sentence})
        blocked = egress.inspect(f"検索 {sentence} 先行技術", pstore.get_case(case["id"]))
        assert blocked is not None, field
        assert egress.inspect("インバータ 冷却 風路", pstore.get_case(case["id"])) is None
    case = pstore.create_case("非常に固有の名称を持つ電力変換装置の二重冷却風路構造について")
    assert egress.inspect("非常に固有の名称を持つ電力変換装置の二重冷却風路構造について", pstore.get_case(case["id"])) is not None


# ---- G2: 会話の自動の秘密 ----

def _chat_provider(monkeypatch, cp, requests, tool_first=True, same_round=False, query="インバータ",
                   before_prompt=None, before_answer=None):
    from app.models_mgmt.runtime_provider import RuntimeChunk
    from app.workflows import chat_tools, rag

    class Provider:
        tools_verified = True

        async def stream_chat(self, request, request_id=None):
            requests.append(request)
            if before_prompt:
                before_prompt(request, len(requests))
            if tool_first and len(requests) == 1:
                calls = [{"id": "c1", "name": chat_tools.SEARCH_KNOWLEDGE,
                          "arguments": json.dumps({"query": query})}]
                if same_round:
                    calls.insert(0, {"id": "x", "name": chat_tools.WEB_SEARCH,
                                     "arguments": '{"query":"never-send"}'})
                    calls.insert(0, {"id": "y", "name": chat_tools.HAND_OFF_OPENCODE,
                                     "arguments": '{"task":"never-send"}'})
                yield RuntimeChunk("tool_call", tool_calls=calls)
            else:
                if before_answer is not None:
                    await asyncio.to_thread(before_answer)
                yield RuntimeChunk("content", content="答え")

        async def cancel(self, request_id):
            return False

    async def fake_ctx(base_url, model):
        return 32768

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: Provider())
    monkeypatch.setattr(cp, "_context_max", fake_ctx)
    monkeypatch.setattr(rag, "collection_exists", lambda name: False)
    monkeypatch.setattr("app.knowledge.context.query_vector", no_vector)
    monkeypatch.setattr("app.knowledge.store.has_shared_collections", lambda: True)
    monkeypatch.setattr("app.security.chat_local.registered", lambda b, m: b.startswith("http://127.0.0.1:18080"))
    monkeypatch.setattr("app.security.chat_local.serving", lambda b, m: b.startswith("http://127.0.0.1:18080"))
    monkeypatch.setattr("app.security.chat_local.target", lambda b, m: LOCAL)


def _run(cp, conv, msg):
    from app.jobs import service as jobs

    async def scenario():
        job = jobs.create("chat.completion", "t", lambda j: cp._run_chat_job(
            j, msg, conv, [{"role": "user", "content": "インバータは？"}],
            {"base_url": LOCAL[0], "model": LOCAL[1], "thinking": "off", "max_output_tokens": 128, "mode": "chat"}))
        for _ in range(3000):          # 全体の実行の負荷で 6 秒では終わらないことがあった（最大 60 秒待つ）
            await asyncio.sleep(0.02)
            if job.status not in ("queued", "running"):
                break
        return job

    return asyncio.run(scenario())


def _setup_conv(conv, msg):
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation

    with SessionLocal() as db:
        db.add(Conversation(id=conv, owner_user_id=None))
        db.flush()
        db.add(ChatMessage(id=msg, conversation_id=conv, role="assistant", status="generating"))
        db.commit()


def _confidential(conv) -> bool:
    from app.database import SessionLocal
    from app.models import Conversation

    with SessionLocal() as db:
        return db.get(Conversation, conv).confidential_at is not None


@pytest.mark.parametrize("collection", ["std", "idea-lit", "gen"])
def test_unlocked_unverified_conversation_never_reads_protected_data(client, monkeypatch, collection):
    """An unverified endpoint still sees only public Knowledge."""
    import app.workflows.chat_persist as cp
    from app.knowledge import store

    store.create_collection("std", shard="standards", kind="standard")
    store.create_collection("idea-lit", shard="patents", kind="patent")
    store.create_collection("gen", sensitivity="public")
    store.add_document(collection, [store.NewChunk("インバータの試験")], title="資料", body="インバータの試験")
    conv, msg = f"pr-cv-{collection}", f"pr-am-{collection}"
    _setup_conv(conv, msg)
    requests: list = []
    _chat_provider(monkeypatch, cp, requests)
    monkeypatch.setattr("app.security.chat_local.registered", lambda b, m: False)
    job = _run(cp, conv, msg)
    assert job.status == "succeeded", job.error
    assert _confidential(conv) is False
    seen = json.dumps([m for r in requests[1:] for m in r.messages], ensure_ascii=False)
    assert ("インバータの試験" in seen) is (collection == "gen")
    # 外したことは件数だけで画面へ知らせる（「全範囲なら見つかるかもしれない」の合図。中身は渡さない）
    from app.database import SessionLocal
    from app.models import ChatMessage

    with SessionLocal() as db:
        meta = json.loads(db.get(ChatMessage, msg).meta_json or "{}")
    assert not meta.get("protected_hidden")


@pytest.mark.parametrize("collection,protected", [("book-test", True), ("general-public-test", False)])
def test_managed_model_reads_matched_knowledge_and_locks_only_when_protected(client, monkeypatch, collection, protected):
    import app.workflows.chat_persist as cp
    from app.knowledge import store

    store.create_collection(collection, sensitivity="confidential" if protected else "public")
    if protected:
        assert store.find_collection(collection) is not None
    store.add_document(collection, [store.NewChunk("インバータの試験 REF487")],
                       title="Power Electronics Handbook", body="インバータの試験 REF487",
                       ai_use="local_only" if protected else "allowed", ext_id=collection)
    conv, msg = f"managed-cv-{collection}", f"managed-msg-{collection}"
    _setup_conv(conv, msg)
    requests = []
    _chat_provider(monkeypatch, cp, requests, same_round=protected)
    from app.workflows import research_tools
    async def never_search(*a, **k):
        pytest.fail("public web tool must not run in a batch that used protected Knowledge")
    monkeypatch.setattr(research_tools, "run_search_tool", never_search)
    async def never_embed(question):
        raise AssertionError("an external embedding provider must not receive the query of a local protected lookup")
    monkeypatch.setattr("app.knowledge.context.query_vector", never_embed)

    async def embedding_is_external():      # R1（2026-12-20）: ローカルの埋め込みなら意味検索も使う。外部の埋め込みなら使わない
        return False
    monkeypatch.setattr("app.knowledge.context.embedding_is_local", embedding_is_external)
    job = _run(cp, conv, msg)
    assert job.status == "succeeded", job.error
    assert "REF487" in json.dumps(requests[1].messages, ensure_ascii=False)
    assert _confidential(conv) is protected
    assert requests[1].local_only is protected
    assert requests[1].managed_chat is protected


@pytest.mark.parametrize("collection", ["std", "idea-lit"])
def test_locked_conversation_reads_protected_data_with_the_local_model(client, monkeypatch, collection):
    """「全範囲」（ロックした会話）では、ローカルのモデルへ守るデータを渡す。"""
    import app.workflows.chat_persist as cp
    from app.database import SessionLocal
    from app.knowledge import store
    from app.models import Conversation

    store.create_collection("std", shard="standards", kind="standard")
    store.create_collection("idea-lit", shard="patents", kind="patent")
    store.add_document(collection, [store.NewChunk("インバータの試験")], title="資料", body="インバータの試験")
    conv, msg = f"pr-lk-{collection}", f"pr-lm-{collection}"
    _setup_conv(conv, msg)
    with SessionLocal() as db:
        from datetime import datetime, timezone

        db.get(Conversation, conv).confidential_at = datetime.now(timezone.utc)
        db.commit()
    requests: list = []
    _chat_provider(monkeypatch, cp, requests)
    # ロックした会話は入口でモデルを「この PC のローカルモデル」へ置き換える（offline.local_target）。置き換え先は
    # 登録済みのモデルの状態で変わり、全体の実行ではほかの試験の登録に左右された。ここでは試験のローカルの接続先に固定する
    monkeypatch.setattr("app.security.offline.local_target", lambda base_url, model: LOCAL)
    job = _run(cp, conv, msg)
    assert job.status == "succeeded", job.error
    assert all(r.base_url.startswith("http://127.0.0.1:18080") for r in requests), [r.base_url for r in requests]
    seen = json.dumps([m for r in requests[1:] for m in r.messages], ensure_ascii=False)
    assert "インバータの試験" in seen


def test_auto_lock_is_one_way_and_not_applied_twice(admin_client):
    """自動の印は既存の秘密の印（confidential_at・解除不可）。付いた会話の次の送信は既存の仕組み
    （chat_persist._start_send → offline.local_target・test_offline_research.py）でローカルへ替わる。"""
    from app.workflows import chat_persist as cp

    conv = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    assert cp._auto_confidential(conv, None) is True and cp._auto_confidential(conv, None) is False
    assert _confidential(conv)
    assert admin_client.post(f"/api/v1/chat/conversations/{conv}/confidential", headers=CSRF_HEADERS,
                             json={"confidential": False}).status_code == 409


def test_public_patent_publications_from_apis_are_not_protected(monkeypatch, tmp_path):
    """公式 API・フィードから取った公報は公開として保存し、守るデータにしない（外へ出てよい）。
    根拠: 利用者の決定 2026-11-29「インターネットや API から取ってきたデータは外に出ても大丈夫」。それまでは
    patent-sources が機密の既定で作られ、公報までローカル LLM だけになっていた（Claude のレビューで発見）。"""
    import asyncio

    from app.knowledge import ingest, protection, sources, store

    async def no_embed(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", no_embed)
    rec = {"kind": "patent", "ext_id": "EP1234567A1", "title": "公開の公報", "url": "https://example.org/ep",
           "source": "epo", "body": "公開された請求項の本文", "biblio": {}}
    asyncio.run(sources.ingest([rec]))
    ref = store.find_collection("patent-sources")
    assert ref.shard == "patents" and ref.sensitivity == "public"
    assert not protection.is_protected_collection("patent-sources")
    docs = store.list_documents("patent-sources")
    assert docs and all(d["sensitivity"] == "public" for d in docs)
    assert not any(protection.is_protected_doc({**d, "collection": "patent-sources"}) for d in docs)
    # 利用者の資料のコレクション（機密）は守る
    store.create_collection("my-ideas", shard="patents", kind="patent")
    assert protection.is_protected_collection("my-ideas")


def test_workflow_refuses_egress_nodes_after_reading_protected_data():
    """守るデータを読んだ実行では、許可の一覧に無いノード（HTTP・Webhook・ダウンロード・スクレイピング・SSH・Python・
    別のフロー・Add-on など）を実行前に断る。読んでいなければ今までどおり。
    根拠: 2026-11-29 Claude のレビュー（LLM ノードだけを止めても、http.request などで外へ送れた）。"""
    import pytest as _pytest

    from app.workflows import nodes

    protected_ctx = {"n1": {"status": "SUCCEEDED", "output": {"context": "規格の本文", "protected": True}}}
    plain_ctx = {"n1": {"status": "SUCCEEDED", "output": {"context": "公開の記事"}}}
    for ntype in ("http.request", "notify.webhook", "http.download", "web.scrape", "cmd.python", "cmd.ssh",
                  "flow.call", "rag.build", "human.approval", "code.agent", "addon.someone.send"):
        with _pytest.raises(nodes.NodeError) as exc:
            nodes.refuse_after_protected(ntype, protected_ctx)
        assert exc.value.code == "PROTECTED_LOCAL_ONLY"
        nodes.refuse_after_protected(ntype, plain_ctx)          # 読んでいなければ通る
    for ntype in ("llm.chat", "data.transform", "file.write", "condition.if", "rag.query"):
        nodes.refuse_after_protected(ntype, protected_ctx)      # ローカルで完結する・接続先を自分で確かめるものは通る
    # 名前付き変数に入った印も見る
    nodes.refuse_after_protected("http.request", {"__vars__": {"x": {"protected": False}}})
    with _pytest.raises(nodes.NodeError):
        nodes.refuse_after_protected("http.request", {"__vars__": {"x": {"protected": True}}})


def test_engine_calls_the_protected_gate_before_every_node():
    """engine の 1 ノードの実行の入口が、実行の前に refuse_after_protected を呼ぶこと（入口を通らない道を作らない）。"""
    import inspect

    from app.workflows import engine

    src = inspect.getsource(engine)
    assert "refuse_after_protected(ntype, run_context)" in src
    assert src.index("refuse_after_protected(ntype, run_context)") < src.index('entry: dict[str, Any] = {"status": "PENDING"')


def test_send_unlocked_local_book_then_reject_cloud_followup_without_managed_runtime(admin_client, monkeypatch):
    import time
    from app.knowledge import store
    from app.security import chat_local, offline
    from app.workflows import chat_persist as cp

    store.create_collection("handbook-test", kind="book", sensitivity="confidential")
    store.add_document("handbook-test", [store.NewChunk("インバータの試験 CHAPTER_A_UNIQUE")],
                       title="POWER ELECTRONICS HANDBOOK", body="インバータの試験 CHAPTER_A_UNIQUE",
                       ai_use="local_only", meta={"book": {"title": "POWER ELECTRONICS HANDBOOK",
                                                          "toc": [{"title": "CHAPTER_A_UNIQUE", "page": 5}]}})
    store.create_collection("popular-news", kind="news")
    store.add_document("popular-news", [store.NewChunk("POWER ELECTRONICS HANDBOOK " * 40)],
                       title="News distraction", body="POWER ELECTRONICS HANDBOOK " * 40, ai_use="allowed")
    sent = []
    snapshots = []
    def verify_before_prompt(request, call):
        snapshots.append(json.dumps(request.messages, ensure_ascii=False))
        if call == 1:
            assert not _confidential(conv)
        else:
            assert _confidential(conv) and request.local_only and request.managed_chat
            assert offline.external_research_blocked()
    _chat_provider(monkeypatch, cp, sent, same_round=True,
                   query="Knowledgeの『POWER ELECTRONICS HANDBOOK』の目次を教えて",
                   before_prompt=verify_before_prompt)
    monkeypatch.setattr(cp, "_opencode_hand_off_target", lambda *a: ("qa-code", "/unused/qa"))
    original_job = cp._run_chat_job
    async def guard_job(job, assistant_id, conv_id, history, params):
        assert params.get("mode") != "code", "same-round request reached OpenCode dispatch"
        return await original_job(job, assistant_id, conv_id, history, params)
    monkeypatch.setattr(cp, "_run_chat_job", guard_job)
    from app.workflows import research_tools
    async def never_search(*a, **k):
        pytest.fail("same-round web search must not start")
    monkeypatch.setattr(research_tools, "run_search_tool", never_search)
    root = "/api/v1/chat/conversations"
    conv = admin_client.post(root, headers=CSRF_HEADERS).json()["id"]
    from app.database import SessionLocal
    from app.memory import store as memory_store
    from app.models import Conversation

    with SessionLocal() as db:
        owner_id = db.get(Conversation, conv).owner_user_id
    existing = memory_store.add(owner_id, "Synthetic existing memory", source_kind="chat", source_id=conv)
    assert existing and not existing.protected
    r = admin_client.post(f"{root}/{conv}/send", headers=CSRF_HEADERS,
                          json={"base_url": LOCAL[0], "model": LOCAL[1], "mode": "chat", "mode_choice": "auto",
                                "content": "POWER ELECTRONICS HANDBOOKのインバータについて"})
    assert r.status_code == 201, r.text
    assistant = r.json()["assistant_message_id"]
    for _ in range(150):
        rows = admin_client.get(f"{root}/{conv}/messages").json()["messages"]
        row = next(m for m in rows if m["id"] == assistant)
        if row["status"] != "generating":
            break
        time.sleep(0.02)
    assert row["status"] == "completed", row
    assert row["meta"]["auto_confidential"]
    assert not row["meta"].get("opencode_session")
    final_prompt = snapshots[1]
    assert "CHAPTER_A_UNIQUE" in final_prompt and "News distraction" not in final_prompt
    assert "CHAPTER_A_UNIQUE" not in snapshots[0]
    assert any(m.id == existing.id and m.protected for m in memory_store.list_memories(owner_id))
    assert memory_store.delete(owner_id, existing.id)
    assert all(req.base_url == LOCAL[0] for req in sent)

    def refused(*a):
        raise offline.LocalModelUnavailable(offline.NO_LOCAL_MODEL)
    monkeypatch.setattr(chat_local, "target", refused)
    r = admin_client.post(f"{root}/{conv}/send", headers=CSRF_HEADERS,
                          json={"base_url": EXTERNAL[0], "model": EXTERNAL[1], "mode": "chat",
                                "content": "資料の続き"})
    assert r.status_code == 409
    assert len(sent) == 2


@pytest.mark.parametrize("problem", ["deleted", "mismatched_owner", "missing_user", "wrong_assistant"])
def test_queued_chat_aborts_before_driver_when_live_context_is_gone(client, monkeypatch, problem):
    from types import SimpleNamespace
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation
    from app.workflows import chat_persist as cp

    conv, reply = f"queued-{problem}", f"queued-reply-{problem}"
    _setup_conv(conv, reply)
    with SessionLocal() as db:
        db.add(ChatMessage(id=f"user-{problem}", conversation_id=conv, role="user", status="completed"))
        db.get(ChatMessage, reply).job_id = "job-fixture"
        db.commit()
    params = {"user_message_id": f"user-{problem}", "owner_user_id": None, "submitted_confidential": True}
    with SessionLocal() as db:
        if problem == "deleted":
            db.delete(db.get(ChatMessage, reply))
            db.delete(db.get(ChatMessage, f"user-{problem}"))
            db.delete(db.get(Conversation, conv))
        elif problem == "mismatched_owner":
            params["owner_user_id"] = 900001
        elif problem == "missing_user":
            db.delete(db.get(ChatMessage, f"user-{problem}"))
        else:
            db.get(ChatMessage, reply).role = "user"
        db.commit()

    async def never_route(*args, **kwargs):
        pytest.fail("private queued history was routed after the parent context was lost")

    monkeypatch.setattr(cp, "_run_chat_job_impl", never_route)
    job = SimpleNamespace(id="job-fixture", owner_user_id=params["owner_user_id"])
    with pytest.raises(RuntimeError, match="会話とメッセージ"):
        asyncio.run(cp._run_chat_job(job, reply, conv, [{"role": "user", "content": "synthetic secret"}], params))

    if problem != "deleted":
        with SessionLocal() as db:
            status = db.get(ChatMessage, reply).status
            assert status == ("failed" if problem == "missing_user" else "generating")


def test_research_autosave_is_sticky_private_and_stops_after_deletion(client, monkeypatch):
    from app.database import SessionLocal
    from app.knowledge import research
    from app.models import ChatMessage, Conversation
    from app.security import offline
    from app.workflows import chat_persist as cp

    conv, reply = "autosave-safety", "autosave-safety-msg"
    _setup_conv(conv, reply)
    saved = []
    monkeypatch.setattr(research, "from_chat", lambda **kw: saved.append(kw))
    result = {"question": "synthetic", "answer": "synthetic response",
              "web_sources": [{"url": "https://public.example", "title": "public citation"}], "tool_log": []}
    with offline.confidential_scope():
        cp._autosave_chat_research(conv, reply, **result)
        assert len(saved) == 1 and saved[0]["confidential"] is True
        with SessionLocal() as db:
            db.delete(db.get(ChatMessage, reply))
            db.delete(db.get(Conversation, conv))
            db.commit()
        assert cp._autosave_chat_research(conv, reply, **result) is None
    assert len(saved) == 1


def test_deletion_after_private_tool_does_not_autosave_generation(client, monkeypatch):
    from app.database import SessionLocal
    from app.knowledge import research, store
    from app.models import ChatMessage, Conversation
    from app.workflows import chat_persist as cp

    conv, msg = "del-after-secret", "del-after-secret-msg"
    _setup_conv(conv, msg)
    store.create_collection("del-private-material", kind="book", sensitivity="confidential")
    store.add_document("del-private-material", [store.NewChunk("インバータの試験 DELETE487")],
                       title="Synthetic Handbook", body="インバータの試験 DELETE487", ai_use="local_only")

    def delete_midanswer():
        assert _confidential(conv)
        with SessionLocal() as db:
            db.delete(db.get(ChatMessage, msg))
            db.delete(db.get(Conversation, conv))
            db.commit()

    sent, saved = [], []
    _chat_provider(monkeypatch, cp, sent, before_answer=delete_midanswer)
    monkeypatch.setattr(research, "from_chat", lambda **kw: saved.append(kw))
    job = _run(cp, conv, msg)
    assert job.status == "succeeded", job.error
    assert "DELETE487" in json.dumps(sent[1].messages, ensure_ascii=False)
    assert not saved


def test_cold_private_chat_cancel_leaves_terminal_row(client, monkeypatch):
    from types import SimpleNamespace
    from app.database import SessionLocal
    from app.models import ChatMessage
    from app.security import chat_local
    from app.workflows import chat_persist as cp

    conv, msg = "cold-cancel", "cold-cancel-msg"
    _setup_conv(conv, msg)
    with SessionLocal() as db:
        db.get(ChatMessage, msg).job_id = "job-fixture"
        db.commit()
    monkeypatch.setattr(chat_local, "target", lambda *_: LOCAL)
    monkeypatch.setattr(chat_local, "serving", lambda *_: False)

    class Provider:
        async def _timed_prepare(self, request):
            raise asyncio.CancelledError

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda _: Provider())
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(cp._run_chat_job(SimpleNamespace(id="job-fixture", owner_user_id=None, cancel_requested=True), msg, conv, [], {
            "submitted_confidential": True, "base_url": LOCAL[0], "model": LOCAL[1]}))
    with SessionLocal() as db:
        assert db.get(ChatMessage, msg).status == "canceled"
