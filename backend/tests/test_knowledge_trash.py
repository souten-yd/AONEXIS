"""資料を選んで消す（ごみ箱つき）: DELETE /knowledge/documents/{ref}・POST …/documents/delete|restore・GET /knowledge/trash。

目的: 消した文書が、一覧・検索（/search・番号）・AI の文脈・Noesis の同期の候補から消えること。30 日間はごみ箱から戻せ、
  戻すと元どおり（断片・検索）に見えること。30 日後の掃除で本当に消え（断片・埋め込み・索引・使う文書の無い原本の blob）、
  ほかの文書が使う blob は残ること。守る資料も同じに消せること。権限の無い人は消せないこと。監査に件数と ref だけが残り題名は残らないこと。
評価: 隔離した data に文書を直接入れ、trash.py の関数と API の応答を確かめる（時計は now を渡して進める）。
対象: feature:knowledge, api:DELETE /api/v1/knowledge/documents/{ref}, api:POST /api/v1/knowledge/documents/delete, file:backend/app/knowledge/trash.py
根拠: 2026-12-02 利用者「資料について、一般の項目は全て削除して。各資料選択して削除できる機能をつけて」。元に戻せる期間は 7 日→2026-12-05 に 30 日へ（置き場ごと消した事故のあと）。
"""
from __future__ import annotations

import shutil
import time

import pytest
from sqlalchemy import select

from app.config import data_dir
from tests.conftest import CSRF_HEADERS

API = "/api/v1/knowledge"


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield
    from app.knowledge import search_index

    for timer in list(search_index._pending.values()):   # 消した・戻した直後の索引更新の予約を、次の試験へ持ち越さない
        timer.cancel()
    search_index._pending.clear()
    search_index._built.update(docs="", news="")
    store._schema_ready.clear()


def _add(collection: str, title: str, body: str, **kwargs) -> str:
    from app.knowledge import store

    ref = store.find_collection(collection)
    result = store.add_document(collection, [store.NewChunk(body)], title=title, body=body, **kwargs)
    return f"{ref.shard}:{result['doc_id']}"


@pytest.fixture
def seeded():
    from app.knowledge import store

    store.create_collection("gazettes", shard="patents", kind="patent", sensitivity="public")
    store.create_collection("notes", shard="general", kind="general")
    store.create_collection("standards", shard="standards", kind="standard")
    return {
        "a": _add("notes", "放熱の設計メモ", "ヒートシンクの熱抵抗を見積もる zebrafinch。", ext_id="a"),
        "b": _add("notes", "冷却の別のメモ", "ファンの風量を決める。", ext_id="b"),
        "pat": _add("gazettes", "US4683195A Process", "amplifying nucleic acid sequences", ext_id="p", sensitivity="public"),
        "std": _add("standards", "MIL-STD-810H", "Environmental engineering considerations.", ext_id="s"),
    }


def _titles(**kw):
    from app.knowledge import library

    return {r["title"] for r in library.browse(category="all", per_page=200, **kw)["items"]}


def _chunks(shard: str, doc_id: int) -> int:
    from app.knowledge import store

    conn = store.connect(shard)
    try:
        return conn.execute("SELECT COUNT(*) FROM chunks WHERE doc_id=?", (doc_id,)).fetchone()[0]
    finally:
        conn.close()


def test_trashed_documents_vanish_from_list_search_and_identifier(seeded):
    from app.knowledge import documents, store, trash

    assert "放熱の設計メモ" in _titles()
    assert trash.trash([seeded["a"]]) == {"trashed": [seeded["a"]], "missing": []}
    assert "放熱の設計メモ" not in _titles() and "冷却の別のメモ" in _titles()
    names = [c["collection"] for c in store.list_collections()]
    assert not [n for n in names if n.startswith("__trash_")]
    assert [d["ref"] for d in documents.search_documents("zebrafinch", consumer="human")] == []
    with pytest.raises(store.KnowledgeError):
        documents.get_document(seeded["a"])
    # もう一度消そうとしても missing（二重に消さない）
    assert trash.trash([seeded["a"]])["missing"] == [seeded["a"]]


