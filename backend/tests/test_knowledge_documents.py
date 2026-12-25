"""文書を単位にした RAG（書誌の関係・全文か骨格・規格・PDF・AI アシスタントの道具）。

目的:
- 特許・規格は文書を単位に探し、入るなら全文、入らなければ骨格（要約・請求項・適用範囲・引用規格）と該当箇所を
  元の順で渡すこと。reranker の上位 k 件で文書の中身を削らないこと。
- 公報番号・規格番号で書誌の関係（引用する・引用される・別の版）を結び、検索で 1 hop 広げること。
- 規格は条項で分割し、番号で引け、利用判定で本文の保存・AI 利用を止めること。旧版を現行にしないこと。
- PDF からページの文章・図のページの画像・原本を保存し、ページを locator に持つこと。
- AI アシスタントの道具は、cloud のモデルへ機密・AI 利用の許されない規格を渡さないこと。

根拠: 2026-11-21 利用者「特許・規格は書誌全体が関係する。上位何件に絞れない。コンテキストが十分なら全文を入れて回答」
「PDF から画像・文章・波形グラフ・表を抽出して記録し、体系的に引き出す規格検索」。docs/research-patent-standards-rag.md。
"""
from __future__ import annotations

import asyncio
import shutil
import zlib

import pytest

from app.config import data_dir
from tests.conftest import CSRF_HEADERS


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    store._schema_ready.clear()


PATENT_A = ("【書誌事項】特開2026-116114\n【要約】【課題】スイッチング損失を減らす。\n【特許請求の範囲】\n【請求項１】\n"
            "スイッチング素子と、制御部と、を備えるインバータ。\n【請求項２】\n前記制御部がＰＷＭ制御する請求項１のインバータ。\n"
            "【発明の詳細な説明】\n【技術分野】電力変換。\n" + "実施例の説明。" * 400 + "\n先行技術: 特許第7123456号、IEC 61000-4-2:2008 に準拠。")
PATENT_B = "【書誌事項】特許第7123456号\n【特許請求の範囲】\n【請求項１】\nゲート駆動回路を備える電力変換装置。\n" + "従来例。" * 50
STANDARD = ("1 適用範囲\nこの規格は静電気放電イミュニティ試験について規定する。\n"
            "2 引用規格\nIEC 60050-161 は、この規格に引用されることによって、この規格の規定の一部を構成する。\n"
            "3 用語及び定義\n3.1 接触放電\n電極を供試装置に接触させて放電する方法。\n"
            "5 試験レベル\n接触放電の試験レベルは 2 kV、4 kV、6 kV、8 kV とする。\n")


def _patents():
    from app.knowledge import store

    store.create_collection("lit", shard="patents", kind="patent")
    a = store.add_document("lit", [store.NewChunk(PATENT_A[i:i + 600]) for i in range(0, len(PATENT_A), 600)],
                           title="特開2026-116114 インバータ", body=PATENT_A)
    b = store.add_document("lit", [store.NewChunk(PATENT_B)], title="特許第7123456号 電力変換装置", body=PATENT_B)
    return f"patents:{a['doc_id']}", f"patents:{b['doc_id']}"


def test_bibliographic_links_and_one_hop_expansion():
    from app.knowledge import documents

    a, b = _patents()
    related = documents.related_documents(a)
    assert {"ref": b, "relation": "cites"}.items() <= related[0].items()
    assert documents.related_documents(b)[0]["relation"] == "cited_by"
    ranked = documents.search_documents("スイッチング損失", names=["lit"], consumer="local", mode="fulltext")
    assert ranked[0]["ref"] == a and any(d["ref"] == b and d["relation"] == "cites" for d in ranked)
    exact = documents.search_documents("特許第7123456号", names=["lit"], consumer="local", mode="fulltext")
    assert exact[0]["ref"] == b and exact[0]["relation"] == "exact"


def test_whole_documents_when_they_fit_else_outline_with_all_claims():
    from app.knowledge import context, documents

    a, _ = _patents()
    ranked = documents.search_documents("インバータ 請求項", names=["lit"], consumer="local", mode="fulltext")
    full = context.build("q", ranked, budget_chars=200_000)
    assert full.mode == "full" and PATENT_A in full.text and full.sources[0]["label"] == "D1"
    small = context.build("q", ranked, budget_chars=3_000, max_docs=1)
    assert small.mode == "outline"
    assert "【請求項１】" in small.text and "【請求項２】" in small.text     # 請求項は削らない
    assert len(small.text) < 3_600


