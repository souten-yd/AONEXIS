"""本（購入した PDF・EPUB）の入口: 資料集 books・取り込みの口・書庫の「本」・守り（knowledge/books.py）。

目的:
- 本の資料集（books。分野 general・種類 book・機密）が必要なときに 1 つだけ作られ、同名で種類の違うものがあれば断ること。
- POST /knowledge/books/pdf-jobs が本の資料集を作って既存の読み取り（reader/register.ingest_file）へ渡すこと（新しい読み取りの系統を作らない）。
  ログインしていなければ 401/403。PDF・EPUB 以外は 422。
- 取り込んだ本が書庫の「本」に、題名・著者・出版社・年・章の数つきで並び、ほかの分類に混ざらないこと（counts・絞り込み・検索）。
- 本は常に機密・手元の LLM だけ（ai_use=local_only）。クラウド向けの検索（documents.allowed_for・store.search_all）は会話に結び付けても返さず、
  手元（local）は返す。LLM を呼ぶ前の関所（protection.is_protected_collection）は本の資料集を守る側として扱い、串刺し検索（unified_search）の
  手元の検索には出る。新しい関所は作らず、既存の方針の読み取りだけで効くこと。
- 名前を付け直しても参照・本文・原本・方針は変わらず、端末内の検索に新しい名前が出る。閲覧のみでは変更できない。
評価: 隔離した data に自作の小さな EPUB・PDF を入れる（利用者の本は使わない）。LLM・埋め込みは呼ばない。
対象: feature:knowledge, api:POST /api/v1/knowledge/books/pdf-jobs, file:backend/app/knowledge/books.py
根拠: 2026-12-04 利用者「DRM フリーの買った本の PDF があるが Knowledge のどこに入れたら、規格などとの統一抽出機能を使って図書として保存できるか？
  データは調査、検索などのデータとして再利用したい」。
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import data_dir
from app.knowledge import books, documents, ingest, library, protection, store
from app.knowledge.reader import register
from tests.conftest import CSRF_HEADERS
from tests.test_reader_harness import _epub


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import storage

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()

    async def no_embed(chunks, collection):
        return "", False

    monkeypatch.setattr(ingest, "_embed", no_embed)
    yield
    store._schema_ready.clear()


def test_books_collection_is_created_once_as_confidential_book_kind():
    ref = books.ensure_collection()
    assert (ref.name, ref.shard, ref.kind, ref.sensitivity) == ("books", "general", "book", "confidential")
    assert books.ensure_collection().name == "books" and [c["collection"] for c in store.list_collections()].count("books") == 1


def test_a_same_named_collection_of_another_kind_is_refused():
    store.create_collection("books", kind="general")
    with pytest.raises(store.KnowledgeError, match="本の資料集ではありません"):
        books.ensure_collection()


def test_book_job_endpoint_ensures_collection_and_uses_the_existing_reader(admin_client, monkeypatch, tmp_path):
    from app.jobs import service as jobs

    path = tmp_path / "b.epub"
    path.write_bytes(b"x")
    monkeypatch.setattr("app.files.service.resolve", lambda p: path if p == str(path) else (_ for _ in ()).throw(AssertionError(p)))
    made, calls = [], []

    class FakeJob:
        id = "job-1"

    def fake_create(kind, label, run, **kwargs):
        made.append((kind, run))
        return FakeJob()

    async def fake_ingest(collection, p, **kwargs):
        calls.append((collection, p, kwargs.get("title")))
        return {"doc_id": 1}

    monkeypatch.setattr(jobs, "create", fake_create)
    monkeypatch.setattr(register, "ingest_file", fake_ingest)
    r = admin_client.post("/api/v1/knowledge/books/pdf-jobs", json={"path": str(path), "title": "題名"}, headers=CSRF_HEADERS)
    assert r.status_code == 201 and r.json() == {"job_id": "job-1"}
    assert store.find_collection("books").kind == "book" and made[0][0] == "knowledge.pdf"
    asyncio.run(made[0][1](FakeJob()))
    assert calls == [("books", path, "題名")]                       # 既存の ingest_file（種類 book の入口の方針・profile）へ渡る
    txt = tmp_path / "b.txt"
    txt.write_text("x")
    monkeypatch.setattr("app.files.service.resolve", lambda p: txt)
    assert admin_client.post("/api/v1/knowledge/books/pdf-jobs", json={"path": str(txt)}, headers=CSRF_HEADERS).status_code == 422


def test_book_job_endpoint_requires_login():
    from fastapi.testclient import TestClient

    from app.main import app

    assert TestClient(app).post("/api/v1/knowledge/books/pdf-jobs", json={"path": "/x.pdf"}, headers=CSRF_HEADERS).status_code in (401, 403)


def _ingest_book(tmp_path) -> str:
    books.ensure_collection()
    out = asyncio.run(register.ingest_file("books", _epub(tmp_path)))
    return f"general:{out['doc_id']}"


def test_ingested_book_is_listed_under_book_with_its_fields(tmp_path):
    ref = _ingest_book(tmp_path)
    store.create_collection("notes")
    store.add_document("notes", [store.NewChunk("Alpha の一般メモ")], title="一般メモ", body="Alpha の一般メモ")
    page = library.browse(category="book")
    assert page["counts"]["book"] == 1 and page["counts"]["general"] == 1 and page["total"] == 1
    row = page["items"][0]
    assert row["ref"] == ref and row["category"] == "book" and row["title"] == "Test Book"
    assert row["authors"] == ["Jane Doe"] and row["publisher"] == "Pub Co" and row["year"] == 2019 and row["number"] == "9781234567897"
    assert row["chapters"] == 2 and row["ai_use"] == "local_only" and row["sensitivity"] == "confidential"
    assert [r["title"] for r in library.browse(category="general")["items"]] == ["一般メモ"]          # 本は一般へ混ざらない
    assert library.browse(category="book", publisher="Pub Co")["total"] == 1 and library.browse(category="book", year=2020)["total"] == 0
    assert library.browse(category="book", q="Jane")["items"][0]["hit"]["field"] == "著者"


def test_book_is_local_only_for_search_and_never_returned_to_cloud(tmp_path):
    ref = _ingest_book(tmp_path)
    doc = documents.get_document(ref)
    row = {"ref": ref, "collection": "books", "sensitivity": doc["sensitivity"], "ai_use": doc["ai_use"]}
    assert documents.allowed_for(row, "cloud") is False and documents.allowed_for(row, "cloud", bound=["books"]) is False
    assert documents.allowed_for(row, "local", bound=["books"]) is True
    assert protection.is_protected_doc(row) and protection.is_protected_collection("books")
    assert store.search_all("Alpha", consumer="cloud", bound=["books"], mode="fulltext") == []
    assert {h["collection"] for h in store.search_all("Alpha", consumer="local", bound=["books"], mode="fulltext")} == {"books"}
    with pytest.raises(protection.ProtectedLocalOnly):
        protection.require_local_for(["books"], "https://api.example.invalid/v1", "gpt-x")


def test_unified_search_returns_the_book_as_its_own_type_locally_but_not_to_cloud(tmp_path):
    """目的: 本を一般から分けて type=book で返す（札・件数・種類の絞り込み）。手元には出て、クラウド向けには今どおり返らない。
    根拠: 2026-12-04 利用者「探すに本の分類を足す」。新しい関所は作らず、既存の方針（local_only・機密）が効くこと。"""
    from app.knowledge import search_index, unified_search as U

    ref = _ingest_book(tmp_path)
    store.create_collection("notes")
    store.add_document("notes", [store.NewChunk("Alpha の一般メモ")], title="一般メモ", body="Alpha の一般メモ")
    U._rows_cache.update(at=0, rows={})
    U._names_cache.update(at=0, names={})
    U._result_cache.clear()
    assert U._type_of(ref, U.rows_by_ref()) == "book"
    assert U.parse_types("book,general") == ("book", "general")

    def run(**kw):
        return asyncio.run(U.search(U.Params(q="Alpha", rerank=False, translate=False, noesis=False, **kw), use_cache=False))

    local = run(types=("book",))
    assert [i["ref"] for i in local["items"]] == [ref] and local["items"][0]["type"] == "book"
    assert local["items"][0]["detail"]["authors"] == ["Jane Doe"] and local["items"][0]["detail"]["publisher"] == "Pub Co"
    assert [i["type"] for i in run(types=("general",))["items"]] == ["general"]      # 一般には本が混ざらない
    assert run()["facets"]["types"]["book"] == 1
    for kw in ({"types": ("book",)}, {}, {"collections": ("books",)}):
        assert [i for i in run(consumer="cloud", **kw)["items"] if i["type"] == "book"] == []
    # 後の試験へ索引・覚えを持ち越さない（test_unified_search は自分の data で作り直す前提）
    search_index._state.update(checked=0.0, path="")
    search_index._built.update(docs="", news="")
    U._rows_cache.update(at=0.0, rows={}, stamp=None)
    U._names_cache.update(at=0.0, names={}, stamp=None)
    U._result_cache.clear()


def test_rename_book_updates_catalog_and_search_without_touching_source(admin_client, tmp_path, monkeypatch):
    from app.knowledge import search_index, unified_search

    ref = _ingest_book(tmp_path)
    old = documents.get_document(ref)
    old_text = documents.document_text(ref)
    title = "幻想技術の手引き"
    url = f"/api/v1/knowledge/books/{ref}/title"
    queued = []
    monkeypatch.setattr(search_index, "after_write", queued.append)

    result = admin_client.patch(url, json={"title": f"  {title}  "}, headers=CSRF_HEADERS)
    assert result.status_code == 200, result.text
    assert result.json() == {"ref": ref, "title": title}
    assert queued == ["general"]
    new = documents.get_document(ref)
    assert new["title"] == title
    assert new["meta"]["book"] == old["meta"]["book"]
    assert {k: v for k, v in new.items() if k not in {"meta", "title"}} == {
        k: v for k, v in old.items() if k not in {"meta", "title"}
    }
    assert documents.document_text(ref) == old_text
    assert library.browse(category="book", q=title)["items"][0]["title"] == title
    assert documents.find_book_titles(title, consumer="local")[0]["ref"] == ref
    assert documents.find_book_titles(old["meta"]["book"]["title"], consumer="local")[0]["title"] == title
    assert documents.find_book_titles(title, consumer="cloud", bound=["books"]) == []
    result = admin_client.get("/api/v1/search", params={"types": "book", "q": title})
    assert result.status_code == 200
    assert [(item["ref"], item["title"]) for item in result.json()["items"]] == [(ref, title)]
    search_index.refresh(unified_search.rows_by_ref(), force=True)
    assert title in search_index.field_text(ref, "title", 0)

    assert admin_client.patch(url, json={"title": title}, headers=CSRF_HEADERS).status_code == 200
    assert queued == ["general"]
    assert admin_client.patch(url, json={"title": "  "}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.patch(url, json={"title": "甲\n乙"}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.patch(url, json={"title": "a" * 501}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.patch(url, json={"title": "異なる名称"}).status_code == 403
    assert documents.get_document(ref)["title"] == title


def test_rename_book_checks_scope_and_permissions(admin_client, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient
    from app.main import app
    from app.knowledge import trash
    from app.security.deps import get_current_user

    ref = _ingest_book(tmp_path)
    url = f"/api/v1/knowledge/books/{ref}/title"
    args = {"json": {"title": "新しい名称"}, "headers": CSRF_HEADERS}
    assert TestClient(app).patch(url, **args).status_code in (401, 403)
    for permission in ("workflows.run", "workflows.edit"):
        monkeypatch.setitem(app.dependency_overrides, get_current_user,
                            lambda: SimpleNamespace(role=SimpleNamespace(permissions_json=f'["{permission}"]')))
        assert admin_client.patch(url, **args).status_code == 403
        monkeypatch.delitem(app.dependency_overrides, get_current_user)
    store.create_collection("reports")
    report = store.add_document("reports", [store.NewChunk("report")], title="Report")
    assert admin_client.patch(f"/api/v1/knowledge/books/general:{report['doc_id']}/title", **args).status_code == 404
    for invalid in ("general:9999999999999999999", "general:" + "9" * 4301, "general:²"):
        assert admin_client.patch(f"/api/v1/knowledge/books/{invalid}/title", **args).status_code == 404
    assert trash.trash([ref])["trashed"] == [ref]
    assert admin_client.patch(url, **args).status_code == 404


def test_book_display_name_survives_a_forced_reread():
    books.ensure_collection()
    seed = store.add_document("books", [store.NewChunk("Original")], ext_id="synthetic",
                              meta={"book": {"title": "Original"}}, title="Original")
    books.rename(f"general:{seed['doc_id']}", "Custom Book")
    updated = store.add_document("books", [store.NewChunk("Rescanned")], ext_id="synthetic", force=True,
                                 meta={"book": {"title": "Original"}}, title="Original")
    assert documents.get_document(f"general:{updated['doc_id']}")["title"] == "Custom Book"
