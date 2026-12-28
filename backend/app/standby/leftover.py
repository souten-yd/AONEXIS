"""取り残された会話。入れ替えのときに退けた古い DB にあって、いまの DB に無い会話・発言を一覧にし、選んだ物だけを足す。上書きはしない。"""
from __future__ import annotations

import shutil
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.addons.lending import LendError as StandbyError
from app.config import data_dir
from app.jsonfile import write_json
from app.security import keystore
from app.standby import manifest, swap

LIMIT = 500


def _open(name: str) -> tuple[Path, sqlite3.Connection]:
    try:
        folder = swap.kept_folder(name)
    except KeyError as exc:
        raise StandbyError(404, "kept_unknown", "この古いデータはもうありません") from exc
    path = folder / manifest.MAIN_DB
    if not path.is_file():
        raise StandbyError(404, "kept_unknown", "この古いデータに会話の記録がありません")
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return folder, db


def _current(query: str, values: tuple[Any, ...] = ()) -> set[str]:
    from app.database import engine

    with engine.connect() as now:
        return {row[0] for row in now.exec_driver_sql(query, values)}


def find(name: str, username: str) -> list[dict[str, Any]]:
    """この利用者の、取り残された会話。kind は new（いまは無い）か more（いまもあるが、入っていない発言がある）。"""
    folder, db = _open(name)
    with closing(db):
        since = keystore.read_json(folder / "kept.json").get("shared_until")
        after = datetime.fromtimestamp(since, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if since else ""
        rows = db.execute("SELECT c.id, c.title, c.updated_at FROM conversations c JOIN users u ON u.id = c.owner_user_id "
                          "WHERE u.username = ? AND c.updated_at >= ? ORDER BY c.updated_at DESC", (username, after)).fetchall()
        here = _current("SELECT id FROM conversations")
        taken = set(keystore.read_json(folder / "taken.json").get("ids") or [])
        found = []
        for row in rows:
            if row["id"] in taken or len(found) >= LIMIT:
                continue
            ids = {message[0] for message in db.execute("SELECT id FROM chat_messages WHERE conversation_id = ?", (row["id"],))}
            missing = len(ids - _current("SELECT id FROM chat_messages WHERE conversation_id = ?", (row["id"],))) if row["id"] in here else len(ids)
            if missing:
                found.append({"id": row["id"], "title": row["title"], "updated_at": row["updated_at"].replace(" ", "T") + "Z", "messages": missing,
                              "kind": "more" if row["id"] in here else "new"})
    return found


def take(name: str, username: str, ids: list[str]) -> int:
    """選んだ会話を足す。いまもある会話は、別の会話「〈題〉（取り残し）」として全部を足す。"""
    from app.database import engine

    wanted = {row["id"]: row for row in find(name, username) if row["id"] in ids}
    folder, db = _open(name)
    with closing(db), engine.begin() as now:
        owner = now.exec_driver_sql("SELECT id FROM users WHERE username = ?", (username,)).scalar_one()

        def copy(table: str, where: str, values: tuple[Any, ...], change: Any) -> None:
            shared = [row[1] for row in now.exec_driver_sql(f"PRAGMA table_info({table})")]
            columns = [name for name in shared if name in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}]
            for row in db.execute(f"SELECT * FROM {table} WHERE {where}", values):
                new = {**{column: row[column] for column in columns}, **change(row)}
                now.exec_driver_sql(f"INSERT INTO {table} ({', '.join(new)}) VALUES ({', '.join('?' * len(new))})", tuple(new.values()))

        for old_id, item in wanted.items():
            again = item["kind"] == "more"
            new_id = uuid.uuid4().hex if again else old_id
            copy("conversations", "id = ?", (old_id,), lambda row, new_id=new_id, again=again: {
                "id": new_id, "owner_user_id": owner, **({"title": f"{row['title'][:190]}（取り残し）"} if again else {})})
            copy("chat_messages", "conversation_id = ?", (old_id,), lambda row, new_id=new_id, again=again: {
                "conversation_id": new_id, "job_id": None, **({"id": uuid.uuid4().hex} if again else {}),
                **({"status": "interrupted"} if row["status"] == "generating" else {})})
            copy("chat_references", "conversation_id = ?", (old_id,), lambda row, new_id=new_id: {"id": None, "conversation_id": new_id})
            _files(folder, old_id, new_id)
    taken = keystore.read_json(folder / "taken.json").get("ids") or []
    write_json(folder / "taken.json", {"ids": [*taken, *wanted]}, indent=None)
    return len(wanted)


def _files(folder: Path, old_id: str, new_id: str) -> None:
    """添付と、会話ごとの索引。いまある物は変えない。添付は発言の中の道が元の会話の番号を指すので、元の番号の所へ足す。"""
    uploads = folder / "chat-uploads" / old_id
    for file in uploads.rglob("*") if uploads.is_dir() else ():
        target = data_dir() / "chat-uploads" / old_id / file.relative_to(uploads)
        if file.is_file() and not file.is_symlink() and not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copy2(file, target)
    index, target = folder / "rag" / f"chat-{old_id}.db", data_dir() / "rag" / f"chat-{new_id}.db"
    if index.is_file() and not target.exists():
        from app.knowledge.backup import snapshot_sqlite

        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        snapshot_sqlite(index, target)