def test_cloud_consumers_get_no_confidential_or_prohibited_documents():
    from app.knowledge import documents, store

    _patents()
    store.create_collection("pub", shard="patents", kind="patent", sensitivity="public")
    store.add_document("pub", [store.NewChunk("インバータの公開公報")], title="公開")
    store.add_document("pub", [store.NewChunk("インバータの規格本文")], title="規格", ai_use="prohibited")
    cloud = documents.search_documents("インバータ", consumer="cloud", mode="fulltext")
    assert [d["title"] for d in cloud] == ["公開"]
    local = documents.search_documents("インバータ", consumer="local", mode="fulltext")
    assert "規格" not in [d["title"] for d in local] and len(local) >= 2      # prohibited はローカルにも出ない（2026-12-20 変更）
    human = documents.search_documents("インバータ", consumer="human", mode="fulltext")
    assert "規格" in [d["title"] for d in human]


def test_standards_are_split_by_clause_and_gated_by_license():
    from app.knowledge import documents, standards

    async def no_embed(chunks, collection):
        return "", False

    from app.knowledge import ingest
    ingest_embed = ingest._embed
    ingest._embed = no_embed
    try:
        allowed = asyncio.run(standards.register(designation="JIS C 61000-4-2", title="静電気放電イミュニティ試験",
                                                 edition="2012", instrument="written_permission", text=STANDARD,
                                                 permission_ref="JSA-AI-1", reviewer="owner", reviewed_on="2026-11-21",
                                                 granted_storage="shared_server", granted_ai_use="local_only"))
        bought = asyncio.run(standards.register(designation="IEC 61000-4-3:2020", title="放射イミュニティ",
                                                instrument="purchase", text="本文" * 100))
    finally:
        ingest._embed = ingest_embed
    assert allowed["license"]["storage"] == "shared_server" and allowed["fulltext_stored"]
    assert bought["license"]["ai_use"] == "prohibited" and not bought["fulltext_stored"]
    assert documents.document_text(bought["doc_ref"]) == ""                    # 購入した本文は持たない
    def found(question):       # 規格の検索は共通の検索（documents.search_documents・GET /search の中身）だけ
        return documents.search_documents(question, names=["standards"], consumer="human", mode="fulltext", expand=False)

    hits = found("試験レベル")
    assert hits[0]["hits"][0]["locator"]["clause"] == "5"
    assert found("JIS C 61000-4-2")[0]["relation"] == "exact"
    assert "IEC 61000-4-3" in found("IEC 61000-4-3")[0]["title"]
    rows = {s["designation"]: s for s in standards.list_standards()}
    assert rows["IEC 61000-4-3:2020"]["storage"] == "personal_copy"
    outline = documents.document_outline(allowed["doc_ref"], [], limit=5000)
    assert "適用範囲" in outline and "引用規格" in outline


