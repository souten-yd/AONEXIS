"""会話の置き場（コレクション ``chat-<会話ID>``）を、その会話の持ち主だけに限る。

ナレッジは全員で共有する作りだが、会話の添付だけは会話の持ち主の物。一覧は題名を伏せ、横断の検索は会話の置き場を
初めから外している。残る道は、置き場の名前や文書の参照（``general:12``）を要求に直に書く事なので、入口の手前で見る。

- 見る所は、パス・クエリ・本文（JSON）の一番上の値。入口ごとに書くと足し忘れるので、router に 1 回だけ付ける。
- 他の人の会話なら 404（在るかどうかも教えない）。持ち主の無い会話と、もう消えた会話の置き場は今までどおり。
- 置き場を消す操作（DELETE /collections/{name} と、その前の件数の確認）は、管理者の片付けのために通す。中身は返らない。
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Iterable

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.knowledge import collection_groups, store
from app.models import Conversation, User
from app.security.deps import get_current_user, user_permissions

_CLEANUP = {("DELETE", "/collections/{name}"), ("GET", "/collections/{name}/delete-preview")}


def _strings(value: object) -> Iterable[str]:
    for item in value if isinstance(value, (list, tuple)) else (value,):
        if isinstance(item, str):
            yield from (part.strip() for part in item.split(",")) if len(item) < 2000 else ()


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
        shard, _, number = value.partition(":")
        if shard in store.SHARDS and number.isascii() and number.isdigit() and len(number) < 19:
            refs.add((shard, int(number)))
        elif collection_groups.conversation_id_of(value):
            names.add(value)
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
    spaces = {name for item in items for name in _strings([item.get("from"), item.get("collection")])
              if collection_groups.conversation_id_of(name)}
    hidden = {name for name in spaces if foreign(db, user, [name])}
    return [item for item in items if item.get("from") not in hidden and item.get("collection") not in hidden]


async def guard(request: Request, user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> None:
    values = [*request.path_params.values(), *request.query_params.values()]
    if request.method not in ("GET", "HEAD") and "json" in request.headers.get("content-type", "application/json"):
        try:
            body = json.loads(await request.body() or b"null")
        except (ValueError, UnicodeDecodeError):
            body = None                     # 形の誤りは入口の検証が 422 で断る
        if isinstance(body, dict):
            values.extend(body.values())
    wanted = {text for value in values for text in _strings(value) if text}
    if not wanted:
        return
    path = getattr(request.scope.get("route"), "path", "")
    if any(request.method == method and path.endswith(tail) for method, tail in _CLEANUP) and "settings.manage" in user_permissions(user):
        return
    if await asyncio.to_thread(foreign, db, user, wanted):
        raise HTTPException(status_code=404, detail="見つかりません")
