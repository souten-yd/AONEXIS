"""秘密値の暗号化と固定の印は、Fernet の公開の口だけで作り、今までの値を変えない。

目的: cryptography を新しくしても、保存済みの暗号文・通知の登録・プレビューの印がそのまま使える。
根拠: cryptography 51 で Fernet の中の値（_signing_key）が無くなり、それを読んでいた keyed_digest が例外になる。
対象: file:backend/app/security/crypto.py
評価: 50.0.0 で作った印と暗号文を固定値で照合し、公開の口だけの Fernet でも同じ値になる。壊れた鍵では作らない。
"""
import base64
import importlib.util

import pytest
from cryptography.fernet import Fernet, InvalidToken

from app.security import crypto


KEY = base64.urlsafe_b64encode(bytes(range(32)))
# Produced by ControlDeck's legacy derivation with cryptography 50.0.0 and KEY.
PUSH_DIGEST = "f321363fd60a2ec406856f7e81687d2bf41d09ccb3a5f446a184d9a20c599f5e"
WORKSPACE_DIGEST = "36063a032398c86eeb5ac2df210a6baedd4cd13dda237bfceb4fd7496625a275"[:32]
PROJECT_DIGEST = "f6f156a40e930c5839730206b61c21944066fa6b0271795857853b41127a4570"[:32]
LEGACY_TOKEN = (
    "gAAAAABlU_EAJUjDAcU5awbu8fEl4tgYQQOXYNLDRRC_WhxX1UPpkWvBLp1nARpyf"
    "kJy1TI33Z0bM05-ZXzAENj1Clmv-2dJLw=="
)


class PublicFernet:
    """Adapter that exposes only the public APIs; not an emulation of any package version."""

    __slots__ = ("_codec",)
    generate_key = staticmethod(Fernet.generate_key)

    def __init__(self, key):
        self._codec = Fernet(key)

    def encrypt(self, data):
        return self._codec.encrypt(data)

    def decrypt(self, token, ttl=None):
        return self._codec.decrypt(token, ttl=ttl)


@pytest.fixture
def isolated_crypto(tmp_path):
    # A fresh module keeps its process-local cache separate from the app's cache.
    spec = importlib.util.spec_from_file_location("synthetic_fernet_crypto", crypto.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.data_dir = lambda: tmp_path
    module.Fernet = PublicFernet
    return module


def test_fernet_fixed_legacy_vectors_use_only_public_api(tmp_path, isolated_crypto):
    key_file = tmp_path / "secret.key"
    key_file.write_bytes(KEY + b"\n")
    assert isolated_crypto.keyed_digest("push-endpoint", "https://fixture.invalid/device", length=64) == PUSH_DIGEST
    assert isolated_crypto.keyed_digest("workspace-lab-preview", "sample:123") == WORKSPACE_DIGEST
    assert isolated_crypto.keyed_digest("project-run-preview", "sample:123") == PROJECT_DIGEST
    assert isolated_crypto.keyed_digest("push-endpoint", "https://fixture.invalid/device") == PUSH_DIGEST[:32]
    assert isolated_crypto.decrypt_text(LEGACY_TOKEN) == "legacy fixture"
    with pytest.raises(InvalidToken):
        isolated_crypto.decrypt_text(LEGACY_TOKEN, ttl_seconds=0)
    assert Fernet(KEY).decrypt(isolated_crypto.encrypt_text("new fixture").encode()) == b"new fixture"
    assert key_file.read_bytes() == KEY + b"\n"


def test_fernet_process_loads_one_shared_credential(tmp_path, isolated_crypto):
    key_file = tmp_path / "secret.key"
    token = isolated_crypto.encrypt_text("synthetic")
    new_key = key_file.read_bytes()
    assert Fernet(new_key).decrypt(token.encode()) == b"synthetic"
    assert key_file.stat().st_mode & 0o777 == 0o600
    # No key reload in the second operation; both APIs use the same original material.
    key_file.unlink()
    first = isolated_crypto.keyed_digest("fixture", "message")
    assert len(first) == 32
    assert isolated_crypto.keyed_digest("fixture", "message") == first
    assert not key_file.exists()
    assert isolated_crypto.decrypt_text(token) == "synthetic"


@pytest.mark.parametrize("operation", ["encrypt", "decrypt", "digest"])
def test_fernet_malformed_credential_fails_closed(tmp_path, isolated_crypto, operation):
    key_file = tmp_path / "secret.key"
    wrong_length = base64.urlsafe_b64encode(b"short")
    key_file.write_bytes(wrong_length)
    operations = {
        "encrypt": lambda: isolated_crypto.encrypt_text("synthetic"),
        "decrypt": lambda: isolated_crypto.decrypt_text(LEGACY_TOKEN),
        "digest": lambda: isolated_crypto.keyed_digest("fixture", "message"),
    }
    with pytest.raises(ValueError):
        operations[operation]()
    assert key_file.read_bytes() == wrong_length


def test_a_power_cut_while_making_the_key_leaves_nothing(tmp_path, isolated_crypto, monkeypatch):
    """書いている途中で止まっても、空や半端な secret.key を残さない。次の起動で作り直せる。"""
    seen = []

    def cut(_fd):
        seen.append((tmp_path / "secret.key").exists())
        raise OSError("電源が切れた")

    with monkeypatch.context() as patch:
        patch.setattr(isolated_crypto.os, "fsync", cut)
        with pytest.raises(OSError, match="電源"):
            isolated_crypto.encrypt_text("x")
    assert seen == [False] and list(tmp_path.iterdir()) == []
    assert isolated_crypto.decrypt_text(isolated_crypto.encrypt_text("x")) == "x"
    assert [(path.name, path.stat().st_mode & 0o777, path.stat().st_nlink) for path in tmp_path.iterdir()] == [("secret.key", 0o600, 1)]


@pytest.mark.parametrize("links", [True, False])
def test_a_key_that_appeared_meanwhile_is_kept(tmp_path, isolated_crypto, monkeypatch, links):
    """鍵を作っている間に、別のプロセスが鍵を置いたら、上書きせずにそちらを使う。2 つの名前を付けられないディスクでも同じ。"""
    real = isolated_crypto.os.link

    def link(source, target):
        (tmp_path / "secret.key").write_bytes(KEY)
        if not links:
            raise PermissionError("このディスクでは使えない")
        real(source, target)

    monkeypatch.setattr(isolated_crypto.os, "link", link)
    assert isolated_crypto.current_key() == KEY and [path.name for path in tmp_path.iterdir()] == ["secret.key"]


def test_the_key_is_made_where_links_are_not_supported(tmp_path, isolated_crypto, monkeypatch):
    def link(_source, _target):
        raise PermissionError("このディスクでは使えない")

    monkeypatch.setattr(isolated_crypto.os, "link", link)
    assert isolated_crypto.decrypt_text(isolated_crypto.encrypt_text("x")) == "x" and [path.name for path in tmp_path.iterdir()] == ["secret.key"]
