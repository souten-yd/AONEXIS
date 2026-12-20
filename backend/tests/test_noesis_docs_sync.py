"""目的: 公開の特許・規格を Noesis の知識の分野へ送る道（noesis_migrate --domain patents/standards・noesis_docs_sync）と、横断検索（knowledge/federated・noesis_tools の doc 種類）の試験。
Noesis は模擬（hub_link.call・hub_route.read を差し替える）。本物の Noesis・本番の DB・外への通信は使わない。

根拠: 2026-12-02 利用者「Noesis への同期と検索、横断検索などもお願いします」。共通の約束は doc-schema-20261202.md（文書の meta の形）。
守ること:
- 送るのは公開かつ AI 利用可のものだけ。案件（区分が公開でない）・アイデア・コレクションが公開でないもの・購入した規格・判定が公開でない規格は読まない・送らない。
- 規格の分野は protection.is_protected_doc が常に守る側のまま。米国政府の公開規格（FAA・DoD 配布区分 A）だけが is_public_us_gov_standard の厳しい例外で通る。
- meta（要約・課題・解決手段・適用範囲・請求項など）を Noesis の meta.controldeck.doc と abstract に運ぶ。大きすぎれば削って上限に入れる。冪等・差分だけ・元で消えたものの取り下げ（多すぎれば止める）。
- 横断検索は順位の RRF で合わせ、移した文書の重複を 1 件にし両方の札を付ける。守る資料が結果にあれば Noesis へ問わない。Noesis が落ちても手元の結果を返す。
"""
from __future__ import annotations

import json

import pytest

from app.knowledge import noesis_docs_sync as nds, noesis_migrate as nm, noesis_tools, protection
from app.news import hub_link
from tests.test_noesis_migrate import FakeNoesis, _make_db

PUB_POLICY = {"v": 1, "protected": False, "sensitivity": "public", "ai_use": "allowed", "store_fulltext": True, "kind": "public_source", "shard": "patents"}


def _patent_meta(**kw):
    return {"policy": PUB_POLICY, "pub_number": "US6285999B1", "assignees": ["Google LLC"], "problem": "検索の順位付けが遅い", "solution": "リンクの数で順位を付ける",
            "summary": "ページの重要度を被リンクで決める方法。", "section": "G", "claims": [{"n": 1, "independent": True, "depends_on": [], "text": "x" * 500}], "category": "patent", **kw}


def _std_meta(distribution="A", publisher="faa", instrument="us_gov_public", ai="allowed", protected=False):
    return {"policy": {**PUB_POLICY, "shard": "standards", "protected": protected, "kind": "standard"},
            "license": {"publisher": publisher, "instrument": instrument, "storage": "shared_server", "ai_use": ai},
            "license_input": {"instrument": instrument, "distribution": distribution}, "doc_number": "AC 20-115D", "scope": "機上ソフトウェアの認証の適用範囲"}


@pytest.fixture
def pat_db(tmp_path):
    p = tmp_path / "patents.sqlite3"
    _make_db(p, [
        {"coll": "patent-sources", "ckind": "patent", "ext": "US6285999B1", "title": "PageRank 特許", "meta": _patent_meta(), "chunks": ["ページの重要度を被リンクで決める。", "請求項 1"]},
        {"coll": "patent-sources", "ckind": "patent", "ext": "US1", "title": "守る方針", "meta": _patent_meta(policy={**PUB_POLICY, "protected": True}), "chunks": ["守る"]},
        {"coll": "cases", "ckind": "patent", "csens": "confidential", "ext": "case1", "sens": "confidential", "title": "自分の案件", "chunks": ["案件の秘密"]},
        {"coll": "cases2", "ckind": "patent", "csens": "confidential", "ext": "case2", "sens": "public", "title": "入れ物が非公開", "chunks": ["入れ物の秘密"]},
        {"coll": "patent-sources", "ckind": "patent", "ext": "US2", "ai": "local_only", "title": "局所", "chunks": ["局所の秘密"]},
    ])
    return p


@pytest.fixture
def std_db(tmp_path):
    p = tmp_path / "standards.sqlite3"
    _make_db(p, [
        {"coll": "standards", "ckind": "standard", "ext": "AC 20-115D", "title": "AC 20-115D", "meta": _std_meta(), "chunks": ["機上ソフトウェアの認証"]},
        {"coll": "standards", "ckind": "standard", "ext": "MIL-STD-810H", "title": "MIL 区分 B", "meta": _std_meta(distribution="B", publisher="dod"), "chunks": ["B"]},
        {"coll": "standards", "ckind": "standard", "ext": "JIS C 1", "title": "購入", "meta": _std_meta(instrument="purchase", publisher="jsa"), "chunks": ["購入の本文"]},
        {"coll": "standards", "ckind": "standard", "ext": "ISO 1", "title": "方針なし", "meta": {}, "chunks": ["方針なしの本文"]},
        {"coll": "standards", "ckind": "standard", "ext": "AC 2", "title": "判定が AI 不可", "meta": _std_meta(ai="local_only"), "chunks": ["AI 不可"]},
    ])
    return p


