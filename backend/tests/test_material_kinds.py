"""資料の種類の語彙（knowledge/material_kinds）が、探す・資料・AI の重みの全部の入口で同じ表として読まれること。

目的: 種類の id・表示名・並び・どこから引くか（手元の分野／Noesis の ident の形）が 1 か所だけにあり、検索の type・資料の分類・
  search_weights（material_kind・INTENT_KINDS）がその表から導かれること。講座（ocw:）・参照コード（simref:）・ベンチマーク（simbench:）が
  「一般」と別の 1 つの種類にだけ出ること（講座が「一般」と「技術」の両方に出ていた不具合）。古い呼び名（types=tech）は 3 つの種類へ読み替わること。
  資料の一覧は、複数の種類を選べ、全部外すと全部になり、Noesis にだけある資料（題・種類・出どころ・家の中だけの印）も同じ表に並ぶこと。
評価: 表そのものと、API・関数の応答を確かめる（Noesis は読む口を差し替える。外へは出さない）。
対象: feature:knowledge, api:GET /api/v1/knowledge/material-kinds, api:GET /api/v1/knowledge/documents, file:backend/app/knowledge/material_kinds.py, file:backend/app/knowledge/noesis_catalog.py
根拠: 2026-12-13 利用者「探すの項目がめっちゃ増えてきてる。技術と知識とかほぼ同じことを言ってると思う。分けてる意味あるんですか？同じであれば統合してほしい。
  資料のところも、探すのところにないようなものもある。被っているものがあったら統一して、ユーザーに分かりやすくしてほしい」。
"""
from __future__ import annotations

import pytest

from app.knowledge import library, material_kinds, noesis_catalog, search_weights, unified_search


def test_one_table_feeds_every_consumer():
    ids = material_kinds.IDS
    assert ids == ("patent", "standard", "paper", "book", "lecture", "code_ref", "benchmark", "general", "research")      # 画面のチップの並び
    assert material_kinds.LABEL["code_ref"] == "参照コード" and material_kinds.LABEL["lecture"] == "講座"
    assert library.CATEGORIES == ids                                            # 資料の分類
    assert set(ids) <= set(unified_search.TYPES) and set(material_kinds.NEWS_TYPES) <= set(unified_search.TYPES)      # 検索の type
    assert unified_search.TYPES == material_kinds.SEARCH_TYPES
    assert search_weights.IDENT_KIND == material_kinds.IDENT_KIND and search_weights.TECH_KINDS == material_kinds.NOESIS_IDS
    known = set(unified_search.TYPES)
    assert all(set(kinds) <= known for kinds in search_weights.INTENT_KINDS.values())      # AI の重みの種類も同じ表の中
    assert library.LOCAL_CATEGORIES == material_kinds.LOCAL_IDS and not set(library.LOCAL_CATEGORIES) & set(material_kinds.NOESIS_IDS)


def test_ident_decides_exactly_one_kind_and_lecture_is_not_general():
    typ = lambda ident, shard="engineering": unified_search._noesis_type({"kind": "doc", "source": shard, "ident": ident})
    assert typ("ocw:mit/1") == "lecture" and typ("simref:a:b", "software") == "code_ref" and typ("simbench:x", "software") == "benchmark"
    assert typ("web:1") == "general" and typ("x", "patents_public") == "patent" and typ("y", "standards_public") == "standard"
    rows = [{"kind": "doc", "ref": "d1", "title": "講義", "ident": "ocw:a/1", "source": "engineering"}]
    for want, expect in ((("general", "research"), 0), (("lecture",), 1), (material_kinds.IDS, 1)):
        assert len(unified_search._noesis_cands(rows, want)) == expect      # 一般を選んでも講座は出ない・講座を選べば出る・全部なら 1 回だけ


def test_old_names_read_as_new_types():
    assert material_kinds.expand("tech") == material_kinds.NOESIS_IDS
    assert material_kinds.expand("patent,tech,lecture") == ("patent",) + material_kinds.NOESIS_IDS
    assert material_kinds.expand("implementation") == ("code_ref",) and material_kinds.expand("") == ()


def test_material_kinds_endpoint(admin_client):
    out = admin_client.get("/api/v1/knowledge/material-kinds").json()
    assert [m["id"] for m in out["materials"]] == list(material_kinds.IDS) and out["materials"][5]["label"] == "参照コード"
    assert {m["id"]: m["source"] for m in out["materials"]}["lecture"] == "noesis" and out["news"]["types"] == ["news", "thing", "event"]
    assert [s["id"] for s in out["scopes"]] == ["all", "materials", "news"]


