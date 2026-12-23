"""会話の添付の置き場（chat-<会話ID>）を、会話の持ち主だけに限ること（knowledge/chat_space.py）。

目的: 他の人の会話の添付を、置き場の名前や文書の参照（general:12）を直に書いて読む・変える・消す事ができない。
根拠: 2026-12-23 の安全の点検で再現した（一覧では題名を伏せているのに、GET /knowledge/documents/{ref} で本文が読めた。
  参照は連番なので順に試せる）。ナレッジのほかの置き場は全員で共有する作りで、変えない。
対象: api:/api/v1/knowledge, api:/api/v1/search, api:/api/v1/patents, api:/api/v1/chat, file:backend/app/knowledge/chat_space.py
評価: 隔離した data に、自分・他の人・持ち主なし・消えた会話の置き場を作り、入口の全数へ名前と参照を入れて応答を見る。LLM・埋め込みは呼ばない。
"""
from __future__ import annotations

import shutil

import pytest
from sqlalchemy import func

from app.config import data_dir
from app.database import SessionLocal
from app.knowledge import chat_space
from app.main import app
from app.models import AuditLog, Conversation, User
from tests.conftest import CSRF_HEADERS

API = "/api/v1"
MINE, OTHERS, SHARED, GONE = "a" * 32, "b" * 32, "c" * 32, "d" * 32
SECRET = "他の人の会話の添付の本文"


@pytest.fixture()
def spaces(admin_client):
    from app.knowledge import search_index, storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    db = SessionLocal()
    last_audit = db.query(func.max(AuditLog.id)).scalar() or 0
    admin = db.query(User).filter(User.username == "admin").one()
    other = User(username="chat-space-other", password_hash="x", role_id=admin.role_id)
    db.add(other)
    db.flush()
    db.add_all([Conversation(id=MINE, title="自分", owner_user_id=admin.id), Conversation(id=OTHERS, title="他人", owner_user_id=other.id),
                Conversation(id=SHARED, title="持ち主なし", owner_user_id=None)])
    db.commit()
    refs = {}
    for conv in (MINE, OTHERS, SHARED, GONE):
        name = f"chat-{conv}"
        store.create_collection(name)
        body = SECRET if conv == OTHERS else "本文"
        shard = store.find_collection(name).shard
        refs[conv] = f"{shard}:{store.add_document(name, [store.NewChunk(body)], title='添付', body=body)['doc_id']}"
    yield refs
    for timer in list(search_index._pending.values()):
        timer.cancel()
    search_index._pending.clear()
    db.query(Conversation).filter(Conversation.id.in_([MINE, OTHERS, SHARED])).delete()
    db.query(User).filter(User.username == "chat-space-other").delete()
    # 監査の件数を数える試験（test_knowledge_collection_trash）へ残さない
    db.query(AuditLog).filter(AuditLog.id > last_audit, AuditLog.action.like("knowledge.%")).delete()
    db.commit()
    db.close()
    store._schema_ready.clear()


def test_the_leak_is_real_without_the_guard_and_closed_with_it(spaces, admin_client, monkeypatch):
    url = f"{API}/knowledge/documents/{spaces[OTHERS]}"
    refused = admin_client.get(url)
    assert refused.status_code == 404 and SECRET not in refused.text
    monkeypatch.setattr(chat_space, "foreign", lambda *a: False)
    assert SECRET in admin_client.get(url).text


def _guarded_routes():
    """名前か参照をパスに取る入口の全部（knowledge・patents）。"""
    for path, methods in app.openapi()["paths"].items():
        if not path.startswith((f"{API}/knowledge/", f"{API}/patents/")):
            continue
        for method in methods:
            if "/collections/{name}" in path or "{ref}" in path:
                yield method.upper(), path