def test_restore_brings_back_chunks_and_search(seeded):
    from app.knowledge import documents, trash

    trash.trash([seeded["a"], seeded["pat"]])
    assert [r["ref"] for r in trash.list_trash()] and {r["title"] for r in trash.list_trash()} >= {"放熱の設計メモ"}
    out = trash.restore([seeded["a"]])
    assert out["restored"] == [seeded["a"]]
    assert "放熱の設計メモ" in _titles()
    assert [d["ref"] for d in documents.search_documents("zebrafinch", consumer="human")] == [seeded["a"]]
    assert documents.get_document(seeded["a"])["collection"] == "notes"
    assert [r["ref"] for r in trash.list_trash()] == [seeded["pat"]]


def test_restore_recreates_missing_collection_and_reports_ext_id_conflict(seeded):
    from app.knowledge import store, trash

    trash.trash([seeded["a"]])
    store.delete_collection("notes")
    assert trash.restore([seeded["a"]])["restored"] == [seeded["a"]]
    assert store.find_collection("notes") is not None
    trash.trash([seeded["a"]])
    _add("notes", "同じ識別子で入れ直した", "別の本文", ext_id="a")
    out = trash.restore([seeded["a"]])
    assert out["conflicts"] == [seeded["a"]] and out["restored"] == []


def test_sweep_deletes_after_thirty_days_only(seeded):
    from app.knowledge import store, trash

    now = time.time()
    trash.trash([seeded["a"]], now=now)
    assert trash.sweep(now=now + 6 * 86400) == 0
    shard, doc_id = seeded["a"].split(":")
    assert _chunks(shard, int(doc_id)) == 1
    assert trash.sweep(now=now + 30 * 86400 + 1) == 1
    assert _chunks(shard, int(doc_id)) == 0 and trash.list_trash() == []
    conn = store.connect(shard)
    try:
        assert conn.execute("SELECT COUNT(*) FROM documents WHERE id=?", (int(doc_id),)).fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM identifiers WHERE doc_id=?", (int(doc_id),)).fetchone()[0] == 0
    finally:
        conn.close()


def test_purge_removes_unshared_blob_and_keeps_shared_one(seeded):
    from app.knowledge import store, trash

    solo = store.put_blob("general", b"solo-original", "application/pdf")
    shared = store.put_blob("general", b"shared-original", "application/pdf")
    for ref, shas in ((seeded["a"], (solo, shared)), (seeded["b"], (shared,))):
        shard, doc_id = ref.split(":")
        conn = store.connect(shard)
        try:
            for sha in shas:
                conn.execute("INSERT INTO document_assets(doc_id, sha256, role) VALUES(?,?,'original')", (int(doc_id), sha))
            conn.commit()
        finally:
            conn.close()
    path_solo, path_shared = store.blob_path(solo), store.blob_path(shared)
    trash.trash([seeded["a"]], now=0)
    trash.sweep(now=31 * 86400)
    assert not path_solo.exists() and store.blob_info(solo) is None
    assert path_shared.exists() and store.blob_info(shared) is not None


def test_noesis_candidates_exclude_trashed_so_retract_picks_them_up(seeded):
    from app.knowledge import noesis_migrate as nm
    from app.knowledge import store, trash

    shard, doc_id = seeded["pat"].split(":")
    conn = store.connect(shard)
    try:
        before = [r["id"] for r in nm.candidates(conn)]
    finally:
        conn.close()
    assert int(doc_id) in before
    trash.trash([seeded["pat"]])
    conn = store.connect(shard)
    try:
        assert int(doc_id) not in [r["id"] for r in nm.candidates(conn)]
    finally:
        conn.close()


def test_protected_documents_delete_the_same_way(seeded):
    from app.knowledge import protection, trash

    assert protection.is_protected_doc({"shard": "standards", "sensitivity": "confidential", "ai_use": "local_only", "meta": "{}"})
    out = trash.trash([seeded["std"]])
    assert out["trashed"] == [seeded["std"]]
    assert "MIL-STD-810H" not in _titles()
    assert trash.restore([seeded["std"]])["restored"] == [seeded["std"]]


def test_reserved_name_cannot_be_created_and_news_shard_is_refused(seeded):
    from app.knowledge import store, trash

    with pytest.raises(store.KnowledgeError):
        store.create_collection("__trash_general__x")
    with pytest.raises(store.KnowledgeError):
        trash.trash(["news:1"])
    with pytest.raises(store.KnowledgeError):
        trash.trash([f"general:{i}" for i in range(501)])