@pytest.fixture
def fresh():
    """資料の一覧を引く試験は、空の知識の DB から始める（ほかの試験の文書が混ざらないように）。"""
    import shutil

    from app.config import data_dir
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


@pytest.fixture
def noesis(monkeypatch, fresh):
    rows = [
        {"ref": "k:engineering/1", "origin": "noesis", "category": "lecture", "title": "流体力学の講義", "title_ja": "", "number": "", "ident": "ocw:mit/fluid", "source": "ocw",
         "collection": "engineering", "date": "2020-01-01", "year": 2020, "created": 0, "sensitivity": "public", "ai_use": "local_only", "has_original": False, "has_summary": False, "summary_line": "", "local_only": True},
        {"ref": "k:software/2", "origin": "noesis", "category": "code_ref", "title": "ソルバの実装", "title_ja": "", "number": "", "ident": "simref:of:icoFoam", "source": "ref",
         "collection": "software", "date": "", "year": None, "created": 0, "sensitivity": "public", "ai_use": "allowed", "has_original": False, "has_summary": False, "summary_line": "", "local_only": False},
    ]
    monkeypatch.setattr(noesis_catalog, "rows_nowait", lambda: ([dict(r) for r in rows], "ready"))


def test_library_lists_noesis_materials_and_selects_several_kinds(noesis):
    out = library.browse(category="lecture,code_ref")
    assert {r["ref"] for r in out["items"]} == {"k:engineering/1", "k:software/2"} and out["categories"] == ["lecture", "code_ref"]
    assert out["counts"]["lecture"] == 1 and out["counts"]["code_ref"] == 1 and out["counts"]["benchmark"] == 0
    lec = next(r for r in out["items"] if r["category"] == "lecture")
    assert lec["origin"] == "noesis" and lec["local_only"] is True and lec["ident"].startswith("ocw:")      # 題・種類・出どころ・家の中だけの印
    assert [r["ref"] for r in library.browse(category="lecture")["items"]] == ["k:engineering/1"]
    assert len(library.browse(category="")["items"]) == 2 and len(library.browse(category="all")["items"]) == 2      # 全部外す＝資料の全部
    assert [r["ref"] for r in library.browse(category="lecture,code_ref", q="流体")["items"]] == ["k:engineering/1"]
    assert library.browse(category="lecture", refs_only=True)["refs"] == []      # Noesis にだけある資料は消せない（選択に入れない）
    assert library.browse(category="tech")["total"] == 2                          # 古い呼び名
    with pytest.raises(Exception):
        library.browse(category="bogus")


def test_noesis_catalog_lists_by_ident_and_hides_other_docs(monkeypatch):
    from app.knowledge import federated
    from app.news import hub_link

    monkeypatch.setattr(federated, "enabled", lambda: True)
    noesis_catalog.forget()

    def call(method, path, **kw):
        shard = kw["params"]["shard"]
        docs = {"engineering": [{"id": 1, "ident": "ocw:a", "title": "講座", "ai_use": "local_only", "sensitivity": "public", "published_at": "2021-02-03"},
                                {"id": 2, "ident": "web:x", "title": "ふつう", "ai_use": "allowed", "sensitivity": "public"},
                                {"id": 3, "ident": "ocw:b", "title": "消えた講座", "ai_use": "allowed", "sensitivity": "public"}],
                "software": [{"id": 9, "ident": "simbench:c", "title": "基準", "ai_use": "prohibited", "sensitivity": "public"}]}[shard]
        ch = [{"op": "upsert", "id": d["id"], "data": d} for d in docs]
        return {"changes": ch + ([{"op": "delete", "id": 3, "data": None}] if shard == "engineering" else []), "has_more": False, "cursor": 5}

    monkeypatch.setattr(hub_link, "call", call)
    got = {r["ref"]: r for r in noesis_catalog.rows()}
    # 一般の文書・削除済みは出ない。AI に使わせない（prohibited）資料は、人が見る画面の一覧には出る（2026-12-20 の決まり。access_gate）
    assert set(got) == {"k:engineering/1", "k:software/9"}
    assert got["k:engineering/1"]["category"] == "lecture" and got["k:engineering/1"]["local_only"] is True and got["k:engineering/1"]["year"] == 2021
    noesis_catalog.forget()


