"""鍵の保存庫の共通部品（security/keystore）と、それを使う 4 か所の保存の形が変わっていないことの試験。

目的: 部品を 1 つにまとめても既存の鍵のファイル（場所・JSON の形・Fernet の暗号文・0600）がそのまま読める・書けること。
根拠: 2026-11-29 の統合（docs/route-consolidation.md #15）。保存の形が変わると本番の既存の鍵が読めなくなる。
"""
from __future__ import annotations

import json
import stat

import pytest

VALUE = "-".join(["val", "abcdefghijkl"])   # 実行時に組み立てる見本（秘密の値の検査に載らないように）
PLAIN = "".join(["abc", "123456789"])
ZEN = "-".join(["zen", "key", "123456"])


@pytest.fixture
def data():
    """試験用の data_dir（conftest が隔離済み）。対象のファイルを前後で消す。"""
    import shutil

    from app.config import data_dir

    root = data_dir()

    def clean():
        shutil.rmtree(root / "research", ignore_errors=True)
        shutil.rmtree(root / "sub", ignore_errors=True)
        for name in ("opencode-zen.json", "opencode-zen.tmp"):
            (root / name).unlink(missing_ok=True)
        from app.knowledge import sources
        sources._path().unlink(missing_ok=True)

    clean()
    yield root
    clean()


def test_seal_roundtrip_and_broken_token_is_empty(data):
    from app.security import keystore

    token = keystore.seal(VALUE)
    assert token != VALUE and keystore.unseal(token) == VALUE
    assert keystore.unseal("") == "" and keystore.unseal(None) == "" and keystore.unseal("壊れた") == ""
    assert keystore.tail_hint(VALUE) == "••••ijkl" and keystore.tail_hint("short") == "••••"
    assert keystore.tail_hint("") == ""


def test_write_json_is_0600_atomic_and_read_json_tolerates_garbage(data):
    from app.security import keystore

    path = data / "sub" / "k.json"
    keystore.write_json(path, {"a": 1})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and not path.with_suffix(".tmp").exists()
    assert keystore.read_json(path) == {"a": 1}
    path.write_text("[1]")
    assert keystore.read_json(path) == {}
    path.write_text("{壊れ")
    assert keystore.read_json(path) == {}


def test_research_keys_file_shape_is_unchanged(data):
    from app.security.crypto import decrypt_text
    from app.workflows import research_keys

    research_keys.set_keys({"reddit_client_id": f" {PLAIN} "})
    file = data / "research" / "keys.json"
    raw = json.loads(file.read_text())
    assert list(raw) == ["keys"] and decrypt_text(raw["keys"]["reddit_client_id"]) == PLAIN
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    assert research_keys.secret("reddit_client_id") == PLAIN and research_keys.hint("reddit_client_id") == "••••6789"
    research_keys.set_extra_forums(["forum.example.org"])           # 他の項目は消えない
    assert json.loads(file.read_text())["keys"] and research_keys.extra_forums() == ["forum.example.org"]
    with pytest.raises(research_keys.ResearchKeyError):
        research_keys.set_keys({"nope": "x"})
    research_keys.set_keys({"reddit_client_id": ""})
    assert research_keys.secret("reddit_client_id") == ""


def test_knowledge_sources_keys_unchanged(data):
    from app.knowledge import sources
    from app.security.crypto import decrypt_text

    sources.set_keys({"epo_key": "k-1"})
    raw = json.loads(sources._path().read_text())
    assert decrypt_text(raw["keys"]["epo_key"]) == "k-1" and sources._secret("epo_key") == "k-1"
    with pytest.raises(sources.SourceError):
        sources.set_keys({"zzz": "x"})
    sources.set_keys({"epo_key": ""})
    assert sources._secret("epo_key") == ""


