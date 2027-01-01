"""目的: 非公開の Add-on は、所有者の GitHub アカウントが gh にいる PC にだけ見えること。
評価: ログインが無い・別のアカウント・通信の失敗では一覧にも導入の口にも出ない。所有者なら出て、署名つきの Release を gh の認証で取る。導入済みはログインが消えても残り、無効化と削除ができる。鍵束がロックされて gh が返らなくても、一覧は待たされず、別のアカウントのトークンで見えることも無い。公開の目録の id は上書きできず、公開コードに非公開の名前を書かない。
対象: feature:features-registry, route:ext-private-addon, file:backend/app/features/private_catalog.py
根拠: 2026-12-23 利用者「所有権を持つアカウントが gh に登録されていなければ、導入ボタンさえ出ないように」
"""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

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


def test_the_keep_running_mark_comes_from_the_catalog_only(gh, tmp_path):
    """目的: 「止まっては困る常駐」の印（keep_running）は非公開の目録だけが付け、導入時の写しに残り、gh が無くても効くこと。
    印の無い目録から作る物は、前と同じ中身であること。束の中の manifest からは付けられないこと。
    根拠: 2027-01-01 利用者の依頼（印は目録に 1 つ・既定は無し）。対象: private_catalog.Entry・remember・installed、release_bundle.PackageManifest。
    評価: 印の無い目録の結果を、変える前の全部の項目と比べる。印のある目録は、写しを読み直した結果で見る。"""
    assert pc.Entry.model_validate(ENTRY).spec(REPO) == {
        "name": "Hidden", "kind": "release-bundle", "route_gated": True, "summary": "非公開の試験用", "private_repo": REPO,
        "artifact_name": "hidden-{version}-{platform}-{arch}.tar.gz", "addon_id": "hidden-deck", "allowed_host_capabilities": ["theme.read"],
        "publisher_keys": ["a2V5"], "platforms": ["linux-x86_64"], "max_download_bytes": 536870912, "max_expanded_bytes": 1073741824,
        "smoke_timeout_sec": 120, "provision_timeout_sec": 600, "retain_versions": 2, "preview": False}
    assert "keep_running" not in pc.Entry.model_validate({**ENTRY, "keep_running": False}).spec(REPO)
    gh.entry = {**ENTRY, "keep_running": True}
    registry.sync_private()
    assert release_bundle.kept(registry.FEATURES["hidden-deck"])
    root = tmp_path / "features" / "hidden-deck"
    (root / "versions" / "1.0.0").mkdir(parents=True)
    (root / "current").symlink_to(root / "versions" / "1.0.0")
    pc.remember("hidden-deck", registry.FEATURES["hidden-deck"])
    gh.token = ""
    registry.FEATURES.pop("hidden-deck")
    registry.sync_private(look=False)               # 起動時の復旧と同じ。gh も通信も使わない
    assert release_bundle.kept(registry.FEATURES["hidden-deck"])
    with pytest.raises(ValueError):
        release_bundle.PackageManifest.model_validate({
            "schema_version": 1, "feature_id": "hidden-deck", "version": "1.0.0", "platform": "linux", "architecture": "x86_64",
            "entrypoint": "run.sh", "addon_manifest": "addon.json", "health_url": "http://127.0.0.1:9/health", "keep_running": True})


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


@pytest.fixture
def locked(gh, monkeypatch):
    """鍵束がロックされた PC。名指しで尋ねると返らず、名指ししなければ gh の設定の値（locked.active）が返る。"""
    state = SimpleNamespace(active="t0ken", asked=[], opened=threading.Event())

    def run(args, *, token="", stdout=None, timeout=30):
        if args[:2] == ["auth", "token"]:
            state.asked.append(("--user" in args, timeout))
            if "--user" in args or state.active is None:
                state.opened.wait(20)
            return (state.active or gh.token).encode() + b"\n"
        return gh(args, token=token, stdout=stdout, timeout=timeout)

    monkeypatch.setattr(pc, "_gh", run)
    monkeypatch.setattr(pc, "KEYRING_WAIT", 0.5)
    yield state
    state.opened.set()


def test_a_locked_keyring_does_not_hold_up_the_list(locked, monkeypatch):
    """2026-12-26、鍵束がロックされた PC で gh が解錠を待ち続け、オプション機能の一覧が毎回 30 秒返らなかった。"""
    registry.sync_private()
    assert "hidden-deck" in registry.KNOWN_FEATURES, "今選ばれているアカウントが所有者なら出る"
    started = time.monotonic()
    registry.sync_private()
    assert time.monotonic() - started < 0.4, "返らないと分かった後は、待たない"
    assert [named for named, _ in locked.asked] == [True, False, False], "待たせている間は、同じ尋ね方を重ねない"
    assert "代えて" in pc.keyring_problem()
    assert all(limit is None for _, limit in locked.asked), "トークンの入れ替えの途中で止めると、ログインを失う"
    # 遅れて返った答えは、しばらく使い回す（尋ね直すと、また待たされる）
    locked.opened.set()
    assert pc._asking[("--user", pc.OWNER)].done.wait(5)
    assert pc._token() == "t0ken" and len(locked.asked) == 3 and "秒かかりました" in pc.keyring_problem()
    monkeypatch.setattr(pc, "LATE_TTL", 0)
    assert pc.keyring_problem() == "" and pc._token() == "t0ken" and len(locked.asked) == 4, "期限が来たら尋ね直す"
    assert pc.keyring_problem() == ""


def test_a_locked_keyring_never_shows_it_to_someone_else(gh, locked):
    gh.login = "someone"
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES


def test_changing_the_account_looks_again(gh, locked):
    registry.sync_private()
    assert "hidden-deck" in registry.KNOWN_FEATURES
    # 目録の使い回しの間に、別のアカウントへ切り替わった
    gh.login, gh.token, locked.active = "someone", "other", "other"
    registry.sync_private()
    assert "hidden-deck" not in registry.KNOWN_FEATURES


def test_no_answer_at_all_is_reported_without_asking_again(locked):
    locked.active = None
    assert pc.visible() == {} and pc.visible() == {}
    assert len(locked.asked) == 2 and "確かめられません" in pc.keyring_problem()
    from app.diagnostics import selftest

    level, text = selftest._gh_login()
    assert level == "warn" and "鍵束" in text and "t0ken" not in text
    pc._asking.clear()
    assert selftest._gh_login()[0] is True


def test_a_slow_gh_is_left_to_finish(tmp_path, monkeypatch):
    """gh は期限の近いトークンを入れ替えてから返すことがあり、途中で止めるとログインを失う（gh 2.108 の `gh auth token --help`）。
    画面は待たせずに、gh は最後まで動かす。gh が無いだけのときは「返らない」に数えない。"""
    import importlib.util

    spec = importlib.util.find_spec("app.features.private_catalog")
    real = importlib.util.module_from_spec(spec)      # conftest が _gh を止めているので、別に読み込んだ本物で確かめる
    spec.loader.exec_module(real)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=False)
    assert real._token() == "" and real.keyring_problem() == ""

    fake = tmp_path / "gh"
    fake.write_text(f"#!/bin/sh\necho start >> {tmp_path}/log\n/bin/sleep 1.5\necho saved >> {tmp_path}/log\necho new-token\n")
    fake.chmod(0o755)
    monkeypatch.setattr(real, "KEYRING_WAIT", 0.3)
    assert real._ask_token() is None and real._ask_token() is None
    assert real._asking[()].done.wait(10) and real._ask_token() == "new-token"
    assert (tmp_path / "log").read_text().split() == ["start", "saved"], "途中で止めず、重ねて動かさない"
