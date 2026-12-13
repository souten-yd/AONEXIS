"""技術の体系（docs/PLAN-knowledge-atlas.md）の波 1 の試験。

目的: (1) 判定シートの種類 public_domain（保護期間満了は公開・本文あり／許諾・裁定は書誌だけ）が入口と同じ結果になること、
(2) （2026-12-13 に NDL の layouttext の変換の試験を削除。欠番）、
(3) 旧字体・OCR の空白の正規化が索引と問いの両方に効き、新字体の問いで旧字体の本文が引けること、
(4) Deep Research の情報源 knowledge と CLI が同じ串刺し検索を呼び、守りの区分（consumer）が効くこと。
評価: 見本で、新字体の問いが旧字体の本文を引け、正規化を外すと引けなくなる。守る資料は cloud の結果に出ず、人（human）には出る。
対象: feature:knowledge, route:search-unified, file:backend/app/knowledge/policy_sheet.py, file:backend/app/knowledge/kanjivar.py, file:backend/app/knowledge/search_cli.py
根拠: 計画 §4.3・§5・§10。
"""
from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import pytest

from app.config import data_dir
from app.knowledge import intake, kanjivar, policy_sheet as ps, store, textproc

@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


# ---------------------------------------------------------------- 1. 判定シート public_domain

def test_public_domain_is_public_allowed_with_fulltext():
    d = ps.decide(ps.Facts(kind="public_domain"))
    assert (d.sensitivity, d.ai_use, d.store_fulltext, d.protected) == ("public", "allowed", True, False)
    assert d.cloud_llm == "yes" and d.noesis_sync == "public" and d.embed and d.local_llm
    assert "c-public-domain" in d.reasons


def test_public_domain_bibliography_only_keeps_no_fulltext():
    d = ps.decide(ps.Facts(kind="public_domain", bibliography_only=True))
    assert (d.sensitivity, d.ai_use, d.store_fulltext) == ("public", "allowed", False)
    assert not d.embed and not d.local_vlm            # 本文が無いので埋め込み・画像の読みへ進めない
    assert "c-public-domain-biblio" in d.reasons


def test_public_domain_rows_have_reason_and_basis():
    rows = {r["id"]: r for r in ps.rows()}
    for rid in ("c-public-domain", "c-public-domain-biblio"):
        assert rows[rid]["why"] and "PLAN-knowledge-atlas" in rows[rid]["basis"]


def test_admit_decides_store_fulltext_from_the_sheet_for_non_standards():
    intake.create_collection("pd", policy_kind="public_domain")
    full = intake.admit("pd", kind="public_domain")
    assert full.store_fulltext and full.sensitivity == "public" and full.ai_use == "allowed" and not full.policy["protected"]
    biblio = intake.admit("pd", kind="public_domain", bibliography_only=True)
    assert not biblio.store_fulltext and biblio.embed_allowed is False
    # 書誌だけの資料は題名などの断片（locator.kind=metadata）以外を書かない・渡さなければ断る
    with pytest.raises(store.KnowledgeError):
        intake.write(biblio, [store.NewChunk("本文")], title="書誌だけ")
    out = intake.write(biblio, [store.NewChunk("題名 著者 出版者", locator={"kind": "metadata"})], title="書誌だけ", body="本文は持たない")
    assert out["doc_id"]
    # 既存の種類は今までどおり本文を持つ
    assert intake.admit("pd", kind="document").store_fulltext


# ---------------------------------------------------------------- 3. 正規化

def test_shinjitai_table_is_general_not_a_word_list():
    assert kanjivar.to_shinjitai("變壓器鐵心圖增發裝兩邊勵磁電流") == "変圧器鉄心図増発装両辺励磁電流"
    assert len(kanjivar.SHINJITAI) > 350
    assert all(len(k) == 1 and len(v) == 1 for k, v in ((chr(c), v) for c, v in kanjivar.SHINJITAI.items()))
    assert kanjivar.to_shinjitai("") == "" and kanjivar.to_shinjitai("変圧器") == "変圧器"
    # 中国語の簡体字・語の置き換えは入れない
    assert "濾" not in "".join(kanjivar.SHINJITAI.values()) and chr(0x6FFE) not in {chr(c) for c in kanjivar.SHINJITAI}


def test_shinjitai_data_file_is_a_clean_one_to_one_table():
    import json

    path = Path(kanjivar.__file__).with_name("data") / "kyuji_shinji.json"
    table = json.loads(path.read_text(encoding="utf-8"))
    assert all(len(k) == 1 and len(v) == 1 and k != v for k, v in table.items())     # 1 字→1 字・向きは旧→新
    assert not set(table) & set(table.values())                                       # 連鎖しない（旧字体が別の字の新字体になっていない）
    assert len(table) > 350
    assert {chr(c): v for c, v in kanjivar.SHINJITAI.items()} == table


def test_geta_counting():
    assert kanjivar.count_geta("〓+d〓=〓sin0") == 3
    assert kanjivar.geta_ratio("〓〓ab") == 0.5 and kanjivar.geta_ratio("") == 0.0


def test_content_fingerprints_do_not_fold_variants():
    """引用の照合・内容の指紋（patents/judge._flat → content_guard）は文字そのまま。検索の正規化の影響で指紋の値が変わらない。"""
    from app.patents import judge

    assert textproc.normalize("變壓器", fold_variants=False) == "變壓器" and textproc.normalize("變壓器") == "変圧器"
    assert judge._flat("變 壓 器。") == "變壓器"


