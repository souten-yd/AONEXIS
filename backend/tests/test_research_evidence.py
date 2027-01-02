"""調査の結果を根拠の資料ごと知識の DB へ入れる（knowledge/research.py）の試験。

目的: (1) 調査と根拠は intake を通り、判定シートの行（c-research-bound・c-conversation）が扱いを決める。
(2) 守る資料・守る会話に結び付いた調査と、その根拠の Web ページは機密・手元の LLM だけで外へ出ない（MCP も返さない）。
(3) 同じ Web ページを何度調べても重ねて作らない・知識の中の文書は新しく作らず ref で結ぶ。
(4) 答えの文の印（[R1]）から根拠の本文のどこに拠るかが meta に残る。(5) 逆引き（この資料を根拠にした調査）・MCP の道具・設定・会話の終わりの自動保存。
評価: 隔離した data に直接入れ、関数と API の結果を確かめる（外への取得はしない）。
対象: feature:knowledge, file:backend/app/knowledge/research.py
根拠: 2026-12-02 利用者「AI アシスタントなどでも調査した結果は、その根拠となる資料含めてデータベースに格納し、根拠資料として参照できるようにすること」。
"""
from __future__ import annotations

import json
import shutil

import pytest

from app.config import data_dir
from app.knowledge import intake, library, policy_sheet as ps, research, store

H = {"X-Requested-With": "ControlDeck"}
PAGE = ("ワイヤレス給電の効率は、コイルの位置ずれが 5 mm を超えると 80 パーセントから急に下がる。"
        "光学センサで位置を合わせると、ずれを 1 mm 以内に抑えられる。")


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    from app.knowledge import search_index, unified_search as U

    search_index._built.update(docs="", news="")
    search_index._state.update(checked=0.0, path="")
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)
    U._result_cache.clear()
    store._schema_ready.clear()


def _web(label="R1", url="https://example.com/a/", body=PAGE):
    return {"type": "web", "label": label, "title": "給電の効率", "url": url, "excerpt": body[:60], "body": body}


ANSWER = "位置ずれが 5 mm を超えると効率が下がる [R1]。光学センサで位置を合わせるとずれを抑えられる [R1]。まとめ。"


def _docs(collection):
    return store.list_documents(collection)


def test_save_goes_through_intake_and_links_claims_to_evidence():
    done = research.save(question="給電の効率は何で下がる？", answer=ANSWER, evidence=[_web()], created_by="assistant")
    got = research.get(done["ref"])
    assert got["question"].startswith("給電") and len(got["claims"]) == 2 and not got["bound"]
    claim = got["claims"][0]["evidence"][0]
    assert claim["id"] == "e1" and "5 mm" in claim["quote"] and claim["at"] >= 0     # どの文が本文のどこに拠るか
    # 調査は機密（c-conversation と同じ）、根拠の Web ページは公開の情報として公開
    doc = research.documents.get_document(done["ref"])
    assert doc["sensitivity"] == "confidential" and doc["meta"]["policy"]["kind"] == "research" and doc["meta"]["category"] == "research"
    src = research.documents.get_document(got["evidence"][0]["doc_ref"])
    assert src["sensitivity"] == "public" and src["meta"]["policy"]["kind"] == "web_source" and src["url"] == "https://example.com/a/"
    assert src["meta"]["web_source"]["fetched_at"] and src["meta"]["web_source"]["has_copy"]


def test_same_page_is_not_created_twice_and_same_question_replaces():
    a = research.save(question="Q", answer=ANSWER, evidence=[_web()], conversation_id="c1")
    b = research.save(question="Q", answer=ANSWER + " 追記。", evidence=[_web(url="https://EXAMPLE.com/a")], conversation_id="c1")
    c = research.save(question="Q2", answer=ANSWER, evidence=[_web()], conversation_id="c1")
    assert a["new_sources"] == 1 and b["reused_sources"] == 1 and c["reused_sources"] == 1
    assert len(_docs(research.SOURCES)) == 1            # 重ねて作らない
    assert len(_docs(research.COLLECTION)) == 2          # 同じ会話・同じ問いは置き換え
    src_ref = research.get(c["ref"])["evidence"][0]["doc_ref"]
    assert len(research.cited_by(src_ref)) == 2          # 逆引き