def test_every_route_taking_a_collection_or_a_document_refuses_others_conversations(spaces, admin_client):
    """全数: 入口を足しても、名前か参照をパスに取るなら 404 になる（router に付けた関所を通るため）。"""
    routes = list(_guarded_routes())
    assert len(routes) > 45, "入口を数えられていない"
    leaked = []
    for method, path in routes:
        if any(method == m and path.endswith(tail) for m, tail in chat_space._CLEANUP):
            continue
        url = path.replace("{name}", f"chat-{OTHERS}").replace("{ref}", spaces[OTHERS])
        for param in ("doc_id", "page", "note_id"):
            url = url.replace("{" + param + "}", "1")
        url = url.replace("{table_id}", "t1").replace("{block_id}", "b1")
        assert "{" not in url, url
        response = admin_client.request(method, url, headers=CSRF_HEADERS, **({} if method in ("GET", "DELETE") else {"json": {}}))
        if response.status_code != 404 or response.json()["detail"] != "見つかりません":
            leaked.append((method, path, response.status_code))
    assert not leaked


@pytest.mark.parametrize("method, path, body", [
    ("POST", "/knowledge/documents/delete", {"refs": ["{ref}"]}), ("POST", "/knowledge/documents/restore", {"refs": ["{ref}"]}),
    ("POST", "/chat/register-workflow", {"name": "x", "definition": {"nodes": [{"config": {"collection": "{name}"}}]}}), ("POST", "/knowledge/translate-queue", {"ref": "{ref}"}),
])
def test_a_reference_in_the_body_is_checked_too(spaces, admin_client, method, path, body):
    def fill(value):
        if isinstance(value, list):
            return [fill(v) for v in value]
        if isinstance(value, dict):
            return {k: fill(v) for k, v in value.items()}
        return value.replace("{ref}", spaces[OTHERS]).replace("{name}", f"chat-{OTHERS}")

    answer = admin_client.request(method, API + path, headers=CSRF_HEADERS, json=fill(body))
    assert answer.status_code == 404 and answer.json()["detail"] == "見つかりません"        # 入口そのものが無い 404（Not Found）と数え分ける
    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == "admin").one()
        assert chat_space.foreign(db, admin, [spaces[OTHERS]]) and chat_space.foreign(db, admin, [f"chat-{OTHERS}"])
    finally:
        db.close()


@pytest.mark.parametrize("conv", [MINE, SHARED, GONE])
def test_own_ownerless_and_gone_conversations_stay_readable(spaces, admin_client, conv):
    assert admin_client.get(f"{API}/knowledge/documents/{spaces[conv]}").status_code == 200
    assert admin_client.get(f"{API}/knowledge/collections/chat-{conv}").status_code == 200


def test_trash_hides_others_attachments_and_admin_can_still_clean_up(spaces, admin_client):
    from app.knowledge import trash

    trash.trash([spaces[OTHERS], spaces[MINE]])
    listed = {item["ref"] for item in admin_client.get(f"{API}/knowledge/trash").json()["items"]}
    assert spaces[MINE] in listed and spaces[OTHERS] not in listed
    assert admin_client.post(f"{API}/knowledge/documents/restore", json={"refs": [spaces[OTHERS]]}, headers=CSRF_HEADERS).status_code == 404
    assert admin_client.get(f"{API}/knowledge/collections/chat-{OTHERS}/delete-preview").status_code == 200
    assert admin_client.delete(f"{API}/knowledge/collections/chat-{OTHERS}", headers=CSRF_HEADERS).status_code == 200


def _alive(shard: str, number: int) -> bool:
    from app.knowledge import store

    conn = store.connect(shard)
    try:
        return conn.execute("SELECT 1 FROM documents WHERE id=?", (number,)).fetchone() is not None
    finally:
        conn.close()


