"""目的: TOTP（二要素）の登録から無効化までの流れが動き、秘密が暗号化されること。
評価: 登録・確認・ログイン・無効化の一連が通る。TOTP の秘密は暗号化して保存される。6 桁の番号は、受ける口がどこでも 1 回だけ通り、
    起動し直した後も 2 度目は通らない。時計の前後 1 つ分のずれ・時計が戻った機械・登録し直した鍵では、今までどおり通る。
    覚えのファイルが壊れていても書けなくても、正しい番号の人を締め出さない。
対象: feature:auth-access, file:backend/app/auth, file:backend/app/auth/totp.py
根拠: 2027-01-02 の守りの見直し（番号は 1 回限り。RFC 6238 の 5.2）
"""
import time
import uuid

import pyotp
import pytest

from tests.conftest import CSRF_HEADERS


@pytest.fixture
def clock(monkeypatch):
    """番号の時計。進めると、次の番号になる。"""
    from app.auth import totp

    now = {"at": time.time()}
    monkeypatch.setattr(totp, "_now", lambda: now["at"])
    now["next"] = lambda steps=1: now.update(at=now["at"] + 30 * steps)
    return now


def _fresh_admin_client(client):
    """admin でログイン済みのクライアントを返す。"""
    client.cookies.clear()
    r = client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-password-123"},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200
    return client


def test_totp_full_lifecycle(client, clock):
    now = lambda: pyotp.TOTP(secret).at(clock["at"])  # noqa: E731
    c = _fresh_admin_client(client)

    # setup
    r = c.post("/api/v1/auth/totp/setup", headers=CSRF_HEADERS)
    assert r.status_code == 200
    secret = r.json()["secret"]
    assert r.json()["qr_data_uri"].startswith("data:image/svg+xml;base64,")

    # 間違ったコードは拒否
    assert c.post("/api/v1/auth/totp/verify", json={"code": "000000"}, headers=CSRF_HEADERS).status_code == 400

    # 正しいコードで有効化 → リカバリーコード取得
    code = now()
    r = c.post("/api/v1/auth/totp/verify", json={"code": code}, headers=CSRF_HEADERS)
    assert r.status_code == 200
    recovery = r.json()["recovery_codes"]
    assert len(recovery) == 10

    # me に反映
    me = c.get("/api/v1/auth/me").json()
    assert me["totp_enabled"] is True
    assert me["recovery_codes_remaining"] == 10

    # ログアウト → 2FA なしログインは 401 (two_factor_required)
    c.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password-123"}, headers=CSRF_HEADERS)
    assert r.status_code == 401
    assert r.json()["detail"] == "two_factor_required"

    # TOTP コード付きでログイン成功
    clock["next"]()
    r = c.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "test-password-123", "totp_code": now()},
        headers=CSRF_HEADERS,
    )
    assert r.status_code == 200

    # リカバリーコードでもログインできる（使い捨て）
    c.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    rc = recovery[0]
    r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password-123", "totp_code": rc}, headers=CSRF_HEADERS)
    assert r.status_code == 200
    assert c.get("/api/v1/auth/me").json()["recovery_codes_remaining"] == 9
    # 同じリカバリーコードは 2 度使えない
    c.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password-123", "totp_code": rc}, headers=CSRF_HEADERS)
    assert r.status_code == 401

    # 無効化（TOTP コードで確認。ログインに使った番号とは別の番号）
    clock["next"]()
    c.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password-123", "totp_code": now()}, headers=CSRF_HEADERS)
    clock["next"]()
    r = c.post("/api/v1/auth/totp/disable", json={"code": now()}, headers=CSRF_HEADERS)
    assert r.status_code == 200
    assert c.get("/api/v1/auth/me").json()["totp_enabled"] is False

    # 以降は通常ログイン
    c.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    assert c.post("/api/v1/auth/login", json={"username": "admin", "password": "test-password-123"}, headers=CSRF_HEADERS).status_code == 200