def test_existing_knowledge_document_is_linked_by_ref_not_copied():
    store.create_collection("notes", shard="general", kind="general", sensitivity="public")
    ref = _add("notes", "メモ", "コイルの位置合わせ")
    done = research.save(question="Q", answer="位置合わせが要る [D1]。", evidence=[{"type": "doc", "label": "D1", "ref": ref}])
    ev = research.get(done["ref"])["evidence"][0]
    assert ev["doc_ref"] == ref and ev["title"] == "メモ" and done["new_sources"] == 0
    assert _docs(research.SOURCES) == []
    assert [r["ref"] for r in research.cited_by(ref)] == [done["ref"]]
    with pytest.raises(store.KnowledgeError):
        research.save(question="Q", answer="x", evidence=[{"type": "doc", "ref": "general:9999"}])


def _add(collection, title, body, **kwargs):
    ref = store.find_collection(collection)
    r = store.add_document(collection, [store.NewChunk(body)], title=title, body=body, **kwargs)
    return f"{ref.shard}:{r['doc_id']}"


def test_protected_context_stays_local_and_is_not_returned_to_cloud():
    # 守る会話
    done = research.save(question="未公開の案", answer=ANSWER, evidence=[_web()], confidential=True, conversation_id="c9")
    got = research.get(done["ref"])
    assert got["bound"] and got["ai_use"] == "local_only"
    src = research.documents.get_document(got["evidence"][0]["doc_ref"])
    assert src["ai_use"] == "local_only" and src["sensitivity"] == "confidential" and src["meta"]["policy"]["protected"]
    assert len(_docs(research.SOURCES)) == 1
    # 公開の同じページは別の文書（守る側と混ぜない）
    research.save(question="公開", answer=ANSWER, evidence=[_web()], conversation_id="c10")
    assert len(_docs(research.SOURCES)) == 2
    # MCP（クラウド宛て）は守る調査を返さない
    out = research.run_mcp(research.MCP_GET, {"ref": done["ref"]})
    assert out["is_error"]
    # 守る資料（規格の分野）を根拠にした調査も守る側
    store.create_collection("stds", shard="standards", kind="standard")
    std = _add("stds", "JIS", "規格の本文", ai_use="local_only")
    done2 = research.save(question="規格", answer="x [D1]。", evidence=[{"type": "doc", "label": "D1", "ref": std}])
    assert done2["bound"] and research.get(done2["ref"])["ai_use"] == "local_only"


def test_policy_sheet_rows_decide_research_and_web_source():
    ids = {r["id"] for r in ps.rows()}
    assert "c-research-bound" in ids       # 使い道（Noesis・書き出し）は資料の区分の表の行（research-bound・research-record）が決める
    from app.knowledge import access_gate

    assert {"research-bound", "research-record"} <= {r["id"] for r in access_gate.default_categories()}
    bound = ps.decide(ps.Facts(kind="web_source", bound_to="c1", declared_public=True))
    assert bound.protected and bound.sensitivity == "confidential" and bound.cloud_llm == "no" and bound.noesis_sync == "no" and not bound.export
    open_ = ps.decide(ps.Facts(kind="web_source", declared_public=True))
    assert open_.sensitivity == "public" and not open_.protected and open_.cloud_llm == "yes"
    r = ps.decide(ps.Facts(kind="research", declared_public=True))
    assert r.sensitivity == "confidential" and r.noesis_sync == "no"
    assert "research" in intake.KIND_RULES and "web_source" in intake.KIND_RULES


def test_evidence_validation():
    with pytest.raises(store.KnowledgeError):
        research.save(question="Q", answer="A", evidence=[])
    with pytest.raises(store.KnowledgeError):
        research.save(question="Q", answer="A", evidence=[{"type": "web"}])
    with pytest.raises(store.KnowledgeError):
        research.save(question="Q", answer="A", evidence=[{"type": "nope", "url": "x"}])


