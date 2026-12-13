"""資料の一覧（分類ごとの閲覧）の API: GET /api/v1/knowledge/documents。

目的: 分類（特許・規格・論文・本・一般）ごとに文書を一覧し、大分類（A〜H）・出願人・年・発行元・状態・検索語で絞れ、
  ページ送りと件数（facets）が正しいこと。meta の約束の形（summary・pub_number・assignees・cpc・section・publisher…）が
  まだ無い文書も、今ある書誌（meta.biblio・meta.standard・識別子）から補って一覧に出ること。
  検索語は既存の文書検索（search_documents・find_by_identifier）を通り、番号の一致が先頭に来て「どこに当たったか」が付くこと。
  会話の資料とニュースは出さないこと。1 万件でも一覧が速いこと。
評価: 隔離した data に文書を直接入れ、関数（library.browse）と API の応答を確かめる。
対象: feature:knowledge, api:GET /api/v1/knowledge/documents, file:backend/app/knowledge/library.py
根拠: 2026-12-02 利用者「Knowledge の資料の管理を大改修して、分類ごとにデータ閲覧ができるように。初めには特許公報の一覧。
  検索をかけると絞れるように。特許でも大分類を選択できるように」「両者（特許・規格）とも要約をつけてほしい」。
"""
from __future__ import annotations

import json
import shutil
import time

import pytest

from app.config import data_dir


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


def _add(collection: str, title: str, body: str, meta: dict | None = None, **kwargs) -> str:
    from app.knowledge import store

    ref = store.find_collection(collection)
    result = store.add_document(collection, [store.NewChunk(body)], title=title, body=body, **kwargs)
    if meta is not None:   # meta を作る側（T2・T3）と同じく、文書の meta へ足す
        conn = store.connect(ref.shard)
        try:
            conn.execute("UPDATE documents SET meta=? WHERE id=?", (json.dumps(meta, ensure_ascii=False), result["doc_id"]))
            conn.commit()
        finally:
            conn.close()
    return f"{ref.shard}:{result['doc_id']}"


@pytest.fixture
def seeded():
    from app.knowledge import store

    store.create_collection("gazettes", shard="patents", kind="patent", sensitivity="public")
    store.create_collection("standards", shard="standards", kind="standard")
    store.create_collection("notes", shard="general", kind="general")
    store.create_collection("chat-1", shard="general", kind="conversation")
    store.create_collection("news", shard="news", kind="news")
    refs = {}
    refs["pagerank"] = _add("gazettes", "US6285999B1 Method for node ranking in a linked database",
                            "A method assigns importance ranks to nodes in a linked database.", {
        "category": "patent", "summary": "リンクの構造から文書の重要度を計算する方法。引用の多い文書ほど高く評価する。",
        "pub_number": "US6285999B1", "pub_date": "2001-09-04", "title": "Method for node ranking in a linked database",
        "title_ja": "リンクされたデータベースにおけるノードの順位付け方法", "assignees": ["Google LLC", "Stanford University"],
        "inventors": ["Lawrence Page"], "cpc": ["G06F16/951", "H04L67/02"], "section": "G"})
    refs["dna"] = _add("gazettes", "US4683195A Process for amplifying nucleic acid sequences",
                       "A process for amplifying any desired specific nucleic acid sequence.", {
        "category": "patent", "pub_number": "US4683195A", "pub_date": "1987-07-28", "assignees": ["Cetus Corp"],
        "cpc": [{"code": "C12Q1/686"}], "section": "C", "title": "Process for amplifying nucleic acid sequences"})
    # 約束の形がまだ無い文書（今の取り込みの書誌だけ）
    refs["legacy"] = _add("gazettes", "特開2026-116114 インバータ", "【書誌事項】特開2026-116114\n【要約】スイッチング損失を減らす。",
                          {"biblio": {"title": "インバータ", "applicants": ["架空電機"], "ipc": ["H02M7/48"],
                                      "publication_date": "2026-07-01"}})
    refs["idea"] = _add("gazettes", "自分のアイデアのメモ", "新しい冷却の構造を考える。")
    refs["faa"] = _add("standards", "AC 20-115D Airborne Software", "This AC describes an acceptable means for software.", {
        "category": "standard", "publisher": "FAA", "doc_number": "AC 20-115D", "title": "Airborne Software Development Assurance",
        "revision": "D", "issue_date": "2017-07-21", "status": "current", "summary": "機上ソフトウェアの開発保証の方法を示す。",
        "scope": "機上のシステムと装置のソフトウェア。"})
    refs["mil"] = _add("standards", "MIL-STD-810H", "Environmental engineering considerations.", {
        "category": "standard", "publisher": "DoD", "doc_number": "MIL-STD-810H", "revision": "H", "status": "cancelled"})
    refs["iec"] = _add("standards", "IEC 61000-4-2 イミュニティ試験", "静電気放電の試験。",
                       {"standard": {"designation": "IEC 61000-4-2:2008", "title": "イミュニティ試験", "edition": "2008", "status": "current"}})
    refs["note"] = _add("notes", "放熱の設計メモ", "ヒートシンクの熱抵抗を見積もる。")
    refs["paper"] = _add("notes", "Attention is all you need", "The Transformer architecture.", {"category": "paper", "summary": "注意機構だけで系列を変換する。"})
    _add("chat-1", "会話の資料", "天気の話。node ranking")
    _add("news", "ニュース", "node ranking のニュース")
    return refs