def test_consumers_see_lecture_by_their_own_range():
    """consumer ごとの守り: 家の中だけ（local_only）の講座は、画面（human）と手元の LLM（local）には出し、クラウド（cloud）へは出さない。区分が公開でない資料は誰にも出さない。
    AI に使わせない（prohibited）資料は人の画面だけ（2026-12-20 利用者「規格の規約は AI への入力・利用全般を禁じる」。それまでは人にも出さなかった）。"""
    from app.knowledge import noesis_tools

    lecture = {"ident": "ocw:mit/1", "sensitivity": "public", "ai_use": "local_only"}
    assert noesis_tools.doc_visible(lecture, "human") and noesis_tools.doc_visible(lecture, "local") and not noesis_tools.doc_visible(lecture, "cloud")
    assert [c for c in ("human", "local", "cloud") if noesis_tools.doc_visible({**lecture, "ai_use": "prohibited"}, c)] == ["human"]
    assert not any(noesis_tools.doc_visible({**lecture, "sensitivity": "confidential"}, c) for c in ("human", "local", "cloud"))


def test_frontend_definition_is_generated_from_the_table():
    """画面（frontend/src/api/materialKinds.generated.ts）は表から作った 1 つの定義だけを読む。表を変えたら `python -m app.knowledge.material_kinds --write` で作り直す。"""
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / material_kinds.TS_PATH
    assert path.read_text(encoding="utf-8") == material_kinds.render_ts()


def test_library_counts_do_not_wait_for_slow_or_dead_noesis(monkeypatch, fresh):
    """目的: Noesis が応答しない・遅いときも、資料の件数の API（library.browse）は待たずに手元の件数を返す。
    根拠: 2026-12-18 Knowledge を開くと件数が 28 秒かかった（Noesis の講座の一覧を直列で読み、落ちていると要求のたびに時間切れまで待っていた）。"""
    import threading
    import time

    from app.knowledge import federated
    from app.news import hub_link

    monkeypatch.setattr(federated, "enabled", lambda: True)
    noesis_catalog.forget()
    release = threading.Event()
    calls = []

    def slow(method, path, **kw):
        calls.append(kw["params"]["shard"])
        release.wait(5)
        raise TimeoutError("down")

    monkeypatch.setattr(hub_link, "call", slow)
    t0 = time.perf_counter()
    out = library.browse(category="all")
    assert time.perf_counter() - t0 < 1.0 and out["remote"] == "loading" and out["counts"]["lecture"] == 0
    release.set()
    for _ in range(100):      # 裏の読み込みが失敗で終わるまで待つ
        if noesis_catalog.rows_nowait()[1] == "unavailable":
            break
        time.sleep(0.05)
    n = len(calls)
    assert library.browse(category="all")["remote"] == "unavailable"
    assert len(calls) == n      # 失敗の間は問い直さない（要求のたびに待たない）
    noesis_catalog.forget()


def test_noesis_catalog_serves_stale_and_refreshes_in_background(monkeypatch):
    """目的: 覚えが古くても件数の API は古い行をすぐ返し、裏で読み直す（覚えの無効化は forget）。"""
    import time

    from app.knowledge import federated
    from app.news import hub_link

    monkeypatch.setattr(federated, "enabled", lambda: True)
    noesis_catalog.forget()
    version = {"n": 1}

    def call(method, path, **kw):
        d = {"id": 1, "ident": "ocw:a", "title": f"v{version['n']}", "ai_use": "allowed", "sensitivity": "public"}
        return {"changes": [{"op": "upsert", "id": 1, "data": d}] if kw["params"]["shard"] == "engineering" else [], "has_more": False, "cursor": 1}

    monkeypatch.setattr(hub_link, "call", call)
    assert noesis_catalog.rows()[0]["title"] == "v1"
    version["n"] = 2
    for shard, (at, rows) in list(noesis_catalog._cache.items()):
        noesis_catalog._cache[shard] = (at - noesis_catalog.TTL - 1, rows)
    assert noesis_catalog.rows_nowait()[0][0]["title"] == "v1"      # 古い行をすぐ返す
    for _ in range(100):
        if noesis_catalog.rows_nowait()[0][0]["title"] == "v2":
            break
        time.sleep(0.05)
    assert noesis_catalog.rows_nowait()[0][0]["title"] == "v2"
    noesis_catalog.forget()