def test_every_write_goes_through_intake_and_standards_need_license_input(admin_client, monkeypatch, tmp_path):
    """知識の DB への書き込みは intake（入口）だけ。ライセンスの判定も intake の中だけ。

    - 汎用の口（資料集の文書追加・ingest・PDF・分類表・RAG の取り込みノードの関数・コピー）は license_input を持たないので、
      規格の分野（shard=standards）へは入れない。経路ごとの「規格なら断る」は書かない（入口の 1 か所）。
    - store.add_document と standards_license.evaluate の呼び出しは intake.py の外に無いこと（コードの検査。news の記事は別の設計）。
    根拠: 2026-11-29 利用者「ライセンス判定は入り口を統合して、その前で判定して DB に登録。いろんな経路で判定しない」・
    Claude の調査（資料の管理から standards へ直接足せた穴）。
    """
    import re
    from pathlib import Path

    from app.knowledge import ingest, standards, store
    from app.workflows import rag

    async def no_embed(*a, **k):
        raise AssertionError("入口で断る前に埋め込みへ進んではいけない")

    monkeypatch.setattr(rag, "_embed_batched", no_embed)
    monkeypatch.setattr(ingest, "_embed", no_embed)
    standards.ensure_collection()
    r = admin_client.post("/api/v1/knowledge/collections/standards/documents",
                          json={"text": "購入した規格の本文", "source": "x"}, headers=CSRF_HEADERS)
    assert r.status_code == 422 and "Knowledge" in r.json()["detail"] and "規格" in r.json()["detail"], r.text
    with pytest.raises(rag.RagError):                                   # RAG の取り込みノードなど、API を通らない呼び出しも同じ
        asyncio.run(rag.add_document("standards", "購入した規格の本文", "x"))
    with pytest.raises(store.KnowledgeError):
        asyncio.run(ingest.ingest_text("standards", "購入した規格の本文", title="x"))
    with pytest.raises(store.KnowledgeError):
        asyncio.run(ingest.ingest_pdf("standards", tmp_path / "none.pdf"))
    with pytest.raises(store.KnowledgeError):
        asyncio.run(ingest.ingest_classification("standards", "A01B\t説明"))
    with pytest.raises(store.KnowledgeError):
        store.copy_collection("standards", "standards-copy")
    # 入れ物（Admission）を入口の外で作って write へ渡しても書けない（分野を偽る・判定の記録の無い規格）。2026-11-29 Claude のレビュー
    from app.knowledge import intake
    chunk = [store.NewChunk(text="購入した規格の本文", locator={})] if hasattr(store, "NewChunk") else []
    for forged in (intake.Admission(collection="standards", shard="general"),
                   intake.Admission(collection="standards", shard="standards")):
        with pytest.raises(store.KnowledgeError):
            intake.write(forged, chunk)
    assert store.list_documents("standards") == []
    # 規格でない資料集は今までどおり入口を通って足せる
    store.create_collection("docs")

    async def fake_embed(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", fake_embed)
    asyncio.run(ingest.ingest_text("docs", "一般の資料", title="A"))
    assert len(store.list_documents("docs")) == 1
    # 入口の外から DB へ書く所・ライセンスを判定する所が無いこと
    app_dir = Path(store.__file__).resolve().parents[1]
    writers, judges = [], []
    for path in app_dir.rglob("*.py"):
        rel = path.relative_to(app_dir).as_posix()
        text = path.read_text(encoding="utf-8")
        if re.search(r"\b(?:k?store)\.add_document\b|\bstore\.add_document\b", text) and rel not in (
                "knowledge/intake.py", "news/rag.py"):
            writers.append(rel)
        if re.search(r"\bsl\.evaluate\(|standards_license\.evaluate\(", text) and rel not in (
                "knowledge/access_gate.py", "knowledge/standards_license.py"):      # ライセンスの判定は資料の関所（2026-12-20）の中だけ
            judges.append(rel)
    assert writers == [] and judges == [], (writers, judges)


def test_new_edition_supersedes_the_current_one(admin_client):
    from app.knowledge import standards

    for edition in ("2008", "2025"):
        asyncio.run(standards.register(designation=f"IEC 61000-4-2:{edition}", title="ESD", instrument="purchase"))
    status = {s["edition"]: s["status"] for s in standards.list_standards()}
    assert status == {"2008": "superseded", "2025": "current"}
    q = {"q": "IEC 61000-4-2", "types": "standard", "source": "local"}
    assert len(admin_client.get("/api/v1/search", params={**q, "drop_superseded": "true"}).json()["items"]) == 1    # 旧版は共通の検索でも出さない
    assert len(admin_client.get("/api/v1/search", params=q).json()["items"]) == 2


def _pdf(pages: list[str]) -> bytes:
    """ASCII だけの最小の PDF（テスト用）。"""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids = []
    font = len(pages) * 2 + 3
    for i, text in enumerate(pages):
        page_no, content_no = 3 + i * 2, 4 + i * 2
        kids.append(f"{page_no} 0 R")
        lines = "".join(f"BT /F1 12 Tf 40 {760 - 18 * j} Td ({line}) Tj ET\n" for j, line in enumerate(text.split("\n")))
        stream = zlib.compress(lines.encode())
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 {font} 0 R >> >> "
                    f"/Contents {content_no} 0 R >>")
        objs.append((f"<< /Length {len(stream)} /Filter /FlateDecode >>\nstream\n", stream))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(pages)} >>"
    objs.append("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(out))
        if isinstance(obj, tuple):
            out += f"{n} 0 obj\n{obj[0]}".encode() + obj[1] + b"\nendstream\nendobj\n"
        else:
            out += f"{n} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="poppler-utils が無い")
def test_pdf_pages_figures_and_original_are_kept(tmp_path, monkeypatch):
    from app.knowledge import documents, ingest, pdf_ingest, store

    async def no_embed(chunks, collection):
        return "", False

    async def vlm(png, job=None):
        assert png.startswith(b"\x89PNG")
        return "Figure 1: block diagram of the inverter (inference)"

    monkeypatch.setattr(ingest, "_embed", no_embed)
    monkeypatch.setattr(pdf_ingest, "describe_page", vlm)
    path = tmp_path / "spec.pdf"
    path.write_bytes(_pdf(["1 Scope\nThis document specifies the inverter test with enough words to skip OCR here.",
                           "Figure 1 shows the block diagram\nTable 1 lists the voltage levels for the inverter test."]))
    store.create_collection("docs")
    result = asyncio.run(ingest.ingest_pdf("docs", path, title="Spec"))
    assert result["pdf"]["page_count"] == 2 and result["pdf"]["figure_pages"] == [2]
    assert result["pdf"]["figures_described"] == [2]
    doc = documents.get_document(f"general:{result['doc_id']}")
    roles = sorted(a["role"] for a in doc["assets"])
    assert roles == ["layout", "original", "page"]
    assert store.blob_path(next(a["sha256"] for a in doc["assets"] if a["role"] == "original")).read_bytes() == path.read_bytes()
    hits = store.search(["docs"], "block diagram", mode="fulltext")
    assert any(h["locator"].get("kind") == "figure" and h["locator"]["page"] == 2 for h in hits)
    assert any(h["locator"].get("page") == 1 for h in store.search(["docs"], "Scope inverter", mode="fulltext"))
    assert doc["annotations"][0]["basis"] == "model_inference"


def test_assistant_tool_respects_the_consumer(monkeypatch):
    from app.knowledge import context, store
    from app.workflows import chat_tools

    _patents()

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    call = {"name": chat_tools.SEARCH_KNOWLEDGE, "arguments": '{"query": "スイッチング損失"}'}
    text, record = asyncio.run(chat_tools.run_knowledge(call, consumer="local", bound=[], max_chars=200_000))
    assert record["mode"] == "full" and "【請求項１】" in text and "[D1]" in text
    text, record = asyncio.run(chat_tools.run_knowledge(call, consumer="cloud", bound=[], max_chars=200_000))
    assert record["count"] == 0     # 機密の公報は cloud へ出さない
    assert store.has_shared_collections()


def test_knowledge_api_find_document_and_asset(admin_client, monkeypatch):
    from app.knowledge import context, store

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    a, b = _patents()
    sha = store.put_blob("patents", b"\x89PNG\r\n\x1a\nfig", "image/png", role="figure")
    conn = store.connect("patents")
    conn.execute("INSERT INTO document_assets(doc_id, sha256, role, ord, meta) VALUES(?,?,?,?,?)",
                 (int(a.split(":")[1]), sha, "figure", 0, "{}"))
    conn.commit()
    conn.close()
    r = admin_client.get("/api/v1/search", params={"q": "スイッチング損失", "types": "patent", "source": "local"})
    assert r.status_code == 200 and r.json()["items"][0]["local_ref"] == a
    doc = admin_client.get(f"/api/v1/knowledge/documents/{a}").json()
    assert doc["related"][0]["ref"] == b and doc["assets"][0]["url"].endswith(sha)
    assert admin_client.get(doc["assets"][0]["url"]).content.startswith(b"\x89PNG")
    assert admin_client.get("/api/v1/knowledge/assets/" + "0" * 64).status_code == 404
    assert admin_client.get("/api/v1/knowledge/documents/../etc").status_code in (404, 422)
    decided = admin_client.post("/api/v1/knowledge/standards/decide", json={"designation": "JIS C 0001"},
                                headers=CSRF_HEADERS).json()
    assert decided["ai_use"] == "prohibited"


def test_exact_book_title_recovers_from_all_news_body_pool(monkeypatch):
    from app.knowledge import documents, store

    store.create_collection("books", shard="general", kind="book")
    book = store.add_document("books", [store.NewChunk("no title in this OCR body")],
        title="Asset Filename", ai_use="local_only", meta={"book": {"title": "Synthetic Converter Handbook",
                                                           "toc": [{"title": "Fundamentals", "page": 3}]}})
    store.create_collection("news-technical", shard="news", kind="news", sensitivity="public")
    news = store.add_document("news-technical", [store.NewChunk("Synthetic Converter Handbook")], title="Daily report")
    real_search = store.search

    def saturated(*args, **kwargs):
        return real_search(["news-technical"], "Synthetic Converter Handbook", mode="fulltext", limit=80)

    monkeypatch.setattr(store, "search", saturated)
    names = ["books", "news-technical"]
    q = "  ＳＹＮＴＨＥＴＩＣ Converter   Handbook  "
    res = documents.search_documents(q, names=names, consumer="local", mode="hybrid", expand=False)
    assert [r["ref"] for r in res] == [f"general:{book['doc_id']}", f"news:{news['doc_id']}"]
    assert res[0]["relation"] == "title" and res[0]["title"] == "Synthetic Converter Handbook"
    for label in ("cloud", "local"):
        scope = names if label == "cloud" else ["news-technical"]
        hidden = documents.search_documents(q, names=scope, consumer=label, bound=["books"], mode="hybrid", expand=False)
        assert [r["ref"] for r in hidden] == [f"news:{news['doc_id']}"]
    assert not documents.find_book_titles('"Synthetic Converter Handbook" -report')
    assert not documents.find_book_titles("Synthetic Converter Handbook OR notes")
    assert not documents.find_book_titles(q, names=[])
    assert not documents.find_book_titles("Converter Handbook")


def test_exact_book_tool_uses_registered_toc_without_embedding_or_full_text(monkeypatch):
    from app.knowledge import context, documents, store
    from app.workflows import chat_tools

    store.create_collection("books", shard="general", kind="book")
    book = store.add_document("books", [store.NewChunk("private body should not be read")],
        title="Synthetic Converter Handbook", ai_use="local_only", meta={"title_ja": "合成変換器ハンドブック",
            "book": {"title": "Synthetic Converter Handbook", "authors": ["Author Fixture One", "Author Fixture Two"],
                     "toc": [{"title": "Chapter 1: conversion", "page": 5}]}})
    store.add_document("books", [store.NewChunk("this prohibited record must not appear")],
        title="Synthetic Converter Handbook", ai_use="prohibited")

    async def no_embed(*args):
        raise AssertionError("explicit title sent to embedding")

    def no_body(*args):
        raise AssertionError("title lookup read the entire body")

    monkeypatch.setattr(context, "query_vector", no_embed)
    monkeypatch.setattr(documents, "document_text", no_body)
    call = {"name": "search_knowledge", "arguments": '{"query":"Knowledgeの『Synthetic Converter Handbook』の目次を教えて"}'}
    text, meta = asyncio.run(chat_tools.run_knowledge(call, consumer="local", bound=[], max_chars=2400))
    assert meta.get("count") == 1 and meta["sources"][0]["label"] == "D1", (text, meta)
    assert f"general:{book['doc_id']}" in {x["ref"] for x in meta["sources"]} and all(x["protected"] for x in meta["sources"])
    assert "Chapter 1: conversion" in text and "private body" not in text
    assert "著者: Author Fixture One、Author Fixture Two" in text
    text, meta = asyncio.run(chat_tools.run_knowledge(call, consumer="local", bound=[], max_chars=2400,
                                                     exclude_protected=True))
    assert meta["count"] == 0 and meta["hidden_protected"] == 1
    assert "Chapter 1" not in text and "Synthetic Converter Handbook" not in text
    result, rows = asyncio.run(context.search_and_build("合成変換器ハンドブックの章構成", consumer="local",
                                                        budget_chars=2400))
    assert f"general:{book['doc_id']}" in {r["ref"] for r in rows} and result.mode == "outline"
    assert len(result.text) <= 2400
    result, rows = asyncio.run(context.search_and_build("Synthetic Converter Handbook", consumer="local",
                                                        budget_chars=2400))
    assert f"general:{book['doc_id']}" in {r["ref"] for r in rows} and result.mode == "outline"
    assert "著者: Author Fixture One、Author Fixture Two" in result.text


@pytest.mark.parametrize("change", ["replacement", "prohibited_replacement", "policy_revoked"])
def test_exact_book_outline_drops_changed_snapshot_without_citation(monkeypatch, change):
    # An exact-title hit is not permission to read whichever record now has that ID.
    from app.knowledge import context, documents, store

    title = "Synthetic Converter Handbook"
    store.create_collection("books", shard="general", kind="book", sensitivity="public")

    def add(label, ai_use):
        return store.add_document("books", [store.NewChunk(f"{label} body")],
                                  title=title, sensitivity="public", ai_use=ai_use,
                                  meta={"book": {"title": title, "toc": [{"title": f"{label} TOC"}]}})

    old = add("original fixture", "allowed")
    find = documents.find_book_titles

    def swap_after_lookup(*args, **kwargs):
        hits = find(*args, **kwargs)
        assert [h["ref"] for h in hits] == [f"general:{old['doc_id']}"]
        if change == "policy_revoked":
            conn = store.connect("general")
            try:
                # No timestamp bump: retry must still obey current authorization.
                conn.execute("UPDATE documents SET ai_use='prohibited' WHERE id=?", (old["doc_id"],))
                conn.commit()
            finally:
                conn.close()
        else:
            assert store.delete_document("books", old["doc_id"])
            policy = "prohibited" if change == "prohibited_replacement" else "allowed"
            replacement = add("replacement fixture", policy)
            assert replacement["doc_id"] == old["doc_id"]
        return hits

    async def no_embed(*args):
        raise AssertionError("changed exact book sent to embedding")

    monkeypatch.setattr(documents, "find_book_titles", swap_after_lookup)
    monkeypatch.setattr(context, "query_vector", no_embed)
    built, ranked = asyncio.run(context.search_and_build(f"『{title}』の目次", consumer="cloud",
                                                         names=["books"], budget_chars=2400))
    assert built.mode == "empty" and built.text == "" and built.sources == [] and ranked == []


@pytest.mark.parametrize("suffix", ["について、整流回路の説明をして", "について", "の目次にある整流回路はどう動きますか？"])
def test_quoted_book_content_question_keeps_normal_search_and_prioritizes_title(monkeypatch, suffix):
    from app.knowledge import context, store

    title = "Synthetic Converter Handbook"
    store.create_collection("books", shard="general", kind="book")
    book = store.add_document("books", [store.NewChunk("Book body: the rectifier converts alternating current.")],
                              title=title, ai_use="local_only",
                              meta={"book": {"title": title, "toc": [{"title": "Outline fixture only"}]}})
    store.create_collection("news-technical", shard="news", kind="news", sensitivity="public")
    news = store.add_document("news-technical", [store.NewChunk("Synthetic Converter Handbook 整流回路")],
                              title="A news headline")
    search = store.search
    embedding_calls = []

    def saturated(*args, **kwargs):
        return search(["news-technical"], "Synthetic Converter Handbook", mode="fulltext", limit=80,
                      evidence_snapshot=kwargs.get("evidence_snapshot", False))

    async def embed(question):
        embedding_calls.append(question)
        return None, ""

    monkeypatch.setattr(store, "search", saturated)
    monkeypatch.setattr(context, "query_vector", embed)
    question = f"『{title}』{suffix}"
    built, ranked = asyncio.run(context.search_and_build(question, consumer="local", budget_chars=2400))
    assert embedding_calls == [question]
    assert [row["ref"] for row in ranked] == [f"general:{book['doc_id']}", f"news:{news['doc_id']}"]
    assert built.mode == "full" and "Book body: the rectifier" in built.text
    assert "Outline fixture only" not in built.text


def test_exact_and_related_never_cross_into_unbound_conversation():
    from app.knowledge import documents, store

    store.create_collection("source-public", sensitivity="public")
    store.create_collection("unrelated-conversation", kind="conversation", sensitivity="public")
    anchor = store.add_document("source-public", [store.NewChunk("trigger inverter topology")],
                                title="Public example", body="trigger inverter topology cites IEC 61000-4-2")
    hidden = store.add_document("unrelated-conversation", [store.NewChunk("PRIVATE_REFERENCE_CANARY")],
                                title="IEC 61000-4-2 Private reference", body="PRIVATE_REFERENCE_CANARY")
    anchor_ref, hidden_ref = f"general:{anchor['doc_id']}", f"general:{hidden['doc_id']}"
    assert any(ref["ref"] == hidden_ref for ref in documents.related_documents(anchor_ref))
    assert documents.search_documents("IEC 61000-4-2", names=[], consumer="local") == []
    assert documents.search_documents("IEC 61000-4-2", names=["unrelated-conversation"], consumer="local") == []
    hits = documents.search_documents("trigger inverter", consumer="local", mode="fulltext")
    assert anchor_ref in {r["ref"] for r in hits} and hidden_ref not in {r["ref"] for r in hits}
    bound = ["unrelated-conversation"]
    hits = documents.search_documents("trigger inverter", consumer="local", mode="fulltext", bound=bound)
    assert hidden_ref in {r["ref"] for r in hits}
    hits = documents.search_documents("trigger inverter", names=["source-public"], consumer="local",
                                      mode="fulltext", bound=bound)
    assert hidden_ref not in {r["ref"] for r in hits}


@pytest.mark.parametrize("budget", [3500, 15000])
@pytest.mark.parametrize("change", ["reused_id", "new_public_version", "revoked", "became_protected"])
def test_title_ranked_content_drops_changed_document_and_citation(monkeypatch, budget, change):
    from app.knowledge import context, documents, store

    title = "Synthetic Converter Handbook"
    store.create_collection("books", shard="general", kind="book", sensitivity="public")
    old = store.add_document("books", [store.NewChunk("rectifier original excerpt")],
                             title=title, body="rectifier old public content " * 250, ai_use="allowed")
    search = documents.search_documents

    async def no_vector(question):
        return None, ""

    def swap_after_rank(*args, **kwargs):
        hits = search(*args, **kwargs)
        assert hits[0]["relation"] == "title" and hits[0].get("_book_version")
        if change in ("reused_id", "new_public_version"):
            assert store.delete_document("books", old["doc_id"])
            new = store.add_document("books", [store.NewChunk("NEVER_EXPOSE_REPLACEMENT_EXCERPT")],
                                     title=title, body="NEVER_EXPOSE_REPLACEMENT_BODY " * 250,
                                     ai_use="allowed" if change == "new_public_version" else "prohibited")
            assert new["doc_id"] == old["doc_id"]
        else:
            conn = store.connect("general")
            try:
                # An ACL change must be detected even when the timestamp was unchanged.
                conn.execute("UPDATE documents SET ai_use=? WHERE id=?",
                             ("local_only" if change == "became_protected" else "prohibited", old["doc_id"]))
                conn.commit()
            finally:
                conn.close()
        return hits

    def never_load_by_id(*_a, **_kw):
        pytest.fail("title result bypassed its ranked-version read fence")

    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(documents, "search_documents", swap_after_rank)
    monkeypatch.setattr(documents, "document_text", never_load_by_id)
    monkeypatch.setattr(documents, "document_outline", never_load_by_id)
    built, ranked = asyncio.run(context.search_and_build(f"『{title}』について、rectifier を説明して",
                                                         consumer="local", exclude_protected=True,
                                                         names=["books"], budget_chars=budget))
    assert built.mode == "empty" and built.text == "" and built.sources == [] and ranked == []


def test_long_title_book_restores_relevant_excerpt_when_news_owns_global_hits(monkeypatch):
    from app.knowledge import context, store

    title = "Synthetic Converter Handbook"
    store.create_collection("books", kind="book", shard="general")
    store.create_collection("latest", kind="news", shard="news", sensitivity="public")
    book = store.add_document("books",
        [store.NewChunk(f"Unrelated chapter {i} on transformers. " * 30) for i in range(12)] +
        [store.NewChunk("RECTIFIER_CANARY rectifier rectification bridge", locator={"heading": "Rectifier circuits"})],
        title=title, ai_use="local_only")
    store.add_document("latest", [store.NewChunk(f"{title} rectifier news")], title="News distraction")
    search = store.search
    monkeypatch.setattr(store, "search", lambda *_a, **_k: search(["latest"], "rectifier", mode="fulltext", limit=80))

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    built, ranked = asyncio.run(context.search_and_build(f"『{title}』について rectifier を説明して",
                                                         consumer="local", budget_chars=3500))
    assert built.mode == "outline"
    assert ranked[0]["ref"] == f"general:{book['doc_id']}"
    assert built.sources[0]["label"] == "D1" and "RECTIFIER_CANARY" in built.text


@pytest.mark.parametrize("route", ["match", "exact", "cites"])
@pytest.mark.parametrize("change", ["reused_public_id", "revoked"])
def test_ranked_body_evidence_never_reopens_id_after_rank(monkeypatch, route, change):
    from app.knowledge import context, documents, store

    store.create_collection("books", shard="general", kind="book", sensitivity="public")
    store.add_document("books", [store.NewChunk("anchorlexical")], title="JIS C 0001 Synthetic upstream",
                       body="anchorlexical reference IEC 61000-4-2")
    old = store.add_document("books", [store.NewChunk("targetlexical ALLOWED_BODY")],
                             title="IEC 61000-4-2 target", body="ALLOWED_BODY", ai_use="allowed")
    ref = f"general:{old['doc_id']}"
    question = {"match": "targetlexical", "exact": "IEC 61000-4-2", "cites": "anchorlexical"}[route]
    if route == "exact":
        monkeypatch.setattr(store, "search", lambda *_a, **_k: [])
    stage = "related_rows" if route == "cites" else "search_documents"      # 引用でたどった行は、並べ直しの後の段で足される（2026-12-26）
    search = getattr(documents, stage)

    def mutate_after_rank(*args, **kwargs):
        candidates = search(*args, **kwargs)
        hit = [d for d in candidates if d["ref"] == ref][0]
        assert hit["relation"] == route and hit["_evidence_version"]
        if change == "revoked":
            conn = store.connect("general")
            try:
                conn.execute("UPDATE documents SET ai_use='prohibited' WHERE id=?", (old["doc_id"],))
                conn.commit()
            finally:
                conn.close()
        else:
            assert store.delete_document("books", old["doc_id"])
            other = store.add_document("books", [store.NewChunk("REPLACEMENT_SECTION")],
                                       title="IEC 61000-4-2 target", body="REPLACEMENT_BODY", ai_use="allowed")
            assert other["doc_id"] == old["doc_id"]
        return candidates

    async def no_vector(question):
        return None, ""

    def never_by_id(*_a, **_k):
        pytest.fail("ranked body or excerpt bypassed its version lock")

    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(documents, stage, mutate_after_rank)
    monkeypatch.setattr(documents, "document_text", never_by_id)
    monkeypatch.setattr(documents, "document_outline", never_by_id)
    built, ranked = asyncio.run(context.search_and_build(question, consumer="local", names=["books"], budget_chars=3000))
    assert all(d["ref"] != ref for d in ranked + built.sources)
    assert "ALLOWED_BODY" not in built.text and "REPLACEMENT" not in built.text


def test_hydrated_ordinary_hits_must_still_be_in_selected_public_collections(monkeypatch):
    from app.knowledge import context, documents, store

    names = ["selected-general-fixture", "unselected-general-fixture"]
    refs = []
    for name, marker in zip(names, ["SELECTED_BODY_CANARY", "UNSELECTED_BODY_CANARY"], strict=True):
        store.create_collection(name, shard="general", kind="generic", sensitivity="public")
        doc = store.add_document(name, [store.NewChunk(f"ZXVfixture {marker}")],
                                 title=name, body=marker, sensitivity="public", ai_use="allowed")
        refs.append(f"general:{doc['doc_id']}")
    search = store.search

    def return_misrouted_hydration(requested, *args, **kwargs):
        assert requested == names[:1]
        return search(names, *args, **kwargs)

    async def no_vector(_):
        return None, ""

    monkeypatch.setattr(store, "search", return_misrouted_hydration)
    monkeypatch.setattr(context, "query_vector", no_vector)
    built, ranked = asyncio.run(context.search_and_build("ZXVfixture", consumer="local",
                                                         names=names[:1], budget_chars=5000))
    assert [hit["ref"] for hit in ranked] == refs[:1]
    assert [ref["ref"] for ref in built.sources] == refs[:1]
    assert "SELECTED_BODY_CANARY" in built.text and "UNSELECTED_BODY_CANARY" not in built.text
