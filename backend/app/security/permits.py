"""ほかの機械へ出す許可（6 桁の番号を見くらべて、頼まれた側の人が許可する）。Add-on の貸し出し（addons/lending.py）と控え（standby）が使う。

記録は 0600 の JSON 1 つ。秘密の値は頼んだ相手に 1 回だけ返し、こちらはハッシュだけを持つ。待ちの行は 10 分で消え、鍵ごとに 1 件・全部で 5 件まで
（1 つの鍵の頼みが、ほかの機械の頼みの場所を取らない）。
番号を先に見せて、相手に入れてもらうとき（link/offer.py）は grant で許可済みの行を作る。trial_until を持つ行は、その時刻までの仮の許可。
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


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class TooMany(Exception):
    """許可を待っている頼みが多すぎる。"""


class Permits:
    def __init__(self, path: Callable[[], Path], name: str = "borrowers") -> None:
        self._path, self._name = path, name
        self.lock = threading.RLock()

    def rows(self) -> list[dict[str, Any]]:
        now = time.time()
        return [row for row in keystore.read_json(self._path()).get(self._name) or []
                if (row.get("trial_until") or now + 1 if row["state"] == "approved" else row["created_at"] + PENDING_SECONDS) > now]

    def save(self, rows: list[dict[str, Any]]) -> None:
        write_json(self._path(), {self._name: rows}, indent=None, make_parents=True)

    def _new(self, name: str, instance_id: str, **more: Any) -> tuple[dict[str, Any], str]:
        secret = secrets.token_urlsafe(32)
        return {"id": uuid.uuid4().hex, "name": name, "instance_id": instance_id, "secret_hash": digest(secret), "created_at": time.time(), **more}, secret

    def ask(self, name: str, instance_id: str, *, key: str, **more: Any) -> tuple[dict[str, Any], str]:
        """頼みを待ちの行にする。(行, 秘密の値) を返す。key は頼みに使ったゲートウェイの鍵。
        同じ鍵の同じ機械の前の待ちは置き換える。同じ鍵でも名乗る機械が違えば、前の待ちが片づくまで断る。"""
        by = digest(key)
        with self.lock:
            rows = [row for row in self.rows() if row["state"] == "approved" or (row["instance_id"], row.get("asked_by")) != (instance_id, by)]
            waiting = [row for row in rows if row["state"] == "pending"]
            codes = {row["code"] for row in waiting}
            if len(waiting) >= MAX_PENDING or by in {row.get("asked_by") for row in waiting}:
                raise TooMany
            while (code := f"{secrets.randbelow(10 ** 6):06d}") in codes:
                pass
            row, secret = self._new(name, instance_id, code=code, state="pending", asked_by=by, **more)
            self.save([*rows, row])
        return row, secret

    def grant(self, name: str, instance_id: str, **more: Any) -> tuple[dict[str, Any], str]:
        """もう許可済みの行を作る（こちらの画面に出した番号を、相手が入れたとき）。(行, 秘密の値) を返す。"""
        row, secret = self._new(name, instance_id, code="", state="approved", **more)
        with self.lock:
            self.save([*self.rows(), row])
        return row, secret

    def find(self, field: str, value: str) -> dict[str, Any] | None:
        """ハッシュだけを持つ値（field）の持ち主。"""
        mine, found = digest(value), None
        for row in self.rows():
            if secrets.compare_digest(str(row.get(field) or ""), mine):
                found = row
        return found if value else None

    def who(self, secret: str) -> dict[str, Any] | None:
        """秘密の値の持ち主。知らない値なら None。"""
        with self.lock:
            found = self.find("secret_hash", secret)
            if found is not None and found["state"] == "approved" and time.time() - (found.get("last_used_at") or 0) > USED_EVERY:
                found["last_used_at"] = time.time()
                self.save([found if row["id"] == found["id"] else row for row in self.rows()])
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
