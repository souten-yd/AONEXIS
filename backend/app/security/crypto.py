"""環境変数など秘密値の保存用暗号化（Fernet）。鍵は data_dir 内 0600 で保管。

交代（standby/swap.py）で鍵を入れ替えた機械では、前の鍵を secret-previous.key（1 行 1 本）に残し、復号だけに使う。
機械ごとの設定（つないだ機械の鍵など）は前の鍵で封じたままなので、これが無いと開けない。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
from functools import lru_cache

from cryptography.fernet import Fernet, MultiFernet

from app.config import data_dir

PREVIOUS_KEYS = "secret-previous.key"


@lru_cache
def _fernet_material() -> tuple[Fernet | MultiFernet, bytes]:
    key_path = data_dir() / "secret.key"
    if key_path.exists():
        key = key_path.read_bytes().strip()
    else:
        key = Fernet.generate_key()
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(key)
    current = Fernet(key)  # Validate the persisted key before deriving either credential.
    previous = data_dir() / PREVIOUS_KEYS
    older = previous.read_bytes().split() if previous.exists() else []
    return MultiFernet([current, *map(Fernet, older)]) if older else current, _digest_key(key)


def _digest_key(key: bytes) -> bytes:
    # Fernet's specified raw key format is signing-key || encryption-key (16 bytes each).
    # Keep the existing digest key stable without reading fields on the Fernet instance.
    signing_half = base64.urlsafe_b64decode(key)[:16]
    return hashlib.sha256(b"control-deck-keyed-digest:" + signing_half).digest()


def current_key() -> bytes:
    """この機械の鍵そのもの。控えへ 1 回だけ送るとき（standby/link.py）と、入れ替えの支度だけが使う。"""
    _fernet()                                          # まだ無ければ、ここで作られる
    return (data_dir() / "secret.key").read_bytes().strip()


def key_id(key: bytes) -> str:
    """鍵が同じかを見くらべるための印。鍵そのものは分からない。"""
    return hmac.new(_digest_key(key), b"key-id", hashlib.sha256).hexdigest()[:32]


def _fernet() -> Fernet | MultiFernet:
    return _fernet_material()[0]


def encrypt_text(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_text(token: str, *, ttl_seconds: int | None = None) -> str:
    """ttl_secondsを渡すと、発行からその秒数を過ぎたtokenを無効として扱う。"""
    if ttl_seconds is None:
        return _fernet().decrypt(token.encode()).decode()
    return _fernet().decrypt(token.encode(), ttl=ttl_seconds).decode()


SECRET_KEY_MARKERS = (
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASS",
    "API_KEY",
    "PRIVATE_KEY",
    "AUTH",
    "COOKIE",
)


def is_secret_key(name: str) -> bool:
    upper = name.upper()
    return any(marker in upper for marker in SECRET_KEY_MARKERS)


def mask_env(env: dict[str, str]) -> dict[str, str]:
    """表示・ログ用に秘密らしき値をマスクする。"""
    return {k: ("••••••" if is_secret_key(k) else v) for k, v in env.items()}


def keyed_digest(purpose: str, message: str, *, length: int = 32) -> str:
    """data_dir の鍵から作る、推測できない固定の印（hex）。

    同じ purpose と message なら何度でも同じ値になるので、DB に控えを持たずに照合できる。
    鍵そのものは外へ出ない（HMAC-SHA256）。"""
    _, key = _fernet_material()
    return hmac.new(key, f"{purpose}\x00{message}".encode(), hashlib.sha256).hexdigest()[:length]