def _spellings(ref: str) -> list[str]:
    """同じ文書を指すつもりの、別の綴り。int() はどれも同じ番号に読む。"""
    shard, _, number = ref.partition(":")
    wide = str.maketrans("0123456789", "０１２３４５６７８９")
    arabic = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
    return [f"{shard}:{number.zfill(19)}", f"{shard}:{number.zfill(300)}", f"{shard}:{number.zfill(5)}", f"{shard}:{number.translate(wide)}",
            f"{shard}:{number.translate(arabic)}", f"{shard}:0{number.translate(wide)}", f"{shard}: {number}", f"{shard}:+{number}", f"{shard}:{number}_"]


def test_another_spelling_of_a_reference_does_not_slip_past(spaces, admin_client):
    """目的: 読める綴りと確かめる綴りを同じにする。根拠: 2026-12-23 の評価で、19 桁のゼロ埋め・全角の数字の番号が関所を抜け、本文が読めた。
    評価: パス・クエリ・本文のどこに書いても、本文が返らず、他の人の文書は消えない。自分の文書は 18 桁までのゼロ埋めで読める。"""
    from urllib.parse import quote

    from app.knowledge import documents

    leaked = []
    for ref in _spellings(spaces[OTHERS]):
        assert SECRET not in admin_client.get(f"{API}/knowledge/reader/refresh", params={"refs": ref}).text     # 読めない参照は飛ばす入口
        answers = [admin_client.get(f"{API}/knowledge/documents/{quote(ref)}"),
                   admin_client.post(f"{API}/knowledge/documents/delete", json={"refs": [ref]}, headers=CSRF_HEADERS),
                   admin_client.post(f"{API}/knowledge/translate-queue", json={"ref": ref}, headers=CSRF_HEADERS)]
        leaked += [(ref, a.status_code) for a in answers if a.status_code < 400 or SECRET in a.text]
    assert not leaked
    shard, number = documents.parse_ref(spaces[OTHERS])
    assert _alive(shard, number)
    mine = spaces[MINE].partition(":")
    assert admin_client.get(f"{API}/knowledge/documents/{mine[0]}:{mine[2].zfill(18)}").status_code == 200


def test_every_reader_of_a_reference_uses_the_one_parser():
    """目的: 「分野:番号」を自前で読む所を増やさない（全数）。読み方が 2 つあると、確かめる綴りと読む綴りがずれる。"""
    import re
    from pathlib import Path

    root = Path(chat_space.__file__).resolve().parents[1]
    own = [f"{path.relative_to(root)}:{n}" for path in root.rglob("*.py") for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
           if re.search(r"SHARDS\b.*\.isdigit\(\)|\.isdigit\(\).*SHARDS\b", line)]
    assert own == []
    for ref in ("general:1", "news:000000000000000001"):
        assert chat_space.documents.parse_ref(ref)[1] == 1
    for ref in ("general:", "general:0000000000000000001", "general:１", "general:²", "general:-1", "x:1", "general:1\n", "", "general"):
        with pytest.raises(chat_space.store.KnowledgeError):
            chat_space.documents.parse_ref(ref)


@pytest.mark.parametrize("kind", ["application/json", "Application/JSON", "APPLICATION/JSON; charset=utf-8", "application/problem+JSON", "application/vnd.x+json",
                                  "text/plain", "", None, "multipart/form-data; boundary=x", "application/x-www-form-urlencoded"])
def test_the_body_is_checked_whatever_its_content_type_says(spaces, admin_client, kind):
    """目的: 本文の種類の書き方で関所を抜けられない。評価: どの書き方でも、他の人の文書はごみ箱へ移らない。"""
    import json

    from app.knowledge import documents

    headers = {**CSRF_HEADERS, **({"Content-Type": kind} if kind is not None else {})}
    answer = admin_client.post(f"{API}/knowledge/documents/delete", content=json.dumps({"refs": [spaces[OTHERS]]}), headers=headers)
    assert answer.status_code >= 400, answer.text
    shard, number = documents.parse_ref(spaces[OTHERS])
    assert _alive(shard, number)
    assert spaces[OTHERS] not in {item["ref"] for item in admin_client.get(f"{API}/knowledge/trash").json()["items"]}