def test_categories_default_patent_and_fallback_from_existing_biblio(seeded):
    from app.knowledge import library

    out = library.browse()
    assert out["category"] == "patent" and out["counts"] == {"patent": 3, "standard": 3, "paper": 1, "book": 0, "lecture": 0, "code_ref": 0, "benchmark": 0, "general": 2, "research": 0}
    # 新しい順（公開日）。書誌だけの文書も番号・出願人・大分類が出る
    assert [r["number"] for r in out["items"]] == ["特開2026-116114", "US6285999B1", "US4683195A"]
    legacy, pagerank = out["items"][0], out["items"][1]
    assert legacy["title"] == "インバータ" and legacy["assignees"] == ["架空電機"] and legacy["section"] == "H"
    assert legacy["has_summary"] is False and legacy["summary_line"] == ""
    assert pagerank["title_ja"].startswith("リンクされた") and pagerank["sections"] == ["G", "H"]
    assert pagerank["summary_line"] == "リンクの構造から文書の重要度を計算する方法。" and "summary" not in pagerank
    assert out["sections"]["G"] == "物理学"
    # 番号も書誌も無い文書（アイデアのメモ）は一般。会話とニュースは出ない
    general = library.browse(category="general")
    assert {r["title"] for r in general["items"]} == {"自分のアイデアのメモ", "放熱の設計メモ"}
    assert library.browse(category="paper")["items"][0]["summary_line"] == "注意機構だけで系列を変換する。"


def test_filters_facets_and_paging(seeded):
    from app.knowledge import library

    out = library.browse(section="H")
    assert [r["number"] for r in out["items"]] == ["特開2026-116114", "US6285999B1"]
    # 件数は絞り込む前（分類の中）で数える（別の大分類へ移れるように）
    assert out["facets"]["sections"]["G"] == 1 and out["facets"]["sections"]["H"] == 2 and out["facets"]["sections"]["A"] == 0
    assert {"name": "Google LLC", "count": 1} in out["facets"]["assignees"]
    assert [y["name"] for y in out["facets"]["years"]] == ["2026", "2001", "1987"]
    assert [r["number"] for r in library.browse(assignee="google llc")["items"]] == ["US6285999B1"]
    assert [r["number"] for r in library.browse(year=1987)["items"]] == ["US4683195A"]
    std = library.browse(category="standard")
    assert {f["name"]: f["count"] for f in std["facets"]["publishers"]} == {"FAA": 1, "DoD": 1, "IEC": 1}
    iec = next(r for r in std["items"] if r["publisher"] == "IEC")
    assert iec["number"] == "IEC 61000-4-2:2008" and iec["revision"] == "2008" and iec["title"] == "イミュニティ試験"
    assert [r["number"] for r in library.browse(category="standard", publisher="DoD")["items"]] == ["MIL-STD-810H"]
    assert [r["number"] for r in library.browse(category="standard", status="cancelled")["items"]] == ["MIL-STD-810H"]
    paged = library.browse(per_page=2, page=2)
    assert paged["total"] == 3 and paged["pages"] == 2 and [r["number"] for r in paged["items"]] == ["US4683195A"]


