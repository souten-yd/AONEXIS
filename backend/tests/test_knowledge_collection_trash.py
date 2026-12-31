"""置き場（コレクション）ごとの削除もごみ箱を通ること（trash.trash_collection・DELETE /knowledge/collections/{name}・POST …/restore）。

目的:
- 利用者が作った置き場を消すと中身は 30 日間ごみ箱に入り（置き場の行は消える）、戻すと同じ名前・設定・中身で作り直される。30 日後の掃除で本当に消える。
- 本・規格のような決まった置き場は、置き場そのものを残して中身だけをごみ箱へ入れる（消えない）。規格・守る資料も同じ後始末で、判定シートの記録（meta.policy）は戻すと残っている。
- 消す前の確認が、消える件数と種類（本・守る資料・規格）を返す。ニュースの置き場・ごみ箱の予約名は消せない。監査に件数だけ残り、題名は残らない。
評価: 隔離した data に作り物の文書を直接入れ、関数と API の応答を確かめる（時計は now を渡して進める）。LLM・埋め込みは呼ばない。
対象: feature:knowledge, api:DELETE /api/v1/knowledge/collections/{name}, api:POST /api/v1/knowledge/collections/{name}/restore, file:backend/app/knowledge/trash.py
根拠: 2026-12-05 利用者「置き場を全部削除したら本（11,922 チャンク）が完全に消えた。データベースとしては不具合では？」。
"""
from __future__ import annotations

import shutil
import time

import pytest

from app.config import data_dir
from tests.conftest import CSRF_HEADERS

API = "/api/v1/knowledge"


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import search_index, storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    search_index._built.update(docs="", news="")
    store._schema_ready.clear()


def _add(collection: str, title: str, body: str, **kw) -> str:
    from app.knowledge import store

    ref = store.find_collection(collection)
    return f"{ref.shard}:{store.add_document(collection, [store.NewChunk(body)], title=title, body=body, **kw)['doc_id']}"


def _titles(collection: str) -> list[str]:
    from app.knowledge import store

    return [d["title"] for d in store.list_documents(collection)]


@pytest.fixture
def seeded():
    from app.knowledge import store

    store.create_collection("mine", config={"description": "自分の置き場"})
    store.create_collection("books", shard="general", kind="book")
    store.create_collection("standards", shard="standards", kind="standard")
    _add("mine", "メモ1", "zebrafinch の話", ext_id="m1")
    _add("mine", "メモ2", "別の話", ext_id="m2")
    _add("books", "ある本", "本の本文", ext_id="b1")
    _add("standards", "MIL-STD-810H", "規格の本文", ext_id="s1", ai_use="prohibited")


def test_deleting_a_user_collection_moves_contents_to_trash_and_restore_recreates_it(seeded):
    from app.knowledge import store, trash

    out = trash.trash_collection("mine")
    assert out["trashed"] == 2 and out["collection_removed"] is True and out["fixed"] is False
    assert store.find_collection("mine") is None
    assert {c["name"] if "name" in c else c["collection"] for c in trash.trashed_collections()} == {"mine"}
    back = trash.restore_collection("mine")
    assert len(back["restored"]) == 2
    ref = store.find_collection("mine")
    assert ref is not None and ref.config.get("description") == "自分の置き場"
    assert sorted(_titles("mine")) == ["メモ1", "メモ2"]


def test_thirty_days_later_the_sweep_really_deletes_but_not_before(seeded):
    from app.knowledge import trash

    now = time.time()
    trash.trash_collection("mine", now=now)
    assert trash.sweep(now=now + 29 * 86400) == 0 and len(trash.list_trash(now=now)) == 2
    assert trash.sweep(now=now + 30 * 86400 + 1) == 2 and trash.list_trash() == []


def test_fixed_collections_stay_and_only_contents_go_to_trash_standards_included(seeded):
    from app.knowledge import store, trash

    assert trash.trash_collection("books")["collection_removed"] is False
    assert store.find_collection("books") is not None and _titles("books") == []
    out = trash.trash_collection("standards")
    assert out["fixed"] is True and out["standards"] == 1 and out["protected"] == 1
    assert store.find_collection("standards") is not None and _titles("standards") == []
    back = trash.restore_collection("standards")
    assert len(back["restored"]) == 1 and _titles("standards") == ["MIL-STD-810H"]


def test_preview_counts_books_protected_and_standards_without_writing(seeded):
    from app.knowledge import trash

    p = trash.preview_collection("books")
    assert (p["documents"], p["books"], p["standards"], p["fixed"]) == (1, 1, 0, True) and p["retention_days"] == 30
    s = trash.preview_collection("standards")
    assert (s["documents"], s["protected"], s["standards"]) == (1, 1, 1)
    assert _titles("books") == ["ある本"]            # 読むだけ


def test_preview_counts_documents_not_chunks(seeded):
    from app.knowledge import store, trash

    store.add_document("books", [store.NewChunk(f"段落 {i}") for i in range(40)], title="長い本", body="x", ext_id="long")
    p = trash.preview_collection("books")
    assert p["documents"] == 2 and p["chunks"] == 41 and p["books"] == 2      # 文書は 2 冊・断片は 41


def test_news_and_reserved_names_are_refused(seeded):
    from app.knowledge import store, trash

    store.create_collection("news", shard="news", kind="news")
    with pytest.raises(store.KnowledgeError):
        trash.trash_collection("news")
    trash.trash_collection("mine")
    with pytest.raises(store.KnowledgeError):
        trash.trash_collection("__trash_general__")
    with pytest.raises(store.KnowledgeError):
        trash.restore_collection("no-such")


def test_api_preview_delete_restore_and_audit_keep_titles_out(seeded, admin_client):
    p = admin_client.get(f"{API}/collections/books/delete-preview").json()
    assert p["documents"] == 1 and p["keeps_collection"] is True
    r = admin_client.delete(f"{API}/collections/books", headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["trashed"] == 1 and r.json()["collection_removed"] is False
    rows = {c["collection"]: c for c in admin_client.get(f"{API}/collections").json()}
    assert rows["books"]["documents"] == 0 and rows["books"]["fixed"] is True      # 置き場は残る
    t = admin_client.get(f"{API}/trash").json()
    assert t["retention_days"] == 30 and [c["collection"] for c in t["collections"]] == ["books"]
    assert admin_client.post(f"{API}/collections/books/restore", headers=CSRF_HEADERS).json()["restored"]
    assert admin_client.delete(f"{API}/collections/mine", headers=CSRF_HEADERS).json()["collection_removed"] is True
    assert "mine" not in {c["collection"] for c in admin_client.get(f"{API}/collections").json()}
    assert admin_client.get(f"{API}/collections/news/delete-preview").status_code == 404
    from sqlalchemy import select
    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        logs = db.scalars(select(AuditLog).where(AuditLog.action.in_(["knowledge.collection_trash", "knowledge.collection_restore"]))).all()
    text = " ".join(f"{a.action} {a.resource_id} {a.metadata_json if hasattr(a, 'metadata_json') else ''}" for a in logs)
    assert len(logs) == 3 and "ある本" not in text and "メモ" not in text
