"""守る資料の関所（利用者の決まり R1〜R4）× 知識の入口の場面の試験。

目的:
- 決まり R1（ローカルは無制限・prohibited も）・R2（外部は守る資料を引けない）・R4（自分の特許の案件とアイデアは鍵があるときだけ）を、
  知識の入口（串刺し検索・チャットの検索道具＝context.search_and_build・MCP の knowledge_search・Deep Research の情報源・
  Nexarch のリーダー・特許の AI 支援）ごとに、同じ資料の組で確かめる。
- 資料の区分（public / protected / patent_idea）× 呼び手の区分（human / local / external）× 会話の鍵（無し / 有り）の表を
  1 か所（access_rules.json＝表）が決めること、表を差し替えたら判定が変わること。
根拠: 2026-12-20 利用者の決まり（~/ControlDeck-評価/配線の統廃合-20261220/設計-守る資料の関所.md）。棚卸し D-protection.md。
  「今の動きを固めてから寄せる」ため、最初の版は今の動きを書き、決まりと食い違う所は xfail(strict) で記録した。寄せたあとは外している。
対象: file:backend/app/knowledge/access_gate.py, file:backend/app/knowledge/unified_search.py, file:backend/app/knowledge/context.py,
  file:backend/app/knowledge/protection.py
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import data_dir

WORD = "静電気試験"


@pytest.fixture(autouse=True)
def corpus(monkeypatch):
    """同じ語を含む資料を、区分ごとに 1 件ずつ置く。"""
    from app.knowledge import context, federated, search_index, storage, store, unified_search as U

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    search_index._state.update(checked=0.0, path="")
    for cache in (U._embed_cache, U._result_cache, U._noesis_late, U._translations):
        cache.clear()
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(federated, "enabled", lambda: False)

    store.create_collection("pub", shard="general", sensitivity="public")
    store.create_collection("books", shard="general", sensitivity="confidential")
    store.create_collection("mine", shard="patents", kind="patent", sensitivity="confidential")
    store.create_collection("others", shard="patents", kind="patent", sensitivity="confidential")
    store.create_collection("std", shard="standards", kind="standard", sensitivity="confidential")
    docs = {
        "public": ("pub", {"ai_use": "allowed", "sensitivity": "public"}, None),
        "book": ("books", {"ai_use": "local_only"}, None),
        "prohibited": ("books", {"ai_use": "prohibited"}, None),
        "standard": ("std", {"ai_use": "allowed"}, None),
        "foreign_patent": ("others", {"ai_use": "allowed"}, None),
        # 自分のアイデア: 入口が付ける印（policy.kind=idea）。列は local_only・機密
        "idea": ("mine", {"ai_use": "local_only"},
                 {"policy": {"v": 1, "kind": "idea", "shard": "patents", "sensitivity": "confidential", "ai_use": "local_only",
                             "protected": True, "store_fulltext": True, "sensitivity_kept": False, "decided_by": "intake"}}),
    }
    refs: dict[str, str] = {}
    for name, (col, kw, meta) in docs.items():
        r = store.add_document(col, [store.NewChunk(f"{name} の {WORD} について。")], title=f"{name} 資料 {WORD}", body=f"{name} の {WORD}",
                               meta=meta, identifiers=[], **kw)
        shard = store.find_collection(col).shard
        refs[name] = f"{shard}:{r['doc_id']}"
    yield refs
    store._schema_ready.clear()


def _search(consumer: str, **kw):
    from app.knowledge import unified_search as U

    p = U.Params(q=WORD, rerank=False, translate=False, noesis=False, consumer=consumer, per_page=30, **kw)
    out = asyncio.run(U.search(p, use_cache=False))
    return {i["local_ref"] for i in out["items"] if i["local_ref"]}


def _names(refs: dict[str, str], found: set[str]) -> set[str]:
    return {k for k, v in refs.items() if v in found}


PUBLIC_ONLY = {"public"}
LOCAL_UNLOCKED = {"public", "book", "standard", "foreign_patent"}      # prohibited はローカルにも出ない（2026-12-20 変更）。R4: idea は鍵が無いと出ない
LOCAL_LOCKED = LOCAL_UNLOCKED | {"idea"}
EVERYTHING = LOCAL_LOCKED | {"prohibited"}      # 人（画面）は読める


# ---- 串刺し検索（Knowledge 画面・MCP・Deep Research・開発の文脈の本体） ----

def test_human_sees_everything(corpus):
    assert _names(corpus, _search("human")) == EVERYTHING


def test_r2_external_sees_only_public(corpus):
    assert _names(corpus, _search("cloud")) == PUBLIC_ONLY


def test_r1_local_with_lock_sees_all_except_license_prohibited_and_includes_idea(corpus):
    assert _names(corpus, _search("local", locked=True)) == LOCAL_LOCKED


def test_r4_local_without_lock_does_not_see_patent_idea(corpus):
    assert _names(corpus, _search("local", locked=False)) == LOCAL_UNLOCKED


def test_r2_external_never_sees_even_with_lock(corpus):
    assert _names(corpus, _search("cloud", locked=True)) == PUBLIC_ONLY


# ---- チャットの検索道具・Nexarch のリーダー・特許の AI 支援（context.search_and_build を通る入口） ----

def _build(consumer: str, **kw):
    from app.knowledge import context

    built, ranked = asyncio.run(context.search_and_build(WORD, consumer=consumer, budget_chars=20000, **kw))
    return {s["ref"] for s in built.sources}, built


def test_chat_tool_local_full_scope_reaches_protected_without_lock(corpus):
    refs, _ = _build("local", exclude_protected=False, lexical_only=True, locked=False)
    assert {"book", "standard", "foreign_patent"} <= _names(corpus, refs)
    assert "idea" not in _names(corpus, refs) and "prohibited" not in _names(corpus, refs)


def test_chat_tool_local_locked_reaches_idea(corpus):
    refs, _ = _build("local", exclude_protected=False, lexical_only=True, locked=True)
    assert "idea" in _names(corpus, refs) and "prohibited" not in _names(corpus, refs)


def test_chat_tool_external_never_gets_protected(corpus):
    refs, built = _build("cloud", exclude_protected=True, lexical_only=False)
    assert _names(corpus, refs) <= PUBLIC_ONLY


def test_leader_knowledge_research_is_external(corpus):
    """Nexarch のリーダー（クラウドの CLI）は外部。守る資料は返らない。"""
    from app.commander import leader_mcp

    out = leader_mcp._knowledge_research(WORD)
    titles = " ".join(s["title"] for s in out.get("sources", []))
    assert "book 資料" not in titles and "standard 資料" not in titles and "idea 資料" not in titles and "prohibited 資料" not in titles


# ---- MCP の knowledge_search ----

def test_mcp_knowledge_search_is_external(corpus):
    from app.addons import agent_mcp

    out = asyncio.run(agent_mcp._run_knowledge({"query": WORD}))
    text = " ".join(out["lines"]) + out["text"]
    assert "public 資料" in text
    for name in ("book", "standard", "idea", "prohibited", "foreign_patent"):
        assert f"{name} 資料" not in text


# ---- Deep Research の情報源 ----

def test_deep_research_source_external_consumer_hides_protected(corpus):
    from app.workflows import research_tools

    got = asyncio.run(research_tools.knowledge_search(WORD, consumer="cloud"))
    refs = {g["meta"]["ref"] for g in got}
    assert _names(corpus, refs) == PUBLIC_ONLY


def test_deep_research_source_local_with_lock_reaches_protected(corpus):
    from app.workflows import research_tools

    got = asyncio.run(research_tools.knowledge_search(WORD, consumer="local", locked=True))
    assert {"book", "idea"} <= _names(corpus, {g["meta"]["ref"] for g in got}) and "prohibited" not in _names(corpus, {g["meta"]["ref"] for g in got})


# ---- 表（データ）を差し替えたら判定が変わる（R5） ----

def test_rule_table_override_changes_decision(corpus, tmp_path, monkeypatch):
    from app.knowledge import access_gate

    base = access_gate.decide({"ai_use": "local_only", "sensitivity": "confidential"}, tier="external", locked=False)
    assert base.visible is False
    rules = access_gate.default_rules()
    rules["rules"]["protected"]["external"] = "allow"
    access_gate.set_rules_for_test(rules)
    try:
        assert access_gate.decide({"ai_use": "local_only", "sensitivity": "confidential"}, tier="external", locked=False).visible is True
    finally:
        access_gate.set_rules_for_test(None)


# ---- 表の検査・上書き・監査（R5） ----

def test_validate_returns_defaults_and_problems_for_bad_tables():
    from app.knowledge import access_gate

    bad = {"rules": {"protected": {"external": "maybe", "local": "allow"}, "weird": {"local": "allow"}}, "purposes": {"zzz": "inherit"}}
    table, problems = access_gate.validate(bad)
    assert table["rules"]["protected"]["external"] == "deny" and table["rules"]["protected"]["local"] == "allow"      # 知らない値は既定へ・正しい値は採る
    assert any("maybe" in p for p in problems) and any("weird" in p for p in problems) and any("zzz" in p for p in problems)
    assert any("patent_idea" in p and "欠け" in p for p in problems)
    assert access_gate.validate(None) == (access_gate.default_rules(), [])


def test_override_file_wins_and_change_is_audited(corpus, client):
    from app.database import SessionLocal
    from app.knowledge import access_gate
    from app.models import AuditLog

    rules = access_gate.default_rules()
    rules["rules"]["patent_idea"]["local"] = "allow"
    with SessionLocal() as db:
        problems = access_gate.save_override(rules, db=db)
        rows = db.query(AuditLog).filter(AuditLog.action == "knowledge.access_rules.change").all()
    try:
        assert problems == [] and rows
        assert access_gate.action_for("patent_idea", "local") == "allow"
        assert _names(corpus, _search("local", locked=False)) >= {"idea"}      # 表だけで R4 が外れる
    finally:
        access_gate.override_path().unlink(missing_ok=True)
        access_gate.reload()
    assert access_gate.action_for("patent_idea", "local") == "require_lock"


# ---- 入口が印を付ける ----

def test_intake_marks_idea_and_patents_screen_documents_and_refuses_public_idea(corpus):
    from app.knowledge import access_gate, intake, store

    store.create_collection("ideas", shard="patents", kind="patent", sensitivity="confidential")
    out = intake.intake("ideas", [store.NewChunk("新しい冷却の発想")], kind="idea", title="冷却のアイデア")
    doc = store.connect("patents").execute("SELECT * FROM documents WHERE id=?", (out["doc_id"],)).fetchone()
    assert access_gate.classify({**dict(doc), "shard": "patents"}) == "patent_idea" and doc["ai_use"] == "local_only"
    out = intake.intake("ideas", [store.NewChunk("画面の文書")], kind="patent_literature", patent_idea=True, title="案件の文書")
    doc = store.connect("patents").execute("SELECT * FROM documents WHERE id=?", (out["doc_id"],)).fetchone()
    assert access_gate.classify({**dict(doc), "shard": "patents"}) == "patent_idea"
    with pytest.raises(store.KnowledgeError):
        intake.admit("ideas", kind="idea", public=True)


def test_migration_marks_existing_patents_screen_documents_only_when_applied(corpus):
    from app.knowledge import access_gate, patent_idea_migrate as mig, store

    store.create_collection("patent-literature", shard="patents", kind="patent", sensitivity="confidential")
    r = store.add_document("patent-literature", [store.NewChunk("古い案件の文書")], title="古い", ai_use="allowed", identifiers=[])
    ref = f"patents:{r['doc_id']}"

    def klass():
        row = store.connect("patents").execute("SELECT * FROM documents WHERE id=?", (r["doc_id"],)).fetchone()
        return access_gate.classify({**dict(row), "shard": "patents"})

    assert klass() == "protected"
    assert mig.run()["targets"] == 1 and klass() == "protected"          # 既定は確認だけ
    assert mig.run(apply=True)["applied"] == 1 and klass() == "patent_idea"
    assert mig.run(apply=True)["targets"] == 0                           # 冪等
    assert ref not in _search("local", locked=False)


def test_license_prohibited_is_its_own_class_denied_to_local_and_vector_index_but_changeable_by_table(corpus):
    """ライセンスで AI 利用が禁じられた資料（ai_use=prohibited）は、ローカルにも出さず埋め込みも作らない。人は画面で読める。
    根拠: 2026-12-20 利用者「規格の規約は AI への入力・利用全般を禁じる。ゲートウェイにて止めて良い」（R1 の prohibited は取り消し）。"""
    from app.knowledge import access_gate

    doc = {"ai_use": "prohibited", "sensitivity": "confidential"}
    assert access_gate.classify(doc) == "license_prohibited"
    for tier in ("local", "external"):
        for locked in (True, False):
            assert access_gate.decide(doc, tier=tier, locked=locked).visible is False
        assert access_gate.decide(doc, tier=tier, locked=True, purpose="vector_index").visible is False
    assert access_gate.decide(doc, tier="human").visible is True
    rules = access_gate.default_rules()
    rules["rules"]["license_prohibited"]["local"] = "allow"      # 契約などで許されたら表で変える
    access_gate.set_rules_for_test(rules)
    try:
        assert access_gate.decide(doc, tier="local", locked=False).visible is True
    finally:
        access_gate.set_rules_for_test(None)


def test_license_prohibited_only_for_the_licence_verdict_and_manual_marks(corpus):
    """license_prohibited に入るのは、規格のライセンスの判定（standards_license.evaluate が入口 intake で決めた ai_use=prohibited）と、
    利用者が資料ごとに手で付けた「AI 利用不可」だけ。購入した本（local_only）・公開の規格（FAA・判定で allowed）は入らない。
    根拠: 2026-12-20 利用者「規格だけですよね？」。本番の今は prohibited が 0 件（standards は allowed 11）。"""
    import asyncio

    from app.knowledge import access_gate, intake, standards, store

    standards.ensure_collection()
    asyncio.run(standards.register(designation="ISO 26262-6:2018", title="functional safety software", instrument="purchase", text="ISO の購入品の本文 " + WORD))
    asyncio.run(standards.register(designation="AC 20-115D", title="Airborne Software", instrument="us_gov_public", text="公開の規格の本文 " + WORD * 40))
    conn = store.connect("standards")
    rows = {r["title"]: dict(r) for r in conn.execute("SELECT * FROM documents")}
    conn.close()
    iso = next(v for k, v in rows.items() if "26262" in k or "safety" in k)
    faa = next(v for k, v in rows.items() if "20-115" in k or "Airborne" in k)
    assert iso["ai_use"] == "prohibited" and access_gate.classify({**iso, "shard": "standards"}) == "license_prohibited"
    assert faa["ai_use"] == "allowed"
    assert access_gate.classify({**faa, "shard": "standards"}) != "license_prohibited"
    assert access_gate.decide({**faa, "shard": "standards"}, tier="local", locked=True).visible is True
    assert access_gate.decide({**iso, "shard": "standards"}, tier="local", locked=True).visible is False
    book = {"ai_use": "local_only", "sensitivity": "confidential", "shard": "general"}
    assert access_gate.classify(book) == "protected"
    assert access_gate.decide(book, tier="local", locked=False).visible is True
    assert access_gate.classify({"ai_use": "prohibited", "sensitivity": "confidential", "shard": "general"}) == "license_prohibited"      # 手で付けた「AI 利用不可」
    # ライセンスの判定は関所の用途で読む（本文の保存・埋め込み）
    dec = access_gate.license_decision(__import__("app.knowledge.standards_license", fromlist=["x"]).LicenseRecord("ISO 26262-6:2018", "purchase"))
    assert access_gate.decide_license(dec, "vector_index") is False
