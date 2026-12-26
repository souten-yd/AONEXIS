"""目的: 非公開の Add-on は、所有者の GitHub アカウントが gh にいる PC にだけ見えること。
評価: ログインが無い・別のアカウント・通信の失敗では一覧にも導入の口にも出ない。所有者なら出て、署名つきの Release を gh の認証で取る。導入済みはログインが消えても残り、無効化と削除ができる。鍵束がロックされて gh が返らなくても、一覧は待たされず、別のアカウントのトークンで見えることも無い。公開の目録の id は上書きできず、公開コードに非公開の名前を書かない。
対象: feature:features-registry, route:ext-private-addon, file:backend/app/features/private_catalog.py
根拠: 2026-12-23 利用者「所有権を持つアカウントが gh に登録されていなければ、導入ボタンさえ出ないように」
"""
from __future__ import annotations

import json

import pytest

from app.features import private_catalog as pc
from app.features import registry, release_bundle
from tests.conftest import CSRF_HEADERS

REPO = "souten-yd/Hidden"
ENTRY = {
    "id": "hidden-deck", "name": "Hidden", "summary": "非公開の試験用",
    "artifact_name": "hidden-{version}-{platform}-{arch}.tar.gz",
    "allowed_host_capabilities": ["theme.read"], "publisher_keys": ["a2V5"],
}


class Gh:
    """gh の代わり。呼ばれた引数と、渡されたトークンを覚える。"""

    def __init__(self, login="souten-yd", token="t0ken", entry=ENTRY):
        self.login, self.token, self.entry, self.calls = login, token, entry, []

    def __call__(self, args, *, token="", stdout=None, timeout=30):
        self.calls.append((args, token))
        if args[:2] == ["auth", "token"]:
            if not self.token:
                raise pc.PrivateCatalogError("no account")
            return self.token.encode() + b"\n"
        assert token == self.token and args[:3] == ["api", "--hostname", "github.com"]
        path = args[-1]
        if path == "user":
            return json.dumps({"login": self.login}).encode()
        if path.startswith("user/repos"):
            return json.dumps([
                {"full_name": "souten-yd/Plain", "topics": []},
                {"full_name": "someone/Else", "topics": [pc.TOPIC]},
                {"full_name": REPO, "topics": [pc.TOPIC]},
            ]).encode()
        if path == f"repos/{REPO}/contents/{pc.FILE}":
            return json.dumps(self.entry).encode()
        if path == f"repos/{REPO}/releases/assets/7":
            if hasattr(stdout, "write"):
                stdout.write(b"bundle")
                return b""
            return b"small"
        raise AssertionError(path)


@pytest.fixture
def gh(monkeypatch, tmp_path):
    fake = Gh()
    monkeypatch.setattr(pc, "_gh", fake)
    monkeypatch.setattr(pc, "data_dir", lambda: tmp_path)
    return fake


def test_only_the_owner_sees_it(gh):
    registry.sync_private()
    assert "hidden-deck" in registry.KNOWN_FEATURES
    spec = registry.FEATURES["hidden-deck"]
    assert spec["private_repo"] == REPO and registry.category("hidden-deck") == "addon"
    # 目録は使い回し、ログインだけ毎回見る
    before = len(gh.calls)
    registry.sync_private()
    assert [c[0][:2] for c in gh.calls[before:]] == [["auth", "token"]]
    # ログインが消えたら、次の一覧から出ない
    gh.token = ""
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES
    with pytest.raises(registry.FeatureError):
        registry.install("hidden-deck")


@pytest.mark.parametrize("broken", [
    {"login": "someone"}, {"token": ""}, {"entry": {**ENTRY, "id": "../x"}},
    {"entry": {**ENTRY, "allowed_host_capabilities": ["everything"]}}, {"entry": {**ENTRY, "publisher_keys": []}},
])
def test_anything_doubtful_stays_hidden(gh, broken):
    for key, value in broken.items():
        setattr(gh, key, value)
    known = set(registry.KNOWN_FEATURES)
    registry.sync_private()
    assert registry.KNOWN_FEATURES == known


def test_a_public_id_cannot_be_replaced(gh):
    gh.entry = {**ENTRY, "id": "media-forge"}
    registry.sync_private()
    assert "private_repo" not in registry.FEATURES["media-forge"]


def test_an_installed_one_stays_after_logging_out(gh, tmp_path):
    registry.sync_private()
    root = tmp_path / "features" / "hidden-deck"
    (root / "versions" / "1.0.0").mkdir(parents=True)
    pc.remember("hidden-deck", registry.FEATURES["hidden-deck"])
    gh.token = ""
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES, "写しだけ残っていても、入っていなければ出さない"
    (root / "current").symlink_to(root / "versions" / "1.0.0")
    # 起動時の復旧は gh も通信も使わない
    calls = len(gh.calls)
    registry.sync_private(look=False)
    assert "hidden-deck" in registry.KNOWN_FEATURES and len(gh.calls) == calls
    with pytest.raises(release_bundle.ReleaseBundleError, match="ログインしていません"):
        release_bundle._metadata(registry.FEATURES["hidden-deck"])