def test_zen_file_shape_is_unchanged(data):
    from app.integrations.opencode import zen
    from app.security.crypto import decrypt_text

    zen.set(ZEN)
    raw = json.loads((data / "opencode-zen.json").read_text())
    assert set(raw) == {"key", "key_hint"} and raw["key_hint"] == "3456" and decrypt_text(raw["key"]) == ZEN
    assert zen.get() == ZEN and zen.configured() and zen.hint() == "3456"
    with pytest.raises(zen.ZenKeyError):
        zen.set("has space")
    zen.clear()
    assert zen.get() == "" and not zen.configured()


def test_old_ciphertext_written_before_the_refactor_is_still_readable(data):
    """統合前のコードと同じ形（Fernet・crypto.encrypt_text）で書いた鍵のファイルを読める。"""
    from app.security.crypto import encrypt_text
    from app.workflows import research_keys

    d = data / "research"
    d.mkdir()
    (d / "keys.json").write_text(json.dumps({"keys": {"stackexchange_key": encrypt_text("se-key-0000")}, "forums": ["a.example.org"]}))
    assert research_keys.secret("stackexchange_key") == "se-key-0000"


def test_key_files_written_by_hand_before_are_still_read_and_kept_0600(data, monkeypatch, tmp_path):
    """目的: 外部モデル（cloud）・Noesis とのつなぎ（hub_link）・Web Push の VAPID・RunPod・ノード・家のハブの鍵を keystore へ寄せても、前の形で
    書いたファイルが読め、書いたファイルが 0600 で、復号できない鍵は「無い」になること。
    根拠: 2026-12-23 ルートの整理。cloud は前は書いてから chmod していて、書いている間は他の利用者に読める瞬間があった。
    評価: 前の書き方（字下げ 1）のファイルを置いて各部品の関数で読む・書く。外へは出ない。"""
    from app.alerts import webpush
    from app.models_mgmt import cloud, homehub, nodes, runpod
    from app.news import hub_link
    from app.security import keystore
    from app.security.crypto import encrypt_text

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    monkeypatch.setattr(cloud, "_path", lambda: tmp_path / "cloud.json")
    entry = {"key": encrypt_text(VALUE), "key_hint": VALUE[-4:]}
    cloud._path().write_text(json.dumps({"providers": {"openrouter": entry}, "egress": {}}, indent=1))
    assert cloud.api_key("openrouter") == VALUE
    cloud.save_egress({next(iter(cloud.CALLERS)): True})
    assert cloud.api_key("openrouter") == VALUE and mode(cloud._path()) == 0o600
    cloud._path().write_text(json.dumps({"providers": {"openrouter": {"key": "壊れた"}}, "egress": {}}))
    assert cloud.api_key("openrouter") == ""

    monkeypatch.setattr(hub_link, "_path", lambda: tmp_path / "news" / "hub.json")
    hub_link._path().parent.mkdir()
    hub_link._path().write_text(json.dumps({**hub_link._empty(), "url": "http://192.168.1.9:1", "token_enc": encrypt_text(VALUE)}, indent=1))
    hub_link.update(lambda s: s.update(verified=True))
    assert hub_link._token(hub_link.load()) == VALUE and hub_link.load()["verified"] and mode(hub_link._path()) == 0o600

    monkeypatch.setattr(webpush, "_key_path", lambda: tmp_path / "push" / "vapid.json")
    first = webpush.public_key()
    assert webpush.public_key() == first and mode(webpush._key_path()) == 0o600
    assert set(json.loads(webpush._key_path().read_text())) == {"private_encrypted", "public"}

    monkeypatch.setattr(runpod, "_load", lambda: {"key": encrypt_text(VALUE), "pod_keys": {"p": encrypt_text(PLAIN), "bad": "壊れた"}})
    assert (runpod.api_key(), runpod.pod_key("p"), runpod.pod_key("bad"), runpod.pod_key("none")) == (VALUE, PLAIN, "", "")
    assert nodes.api_key_of({"key": encrypt_text(VALUE)}) == VALUE and nodes.api_key_of({"key": "壊れた"}) == "" == nodes.api_key_of({})
    assert homehub._key({"key": keystore.seal(VALUE)}) == VALUE and homehub._key({}) == ""