def test_library_lists_research_with_counts():
    done = research.save(question="給電の効率は？", answer=ANSWER, evidence=[_web()], created_by="mcp")
    data = library.browse(category="research")
    assert data["counts"]["research"] == 1 and data["items"][0]["ref"] == done["ref"]
    row = data["items"][0]
    assert row["category"] == "research" and row["evidence_count"] == 1 and row["claims_count"] == 2 and row["created_by"] == "mcp"
    assert library.browse(category="general")["counts"]["research"] == 1


def test_mcp_tools_save_and_get():
    names = [t["name"] for t in research.mcp_tool_definitions()]
    assert names == ["control_deck.research_save", "control_deck.research_get"]
    saved = research.run_mcp(research.MCP_SAVE, {"question": "Q", "answer": ANSWER, "evidence": [_web()]})
    assert saved["ref"] and saved["claims"] == 2
    text = research.run_mcp(research.MCP_GET, {"ref": saved["ref"]})["text"]
    assert "主張1" in text and "根拠 e1" in text
    assert research.run_mcp(research.MCP_SAVE, {"x": 1})["is_error"]
    assert research.run_mcp(research.MCP_GET, {"ref": "general:999"})["is_error"]


def test_from_chat_auto_save_modes(monkeypatch):
    """目的: 既定（deep）では普通の会話の検索を自動で残さず Deep・コードの前の調べものは残す。all は従来どおり・off は自動なし・force はどのモードでも残す。
    根拠: 単純な検索まで調査に溜めると価値のあるものが埋もれる（利用者 2026-12-05）。"""
    srcs = [{"reference_id": "R1", "title": "給電の効率", "url": "https://example.com/a", "excerpt_preview": PAGE[:60]},
            {"reference_id": "R2", "title": "使わない", "url": "https://example.com/b"}]
    args = dict(conversation_id="c1", question="給電は？", answer=ANSWER + "。" * 80, web_sources=srcs, tool_log=[], confidential=False)
    assert research.settings() == {"auto_save_mode": "deep"}
    assert research.from_chat(**args) is None                             # 普通の会話の検索は残さない
    done = research.from_chat(**args, kind="deep")
    assert done and len(research.get(done["ref"])["evidence"]) == 1       # 答えで触れた出典だけ
    assert research.from_chat(**args, kind="code")
    assert research.from_chat(**args, force=True)
    research.set_settings("all")
    assert research.from_chat(**args)                                     # all は従来どおり
    research.set_settings("off")
    assert research.from_chat(**args) is None and research.from_chat(**args, kind="deep") is None and research.from_chat(**args, kind="code") is None
    assert research.from_chat(**args, force=True)                         # 利用者の「保存」はどのモードでも入る
    assert research.from_chat(**{**args, "web_sources": []}, force=True) is None   # 根拠が無ければ入れない
    research.set_settings("all")
    assert research.from_chat(**{**args, "answer": "短い"}) is None
    with pytest.raises(ValueError):
        research.set_settings("x")


