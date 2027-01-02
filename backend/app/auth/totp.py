"""TOTP（RFC 6238）とリカバリーコードのサービス層。

シークレットとリカバリーコードは Fernet 暗号化して保存する。
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import secrets
import threading
import time
from pathlib import Path

import pyotp

from app.config import data_dir, get_config
from app.jsonfile import write_json
from app.models import User
from app.security.crypto import decrypt_text, encrypt_text

logger = logging.getLogger("control_deck.auth.totp")

WINDOW = 1                     # 前後 1 ステップの許容（時刻ずれ対策）
WRONG = "認証コードが正しくありません"
USED = "この認証コードは、もう使いました。次の番号に変わってから入れてください"
_lock = threading.Lock()
_passed: dict[str, dict] = {}   # このプロセスで通した段。ファイルに書けない時も、2 度目を断る


def _now() -> float:
    return time.time()


def generate_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, username: str) -> str:
    issuer = get_config().ui.app_name
    return pyotp.totp.TOTP(secret).provisioning_uri(name=username, issuer_name=issuer)


def qr_data_uri(uri: str) -> str:
    """QR コードを SVG の data URI として返す（Pillow 不要）。"""
    import qrcode.image.svg          # 二要素認証の登録のときだけ要る（Pillow も連れて来る）

    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/svg+xml;base64,{b64}"


def used_file() -> Path:
    """利用者ごとの、最後に通した番号の段。起動し直しても 2 度目を断るため、ファイルに持つ（番号と秘密は書かない）。"""
    return data_dir() / "totp-used.json"


def _used() -> dict:
    try:
        rows = json.loads(used_file().read_text(encoding="utf-8"))
        return rows if isinstance(rows, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):          # 読めないことで、正しい番号の人を締め出さない
        logger.warning("使った認証コードの覚えを読めません。作り直します")
        return {}


def _step(row: object, of: str) -> int:
    """覚えの 1 行の段。別の秘密の行・形の違う行は、覚えが無いのと同じ。"""
    step = row.get("step") if isinstance(row, dict) and row.get("of") == of else None
    return step if type(step) is int else -1


def _keep(rows: dict) -> None:
    try:
        write_json(used_file(), rows)
    except OSError as error:               # 書けないことで、正しい番号の人を締め出さない
        logger.warning("使った認証コードの覚えを書けません（%s）。起動し直すまではメモリで 2 度目を断ります", type(error).__name__)


def refusal(user: User, code: str, *, recovery: bool = True) -> str:
    """番号を確かめる。通れば空、断るなら理由の文。通した番号と、それより前の番号は、どの口でも二度と通さない（RFC 6238 の 5.2）。

    recovery が真なら、リカバリーコードも受けて消費する（保存は呼び手の commit）。"""
    secret, text = get_secret(user), code.strip().replace(" ", "")
    if secret and text:
        made = pyotp.TOTP(secret)
        step = int(_now()) // made.interval
        hits = [step + offset for offset in range(-WINDOW, WINDOW + 1) if secrets.compare_digest(made.at((step + offset) * made.interval).encode(), text.encode())]      # 時刻だけを渡す（ずれの段は、pyotp の版で受け方が違う）
        if hits:
            of = hashlib.sha256(secret.encode()).hexdigest()[:16]      # 登録し直した秘密には、前の覚えを当てない
            with _lock:
                rows, who = _used(), str(user.id)
                # 今より先の段の覚えは、機械の時計が戻ったしるし。当てると、その時刻まで誰も入れなくなる
                before = max((last for row in (rows.get(who), _passed.get(who)) if (last := _step(row, of)) <= step + WINDOW), default=-1)
                if not (fresh := [hit for hit in hits if hit > before]):
                    return USED
                _passed[who] = {"step": fresh[0], "of": of}
                _keep({**rows, who: _passed[who]})
            return ""
    return "" if recovery and consume_recovery_code(user, code) else WRONG


def generate_recovery_codes(count: int = 10) -> list[str]:
    return [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(count)]


def store_secret(user: User, secret: str) -> None:
    user.totp_secret_encrypted = encrypt_text(secret)


def get_secret(user: User) -> str | None:
    if not user.totp_secret_encrypted:
        return None
    try:
        return decrypt_text(user.totp_secret_encrypted)
    except Exception:
        return None


def store_recovery_codes(user: User, codes: list[str]) -> None:
    user.recovery_codes_encrypted = encrypt_text(json.dumps(codes))


def consume_recovery_code(user: User, code: str) -> bool:
    """リカバリーコードを検証し、使えたら消費（削除）して True。"""
    if not user.recovery_codes_encrypted:
        return False
    try:
        codes = json.loads(decrypt_text(user.recovery_codes_encrypted))
    except Exception:
        return False
    normalized = code.strip().lower()
    if normalized in codes:
        codes.remove(normalized)
        user.recovery_codes_encrypted = encrypt_text(json.dumps(codes))
        return True
    return False


def remaining_recovery_codes(user: User) -> int:
    if not user.recovery_codes_encrypted:
        return 0
    try:
        return len(json.loads(decrypt_text(user.recovery_codes_encrypted)))
    except Exception:
        return 0