def test_index_and_query_go_through_the_same_folding():
    assert textproc.index_text("變壓器") == textproc.index_text("変圧器")
    assert textproc.parse_query("變壓器") == textproc.parse_query("変圧器")
    # OCR の空白: 索引の側は詰める（「と見る ことができ る から」）。問いの側の空白は AND の区切りのまま
    assert "でき" in textproc.index_text("ことができ る から").split() and "きる" in textproc.index_text("ことができ る から").split()
    assert textproc.compact_cjk("鐵心 のある 場合 abc def") == "鐵心のある場合 abc def"
    assert " AND " in textproc.parse_query("変圧器 原理")
    from app.knowledge import search_index

    assert search_index.fold("變壓器") == search_index.fold("変圧器")


SAMPLE_LINES = [(True, "變壓器及び非同期機"), (False, "變壓器は或る交流電壓を他の交流電壓に變ずる靜止機器である。"), (False, "送配電事業に廣く用ひられる。")]


def _register_sample_book():
    """旧字体の本文を持つ公有の資料（見本の行を直書き。座標の locator も付ける）。"""
    intake.create_collection("pd", policy_kind="public_domain")
    chunks = [store.NewChunk(text, locator={"pid": "1025358", "koma": 9, "heading": head, "lines": [[10, 10 + 40 * i, 800, 36]]}) for i, (head, text) in enumerate(SAMPLE_LINES)]
    adm = intake.admit("pd", kind="public_domain")
    return intake.write(adm, chunks, title="電気機械変圧器及非同期機", body="")


def test_new_kanji_query_finds_old_kanji_page_and_old_query_too():
    _register_sample_book()
    for q in ("変圧器", "變壓器", "交流電圧"):
        hits = store.search(["pd"], q, mode="fulltext")
        assert hits and any("變壓器" in h["text"] or "交流電壓" in h["text"] for h in hits), q


def test_without_folding_the_new_kanji_query_misses_the_old_kanji_page(monkeypatch):
    """正規化の前（旧字体のまま索引・問い）の状態: 新字体の問いは当たらない。これが正規化を足した理由。"""
    monkeypatch.setattr(textproc, "to_shinjitai", lambda t: t)
    _register_sample_book()
    assert not store.search(["pd"], "変圧器", mode="fulltext")
    assert store.search(["pd"], "變壓器", mode="fulltext")


def test_search_results_carry_book_location_from_chunk_locator():
    from app.knowledge import context, unified_search

    _register_sample_book()
    out = asyncio.run(unified_search.search(unified_search.Params(q="変圧器", consumer="human", rerank=False, translate=False)))
    books = [it["book"] for it in out["items"] if it["book"]]
    assert books and set(books[0]) == {"pid", "koma", "chapter", "heading", "lines"} and books[0]["pid"] == "1025358" and books[0]["koma"] == 9
    assert all("book" in it for it in out["items"])                     # 本でない結果は空 {}
    built, ranked = asyncio.run(context.search_and_build("変圧器", consumer="cloud", budget_chars=4000))
    assert any(src["book"].get("pid") == "1025358" for src in built.sources)
    # Noesis の行の book はそのまま通る（欄が無ければ空）
    c = unified_search.Cand(ref="noesis:k:books/1", type="book", origin=["noesis"], row={"book": {"pid": "9", "koma": 3}})
    assert unified_search.book_of(c)["pid"] == "9" and unified_search.book_of(unified_search.Cand(ref="x", type="general")) == {}


# ---------------------------------------------------------------- 4. Deep Research の情報源・CLI

def _register_secret_doc():
    store.create_collection("secret", sensitivity="confidential")
    store.add_document("secret", [store.NewChunk("機密の変圧器の設計メモ")], title="社内メモ", ai_use="local_only", sensitivity="confidential")


def test_knowledge_search_for_deep_research_hides_protected_from_cloud():
    from app.workflows import research_tools

    _register_sample_book()
    _register_secret_doc()
    found = asyncio.run(research_tools.knowledge_search("変圧器", 8, consumer="cloud"))
    titles = [s["title"] for s in found]
    assert any("変圧器" in t or "非同期機" in t for t in titles) and "社内メモ" not in titles
    assert all(s["source"] == "Knowledge" and s["kind"] == "document" and s["meta"]["ref"] for s in found)
    human = asyncio.run(research_tools.knowledge_search("変圧器", 8, consumer="human"))
    assert "社内メモ" in [s["title"] for s in human]
    assert asyncio.run(research_tools.knowledge_search("  ", 8)) == []


def test_deep_research_knows_the_knowledge_source_and_default_consumer_is_cloud():
    from app.workflows import deep_research, research_tools

    enum = deep_research.PLAN_SCHEMA["properties"]["source_types"]["items"]["enum"]
    assert "knowledge" in enum
    # 秘密の会話の範囲でもクラウドのモデルなら cloud
    assert research_tools.knowledge_consumer("https://api.example.com/v1", "gpt-x") == "cloud"


def test_cli_search_one_line_per_hit_and_respects_consumer(capsys):
    from app.knowledge import search_cli

    _register_sample_book()
    _register_secret_doc()
    assert search_cli.main(["変圧器", "--limit", "5"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert out and all(line.count(" | ") == 3 for line in out)
    assert any("電気機械変圧器及非同期機" in line for line in out) and not any("社内メモ" in line for line in out)
    assert search_cli.main(["変圧器", "--consumer", "human"]) == 0
    assert "社内メモ" in capsys.readouterr().out
    assert search_cli.main(["變壓器", "--json"]) == 0 and '"items"' in capsys.readouterr().out
    assert search_cli.main(["変圧器", "--field", "nope"]) == 1