def test_search_goes_through_document_search_and_narrows(seeded):
    from app.knowledge import library

    out = library.browse(q="nucleic acid")
    assert [r["number"] for r in out["items"]] == ["US4683195A"] and out["sort"] == "relevance"
    assert out["counts"] == {"patent": 1, "standard": 0, "paper": 0, "book": 0, "lecture": 0, "code_ref": 0, "benchmark": 0, "general": 0, "research": 0}
    # 題名・番号に当たればその項目、本文だけなら本文の抜き出し
    assert out["items"][0]["hit"]["field"] == "題名"
    body = library.browse(q="importance ranks")["items"][0]["hit"]
    assert body["field"] == "本文" and "importance ranks" in body["text"]
    # 出願人（本文に無い言葉）でも絞れる。分類をまたぐ件数と候補（top）が返る
    assert library.browse(q="Cetus")["items"][0]["hit"] == {"field": "出願人", "text": "Cetus Corp"}
    cross = library.browse(category="general", q="試験")
    assert cross["items"] == [] and cross["counts"]["standard"] == 1 and cross["top"][0]["category"] == "standard"
    # 番号がぴったり一致した文書は先頭で exact（画面はそのまま開く）
    exact = library.browse(category="all", q="MIL-STD-810H")
    assert exact["items"][0]["number"] == "MIL-STD-810H" and exact["items"][0]["hit"]["exact"] is True
    assert library.browse(category="all", q="us6285999b1")["items"][0]["hit"]["exact"] is True
    # 検索と絞り込みの組み合わせ・会話とニュースは検索にも出ない
    assert library.browse(q="node ranking", section="C")["items"] == []
    assert library.browse(category="all", q="node ranking")["total"] == 1
    assert library.browse(q="linked database", sort="newest")["sort"] == "newest"