def test_the_excerpt_comes_from_this_conversation_only(admin_client):
    """目的: 会話で読んだ Web ページの抜き書き（会話の文献の控え）が、調査の根拠に入ること。ほかの人の会話・秘密の会話の控えと、URL の無い手元の資料は混ざらないこと。
      秘密の会話の調査は、根拠の Web ページごと手元の LLM だけにとどまり、外の AI へは返らないこと。
    評価: 同じ番号（R1）の控えを 3 つの会話に置いて 1 つずつ保存し、根拠・引用・根拠の文書の決定・MCP の読み返しを見る。対象: research._reference_excerpts・from_chat
    根拠: 2027-01-02 の別のチームの点検（無い部品を読む誤りが握りつぶされ、抜き書きがいつも空だった）。"""
    import uuid

    from app.database import SessionLocal
    from app.knowledge import documents
    from app.models import ChatReference, Conversation, User, utcnow

    marks = {"mine": "自分の会話の抜き書き", "other": "ほかの人の会話の抜き書き", "secret": "秘密の会話の抜き書き"}
    ids = {name: uuid.uuid4().hex for name in marks}
    with SessionLocal() as db:
        owner = db.query(User).filter(User.username == "admin").one().id
        for name, mark in marks.items():
            db.add(Conversation(id=ids[name], owner_user_id=None if name == "other" else owner, confidential_at=utcnow() if name == "secret" else None))
            db.flush()
            for n, (url, text) in enumerate((("https://example.com/same", f"{mark}。{PAGE}"), ("", "手元の守る資料の文")), 1):
                db.add(ChatReference(conversation_id=ids[name], sequence=n, short_id=f"R{n}", canonical_key=f"{n}", title="給電", url=url, excerpt=text))
        db.commit()
    sources = [{"reference_id": "R1", "title": "給電", "url": "https://example.com/same", "excerpt_preview": "短い"}, {"reference_id": "R2", "title": "手元", "url": ""}]
    answer = ANSWER + "手元の資料による [R2]。" + "。" * 80
    for name, mark in marks.items():
        done = research.from_chat(conversation_id=ids[name], question="給電は？", answer=answer, web_sources=sources, tool_log=[], confidential=name == "secret", kind="deep")
        got = research.get(done["ref"])
        [found] = got["evidence"]
        text = documents.get_document(found["doc_ref"])
        whole = f"{got} {text}"
        assert found["excerpt"].startswith(mark) and any(link["quote"] for claim in got["claims"] for link in claim["evidence"])
        assert not any(one in whole for other, one in marks.items() if other != name) and "守る資料の文" not in whole
        assert ps.read(text)["protected"] == (name == "secret") and research.run_mcp(research.MCP_GET, {"ref": done["ref"]})["is_error"]
        if name == "secret":
            assert ps.read(text)["cloud_llm"] == "no"
    assert research._reference_excerpts("", ["R1"]) == {} == research._reference_excerpts(uuid.uuid4().hex, ["R1"])


def test_legacy_auto_save_setting_is_migrated():
    """目的: 古い設定 auto_save の真偽を読み替える（入→deep・切→off）。根拠: 今入の人は deep になるのが利用者の決定。"""
    path = research._settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    for old, want in ((True, "deep"), (False, "off")):
        path.write_text(json.dumps({"auto_save": old}), "utf-8")
        assert research.settings()["auto_save_mode"] == want
    path.write_text("{}", "utf-8")
    assert research.settings()["auto_save_mode"] == "deep"


def test_deep_save_entry_follows_mode(monkeypatch):
    """目的: Deep の保存の入口（save_verified_research）は deep で残り、off では残らない。"""
    from app.workflows.research_verify import save_verified_research
    srcs = [{"reference_id": "R1", "title": "給電の効率", "url": "https://example.com/a", "excerpt_preview": PAGE[:60]}]
    kw = dict(conversation_id="c1", question="給電は？", answer=ANSWER + "。" * 80, web_sources=srcs, verification=None, confidential=False)
    assert save_verified_research(**kw)
    research.set_settings("off")
    assert save_verified_research(**kw) is None


def test_api_endpoints(admin_client):
    r = admin_client.post("/api/v1/knowledge/research", headers=H, json={"question": "Q", "answer": ANSWER, "evidence": [_web()]})
    assert r.status_code == 201, r.text
    ref = r.json()["ref"]
    got = admin_client.get(f"/api/v1/knowledge/research/{ref}").json()
    assert got["question"] == "Q" and got["evidence"][0]["doc_ref"]
    cited = admin_client.get(f"/api/v1/knowledge/documents/{got['evidence'][0]['doc_ref']}/cited-by").json()
    assert cited["research"][0]["ref"] == ref
    assert admin_client.put("/api/v1/knowledge/research/settings", headers=H, json={"auto_save_mode": "off"}).json() == {"auto_save_mode": "off"}
    assert admin_client.get("/api/v1/knowledge/research/settings").json()["auto_save_mode"] == "off"
    assert admin_client.put("/api/v1/knowledge/research/settings", headers=H, json={"auto_save_mode": "bad"}).status_code == 422
    assert admin_client.get("/api/v1/knowledge/documents?category=research").json()["counts"]["research"] == 1