def test_release_files_come_through_the_login_and_stay_bounded(gh, tmp_path):
    spec = {"private_repo": REPO, "max_download_bytes": 100}
    assert release_bundle._asset_bytes(spec, {"id": 7, "size": 5}, 10) == b"small"
    release_bundle._download(spec, {"id": 7, "size": 6}, tmp_path / "x")
    assert (tmp_path / "x").read_bytes() == b"bundle"
    with pytest.raises(release_bundle.ReleaseBundleError, match="大きさ"):
        release_bundle._download(spec, {"id": 7, "size": 101}, tmp_path / "y")


def test_the_list_and_the_install_door_agree(gh, admin_client):
    gh.token = ""
    listed = {item["id"] for item in admin_client.get("/api/v1/features").json()}
    assert "hidden-deck" not in listed
    assert admin_client.post("/api/v1/features/hidden-deck/install-jobs", json={}, headers=CSRF_HEADERS).status_code == 404
    gh.token = "t0ken"
    listed = {item["id"]: item for item in admin_client.get("/api/v1/features").json()}
    assert listed["hidden-deck"]["installed"] is False and "t0ken" not in json.dumps(listed)


def _locked_keyring(gh, monkeypatch, *, active):
    """鍵束がロックされた PC。名指しで尋ねると返らず、名指ししなければ gh の設定の値（active）が返る。"""
    asked = []

    def run(args, *, token="", stdout=None, timeout=30):
        if args[:2] == ["auth", "token"]:
            asked.append(("--user" in args, timeout))
            if "--user" in args or active is None:
                raise pc.GhTimeout("返りません")
            return active.encode() + b"\n"
        return gh(args, token=token, stdout=stdout, timeout=timeout)

    monkeypatch.setattr(pc, "_gh", run)
    return asked


def test_a_locked_keyring_does_not_hold_up_the_list(gh, monkeypatch):
    """2026-12-26、鍵束がロックされた PC で gh が解錠を待ち続け、オプション機能の一覧が毎回 30 秒返らなかった。"""
    asked = _locked_keyring(gh, monkeypatch, active="t0ken")
    registry.sync_private()
    assert "hidden-deck" in registry.KNOWN_FEATURES, "今選ばれているアカウントが所有者なら出る"
    assert all(wait <= 2 for _, wait in asked)
    registry.sync_private()
    assert [named for named, _ in asked] == [True, False, False], "返らない尋ね方は、しばらく繰り返さない"
    assert "代えて" in pc.keyring_problem()


def test_a_locked_keyring_never_shows_it_to_someone_else(gh, monkeypatch):
    gh.login = "someone"
    _locked_keyring(gh, monkeypatch, active="t0ken")
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES


def test_changing_the_account_looks_again(gh, monkeypatch):
    _locked_keyring(gh, monkeypatch, active="t0ken")
    registry.sync_private()
    assert "hidden-deck" in registry.KNOWN_FEATURES
    # 目録の使い回しの間に、別のアカウントへ切り替わった
    gh.login, gh.token = "someone", "other"
    _locked_keyring(gh, monkeypatch, active="other")
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES


def test_no_answer_at_all_is_reported_without_asking_again(gh, monkeypatch):
    asked = _locked_keyring(gh, monkeypatch, active=None)
    assert pc.visible() == {} and pc.visible() == {}
    assert len(asked) == 2 and "確かめられません" in pc.keyring_problem()
    from app.diagnostics import selftest

    level, text = selftest._gh_login()
    assert level == "warn" and "鍵束" in text and "t0ken" not in text
    pc._stuck.clear()
    assert selftest._gh_login()[0] is True


def test_only_a_silent_gh_counts_as_a_locked_keyring(monkeypatch):
    """gh が無い・断られたは「返らない」に数えない（数えると、gh を入れた直後も休んだままになる）。"""
    import importlib.util

    spec = importlib.util.find_spec("app.features.private_catalog")
    real = importlib.util.module_from_spec(spec)      # conftest が _gh を止めているので、別に読み込んだ本物で確かめる
    spec.loader.exec_module(real)

    def fail(error):
        def run(*args, **kwargs):
            raise error
        monkeypatch.setattr(real.subprocess, "run", run)

    fail(FileNotFoundError("gh"))
    assert real._token() == "" and real.keyring_problem() == ""
    fail(real.subprocess.TimeoutExpired("gh", 5))
    assert real._token() == "" and "確かめられません" in real.keyring_problem()