def test_totp_secret_is_encrypted(client):
    from app.auth import totp
    from app.database import SessionLocal
    from app.models import User
    from sqlalchemy import select

    db = SessionLocal()
    try:
        user = db.execute(select(User).where(User.username == "admin")).scalar_one()
        secret = totp.generate_secret()
        totp.store_secret(user, secret)
        # 保存値は平文ではない
        assert secret not in (user.totp_secret_encrypted or "")
        # 復号すると一致
        assert totp.get_secret(user) == secret
    finally:
        db.close()


def _someone(secret=None):
    """二要素を入れた、試験だけの利用者。"""
    from app.auth import totp
    from app.database import SessionLocal
    from app.models import Role, User
    from app.security.passwords import hash_password
    from sqlalchemy import select

    name, secret = f"totp-{uuid.uuid4().hex[:8]}", secret or totp.generate_secret()
    with SessionLocal() as db:
        role = db.execute(select(Role).where(Role.name == "viewer")).scalar_one()
        user = User(username=name, password_hash=hash_password("second-pass-12345"), role_id=role.id, is_active=True, totp_enabled=True)
        totp.store_secret(user, secret)
        db.add(user)
        db.commit()
    return name, secret


def _login(name, code):
    from fastapi.testclient import TestClient

    from app.main import app

    http = TestClient(app, headers=CSRF_HEADERS)
    return http, http.post("/api/v1/auth/login", json={"username": name, "password": "second-pass-12345", "totp_code": code})


def test_a_code_works_only_once_even_after_a_restart(client, clock):
    """1 度通った番号は、起動し直しても、別の口でも通らない。次の番号は通る。断る文は「もう使った」と分かる。"""
    import importlib

    from app.auth import totp

    name, secret = _someone()
    code = pyotp.TOTP(secret).at(clock["at"])
    http, first = _login(name, code)
    assert first.status_code == 200
    again = _login(name, code)[1]
    assert again.status_code == 401 and "もう使いました" in again.json()["detail"]
    assert code not in (totp.used_file().read_text(encoding="utf-8")) and secret not in totp.used_file().read_text(encoding="utf-8")
    importlib.reload(totp)                     # 覚えはメモリでなくファイル
    totp._now = lambda: clock["at"]  # noqa: SLF001
    assert _login(name, code)[1].status_code == 401
    assert http.post("/api/v1/auth/totp/disable", json={"code": code}).status_code == 400
    clock["next"]()
    assert _login(name, pyotp.TOTP(secret).at(clock["at"]))[1].status_code == 200
    assert _login(name, code)[1].status_code == 401       # 前の番号は、まだずれの許しの中でも通らない


def test_clock_drift_is_still_allowed(client, clock):
    """前後 1 つ分のずれは通り、2 つ分は通らない（前と同じ幅）。"""
    name, secret = _someone()
    at = lambda steps: pyotp.TOTP(secret).at(clock["at"] + 30 * steps)  # noqa: E731
    assert _login(name, at(-2))[1].status_code == 401
    assert _login(name, at(-1))[1].status_code == 200
    assert _login(name, at(0))[1].status_code == 200
    assert _login(name, at(1))[1].status_code == 200
    assert _login(_someone(secret)[0], at(2))[1].status_code == 401


def test_nobody_is_locked_out_by_a_wrong_clock_or_a_new_secret(client, clock):
    """機械の時計が先の時刻から戻っても、二要素を登録し直しても、正しい番号は通る。"""
    name, secret = _someone()
    clock["next"](100_000)
    assert _login(name, pyotp.TOTP(secret).at(clock["at"]))[1].status_code == 200
    clock["next"](-100_000)
    assert _login(name, pyotp.TOTP(secret).at(clock["at"]))[1].status_code == 200

    from app.auth import totp
    from app.database import SessionLocal
    from app.models import User
    from sqlalchemy import select

    with SessionLocal() as db:
        totp.store_secret(db.execute(select(User).where(User.username == name)).scalar_one(), fresh := totp.generate_secret())
        db.commit()
    assert _login(name, pyotp.TOTP(fresh).at(clock["at"]))[1].status_code == 200