def test_api_delete_restore_trash_list_and_audit(seeded, admin_client):
    from app.database import SessionLocal
    from app.models import AuditLog

    r = admin_client.post(f"{API}/documents/delete", json={"refs": [seeded["a"], seeded["b"]]}, headers=CSRF_HEADERS)
    assert r.status_code == 200, r.text
    assert r.json()["trashed"] == [seeded["a"], seeded["b"]] and r.json()["retention_days"] == 30
    assert admin_client.get(f"{API}/documents/{seeded['a']}").status_code == 404
    found = admin_client.get("/api/v1/search", params={"q": "zebrafinch", "source": "local"})      # 2026-12-13 に POST /knowledge/find を廃止し、串刺し検索へ寄せた
    assert found.status_code == 200 and found.json()["items"] == []
    listing = admin_client.get(f"{API}/documents", params={"category": "general"}).json()
    assert {i["ref"] for i in listing["items"]} == {seeded["pat"]}   # 番号も書誌も無い公報は一般に出る（a・b は出ない）
    trash_list = admin_client.get(f"{API}/trash").json()
    assert {i["ref"] for i in trash_list["items"]} == {seeded["a"], seeded["b"]} and trash_list["items"][0]["days_left"] == 30
    one = admin_client.delete(f"{API}/documents/{seeded['pat']}", headers=CSRF_HEADERS)
    assert one.status_code == 200 and one.json()["trashed"] == [seeded["pat"]]
    assert admin_client.delete(f"{API}/documents/{seeded['pat']}", headers=CSRF_HEADERS).status_code == 404
    back = admin_client.post(f"{API}/documents/restore", json={"refs": [seeded["a"]]}, headers=CSRF_HEADERS)
    assert back.json()["restored"] == [seeded["a"]]
    assert admin_client.get(f"{API}/documents/{seeded['a']}").status_code == 200
    assert admin_client.post(f"{API}/documents/delete", json={"refs": []}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.post(f"{API}/documents/delete", json={"refs": ["general:1"] * 501}, headers=CSRF_HEADERS).status_code == 422
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog).where(AuditLog.action == "knowledge.documents_delete")).scalars().all()
    assert rows and seeded["a"] in str(rows[0].metadata_json if hasattr(rows[0], "metadata_json") else rows[0].__dict__)
    assert "放熱の設計メモ" not in str(rows[0].__dict__)


def test_api_requires_edit_permission(seeded, client, admin_client):
    from app.bootstrap import hash_password
    from app.database import SessionLocal
    from app.models import Role, User

    with SessionLocal() as db:
        for name, role in (("trash-operator", "operator"), ("trash-viewer", "viewer")):
            if db.execute(select(User).where(User.username == name)).scalar_one_or_none() is None:
                db.add(User(username=name, password_hash=hash_password(name + "-9999"),
                            role_id=db.execute(select(Role.id).where(Role.name == role)).scalar()))
        db.commit()
    for name in ("trash-operator", "trash-viewer"):
        assert client.post("/api/v1/auth/login", json={"username": name, "password": name + "-9999"},
                           headers=CSRF_HEADERS).status_code == 200
        assert client.post(f"{API}/documents/delete", json={"refs": [seeded["a"]]}, headers=CSRF_HEADERS).status_code == 403
        assert client.post(f"{API}/documents/restore", json={"refs": [seeded["a"]]}, headers=CSRF_HEADERS).status_code == 403
        assert client.delete(f"{API}/documents/{seeded['a']}", headers=CSRF_HEADERS).status_code == 403
    assert "放熱の設計メモ" in _titles()


def test_refs_only_lists_every_ref_of_the_category_including_same_publication_copies(seeded, admin_client):
    out = admin_client.get(f"{API}/documents", params={"category": "general", "refs_only": "true"}).json()
    assert set(out["refs"]) == {seeded["a"], seeded["b"], seeded["pat"]} and out["rows"] == 3
    assert admin_client.get(f"{API}/documents", params={"category": "standard", "refs_only": "true"}).json()["refs"] == [seeded["std"]]


def test_trashed_documents_leave_the_unified_search_field_index_and_come_back(seeded):
    from app.knowledge import search_index, trash, unified_search

    def indexed() -> set[str]:
        search_index.refresh(unified_search.rows_by_ref(), force=True)
        conn = search_index.connect()
        try:
            return {r["ref"] for r in conn.execute("SELECT ref FROM docs")}
        finally:
            conn.close()

    assert seeded["a"] in indexed()
    trash.trash([seeded["a"]])
    assert seeded["a"] not in indexed()
    trash.restore([seeded["a"]])
    assert seeded["a"] in indexed()