class Fake(FakeNoesis):
    def __init__(self):
        super().__init__()
        self.shards = {"general": False, "patents_public": False, "standards_public": False}

    def call(self, method, path, *, params=None, **kw):
        if method == "DELETE":      # 公開の分野の取り下げ（金庫の印は付けない）
            doc_id = int(path.rsplit("/", 1)[-1])
            ident = next(k for k in self.docs if self._id(k) == doc_id)
            assert not (params or {}).get("include_vault")
            del self.docs[ident]
            return {"ok": True}
        return super().call(method, path, params=params, **kw)


@pytest.fixture
def noesis(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(hub_link, "call", fake.call)
    return fake


def _t(shard):
    return nm.Target("http://127.0.0.1:18791", "tok", shard)


def test_standard_exception_is_strict_and_standard_protection_is_unchanged():
    ok = {"shard": "standards", "sensitivity": "public", "ai_use": "allowed", "meta": _std_meta()}
    assert protection.is_public_us_gov_standard(ok) is True
    # 2026-12-20 利用者の決定: 米国政府の公開規格（FAA・DoD の配布 A）の既定は「公開」（資料の区分の表の行で変えられる）
    assert protection.is_protected_doc(ok) is False
    for bad in ({**ok, "meta": _std_meta(distribution="B", publisher="dod")}, {**ok, "meta": _std_meta(instrument="purchase")}, {**ok, "meta": _std_meta(ai="local_only")},
                {**ok, "meta": _std_meta(protected=True)}, {**ok, "meta": {}}, {**ok, "sensitivity": "confidential"}, {**ok, "ai_use": "local_only"}, {**ok, "shard": "general"}, {**ok, "meta": "{broken"}):
        assert protection.is_public_us_gov_standard(bad) is False


def test_patents_only_public_unprotected_are_sent_with_schema_meta(pat_db, noesis):
    rep = nm.run(pat_db, _t("patents_public"), apply=True, embed_model="m", domain="patents")
    assert rep["selected"] == 1 and rep["written"]["created"] == 1
    assert set(rep["skipped"]) >= {"protected", "collection_not_public", "ai_use:local_only"}
    sent = noesis.docs["controldeck:patent-sources/US6285999B1"]
    assert sent["shard"] == "patents_public" and sent["kind"] == "patent"
    assert "検索の順位付けが遅い" in sent["abstract"] and "Google LLC" in sent["abstract"] and "US6285999B1" in sent["abstract"]
    doc = sent["meta"]["controldeck"]["doc"]
    assert doc["pub_number"] == "US6285999B1" and doc["solution"] and doc["category"] == "patent" and "policy" not in doc
    blob = json.dumps(noesis.docs, ensure_ascii=False)
    for secret in ("案件の秘密", "入れ物の秘密", "局所の秘密", "守る"):
        assert secret not in blob


def test_patent_meta_is_fitted_to_noesis_limit(tmp_path, noesis):
    p = tmp_path / "p.sqlite3"
    big = _patent_meta(claims=[{"n": i, "independent": False, "depends_on": [1], "text": "長い請求項" * 80} for i in range(1, 40)], citations=[f"US{i}" for i in range(400)])
    _make_db(p, [{"coll": "patent-sources", "ckind": "patent", "ext": "US9", "title": "大きい", "meta": big, "chunks": ["本文"]}])
    items, _s, _n = nm.select(nm.open_ro(p), embed_model="m", domain="patents")
    assert len(json.dumps(items[0].payload["meta"], ensure_ascii=False)) <= nm.META_MAX
    assert items[0].payload["meta"]["controldeck"]["doc"]["problem"]      # 課題・解決手段は残る


def test_standards_only_us_gov_public_go_to_standards_public(std_db, noesis):
    rep = nm.run(std_db, _t("standards_public"), apply=True, embed_model="m", domain="standards")
    assert rep["selected"] == 1 and list(noesis.docs) == ["controldeck:standards/AC%2020-115D"]
    sent = noesis.docs["controldeck:standards/AC%2020-115D"]
    assert sent["kind"] == "standard" and sent["policy"]["ai_use"] == "allowed" and sent["policy"]["basis"].startswith("us_gov_public") and "適用範囲" in sent["abstract"]
    assert rep["skipped"] == {"standard_not_public": 4}


def test_domain_guards_and_wrong_target(pat_db):
    with pytest.raises(nm.MigrateError):
        nm.run(pat_db, None, embed_model="m", domain="patents", sensitivity="confidential")
    with pytest.raises(nm.MigrateError):
        nm.run(pat_db, nm.Target("http://127.0.0.1:1", "t", "general"), embed_model="m", domain="patents")      # 公報を一般の分野へは送れない
    with pytest.raises(nm.MigrateError):
        nm.run(pat_db, nm.Target("http://127.0.0.1:1", "t", "patents_vault", vault=True), embed_model="m", domain="patents")


def test_sync_is_idempotent_and_retracts_only_ours(pat_db, noesis):
    t = _t("patents_public")
    first = nds.sync_domain("patents", target=t, source_db=pat_db, embed_model="m")
    assert first["written"]["created"] == 1 and first["retract"]["candidates"] == 0
    again = nds.sync_domain("patents", target=t, source_db=pat_db, embed_model="m")
    assert again["plan"]["same"] == 1 and noesis.posts == 1      # 差分だけ（再送しない）
    noesis.docs["note:manual-1"] = {**noesis.docs["controldeck:patent-sources/US6285999B1"], "ident": "note:manual-1"}      # 手で入れた文書
    noesis.docs["controldeck:patent-sources/gone"] = {**noesis.docs["controldeck:patent-sources/US6285999B1"]}      # 元で消えた（この道具が入れた）
    third = nds.sync_domain("patents", target=t, source_db=pat_db, embed_model="m")
    assert third["retract"]["deleted"] == 1 and "controldeck:patent-sources/gone" not in noesis.docs and "note:manual-1" in noesis.docs


def test_retract_is_held_when_too_many(pat_db, noesis):
    t = _t("patents_public")
    nds.sync_domain("patents", target=t, source_db=pat_db, embed_model="m")
    base = noesis.docs["controldeck:patent-sources/US6285999B1"]
    for i in range(8):
        noesis.docs[f"controldeck:patent-sources/old{i}"] = dict(base)
    out = nds.sync_domain("patents", target=t, source_db=pat_db, embed_model="m")
    assert out["retract"]["held"] and out["retract"]["deleted"] == 0 and len(noesis.docs) == 9


def test_run_all_records_state_and_missing_source_is_skipped(pat_db, noesis, monkeypatch, tmp_path):
    monkeypatch.setattr(nds, "data_dir", lambda: tmp_path)
    res = nds.run_all(domains=("patents", "standards"), target_for=lambda d: _t("patents_public" if d == "patents" else "standards_public"),
                      source_for=lambda d: pat_db if d == "patents" else tmp_path / "none.sqlite3")
    assert res["domains"]["patents"]["ok"] and res["domains"]["standards"]["ok"] and res["domains"]["standards"]["skipped"] == "no_source"
    assert json.loads((tmp_path / "noesis-docs-sync" / "state.json").read_text())["patents"]["written"]["created"] == 1


# ---- 横断検索 ----

def test_noesis_search_returns_knowledge_documents_and_read(monkeypatch):
    """noesis_search の doc 種類: 知識の分野の公開の文書を k:<分野>/<id> で返し、noesis_read で要約と項目を読める。公開でない・AI 利用不可の行は落とす。"""
    def fake_hub(method, path, *, source=None, **kw):
        if path == "/knowledge/search":
            return {"hits": [
                {"shard": "patents_public", "doc": {"id": 5, "ident": "controldeck:p/US1", "kind": "patent", "title": "PageRank 特許", "sensitivity": "public", "ai_use": "allowed", "abstract": "被リンクで順位", "published_at": "1998-01-01"}, "snippet": "被リンクで重要度"},
                {"shard": "standards", "doc": {"id": 1, "ident": "x", "title": "金庫", "sensitivity": "confidential", "ai_use": "local_only"}},
                {"shard": "patents_public", "doc": {"id": 6, "ident": "y", "title": "局所", "sensitivity": "public", "ai_use": "local_only"}}]}
        if path == "/knowledge/documents/patents_public/5":
            return {"shard": "patents_public", "doc": {"id": 5, "ident": "controldeck:p/US1", "title": "PageRank 特許", "sensitivity": "public", "ai_use": "allowed", "abstract": "被リンクで順位",
                                                      "meta": {"controldeck": {"doc": {"pub_number": "US6285999B1", "assignees": ["Google LLC"], "problem": "遅い", "solution": "被リンク"}}}}}
        raise AssertionError(path)
    monkeypatch.setattr(noesis_tools, "_hub", fake_hub)
    out = noesis_tools.search("被リンク", kinds=["doc"], raw=True)
    assert out["count"] == 1 and out["withheld"] == 2 and out["rows"][0]["ref"] == "k:patents_public/5" and out["text"].startswith("k:patents_public/5")
    assert "rows" not in noesis_tools.search("被リンク", kinds=["doc"])
    read = noesis_tools.read("k:patents_public/5")
    assert "公報番号: US6285999B1" in read["text"] and "課題: 遅い" in read["text"] and "解決手段: 被リンク" in read["text"]


def test_doc_terms_split_long_japanese_for_noesis():
    """Noesis は空白で語に分けて引く。空白の無い長い日本語は、漢字・カタカナ・英数字の連なりに分けて渡す（短い語・番号はそのまま）。"""
    assert noesis_tools.doc_terms("AC 20-115D") == "AC 20-115D"
    assert noesis_tools.doc_terms("Acme 電池が出願した特許") == "Acme 電池 出願 特許"
    assert noesis_tools.doc_terms("検索結果が語の数だけで決まる問題") == "検索結果 問題"
    assert noesis_tools.doc_terms("ああああ") == "ああああ"