def test_the_same_code_at_the_same_moment_opens_one_session(client, clock):
    """同時に来ても、通るのは 1 つ。"""
    from concurrent.futures import ThreadPoolExecutor

    name, secret = _someone()
    code = pyotp.TOTP(secret).at(clock["at"])
    with ThreadPoolExecutor(4) as pool:
        answers = sorted(r[1].status_code for r in pool.map(lambda _: _login(name, code), range(4)))
    assert answers == [200, 401, 401, 401]


@pytest.mark.parametrize("broken", ["{{{", "[]", '{"ID": [1]}', '{"ID": "x"}', '{"ID": {"of": "OF", "step": "5"}}', '{"ID": {"of": "OF", "step": null}}',
                                    '{"ID": {"of": "OF", "step": true}}', '{"ID": {"step": 5}}', b"\xff\xfe"])
def test_a_broken_memory_is_written_again(clock, broken):
    """覚えのファイルの形が壊れていても、正しい番号は通り、正しい形で書き直される。2 度目は断る。ほかの人の覚えは残す。"""
    import hashlib
    import json

    from app.auth import totp

    user, code, of = _person(clock)
    raw = broken if isinstance(broken, bytes) else broken.replace("ID", str(user.id)).replace("OF", of).encode()
    others = raw.startswith(b'{"')
    totp.used_file().write_bytes(raw.replace(b"{", b'{"other": {"step": 1, "of": "x"}, ', 1) if others else raw)
    assert totp.refusal(user, code) == ""
    rows = json.loads(totp.used_file().read_text(encoding="utf-8"))
    assert type(rows[str(user.id)]["step"]) is int and (not others or rows["other"] == {"step": 1, "of": "x"})
    assert totp.refusal(user, code) == totp.USED
    assert hashlib.sha256(totp.get_secret(user).encode()).hexdigest().startswith(rows[str(user.id)]["of"])


def test_nobody_is_locked_out_when_the_memory_cannot_be_written(clock, monkeypatch, tmp_path, caplog):
    """書けない所では、警告を残して通す。起動し直すまでは、同じ番号の 2 度目も、前の番号も断る。"""
    from app.auth import totp

    monkeypatch.setattr(totp, "used_file", lambda: tmp_path)              # 道がフォルダなので、読めも書けもしない
    user, code, _ = _person(clock)
    assert totp.refusal(user, code) == "" and "書けません" in caplog.text and code not in caplog.text
    assert totp.refusal(user, code) == totp.USED
    clock["next"]()
    assert totp.refusal(user, code) == totp.USED
    assert totp.refusal(user, pyotp.TOTP(totp.get_secret(user)).at(clock["at"])) == ""


def _person(clock):
    """DB に入れない、二要素の人。(人・今の番号・秘密の印)"""
    import hashlib

    from app.auth import totp
    from app.models import User

    user, secret = User(id=uuid.uuid4().int % 10**9 + 10**9), totp.generate_secret()
    totp.store_secret(user, secret)
    return user, pyotp.TOTP(secret).at(clock["at"]), hashlib.sha256(secret.encode()).hexdigest()[:16]


def test_the_newer_library_that_takes_only_the_time(admin_client, monkeypatch):
    """目的: 番号を作る部品（pyotp）の新しい版は、ずれの段を位置で受けない。部品が上がった日に、二要素の人が誰も入れなくなる。
    評価: 時刻だけを受ける形に差し替え、今と前後 1 段の番号が通り、2 段前が断られるかを見る。対象: app/auth/totp.py の refusal。根拠: 2027-01-02 の GitHub の検査（pyotp 2.12.5）。"""
    from types import SimpleNamespace

    from app.auth import totp

    old = pyotp.TOTP.at
    monkeypatch.setattr(pyotp.TOTP, "at", lambda self, for_time: old(self, for_time))
    secret, now = pyotp.random_base32(), 1_800_000_000
    monkeypatch.setattr(totp, "get_secret", lambda _user: secret)
    monkeypatch.setattr(totp, "_now", lambda: now)
    for index, (drift, passes) in enumerate([(0, True), (-30, True), (30, True), (-60, False)]):
        user = SimpleNamespace(id=f"newer-{index}")
        assert (totp.refusal(user, old(pyotp.TOTP(secret), now + drift), recovery=False) == "") is passes, drift