def test_api_validates_and_returns_the_contract_shape(seeded, admin_client):
    r = admin_client.get("/api/v1/knowledge/documents", params={"section": "G"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["category"] == "patent" and [i["number"] for i in body["items"]] == ["US6285999B1"]
    assert set(body) >= {"items", "total", "page", "per_page", "pages", "counts", "facets", "sections", "top"}
    assert admin_client.get("/api/v1/knowledge/documents", params={"category": "x"}).status_code == 422
    assert admin_client.get("/api/v1/knowledge/documents", params={"per_page": 999}).status_code == 422
    # 詳細は meta をそのまま含む（要約・課題などの項目は詳細で読む）
    detail = admin_client.get(f"/api/v1/knowledge/documents/{seeded['faa']}").json()
    assert detail["meta"]["scope"] == "機上のシステムと装置のソフトウェア。"


def test_same_publication_is_one_row_but_documents_stay_separate(seeded, admin_client):
    """同じ公報の 2 つの文書（公開のページと、利用者が入れた PDF）は、一覧で 1 件にまとまる。

    目的: 番号の書き方が違っても（JP2026116114A と J-PlatPat の PDF の名前 JPA2026116114）同じ公報と分かり、一覧・件数・検索の
      結果が 1 件になること。代表は公開の行で、守る資料の写しは copies と「手元の PDF（守る資料）」の印に出ること。
      まとめるのは表示だけで、文書は別のまま（ref・区分は変えない）。詳細では両方の出どころが取れること。番号の違う公報は混ぜないこと。
    根拠: 2026-12-02 利用者（iPhone の写真）「機能被ってるのあるんじゃないか。整理して」（同じ公報が一覧に 2 行）。"""
    from app.knowledge import library, store

    store.create_collection("my-pdfs", shard="patents", kind="patent", sensitivity="confidential")
    mine = _add("my-pdfs", "JPA2026116114", "【請求項１】インバータであって…", {"category": "patent", "pub_number": "JPA2026116114", "summary": "手元の PDF の要約。"})
    conn = store.connect("patents")
    try:   # 手元の PDF は原本を持つ
        conn.execute("INSERT INTO document_assets(doc_id, sha256, role, ord) VALUES(?,?,?,?)",
                     (int(mine.split(":")[1]), "a" * 64, "original", 0))
        conn.commit()
    finally:
        conn.close()
    assert library._same_key("JP2026116114A") == library._same_key("JPA2026116114") == library._same_key("特開2026-116114") == "jp-a-2026-116114"
    assert library._same_key("JPB7123456") == library._same_key("JP7123456B2") == "jp-b-7123456"
    assert library._same_key("JPA2026116115") != library._same_key("JPA2026116114") and library._same_key("メモ") == ""

    out = library.browse()
    assert out["counts"]["patent"] == 3 and out["total"] == 3          # 4 つの文書が 3 件に
    row = next(r for r in out["items"] if r["number"] == "特開2026-116114")
    assert row["ref"] == seeded["legacy"] and row["sensitivity"] == "public"   # 代表は公開の行
    assert row["local_pdf"] is True and row["local_pdf_protected"] is True
    assert row["copies"] == [{"ref": mine, "number": "JPA2026116114", "title": "JPA2026116114", "collection": "my-pdfs",
                              "sensitivity": "confidential", "ai_use": "allowed", "has_original": True, "protected": True}]
    assert row["summary_line"] == "手元の PDF の要約。" and "same_key" not in row
    assert all("copies" not in r for r in out["items"] if r is not row)
    # 検索でも 1 件。写しにだけ当たる言葉でも、まとめた行として出る
    assert [r["ref"] for r in library.browse(q="JPA2026116114")["items"]] == [seeded["legacy"]]
    only_copy = library.browse(q="請求項")["items"]
    assert [r["ref"] for r in only_copy] == [seeded["legacy"]] and only_copy[0]["hit"]["field"] == "本文" and only_copy[0]["local_pdf_protected"] is True
    # 文書は別のまま: どちらも個別に開け、区分は変わらない
    assert admin_client.get(f"/api/v1/knowledge/documents/{mine}").json()["sensitivity"] == "confidential"
    assert admin_client.get(f"/api/v1/knowledge/documents/{seeded['legacy']}").json()["sensitivity"] == "public"
    # 詳細: 自分を先頭に、両方の出どころ
    got = admin_client.get(f"/api/v1/knowledge/documents/{mine}/copies").json()["copies"]
    assert [c["ref"] for c in got] == [mine, seeded["legacy"]] and [c["protected"] for c in got] == [True, False]
    assert admin_client.get(f"/api/v1/knowledge/documents/{seeded['pagerank']}/copies").json() == {"copies": []}


def test_requires_login(client):
    from fastapi.testclient import TestClient

    from app.main import app

    fresh_client = TestClient(app)   # 共有の client はログイン済みのことがあるので、Cookie の無い別の client で確かめる
    assert fresh_client.get("/api/v1/knowledge/documents").status_code in (401, 403)


def test_ten_thousand_documents_list_fast():
    from app.knowledge import library, store

    store.create_collection("gazettes", shard="patents", kind="patent", sensitivity="public")
    cid = store.find_collection("gazettes").id
    filler = [{"n": i, "independent": i == 1, "text": "請求項の文。" * 60} for i in range(1, 9)]
    conn = store.connect("patents")
    try:
        conn.executemany(
            "INSERT INTO documents(collection_id, ext_id, title, meta, created, updated) VALUES(?,?,?,?,?,?)",
            [(cid, f"x{i}", f"US{i:07d}A1 発明 {i}", json.dumps({
                "category": "patent", "pub_number": f"US{i:07d}A1", "pub_date": f"{1990 + i % 35}-01-01",
                "assignees": [f"会社{i % 300}"], "section": "ABCDEFGH"[i % 8], "summary": "要約の文。" * 5,
                "claims": filler}, ensure_ascii=False), 1.0, 1.0) for i in range(10_000)])
        conn.commit()
    finally:
        conn.close()
    started = time.perf_counter()
    out = library.browse(section="G", page=3)
    elapsed = time.perf_counter() - started
    assert out["total"] == 1250 and len(out["items"]) == 50 and out["pages"] == 25
    assert elapsed < 3.0, f"1 万件の一覧が遅い: {elapsed:.2f}s"   # 実測 0.3 秒前後。機械の負荷に余裕を持たせる
    print(f"10k browse: {elapsed:.3f}s")