def test_nested_values_form_fields_and_indirect_references_are_checked(spaces, admin_client):
    """目的: 入れ子の中・フォームの欄・抽出とリンクの番号からも、他の人の会話へ届かない。"""
    from app.knowledge import documents, essence, links

    db = SessionLocal()
    try:
        admin = db.query(User).filter(User.username == "admin").one()
        ids = {}
        for conv in (OTHERS, MINE):
            shard, number = documents.parse_ref(spaces[conv])
            conn = essence.connect(shard)
            ids[conv] = f"{shard}:" + str(conn.execute("INSERT INTO knowledge_essences(doc_id, created, updated) VALUES(?,0,0)", (number,)).lastrowid)
            conn.commit()
            conn.close()
        conn = links.connect(shard)
        link = conn.execute("INSERT INTO knowledge_links(source_doc_ref, source_essence_id, source_item, target_doc_ref, target_essence_id, target_item, created, updated)"
                            " VALUES(?,1,0,?,1,0,0,0)", (spaces[MINE], spaces[OTHERS])).lastrowid
        conn.commit()
        conn.close()
        for key, value, denied in (("", {"a": [{"b": {"c": spaces[OTHERS]}}]}, True), ("", {"a": [{"b": spaces[MINE]}]}, False),
                                   ("", {spaces[OTHERS]: 1}, True), ("x", "a," * 1500 + spaces[OTHERS], True), ("essence_ref", ids[OTHERS], True),
                                   ("essence_ref", ids[MINE], False), ("target_essence_ref", ids[OTHERS], True), ("link_ref", f"{shard}:{link}", True)):
            assert chat_space._denied(db, admin, list(chat_space._values(key, value))) is denied, (key, value if len(str(value)) < 200 else "長い値")
    finally:
        db.close()
    refused = admin_client.post(f"{API}/knowledge/essences/{ids[OTHERS]}/items/0/review", json={"decision": "approved"}, headers=CSRF_HEADERS)
    assert refused.status_code == 404 and refused.json()["detail"] == "見つかりません"
    form = admin_client.post(f"{API}/knowledge/collections/chat-{MINE}/documents", headers=CSRF_HEADERS, data={"source": f"chat-{OTHERS}"},
                             files={"file": ("a.txt", b"x")})
    assert form.status_code == 404


def test_a_request_with_too_many_values_is_refused_before_they_are_looked_up(spaces, admin_client, monkeypatch):
    """目的: 値を大量に並べた要求で、関所の調べ物だけに時間を使わせない。根拠: 2026-12-23 の再評価（数に上限が無く、参照の数だけ DB を開いた）。
    評価: 上限を超えたら 413 で、DB は引かない。長い文章（読点の多い CSV など）と、上限までの参照は今までどおり。"""
    looked = []
    monkeypatch.setattr(chat_space, "foreign", lambda _db, _user, values: looked.append(len(list(values))) or False)
    shard = spaces[MINE].partition(":")[0]
    put = lambda body: admin_client.post(f"{API}/knowledge/documents/restore", json=body, headers=CSRF_HEADERS)  # noqa: E731
    for body in ({"refs": [f"{shard}:{n}" for n in range(chat_space.MAX_REFS + 1)]}, {"refs": ",".join(f"{shard}:{n}" for n in range(chat_space.MAX_REFS + 1))},
                 {"x": [0] * (chat_space.MAX_VALUES + 1)}, {"x": [["a"] * 1000] * (chat_space.MAX_VALUES // 1000 + 1)},
                 {"essence_ref": [f"{shard}:{n}" for n in range(chat_space.MAX_LINKED + 1)]}):
        assert put(body).status_code == 413
    assert not looked
    for body in ({"text": "1,2,3\n" * 200_000}, {"refs": [f"{shard}:{n}" for n in range(chat_space.MAX_REFS)]}):
        assert put(body).status_code != 413
