"""会話の置き場（コレクション ``chat-<会話ID>``）を、その会話の持ち主だけに限る。

ナレッジは全員で共有する作りだが、会話の添付だけは会話の持ち主の物。一覧は題名を伏せ、横断の検索は会話の置き場を
初めから外している。残る道は、置き場の名前や文書の参照（``general:12``）を要求に直に書く事なので、入口の手前で見る。

- 見る所は、パス・クエリ・本文（JSON とフォーム。入れ子の中も）の値。入口ごとに書くと足し忘れるので、router に 1 回だけ付ける。
- 参照の綴りは documents.parse_ref が読める物だけ（読めない綴りは、入口の側も断る）。抽出とリンクの参照は、元の文書に直して見る。
- WebSocket は通らない（Request を取る依存は WebSocket を開けなくする）。会話の置き場を受ける WebSocket を足すときは foreign を呼ぶ。
- 他の人の会話なら 404（在るかどうかも教えない）。持ち主の無い会話と、もう消えた会話の置き場は今までどおり。
- 見る値の数には上限がある（``MAX_VALUES``・``MAX_REFS``・``MAX_LINKED``）。超えた要求は 413 で断る（見ずに通すことはしない）。
- 置き場を消す操作（DELETE /collections/{name} と、その前の件数の確認）は、管理者の片付けのために通す。中身は返らない。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable

from fastapi import Depends, HTTPException, Request
from python_multipart.exceptions import FormParserError
from sqlalchemy.orm import Session

from app.database import get_db
from app.knowledge import collection_groups, documents, store
from app.models import Conversation, User
from app.security.deps import get_current_user, user_permissions

_CLEANUP = {("DELETE", "/collections/{name}"), ("GET", "/collections/{name}/delete-preview")}
_ESSENCE_KEYS = {"essence_ref", "target_essence_ref"}
_LINK_KEYS = {"link_ref"}
MAX_VALUES = 100_000        # 1 つの要求の中の値（入れ子の中も数える）
MAX_REFS = 5_000            # そのうち、置き場の名前か文書の参照として読める物（画面が一度に送るのは 500 まで）
MAX_LINKED = 200            # 抽出とリンクの参照（1 つずつ元の文書を引く）


class _TooMany(Exception):
    pass


def _values(key: str, value: object) -> Iterable[tuple[str, str]]:
    """要求の中の文字の値を、入れ子の中まで (名前, 値) で返す。"""
    todo = [(key, value)]
    seen = 0
    while todo:
        name, item = todo.pop()
        seen += 1
        if seen + len(todo) > MAX_VALUES:
            raise _TooMany
        if isinstance(item, str):
            yield name, item
        elif isinstance(item, dict):
            todo.extend((str(inner), one) for inner, one in item.items())
            todo.extend((name, str(inner)) for inner in item)
        elif isinstance(item, (list, tuple)):
            todo.extend((name, one) for one in item)


def _parts(text: str) -> Iterable[str]:
    """「a,b」のように並べて書く値も分けて見る。"""
    return (part.strip() for part in text.split(","))


def _collections_of(refs: set[tuple[str, int]]) -> set[str]:
    """文書の参照 → 置き場の名前（会話の置き場だけ。ごみ箱へ入れた文書は元の置き場の名前を meta に持つ）。"""
    found: set[str] = set()
    for shard in {shard for shard, _ in refs}:
        if not store.shard_path(shard).exists():
            continue
        ids = [number for name, number in refs if name == shard]
        conn = store.connect(shard)
        try:
            for start in range(0, len(ids), 500):
                part = ids[start:start + 500]
                rows = conn.execute(
                    "SELECT c.name AS name, c.kind AS kind, d.meta AS meta FROM documents d JOIN collections c ON c.id=d.collection_id "
                    f"WHERE d.id IN ({','.join('?' * len(part))})", part).fetchall()
                for row in rows:
                    found.add(row["name"])
                    if row["kind"] == "trash":
                        found.update(_origins(row["meta"]))
        finally:
            conn.close()
    return {name for name in found if collection_groups.conversation_id_of(name)}


def _origins(meta: str | None) -> set[str]:
    try:
        trashed = (json.loads(meta or "{}") or {}).get("trash") or {}
    except (ValueError, AttributeError):
        return set()
    return {value for value in trashed.values() if isinstance(value, str)} if isinstance(trashed, dict) else set()


def foreign(db: Session, user: User, values: Iterable[str]) -> bool:
    """値の中に、他の人の会話の置き場（名前か、その中の文書の参照）があるか。"""
    names: set[str] = set()
    refs: set[tuple[str, int]] = set()
    for value in values:
        if collection_groups.conversation_id_of(value):
            names.add(value)
            continue
        try:
            refs.add(documents.parse_ref(value))
        except store.KnowledgeError:
            continue
    if refs:
        names |= _collections_of(refs)
    ids = [name[len("chat-"):] for name in names]
    for start in range(0, len(ids), 500):
        if db.query(Conversation.id).filter(Conversation.id.in_(ids[start:start + 500]), Conversation.owner_user_id.isnot(None),
                                            Conversation.owner_user_id != user.id).first() is not None:
            return True
    return False


def visible(db: Session, user: User, items: list[dict]) -> list[dict]:
    """ごみ箱の一覧から、他の人の会話の添付を除く。"""
    spaces = {name for item in items for name in (item.get("from"), item.get("collection"))
              if isinstance(name, str) and collection_groups.conversation_id_of(name)}
    hidden = {name for name in spaces if foreign(db, user, [name])}
    return [item for item in items if item.get("from") not in hidden and item.get("collection") not in hidden]


def _documents_of(key: str, value: str) -> Iterable[str]:
    """抽出・リンクの参照が指す、元の文書の参照。番号は文書とは別に振られるので、そのまま文書の番号としては見ない。"""
    from app.knowledge import essence, links

    try:
        if key in _ESSENCE_KEYS:
            shard, number = essence.parse_essence_ref(value)
            table, columns, connect = "knowledge_essences", ("doc_id",), essence.connect
        else:
            shard, number = links.parse_link_ref(value)
            table, columns, connect = "knowledge_links", ("source_doc_ref", "target_doc_ref"), links.connect
    except store.KnowledgeError:
        return []
    if not store.shard_path(shard).exists():
        return []
    conn = connect(shard)
    try:
        row = conn.execute(f"SELECT {', '.join(columns)} FROM {table} WHERE id=?", (number,)).fetchone()
    finally:
        conn.close()
    return [] if row is None else [f"{shard}:{row[0]}"] if table == "knowledge_essences" else [str(row[0]), str(row[1])]


def _names_something(part: str) -> bool:
    """会話の置き場の名前か、文書の参照として読めるか。"""
    if collection_groups.conversation_id_of(part):
        return True
    try:
        return ":" in part and bool(documents.parse_ref(part))
    except store.KnowledgeError:
        return False


def _denied(db: Session, user: User, values: list[tuple[str, str]]) -> bool:
    linked = {pair for pair in values if pair[0] in _ESSENCE_KEYS | _LINK_KEYS}
    wanted = {part for key, value in values if key not in _ESSENCE_KEYS | _LINK_KEYS for part in _parts(value) if _names_something(part)}
    if len(linked) > MAX_LINKED or len(wanted) > MAX_REFS:
        raise _TooMany
    for key, value in linked:
        wanted.update(_documents_of(key, value))
    return bool(wanted) and foreign(db, user, wanted)


async def _body(request: Request) -> object:
    """本文の値。種類の書き方（Content-Type）では選ばない。入口の側が JSON として読める物は、ここでも読む。"""
    kind = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if kind in ("multipart/form-data", "application/x-www-form-urlencoded"):
        try:
            form = await request.form()                     # 読んだ物は、入口の側でも使い回される
        except FormParserError as exc:
            raise HTTPException(status_code=400, detail="フォームを読めません") from exc
        return [{key: value} for key, value in form.multi_items() if isinstance(value, str)]
    try:
        return json.loads(await request.body() or b"null")
    except (ValueError, RecursionError):
        return None                                         # 形の誤りは入口の検証が 422 で断る


async def guard(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    given: list[tuple[str, object]] = [*request.path_params.items(), *request.query_params.multi_items()]
    if request.method not in ("GET", "HEAD"):
        given.append(("", await _body(request)))
    path = getattr(request.scope.get("route"), "path", "")
    if any(request.method == method and path.endswith(tail) for method, tail in _CLEANUP) and "settings.manage" in user_permissions(user):
        return
    try:
        values = [pair for key, value in given for pair in _values(key, value)]
        if values and await asyncio.to_thread(_denied, db, user, values):
            raise HTTPException(status_code=404, detail="見つかりません")
    except _TooMany as exc:
        raise HTTPException(status_code=413, detail="一度に送る値が多すぎます。分けて送ってください") from exc
