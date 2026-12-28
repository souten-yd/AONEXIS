"""ほかの機械へ出す許可（6 桁の番号を見くらべて、頼まれた側の人が許可する）。Add-on の貸し出し（addons/lending.py）と控え（standby）が使う。

記録は 0600 の JSON 1 つ。秘密の値は頼んだ相手に 1 回だけ返し、こちらはハッシュだけを持つ。待ちの行は 10 分で消え、同時に 5 件まで。
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.jsonfile import write_json
from app.security import keystore

PENDING_SECONDS = 10 * 60
MAX_PENDING = 5
USED_EVERY = 60                      # 最後に使った時刻を書き直す間隔


class TooMany(Exception):
    """許可を待っている頼みが多すぎる。"""


class Permits:
    def __init__(self, path: Callable[[], Path], name: str = "borrowers") -> None:
        self._path, self._name = path, name
        self.lock = threading.RLock()

    def rows(self) -> list[dict[str, Any]]:
        oldest = time.time() - PENDING_SECONDS
        return [row for row in keystore.read_json(self._path()).get(self._name) or [] if row["state"] == "approved" or row["created_at"] > oldest]

    def save(self, rows: list[dict[str, Any]]) -> None:
        write_json(self._path(), {self._name: rows}, indent=None, make_parents=True)

    def ask(self, name: str, instance_id: str, **more: Any) -> tuple[dict[str, Any], str]:
        """頼みを待ちの行にする。(行, 秘密の値) を返す。同じ機械の前の待ちは置き換える。"""
        secret = secrets.token_urlsafe(32)
        with self.lock:
            rows = [row for row in self.rows() if row["state"] == "approved" or row["instance_id"] != instance_id]
            codes = {row["code"] for row in rows if row["state"] == "pending"}
            if len(codes) >= MAX_PENDING:
                raise TooMany
            while (code := f"{secrets.randbelow(10 ** 6):06d}") in codes:
                pass
            row = {"id": uuid.uuid4().hex, "name": name, "instance_id": instance_id, "code": code, "state": "pending",
                   "secret_hash": hashlib.sha256(secret.encode()).hexdigest(), "created_at": time.time(), **more}
            self.save([*rows, row])
        return row, secret

    def who(self, secret: str) -> dict[str, Any] | None:
        """秘密の値の持ち主。知らない値なら None。"""
        digest = hashlib.sha256(secret.encode()).hexdigest()
        found = None
        with self.lock:
            rows = self.rows()
            for row in rows:
                if secrets.compare_digest(row["secret_hash"], digest):
                    found = row
            if not secret or found is None:
                return None
            if found["state"] == "approved" and time.time() - (found.get("last_used_at") or 0) > USED_EVERY:
                found["last_used_at"] = time.time()
                self.save(rows)
        return found


def manager(user_id: int | None) -> set[str]:
    """許可した管理者の、いまの権限。無効になった・管理者でなくなったら空。"""
    from app.database import SessionLocal
    from app.models import User
    from app.security.deps import user_permissions

    with SessionLocal() as db:
        user = db.get(User, user_id) if user_id is not None else None
        permissions = user_permissions(user) if user is not None and user.is_active else set()
    return permissions if "settings.manage" in permissions else set()
