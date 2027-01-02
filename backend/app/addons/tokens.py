from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Any

from app.config import data_dir

TOKEN_TTL_SECONDS = 10 * 60
MAX_TOKEN_TTL_SECONDS = 8 * 60 * 60
# frame cookie だけは寿命が違う。
#
# これは add-on の画面を開いている利用者そのものを指す cookie で、上流へ渡す
# service token とは役割が違う。10 分で切れると、画面を開いたまま少し離れた
# だけで add-on の API が一斉に 401 になり、「データを取得できませんでした」に
# なる。実際 37 分放置しただけで SonicForge のライブラリと生成が両方落ちた。
#
# 短くしても守れるものが少ない。cookie は HttpOnly で add-on の path に限られ、
# 使うたびに利用者の在籍と有効状態を DB で引き直す（無効化すれば即座に弾かれる）。
FRAME_TOKEN_TTL_SECONDS = 30 * 24 * 60 * 60
MAX_FRAME_TOKEN_TTL_SECONDS = 90 * 24 * 60 * 60
# 予約の中で始めた OpenCode の印（node_router.booked_header）。起こしてよい機械を決めるだけで、Add-on の API には使えない。何日も動く予約の途中で切れない長さにする。
BOOKED_TOKEN_TTL_SECONDS = 3 * 24 * 60 * 60
_MAX_TTL = {"frame": MAX_FRAME_TOKEN_TTL_SECONDS, "booked": BOOKED_TOKEN_TTL_SECONDS}      # ほかの kind は MAX_TOKEN_TTL_SECONDS
_KEY_NAME = "addon-token.key"


class AddonTokenError(ValueError):
    pass


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _key_path() -> Path:
    return data_dir() / _KEY_NAME


def _signing_key() -> bytes:
    path = _key_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise AddonTokenError(
                "addon token keyは実行userだけが読める通常fileにしてください"
            )
        key = path.read_bytes()
    except FileNotFoundError:
        key = secrets.token_bytes(32)
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
        )
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(key)
            stream.flush()
            os.fsync(stream.fileno())
    if len(key) != 32:
        raise AddonTokenError("addon token keyが不正です")
    return key


def issue(
    addon_id: str,
    *,
    subject: str,
    kind: str,
    actor_user_id: int | None = None,
    grant_ids: list[str] | tuple[str, ...] | None = None,
    project_id: str | None = None,
    delegated_by: str | None = None,
    local_only: bool = False,
    lent: list[str] | tuple[str, ...] = (),
    unattended: bool = False,
    ttl_seconds: int = TOKEN_TTL_SECONDS,
    now: int | None = None,
) -> str:
    issued = int(time.time()) if now is None else int(now)
    if actor_user_id is not None and (
        not isinstance(actor_user_id, int)
        or isinstance(actor_user_id, bool)
        or actor_user_id <= 0
    ):
        raise AddonTokenError("actor user IDが不正です")
    # 上限は用途で分ける。frame は画面を開いている利用者の cookie なので長く、
    # 上流へ渡す service token は短いままにする。
    ttl_limit = _MAX_TTL.get(kind, MAX_TOKEN_TTL_SECONDS)
    if (
        not isinstance(ttl_seconds, int)
        or isinstance(ttl_seconds, bool)
        or not 1 <= ttl_seconds <= ttl_limit
    ):
        raise AddonTokenError("token TTLが不正です")
    if project_id is not None and (
        not isinstance(project_id, str)
        or not project_id
        or len(project_id) > 128
        or project_id in {".", ".."}
        or project_id.startswith(".")
        or any(character in project_id for character in "/\\\x00")
    ):
        raise AddonTokenError("project IDが不正です")
    delegated_grants = list(dict.fromkeys(grant_ids or ()))
    if len(delegated_grants) > 8 or any(
        not isinstance(value, str)
        or not value.startswith("grant:")
        or len(value) > 128
        for value in delegated_grants
    ):
        raise AddonTokenError("delegated grant IDが不正です")
    if delegated_by is not None and (
        not isinstance(delegated_by, str) or not delegated_by or len(delegated_by) > 64
    ):
        raise AddonTokenError("delegated_byが不正です")
    claims: dict[str, Any] = {
        "aud": addon_id,
        "sub": subject,
        "kind": kind,
        "iat": issued,
        "exp": issued + ttl_seconds,
        "nonce": secrets.token_urlsafe(12),
    }
    if actor_user_id is not None:
        claims["actor_user_id"] = actor_user_id
    if grant_ids is not None:
        claims["grant_ids"] = delegated_grants
    if project_id is not None:
        claims["project_id"] = project_id
    # 委譲（別の Add-on から呼ばれた実行）の印。この印は更新・Job 作成で引き継がれ、
    # 外せない。委譲の 2 段目を断る根拠と、local_only の持ち越しに使う。
    if delegated_by is not None:
        claims["delegated_by"] = delegated_by
    if local_only:
        claims["local_only"] = True
    if lent:                         # この会話に触った、ほかの機械（addons/desk_marks.py）。更新でも引き継ぐ
        claims["lent"] = list(lent)
    if unattended:                     # 予約・出来事で始まった仕事の中で作った。この鍵で頼む事も、人は待っていない
        claims["unattended"] = True
    payload = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode()
    encoded = _b64encode(payload)
    signature = _b64encode(
        hmac.new(_signing_key(), encoded.encode(), hashlib.sha256).digest()
    )
    return f"{encoded}.{signature}"


def verify(
    token: str,
    *,
    addon_id: str,
    kind: str,
    subject: str | None = None,
    max_ttl_seconds: int | None = None,
    now: int | None = None,
    allow_expired: bool = False,
) -> dict[str, Any]:
    """allow_expired は同じ機械の中からの呼び出しにだけ使う。署名と scope は必ず見る。

    許す寿命は kind で決まる。frame は画面を開いている利用者の cookie なので長く、
    上流へ渡す service token は短いままにする。issue 側と同じ分け方にしないと、
    発行できた token を verify が弾く。
    """
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(_signing_key(), encoded.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64decode(signature), expected):
            raise AddonTokenError("token signatureが一致しません")
        payload = json.loads(_b64decode(encoded))
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        if isinstance(exc, AddonTokenError):
            raise
        raise AddonTokenError("tokenが不正です") from exc
    current = int(time.time()) if now is None else int(now)
    if payload.get("aud") != addon_id or payload.get("kind") != kind:
        raise AddonTokenError("token scopeが一致しません")
    if subject is not None and payload.get("sub") != subject:
        raise AddonTokenError("token subjectが一致しません")
    if not isinstance(payload.get("iat"), int) or not isinstance(
        payload.get("exp"), int
    ):
        raise AddonTokenError("token timeが不正です")
    if max_ttl_seconds is None:
        max_ttl_seconds = (
            FRAME_TOKEN_TTL_SECONDS if kind == "frame" else TOKEN_TTL_SECONDS
        )
    ttl_limit = _MAX_TTL.get(kind, MAX_TOKEN_TTL_SECONDS)
    if (
        not isinstance(max_ttl_seconds, int)
        or isinstance(max_ttl_seconds, bool)
        or not 1 <= max_ttl_seconds <= ttl_limit
        or payload["iat"] > current + 30
        or (payload["exp"] <= current and not allow_expired)
        or payload["exp"] - payload["iat"] > max_ttl_seconds
    ):
        raise AddonTokenError("tokenの有効期限が切れています")
    return payload