def test_claim_verdict_container_and_save():
    done = research.save(question="Q", answer=ANSWER, evidence=[_web()])
    claims = research.get(done["ref"])["claims"]
    assert all(c["verdict"]["label"] is None for c in claims)             # 判定は後の段が付ける。最初は未判定
    out = research.set_verdicts(done["ref"], [
        {"claim": 0, "label": "supported", "scores": {"support": 0.9, "source_reliability": 0.6}, "by": "verifier"},
        {"claim": 1, "label": "derived", "note": "計算で導出"}])
    assert out["counts"]["supported"] == 1 and out["counts"]["derived"] == 1 and out["counts"]["pending"] == 0
    got = research.get(done["ref"])["claims"]
    assert got[0]["verdict"]["scores"] == {"support": 0.9, "source_reliability": 0.6} and got[0]["verdict"]["at"]
    assert "[判定: supported]" in research.brief(done["ref"])
    for bad in ({"claim": 0, "label": "great"}, {"claim": 9, "label": "supported"},
                {"claim": 0, "label": "supported", "scores": {"support": 2}}, {"claim": 0, "scores": {"overall": 0.5}}):
        with pytest.raises(store.KnowledgeError):
            research.set_verdicts(done["ref"], [bad])
    assert set(research.VERDICTS) == {"supported", "partially_supported", "contradicted", "derived", "inferred", "not_found", "unverifiable"}
    # 判定つきで渡した主張も検査して保存される
    again = research.save(question="Q2", answer="a", evidence=[_web()],
                          claims=[{"text": "t", "evidence": ["e1"], "verdict": {"label": "unverifiable"}}])
    assert research.get(again["ref"])["claims"][0]["verdict"]["label"] == "unverifiable"
    with pytest.raises(store.KnowledgeError):
        research.save(question="Q3", answer="a", evidence=[_web()], claims=[{"text": "t", "evidence": [], "verdict": {"label": "x"}}])


def test_cross_search_finds_research_by_its_after_write_index():
    """串刺し検索（unified_search）: 調査は intake.write の after_write で索引に入り、種類 research の行として出る。"""
    import asyncio

    from app.knowledge import search_index, unified_search as U

    search_index._state.update(checked=0.0, path="")
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)
    U._result_cache.clear()
    done = research.save(question="給電の位置ずれの影響", answer=ANSWER, evidence=[_web()])
    out = asyncio.run(U.search(U.Params(q="位置ずれ", rerank=False, translate=False, noesis=False), use_cache=False))
    hit = next((i for i in out["items"] if i.get("local_ref") == done["ref"]), None)
    assert hit is not None
    assert hit.get("type") == "research" or hit.get("category") == "research", hit


def test_deep_verification_verdicts_land_in_saved_research(monkeypatch):
    """目的: Deep の検証の段（research_verify）の判定が、保存した調査（research.set_verdicts）の主張へ入り読み出せる。
    根拠: PR #893 を #891 の保存へつなぐ（新しい経路を作らず、from_chat → write_verdicts の 1 本）。評価: 隔離 data・外への取得なし。
    対象: feature:knowledge, file:backend/app/workflows/chat_persist.py"""
    from app.workflows import chat_persist as cp

    monkeypatch.setattr(cp, "_is_confidential_conv", lambda conv_id: False)
    srcs = [{"reference_id": "R1", "title": "給電の効率", "url": "https://example.com/a", "excerpt_preview": PAGE[:60]}]
    buf = {"content": ANSWER + "。" * 80, "meta": {"sources": srcs, "research": {"verification": {"claims": [
        {"id": "c1", "text": "位置ずれが 5 mm を超えると効率が下がる", "verdict": "supported", "reasons": [],
         "facets": {"support": 1.0, "source_reliability": 0.9, "technical_accuracy": "unchecked", "applicability": "ok"}}]}}}}
    out = cp._save_deep_research("c1", "給電は？", buf)
    assert out and out["written"] == len(research.get(out["ref"])["claims"])   # 全部の主張へ判定か not_checked が付く
    got = research.get(out["ref"])
    labels = [c["verdict"]["label"] for c in got["claims"]]
    assert labels[0] == "supported" and got["claims"][0]["verdict"]["by"] == "deep_research_verify"
    assert "[判定: supported]" in research.brief(out["ref"])
