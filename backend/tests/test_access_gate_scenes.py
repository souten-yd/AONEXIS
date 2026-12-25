"""守る資料の関所（利用者の決まり R1〜R4）× 知識の入口の場面の試験。

目的:
- 決まり R1（ローカルは無制限・prohibited も）・R2（外部は守る資料を引けない）・R4（自分の特許の案件とアイデアは鍵があるときだけ）を、
  知識の入口（串刺し検索・チャットの検索道具＝context.search_and_build・MCP の knowledge_search・Deep Research の情報源・
  Nexarch のリーダー・特許の AI 支援）ごとに、同じ資料の組で確かめる。
- 資料の区分（public / protected / patent_idea）× 呼び手の区分（human / local / external）× 会話の鍵（無し / 有り）の表を
  1 か所（access_rules.json＝表）が決めること、表を差し替えたら判定が変わること。
根拠: 2026-12-20 利用者の決まり（~/ControlDeck-評価/配線の統廃合-20261220/設計-守る資料の関所.md）。棚卸し D-protection.md。
  「今の動きを固めてから寄せる」ため、最初の版は今の動きを書き、決まりと食い違う所は xfail(strict) で記録した。寄せたあとは外している。
- カテゴリの表（資料 → 区分。access_rules.json の categories・管理者が設定で変える）: 既定の表が今までの判定と同じこと、行を変えると区分と検索の結果が変わること、
  AI 利用不可を緩める変更は確認が要ること、不正な表は 422、変更は監査に残ること（2026-12-20 利用者「公開、非公開の判定をカテゴリごとに設定で変更できるように」）。
対象: api:GET /knowledge/access-rules, api:PUT /knowledge/access-rules, api:DELETE /knowledge/access-rules, file:backend/app/knowledge/access_gate.py, file:backend/app/knowledge/unified_search.py, file:backend/app/knowledge/context.py,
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


def test_deep_research_without_lock_leaves_protected_out_and_says_so(corpus):
    """目的: 鍵の無い会話の調査に、守る資料を出さない。
    根拠: 調査の検索は子の task で動き、読んだ後に付ける鍵が親へ届かない。守る資料を読んだ調査が、そのまま Web を調べ続け、会話も秘密にならなかった（2026-12-25 点検）。
    対象: research_tools.knowledge_search・unified_search.Params.exclude_protected。評価: 1 件も出ず、入れていないと知らせる。ほかの資料は出る。鍵のある会話では出て、知らせは付かない。"""
    from app.workflows import research_tools

    notes: list[str] = []
    got = _names(corpus, {g["meta"]["ref"] for g in asyncio.run(research_tools.knowledge_search(WORD, consumer="local", locked=False, notes=notes))})
    assert "public" in got and not got & {"book", "idea", "standard", "prohibited"} and notes == [research_tools.PROTECTED_LEFT_OUT]
    asyncio.run(research_tools.knowledge_search(WORD, consumer="local", locked=True, notes=(quiet := [])))
    assert quiet == []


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


# ---- カテゴリの表（資料 → 区分）。管理者が設定で変える（2026-12-20） ----

def _classes(corpus) -> dict[str, str]:
    from app.knowledge import access_gate, store

    out = {}
    for name, ref in corpus.items():
        shard, _, doc_id = ref.partition(":")
        row = store.connect(shard).execute(
            "SELECT d.*, col.name AS collection FROM documents d JOIN collections col ON col.id=d.collection_id WHERE d.id=?", (int(doc_id),)).fetchone()
        out[name] = access_gate.classify({**dict(row), "shard": shard})
    return out


def test_default_category_table_keeps_todays_classification(corpus):
    """既定のカテゴリの表は、表にする前の判定（policy_sheet.access_class）と同じ区分を返す。"""
    assert _classes(corpus) == {"public": "public", "book": "protected", "prohibited": "license_prohibited", "standard": "protected",
                                "foreign_patent": "protected", "idea": "patent_idea"}


def test_default_categories_end_with_catch_all_and_use_known_facts():
    from app.knowledge import access_gate

    rows = access_gate.default_categories()
    assert [r["id"] for r in rows][:3] == ["license-prohibited", "own-idea-case", "patent-screen-private"]      # ライセンスで禁止は一番上
    assert rows[-1]["id"] == "public" and rows[-1]["when"] == {} and access_gate.validate_categories(rows)[1] == []
    assert all(r["label"] and r["why"] for r in rows)


def test_default_concrete_categories_equal_the_old_four_way_rule_for_every_fact_combination():
    """既定の細かいカテゴリの行は、表にする前の判定（禁止→案件→守る→公開）と、事実のすべての組み合わせで同じ区分を返す。
    根拠: 2026-12-20 司令塔「既定の値は今と同じ判定になるように」。行を足し・分けても、既定の動きを変えない。
    規格の分野だけは意図して変えた（公開の規格＝米国政府の著作物は公開、購入・不明・期限切れは AI 利用不可）ので別の試験で確かめる。"""
    import itertools

    from app.knowledge import access_gate

    cats = access_gate.default_categories()
    n = 0
    for shard, kind, coll, sens, ai, prot, idea in itertools.product(
            ("general", "patents", "news", ""), ("", "idea", "case", "book", "patent_literature"),
            ("patent-literature", "books", "x"), ("public", "confidential"), ("allowed", "local_only", "prohibited"),
            (True, False), (True, False)):
        facts = {"shard": shard, "kind": kind, "collection": coll, "sensitivity": sens, "ai_use": ai, "protected": prot, "patent_idea": idea,
                 "store_fulltext": True, "us_gov_open": False, "noncommercial_open": False, "bound": False, "collection_kind": "", "collection_sensitivity": ""}
        old = "license_prohibited" if ai == "prohibited" else "patent_idea" if (idea or kind in ("idea", "case")) else "protected" if prot else "public"
        got = access_gate.match_category(facts, cats)
        # 種類が idea / case のとき patent_idea の事実も真になる（入口の方針が同じ）。facts_of と同じ前提で比べる
        if kind in ("idea", "case"):
            facts["patent_idea"] = True
        assert got is not None and got["class"] == old, (facts, got and got["id"], old)
        n += 1
    assert n == 4 * 5 * 3 * 2 * 3 * 2 * 2


def test_changing_a_category_row_changes_class_and_search(corpus):
    """行の区分を変えると、区分と検索の結果が変わる（コードは変えない）。買った本（protected）を「自分の案件」にすると、鍵の無い会話では出なくなる。"""
    from app.knowledge import access_gate

    assert "book" in _names(corpus, _search("local", locked=False))
    cats = access_gate.default_categories()
    cats.insert(0, {"id": "books-mine", "label": "買った本を案件扱い", "when": {"collection": "books", "ai_use": "local_only"}, "class": "patent_idea"})
    cats.insert(0, {"id": "pub-closed", "label": "公開の資料集を守る側へ", "when": {"collection": "pub"}, "class": "protected"})
    rules = access_gate.default_rules()
    rules["categories"] = cats
    access_gate.set_rules_for_test(rules)
    try:
        assert _classes(corpus)["book"] == "patent_idea" and _classes(corpus)["prohibited"] == "license_prohibited"
        assert "book" not in _names(corpus, _search("local", locked=False)) and "book" in _names(corpus, _search("local", locked=True))
        assert access_gate.is_protected_collection("pub")      # 資料集の単位の関所（LLM を呼ぶ前）も同じ表で決まる
    finally:
        access_gate.set_rules_for_test(None)
    assert _classes(corpus)["book"] == "protected" and "book" in _names(corpus, _search("local", locked=False))
    assert not access_gate.is_protected_collection("pub")


def test_patents_private_rows_can_be_made_patent_idea_by_table(corpus):
    """例（特許の公開でない資料を全部「自分の案件」にする）は、表の行を足すだけで効く。ほかの分野・区分でも同じ仕組み。"""
    from app.knowledge import access_gate

    cats = access_gate.default_categories()
    cats.insert(1, {"id": "patents-private", "label": "特許の公開でない資料", "when": {"shard": "patents", "sensitivity": {"not": "public"}}, "class": "patent_idea"})
    rules = access_gate.default_rules()
    rules["categories"] = cats
    access_gate.set_rules_for_test(rules)
    try:
        assert _classes(corpus)["foreign_patent"] == "patent_idea"
        assert "foreign_patent" not in _names(corpus, _search("local", locked=False))
        assert "foreign_patent" in _names(corpus, _search("local", locked=True))
    finally:
        access_gate.set_rules_for_test(None)


def test_invalid_category_tables_are_rejected_and_fall_back_to_defaults():
    from app.knowledge import access_gate

    ok = access_gate.default_categories()
    bad_tables = {
        "unknown class": [{"id": "a", "when": {}, "class": "secret"}],
        "unknown fact": [{"id": "a", "when": {"colour": "red"}, "class": "public"}] + ok[-1:],
        "unknown value": [{"id": "a", "when": {"shard": "zzz"}, "class": "public"}] + ok[-1:],
        "no catch-all": ok[:-1],
        "duplicate id": [ok[0], ok[0]] + ok[-1:],
        "empty": [],
        "flag not bool": [{"id": "a", "when": {"protected": "yes"}, "class": "public"}] + ok[-1:],
    }
    for name, rows in bad_tables.items():
        assert access_gate.validate_categories(rows)[1], name
        table, problems = access_gate.validate({**access_gate.default_rules(), "categories": rows})
        assert problems and table["categories"] == ok, name       # 1 つでも問題があれば表ごと既定へ（抜けた行で公開に倒さない）


def test_unmatched_document_is_protected_not_public():
    from app.knowledge import access_gate

    only = [{"id": "x", "when": {"shard": "news"}, "class": "public"}]
    assert access_gate.match_category({"shard": "general"}, only) is None
    rules = access_gate.default_rules()
    rules["categories"] = only
    table, problems = access_gate.validate(rules)
    assert problems and table["categories"] == access_gate.default_categories()


def test_access_rules_api_requires_admin_validates_confirms_and_audits(corpus, admin_client):
    from app.database import SessionLocal
    from app.knowledge import access_gate
    from app.models import AuditLog
    from tests.conftest import CSRF_HEADERS

    c = admin_client
    assert c.get("/api/v1/knowledge/access-rules").status_code == 200
    rep = c.get("/api/v1/knowledge/access-rules").json()
    by_id = {r["id"]: r["count"] for r in rep["categories"]}
    assert by_id["license-prohibited"] == 1 and by_id["own-idea-case"] == 1 and by_id["standards-allowed-other"] == 1 and by_id["books-local-only"] == 1
    assert by_id["patents-private-other"] == 1 and by_id["general-public"] == 1 and by_id["news"] == 0 and by_id["public"] == 0      # 件数 0 の行も出る
    assert sum(by_id.values()) == 6 and rep["total"] == 6 and len(rep["categories"]) == 20
    assert [x["id"] for x in rep["classes"]] == ["public", "protected", "patent_idea", "license_prohibited"] and rep["override"] is False
    assert [x["label"] for x in rep["classes"]] == ["公開", "守る資料", "自分の案件", "AI 利用不可"] and all(x["hint"] for x in rep["classes"])

    def put(cats, **extra):
        return c.put("/api/v1/knowledge/access-rules", json={"categories": cats, **extra}, headers=CSRF_HEADERS)

    try:
        cats = rep["categories"]
        bad = put([{"id": "x", "when": {"shard": "zzz"}, "class": "public"}])
        assert bad.status_code == 422 and bad.json()["detail"]["problems"]
        assert not access_gate.override_path().exists()
        # 守る資料の本を公開にする（AI 利用不可は緩めない）→ 通る・件数が動く・監査
        moved = [{**r} for r in cats]
        moved.insert(0, {"id": "books-open", "label": "本", "when": {"collection": "books", "ai_use": "local_only"}, "class": "patent_idea"})
        assert len(moved) == 21
        ok = put(moved)
        assert ok.status_code == 200, ok.text
        assert {r["id"]: r["count"] for r in ok.json()["categories"]}["books-open"] == 1 and ok.json()["override"] is True
        with SessionLocal() as db:
            row = db.query(AuditLog).filter(AuditLog.action == "knowledge.access_rules.change").order_by(AuditLog.id.desc()).first()
        assert row is not None and "books-open" in str(row.__dict__)
        # AI 利用不可を緩める（license_prohibited の行を protected に）→ 確認が無いと 409、確認つきで通る
        lowered = [{**r, "class": "protected"} if r["id"] == "license-prohibited" else r for r in moved]
        refused = put(lowered)
        assert refused.status_code == 409 and refused.json()["detail"]["need_confirmation"] and refused.json()["detail"]["reasons"]
        assert access_gate.classify({"ai_use": "prohibited", "sensitivity": "confidential"}) == "license_prohibited"
        assert put(lowered, confirm_license_downgrade=True).status_code == 200
        assert access_gate.classify({"ai_use": "prohibited", "sensitivity": "confidential"}) == "protected"
        # 規則の表の側（license_prohibited の local を allow）も同じく確認が要る
        rules = rep["rules"]
        loose = {**rules, "license_prohibited": {**rules["license_prohibited"], "local": "allow"}}
        assert c.put("/api/v1/knowledge/access-rules", json={"rules": loose}, headers=CSRF_HEADERS).status_code == 409
    finally:
        r = c.delete("/api/v1/knowledge/access-rules", headers=CSRF_HEADERS)
        assert r.status_code == 200 and r.json()["override"] is False
        access_gate.reload()
    assert access_gate.classify({"ai_use": "prohibited", "sensitivity": "confidential"}) == "license_prohibited"


def test_route_verify_categories_check_passes_and_catches_a_stray_reader(tmp_path):
    """route-verify の knowledge-gate:categories が、今の木で合格し、関所の外が表を読む・判定の部品を呼ぶ木では不合格になる。"""
    import shutil
    from pathlib import Path

    from app import route_verify as rv

    assert all(f.ok for f in rv.check_categories_in_gate())
    repo = Path(rv.REPO)
    root = tmp_path / "repo"
    (root / "backend" / "app" / "knowledge").mkdir(parents=True)
    for rel in ("knowledge/access_rules.json", "knowledge/policy_sheet.py"):
        shutil.copy(repo / "backend" / "app" / rel, root / "backend" / "app" / rel)
    (root / "backend" / "app" / "stray.py").write_text(
        'import json\nfrom app.knowledge import mine\nROW = json.load(open("access_rules.json"))\n'
        'def f(d):\n    return mine.match_category(d)\n', encoding="utf-8")
    found = {f.check: f for f in rv.check_categories_in_gate(root)}
    assert found["knowledge-gate:categories-reader"].ok is False
    assert rv.judge_calls_outside_gate(root / "backend" / "app" / "stray.py")


def test_route_verify_refuses_a_second_road_to_the_local_check(tmp_path):
    """手元か外部か・実行元の本人確認を caller_tier を通さず直に呼ぶファイルは、route-verify の knowledge-gate:judge-exception で不合格になる。
    今の木には 1 つも無い（2026-12-23 に既知の例外 5 件を caller_tier へ寄せて 0 件にした。また別の道を増やさないため）。"""
    from app import route_verify as rv

    assert rv.judge_exception_files() == {}
    (tmp_path / "backend" / "app").mkdir(parents=True)
    (tmp_path / "backend" / "app" / "stray.py").write_text(
        "import asyncio\nfrom app.security import chat_local, offline\nasync def f(b, m):\n"
        "    await asyncio.to_thread(chat_local.registered, b, m)\n    return offline.local_target(b, m)\n", encoding="utf-8")
    assert rv.judge_exception_files(tmp_path) .keys() == {"backend/app/stray.py"}


def test_export_refusal_is_decided_by_the_category_table_and_export_purpose(corpus):
    """書き出しの可否は、資料集の中の文書の区分（表）× 用途 export の表で決まる（collection_has_protected_docs）。
    今の動きからの変更: 一般の分野で local_only / prohibited の文書だけを含む資料集も、書き出しを断る（買った本の中身を外へ出さないため）。
    空の規格の資料集は、文書が無いので断らない。表を変えれば結果が変わる。"""
    from app.knowledge import access_gate, store

    store.create_collection("empty-std", shard="standards", kind="standard", sensitivity="confidential")
    refused = {name: access_gate.collection_has_protected_docs(store.find_collection(name)) for name in ("pub", "books", "mine", "others", "std", "empty-std")}
    assert refused == {"pub": False, "books": True, "mine": True, "others": True, "std": True, "empty-std": False}
    cats = access_gate.default_categories()
    cats.insert(0, {"id": "books-open", "label": "本", "when": {"collection": "books"}, "class": "public"})
    rules = access_gate.default_rules()
    rules["categories"] = cats
    access_gate.set_rules_for_test(rules)
    try:
        assert access_gate.collection_has_protected_docs(store.find_collection("books")) is False
    finally:
        access_gate.set_rules_for_test(None)


# ---- 行ごとの詳細設定（取得の処理と保護の方針）。区分は雛形、行が項目ごとに上書きする（2026-12-20） ----

def _table_with(*rows):
    """既定の表の先頭へ行を足した規則の表（set_rules_for_test へ渡す）。"""
    from app.knowledge import access_gate

    table = access_gate.default_rules()
    table["categories"] = list(rows) + table["categories"]
    return table


def _row(id, when, cls="public", processing=None, protection=None):
    return {"id": id, "label": id, "when": when, "class": cls, "processing": processing or {}, "protection": protection or {}, "why": "試験", "basis": ""}


def test_standards_initial_values_follow_the_license_verdict(corpus):
    """規格の初期値: 購入・不明・期限切れ＝AI 利用不可（埋め込み・LLM・VLM・Noesis・書き出しなし）／米国政府の公開規格＝公開で全部可。
    根拠: 2026-12-20 利用者「規格については初期設定を適切なものとし」。docs/standards-license-policy.md・standards_license.evaluate の判定。"""
    from app.knowledge import policy_sheet as ps, standards_license as sl

    def decide(lic):
        return ps.decide(ps.Facts(kind="standard", shard="standards", collection_sensitivity="confidential", license=lic))

    for name, lic in {"購入": sl.LicenseRecord("ISO 9001:2015", "purchase"), "不明": sl.LicenseRecord("X", "unknown"),
                      "期限切れ": sl.LicenseRecord("IEC 61000", "organisation_contract", reviewer="r", reviewed_on="2020-01-01", permission_ref="p",
                                                 storage="shared_server", ai_use="allowed")}.items():
        d = decide(lic)
        assert d.ai_use == "prohibited", name
        assert (d.embed, d.local_llm, d.local_vlm, d.cloud_llm, d.noesis_sync, d.noesis_query, d.export) == (False, False, False, "no", "no", False, False), name
    gov = decide(sl.LicenseRecord("AC 25.1309-1B", "us_gov_public"))
    assert (gov.ai_use, gov.sensitivity, gov.protected, gov.store_fulltext) == ("allowed", "public", False, True)
    assert (gov.embed, gov.local_llm, gov.local_vlm, gov.cloud_llm, gov.noesis_sync, gov.noesis_query, gov.export) == (True, True, True, "yes", "public", True, True)


def test_registered_standards_are_classified_by_the_default_table(corpus):
    """実際に登録した規格: 購入＝license_prohibited・米国政府の公開規格＝public（外部のモデルにも出る）。"""
    import asyncio

    from app.knowledge import access_gate, standards, store

    standards.ensure_collection()
    asyncio.run(standards.register(designation="ISO 26262-6:2018", title="functional safety", instrument="purchase", text="購入の本文 " + WORD))
    asyncio.run(standards.register(designation="AC 20-115D", title="Airborne Software", instrument="us_gov_public", text="公開の規格の本文 " + WORD * 40))
    conn = store.connect("standards")
    rows = {r["ext_id"] or r["title"]: dict(r) for r in conn.execute("SELECT d.*, c.name AS collection FROM documents d JOIN collections c ON c.id=d.collection_id")}
    by_title = {r["title"]: {**r, "shard": "standards"} for r in rows.values()}
    classes = {t: access_gate.classify(d) for t, d in by_title.items() if "ISO 26262" in t or "AC 20-115D" in t or "Airborne" in t or "functional" in t}
    assert sorted(classes.values()) == ["license_prohibited", "public"], classes
    gov = next(d for t, d in by_title.items() if classes.get(t) == "public")
    assert access_gate.decide(gov, tier="external", locked=False).visible is True
    assert access_gate.processing_of(gov)["noesis_sync"] == "public"


def test_row_processing_overrides_take_effect_in_intake_and_later_stages(corpus):
    """行の「取得の処理」の上書きが、取り込み（保存・埋め込み・全文検索）と後の段（手元の VLM・Noesis への同期）に効く。区分は雛形。"""
    from app.knowledge import access_gate, intake, noesis_migrate, pdf_tables, store

    for name in ("p-default", "p-nostore", "p-noembed", "p-nofts", "p-novlm", "p-nosync"):
        store.create_collection(name, shard="general", sensitivity="public")
    table = _table_with(
        _row("t-nostore", {"collection": "p-nostore"}, processing={"store_fulltext": False}),
        _row("t-noembed", {"collection": "p-noembed"}, processing={"embed": False}),
        _row("t-nofts", {"collection": "p-nofts"}, processing={"fts": False}),
        _row("t-novlm", {"collection": "p-novlm"}, processing={"local_vlm": False}),
        _row("t-nosync", {"collection": "p-nosync"}, processing={"noesis_sync": "no"}))
    access_gate.set_rules_for_test(table)
    try:
        base = intake.admit("p-default")
        assert base.store_fulltext and base.embed_allowed and base.fts_allowed and pdf_tables.vlm_permitted(base)
        assert intake.admit("p-nostore").store_fulltext is False and intake.admit("p-nostore").embed_allowed is False
        assert intake.admit("p-noembed").embed_allowed is False and intake.admit("p-noembed").store_fulltext is True
        assert pdf_tables.vlm_permitted(intake.admit("p-novlm")) is False
        no_fts = intake.admit("p-nofts")
        assert no_fts.fts_allowed is False
        before = store.connect("general").execute("SELECT count(*) FROM chunks_fts").fetchone()[0]
        intake.write(no_fts, [store.NewChunk("全文検索に入れない断片")], title="索引なし")
        intake.write(base, [store.NewChunk("全文検索に入れる断片")], title="索引あり")
        assert store.connect("general").execute("SELECT count(*) FROM chunks_fts").fetchone()[0] == before + 1
        row = {"ckind": "general", "sensitivity": "public", "ai_use": "allowed", "meta": "{}", "cname": "p-nosync", "csens": "public"}
        assert noesis_migrate.classify({**row, "cname": "p-default"}) is None
        assert noesis_migrate.classify(row) == "noesis_sync_off"
    finally:
        access_gate.set_rules_for_test(None)


def test_row_protection_overrides_take_effect_in_search_and_export(corpus):
    """行の「保護の方針」（呼び手 × 用途の上書き）が、検索（外部・手元）と書き出しに効く。区分の雛形はそのまま。"""
    from app.knowledge import access_gate, store

    table = _table_with(
        _row("t-book-external-ok", {"collection": "books"}, "protected", protection={"llm_context": {"external": "allow"}}),
        _row("t-std-local-deny", {"collection": "std"}, "protected", protection={"llm_context": {"local": "deny"}}),
        _row("t-pub-no-export", {"collection": "pub"}, "public", protection={"export": {"external": "deny"}}))
    access_gate.set_rules_for_test(table)
    try:
        assert "book" in _names(corpus, _search("cloud")) and "standard" not in _names(corpus, _search("local", locked=True))
        assert "standard" in _names(corpus, _search("human"))
        assert access_gate.collection_has_protected_docs(store.find_collection("pub")) is True
    finally:
        access_gate.set_rules_for_test(None)
    assert "book" not in _names(corpus, _search("cloud")) and "standard" in _names(corpus, _search("local", locked=True))
    assert access_gate.collection_has_protected_docs(store.find_collection("pub")) is False


def test_class_is_a_preset_and_row_overrides_win_item_by_item():
    from app.knowledge import access_gate

    plain = {"processing": {}}
    assert access_gate.effective_processing(plain, "license_prohibited")["embed"] is False
    assert access_gate.effective_processing(plain, "public")["embed"] is True
    assert access_gate.effective_processing({"processing": {"embed": True}}, "license_prohibited") == {
        **access_gate.presets()["license_prohibited"], "embed": True}
    assert access_gate.effective_action("protected", "external", "llm_context", {"protection": {"llm_context": {"external": "allow"}}}) == "allow"
    assert access_gate.effective_action("protected", "local", "llm_context", {"protection": {"llm_context": {"external": "allow"}}}) == "allow_and_lock"
    problems = access_gate.validate_categories([_row("a", {}, processing={"embed": "yes", "zzz": True}, protection={"llm_context": {"mars": "allow"}, "nope": {}})])[1]
    assert len(problems) >= 4


def test_default_table_keeps_todays_use_decisions_except_standards():
    """使い道（保存・埋め込み・手元の LLM／VLM・クラウド・Noesis・書き出し）の既定は、使い道の表（旧 USE）を取り除く前と、規格以外の全組み合わせで同じ。
    旧 policy_sheet の凍結した写し（tests/old_policy_sheet_reference.py）と、事実の全組み合わせで突き合わせる。"""
    import itertools
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).parent))
    import old_policy_sheet_reference as old

    from app.knowledge import policy_sheet as new

    fields = ("embed", "local_vlm", "local_llm", "cloud_llm", "noesis_sync", "noesis_query", "export", "protected", "store_fulltext", "sensitivity", "ai_use")
    n = 0
    for kind, shard, csens, ckind, rs, rai, nc, bo, bt in itertools.product(
            ("document", "patent_literature", "news", "public_source", "conversation", "research", "web_source", "idea", "case", "book", "paper",
             "public_domain", "attachment"),
            ("general", "patents", "news"), ("public", "confidential"), ("", "conversation"), (None, "public"), (None, "local_only"),
            (False, True), (False, True), ("", "x")):
        kw = dict(kind=kind, shard=shard, collection_sensitivity=csens, collection_kind=ckind, requested_sensitivity=rs, requested_ai_use=rai,
                  noncommercial_open=nc, bibliography_only=bo, bound_to=bt)
        try:
            a, b = new.decide(new.Facts(**kw)), old.decide(old.Facts(**kw))
        except ValueError:
            continue
        for f in fields:
            assert getattr(a, f) == getattr(b, f), (f, kw, getattr(a, f), getattr(b, f))
        n += 1
    assert n > 1500
    # 古い文書（方針なし）を列から読み替える legacy も同じ
    for shard, sens, ai in itertools.product(("general", "patents", "news", "standards", ""), ("public", "confidential"), ("allowed", "local_only", "prohibited")):
        doc = {"shard": shard, "sensitivity": sens, "ai_use": ai}
        a, b = new.read(doc), old.read(doc)
        if shard == "standards":
            continue
        for f in ("embed", "local_llm", "cloud_llm", "noesis_query", "export", "protected"):
            assert a[f] == b[f], (f, doc)


def test_loosening_overrides_need_confirmation_and_are_audited(corpus, admin_client):
    from app.database import SessionLocal
    from app.knowledge import access_gate
    from app.models import AuditLog
    from tests.conftest import CSRF_HEADERS

    c = admin_client
    rep = c.get("/api/v1/knowledge/access-rules").json()
    assert all(r["custom"] is False for r in rep["categories"]) and rep["presets"]["public"]["processing"]["embed"] is True
    assert rep["presets"]["protected"]["protection"]["llm_context"]["external"] == "deny"
    assert [k["id"] for k in rep["processing_keys"]] == ["store_fulltext", "fts", "embed", "local_vlm", "noesis_sync", "noesis_query"]

    def put(rows, **kw):
        return c.put("/api/v1/knowledge/access-rules", json={"categories": rows, **kw}, headers=CSRF_HEADERS)

    def edit(rows, rid, **changes):
        return [{**r, **changes} if r["id"] == rid else r for r in rows]

    cats = rep["categories"]
    try:
        # 緩める上書き（守る資料を外部へ出す・AI 利用不可の埋め込みを入に・守る資料を Noesis へ）は理由つきの確認が要る
        for rid, change in (("books-local-only", {"protection": {"llm_context": {"external": "allow"}}}),
                            ("license-prohibited", {"processing": {"embed": True}}),
                            ("books-local-only", {"processing": {"noesis_sync": "vault"}})):
            r = put(edit(cats, rid, **change))
            assert r.status_code == 409 and r.json()["detail"]["reasons"], (rid, change, r.text)
        assert not access_gate.override_path().exists()
        # 締める上書き（取得の処理を切る）は確認なしで通る・custom の印・監査に変わった項目
        ok = put(edit(cats, "general-public", processing={"embed": False, "fts": False}))
        assert ok.status_code == 200, ok.text
        assert {r["id"]: r["custom"] for r in ok.json()["categories"]}["general-public"] is True
        with SessionLocal() as db:
            row = db.query(AuditLog).filter(AuditLog.action == "knowledge.access_rules.change").order_by(AuditLog.id.desc()).first()
        assert "categories.general-public.processing.embed: None->False" in str(row.__dict__)
        # 確認つきなら緩められる（止めはしない）
        assert put(edit(cats, "books-local-only", protection={"llm_context": {"external": "allow"}}), confirm_license_downgrade=True).status_code == 200
        assert put(edit(cats, "general-public", processing={"embed": "yes"})).status_code == 422
        assert put(edit(cats, "general-public", protection={"llm_context": {"external": "maybe"}})).status_code == 422
    finally:
        c.delete("/api/v1/knowledge/access-rules", headers=CSRF_HEADERS)
        access_gate.reload()
