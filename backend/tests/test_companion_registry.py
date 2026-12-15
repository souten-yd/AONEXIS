"""時計のアプリの登録簿（GitHub の URL で目録に足す・外す・自動で更新）: app/companion/registry.py・apps.py。

目的:
- 登録できるのは souten-yd の repo だけ。URL の形・id・boards・sd_root・sd_last を厳しく検査し、重複・置き場の衝突は通さない。
- 「確かめる」（inspect）は登録簿を変えず、「登録」で足して最初の取り込みまで行う。解除は既定で置き場を残し、purge で消す。
- 今の表の 5 つ（companion の古い置き場名・chaoshead の sd_root/sd_last を含む）は初回に登録簿へ写り、値が変わらない。
- 登録済みのアプリは、最新 Release の版が違えば自動（目録の問い合わせ）と「今すぐ確かめる」で取り込まれる。
- M5OS の機種別 ELF は機器の鍵、型・サイズ・SHA・対象機種を確認し、従来の bin と相互に置き換えない。
根拠: 2026-12-10 利用者「GitHub の URL を登録すると、リリースを見て更新対処できないか」（登録範囲は souten-yd 内で合意）。
新しいアプリを足すたびに ControlDeck の PR と Release が要る（唐揚げダンジョンで #1043）のをなくす。
対象: route:companion-apps-github, file:backend/app/companion/registry.py, file:backend/app/companion/apps.py, file:backend/app/companion/elf_assets.py
"""
from __future__ import annotations

import hashlib
import json

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.models import AuditLog
from tests.conftest import CSRF_HEADERS

H = CSRF_HEADERS
IMG = b"\xe9" + b"\x01" * 69_999


@pytest.fixture()
def reg(monkeypatch, tmp_path):
    """登録簿・置き場・表を試験ごとの場所にし、終われば元へ戻す（本番や他の試験の data に書かない）。"""
    from app.companion import apps, elf_assets, firmware, registry

    monkeypatch.setattr(elf_assets, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(registry, "path", lambda: tmp_path / "registry.json")
    monkeypatch.setattr(firmware, "root", lambda: tmp_path / "fw")
    monkeypatch.setattr(firmware, "STEMS", dict(firmware.STEMS))
    monkeypatch.setattr(apps, "APPS", {k: dict(v) for k, v in apps.APPS.items()})
    monkeypatch.setattr(apps, "_reg_key", None)
    monkeypatch.setattr(apps, "_status", {})
    monkeypatch.setattr(apps.appdata, "root", lambda app_id: tmp_path / "apps" / app_id / "data")
    return tmp_path


@pytest.fixture()
def gh(monkeypatch, reg):
    from app.companion import apps

    state: dict = {"files": {}, "urls": []}

    def fetch(url, hosts, limit):
        state["urls"].append(url)
        return state["files"][url]

    monkeypatch.setattr(apps, "fetch", fetch)
    return state


def release(state, repo, mid, *, boards=None, version="1.0.0", manifest_extra=None, canonical=None, data=IMG, name_in_manifest="新アプリ"):
    """repo の最新 Release（manifest.json と機種ごとの bin）を模擬する。"""
    boards = boards if boards is not None else {"stopwatch": f"{mid}-launcher.bin", "cores3": f"{mid}-cores3-launcher.bin"}
    canon = canonical or repo
    base = f"https://github.com/{canon}/releases/download/v{version}"
    sha = hashlib.sha256(data).hexdigest()
    assets = [{"name": n, "browser_download_url": f"{base}/{n}", "digest": "sha256:" + sha} for n in boards.values()]
    assets.append({"name": "manifest.json", "browser_download_url": f"{base}/manifest.json"})
    manifest = {"id": mid, "name": name_in_manifest, "version": version,
                "boards": {b: {"file": n, "sha256": sha, "size": len(data)} for b, n in boards.items()}, **(manifest_extra or {})}
    state["files"][f"{base}/manifest.json"] = json.dumps(manifest).encode()
    for n in boards.values():
        state["files"][f"{base}/{n}"] = data
    state["files"][f"https://api.github.com/repos/{repo}/releases/latest"] = json.dumps(
        {"tag_name": f"v{version}", "name": f"{version} の Release", "html_url": f"https://github.com/{canon}/releases/tag/v{version}",
         "assets": assets}).encode()


def _actions():
    with SessionLocal() as db:
        return [r.action for r in db.execute(select(AuditLog)).scalars() if r.action.startswith("companion.app.")]


# ---------------------------------------------------------------- 検査（登録簿の部品）


@pytest.mark.parametrize("text,repo", [
    ("souten-yd/NewApp", "souten-yd/NewApp"),
    ("https://github.com/souten-yd/NewApp", "souten-yd/NewApp"),
    ("https://github.com/Souten-YD/NewApp/", "souten-yd/NewApp"),
    ("  https://github.com/souten-yd/NewApp.git ", "souten-yd/NewApp"),
])
def test_parse_repo_accepts_only_owner_repo_forms(text, repo):
    from app.companion import registry

    assert registry.parse_repo(text) == repo


@pytest.mark.parametrize("text", [
    "other/NewApp", "https://github.com/other/NewApp", "http://github.com/souten-yd/NewApp", "https://evil.com/souten-yd/NewApp",
    "https://github.com/souten-yd/NewApp/releases", "https://github.com/souten-yd/NewApp?x=1", "https://github.com/souten-yd/NewApp#a",
    "https://github.com/souten-yd/../NewApp", "souten-yd/..", "souten-yd/.hidden", "souten-yd", "", "souten-yd/a/b",
    "https://user@github.com/souten-yd/NewApp", "https://github.com/souten-yd-evil/NewApp", "souten-yd/a b", "souten-yd/" + "x" * 101,
])
def test_parse_repo_rejects_everything_else(text):
    from fastapi import HTTPException

    from app.companion import registry

    with pytest.raises(HTTPException) as e:
        registry.parse_repo(text)
    assert e.value.status_code == 422


def test_manifest_field_checks():
    from fastapi import HTTPException

    from app.companion import registry

    for bad in ("Bad", "a" * 13, "", "launcher", "a/b", None, 5):
        with pytest.raises(HTTPException):
            registry.check_id(bad)
    assert registry.check_id("new-app_1") == "new-app_1"
    for bad in ("apps/x", "/a/../b", "/a//b", "/a\\b", "/", "a", "/a/" + "x" * 100):
        if bad == "/":
            assert registry.check_sd_root(bad, "x") == "/"
            continue
        with pytest.raises(HTTPException):
            registry.check_sd_root(bad, "x")
    assert registry.check_sd_root(None, "x") is None and registry.check_sd_root("/kd", "x") == "/kd"
    for bad in ("x", ["../a"], ["/a"], ["a\\b"], [""], ["a"] * 17, [5]):
        with pytest.raises(HTTPException):
            registry.check_sd_last(bad)
    assert registry.check_sd_last(["kd/manifest.txt"]) == ["kd/manifest.txt"]
    with pytest.raises(HTTPException):
        registry.check_boards({"boards": {"unknown": {"file": "a.bin"}}}, "x")
    with pytest.raises(HTTPException):
        registry.check_boards({"boards": {"cores3": {"file": "../a.bin"}}}, "x")
    with pytest.raises(HTTPException):
        registry.check_boards({}, "x")
    assert registry.check_boards({"file": "a.bin"}, "x") == {"stopwatch": "a.bin"}


# ---------------------------------------------------------------- 移行（今の表の 5 つ）


def test_first_load_migrates_the_five_builtin_apps_unchanged(reg):
    """登録簿が無い初回の読み込みで、今の 5 つが同じ値で写る（置き場・版・動きを変えない）。
    目的: 既存の置き場・OTA・SD の置き方が移行で変わらない。根拠: 2026-12-10 依頼 3（移行の試験）。"""
    from app.companion import apps, firmware, registry

    before = {k: dict(v) for k, v in apps.APPS.items()}
    apps.sync()
    assert registry.path().is_file()
    assert set(apps.APPS) == {"companion", "chaoswatch", "splashbox", "chaoshead", "karaage", "launcher"}
    for k in ("companion", "chaoswatch", "splashbox", "chaoshead", "karaage"):
        assert apps.APPS[k] == before[k], k
    assert apps.APPS["launcher"] == {"name": "ランチャー", "repo": "", "device": False, "boards": {}}
    assert apps.sd_root("chaoshead") == "/" and apps.sd_last("chaoshead")[0] == "ChaosHead/voice/index.bin" and len(apps.sd_last("chaoshead")) == 4
    assert apps.sd_root("karaage") == "/apps/karaage/data" and apps.sd_last("karaage") == ["kd/manifest.txt"]
    assert apps.sd_root("splashbox") == "/apps/splashbox/data"
    assert firmware.STEMS == {"companion": "m5-stopwatch", "chaoswatch": "chaoswatch", "splashbox": "splashbox", "chaoshead": "chaoshead",
                              "karaage": "karaage", "launcher": "launcher"}
    assert firmware.stem("companion") == "m5-stopwatch" and firmware.stem("chaoswatch", "cores3") == "chaoswatch-cores3"
    saved = json.loads(registry.path().read_text(encoding="utf-8"))["apps"]
    assert all(e["builtin"] for e in saved.values()) and saved["companion"]["stem"] == "m5-stopwatch"


def test_registry_is_the_source_after_migration_and_a_broken_file_falls_back(reg):
    """移行の後は登録簿が正本（外した既定のアプリは再起動しても戻らない）。壊れたファイルは初期値で動き、上書きしない。
    目的: 管理者の解除が起動で巻き戻らない・壊れても目録が止まらない。根拠: 2026-12-10 依頼 3。"""
    from app.companion import apps, registry

    apps.sync()
    entries = json.loads(registry.path().read_text(encoding="utf-8"))["apps"]
    entries.pop("splashbox")
    registry.write(entries)
    apps._reg_key = None
    apps.sync()
    assert "splashbox" not in apps.APPS and "splashbox" not in __import__("app.companion.firmware", fromlist=["x"]).STEMS
    registry.path().write_text("{not json", encoding="utf-8")
    apps.sync()
    assert "splashbox" in apps.APPS                     # 初期値で動く
    assert registry.path().read_text(encoding="utf-8") == "{not json"


# ---------------------------------------------------------------- 確かめる・登録する


def test_inspect_does_not_change_registry_and_register_imports(admin_client, gh):
    """確かめる（inspect）は何も変えず、登録で足して最初の取り込みまで行い、機器の目録へ出る。監査が残る。
    目的: 2 段（確かめる → 登録）と取り込みの一続き。根拠: 2026-12-10 依頼 2。"""
    from app.companion import apps, firmware

    release(gh, "souten-yd/NewApp", "newapp", canonical="souten-yd/NewApp")
    gh["files"]["https://api.github.com/repos/souten-yd/newapp/releases/latest"] = gh["files"]["https://api.github.com/repos/souten-yd/NewApp/releases/latest"]
    r = admin_client.post("/api/v1/companion/apps/inspect", json={"url": "https://github.com/souten-yd/newapp"}, headers=H)     # GitHub は大文字小文字を区別しない
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == "newapp" and body["name"] == "新アプリ" and body["ok"] is True and body["repo"] == "souten-yd/NewApp"
    assert body["boards"] == {"stopwatch": "newapp-launcher.bin", "cores3": "newapp-cores3-launcher.bin"}
    assert body["sd_root"] == "/apps/newapp/data"
    assert "newapp" not in apps.APPS and "newapp" not in firmware.STEMS and not firmware.info("companion")
    rr = admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    assert rr.status_code == 201, rr.text
    assert rr.json()["imported"] is True and rr.json()["import_error"] == ""
    assert firmware.info("newapp", "cores3")["version"] == "1.0.0" and firmware.STEMS["newapp"] == "newapp"
    assert [a["id"] for a in apps.catalog("cores3")] == ["newapp"]
    ui = {a["id"]: a for a in admin_client.get("/api/v1/companion/apps").json()["apps"]}
    assert ui["newapp"]["repo"] == "souten-yd/NewApp" and ui["newapp"]["builtin"] is False and ui["newapp"]["checked_at"]
    assert {"companion.app.register", "companion.app.import"} <= set(_actions())
    dup = admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    assert dup.status_code == 409


def test_register_keeps_registration_when_first_import_fails(admin_client, gh):
    """最初の取り込みが失敗（sha256 不一致）しても登録は残り、理由を返す・一覧に失敗の理由が出る。
    目的: 一時的な失敗で登録をやり直させない。根拠: 2026-12-10 依頼 2・6。"""
    release(gh, "souten-yd/NewApp", "newapp")
    base = "https://github.com/souten-yd/NewApp/releases/download/v1.0.0"
    gh["files"][f"{base}/newapp-launcher.bin"] = b"\xe9" + b"\x02" * 69_999
    rr = admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    assert rr.status_code == 201 and rr.json()["imported"] is False and "sha256" in rr.json()["import_error"]
    ui = {a["id"]: a for a in admin_client.get("/api/v1/companion/apps").json()["apps"]}
    assert "sha256" in ui["newapp"]["error"]
    assert "companion.app.import_failed" in _actions()


@pytest.mark.parametrize("url", ["other/NewApp", "https://github.com/other/NewApp", "https://github.com/souten-yd/NewApp/x", "souten-yd/..", "x"])
def test_register_rejects_other_owners_and_odd_urls_without_fetching(admin_client, gh, url):
    """souten-yd 以外・変な URL は GitHub へ取りに行く前に 422。
    目的: 持ち主の制限を取得の前で効かせる（取りに行く先を増やさない）。根拠: 2026-12-10 利用者「登録範囲は souten-yd 内」。"""
    for path in ("inspect", "register"):
        assert admin_client.post(f"/api/v1/companion/apps/{path}", json={"url": url}, headers=H).status_code == 422
    assert gh["urls"] == []


def test_register_rejects_bad_manifests_and_collisions(admin_client, gh):
    """manifest の不正（id・boards・sd_root）と、id・置き場の衝突は登録しない。
    目的: 既存アプリの置き場・id を乗っ取れない。根拠: 2026-12-10 依頼 2（id は既存と重複不可・launcher 不可）。"""
    from app.companion import apps

    def post(mid, **kw):
        release(gh, "souten-yd/NewApp", mid, **kw)
        return admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)

    assert post("launcher").status_code == 422
    assert post("Bad Id").status_code == 422
    assert post("chaoswatch").status_code == 409                       # 既存の id
    assert post("m5-stopwatch").status_code == 409                     # companion の置き場の名前
    assert post("kd").status_code == 201                               # 短い id は登録できる
    release(gh, "souten-yd/Other", "kd-cores3")
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/Other"}, headers=H).status_code == 409   # kd の CoreS3 の置き場の名前と重なる
    admin_client.delete("/api/v1/companion/apps/kd", headers=H)
    assert post("ok1", boards={"stopwatch": "../x.bin"}).status_code == 422
    assert post("ok1", boards={"mars": "x.bin"}).status_code == 422
    assert post("ok1", manifest_extra={"data": {"sd_root": "/a/../b"}}).status_code == 422
    assert post("ok1", manifest_extra={"sd_last": ["../x"]}).status_code == 422
    assert "ok1" not in apps.APPS
    release(gh, "souten-yd/ChaosWatch", "other")                        # 同じ repo の二重登録は 409（id が違っても）
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/ChaosWatch"}, headers=H).status_code == 409


def test_register_takes_sd_root_and_sd_last_from_manifest(admin_client, gh):
    """manifest の sd_root・sd_last が登録簿に入り、素材の目録の規則（apps.sd_root/sd_last）へ効く。
    目的: アプリ側が素材の置き場を決められる。根拠: 2026-12-10 依頼 2（新しく sd_last・sd_root）。"""
    from app.companion import apps

    release(gh, "souten-yd/NewApp", "newapp", manifest_extra={"sd_root": "/nw", "sd_last": ["nw/manifest.txt"]})
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H).status_code == 201
    assert apps.sd_root("newapp") == "/nw" and apps.sd_last("newapp") == ["nw/manifest.txt"]


def test_registry_endpoints_need_admin(gh):
    """登録・確かめる・解除・今すぐ確かめるは管理者だけ（未ログインは 401/403）。目的: 目録を誰でも変えられない。根拠: 2026-12-10 依頼 6。"""
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as bare:
        for method, path, kw in (("post", "inspect", {"json": {"url": "souten-yd/X"}}), ("post", "register", {"json": {"url": "souten-yd/X"}}),
                                 ("post", "check", {}), ("delete", "chaoswatch", {})):
            assert getattr(bare, method)(f"/api/v1/companion/apps/{path}", headers=H, **kw).status_code in (401, 403)
    assert gh["urls"] == []


# ---------------------------------------------------------------- 解除


def test_unregister_keeps_files_by_default_and_purge_removes(admin_client, gh, reg):
    """解除は目録から外すだけ（置き場の bin は残す）。purge なら bin・素材の置き場も消す。launcher・未登録は外せない。
    目的: 登録し直せば元のまま使える・消す選択も安全に。根拠: 2026-12-10 依頼 4。"""
    from app.companion import apps, firmware

    release(gh, "souten-yd/NewApp", "newapp")
    admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    data_dir = reg / "apps" / "newapp" / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "a.bin").write_bytes(b"x")
    assert admin_client.delete("/api/v1/companion/apps/launcher", headers=H).status_code == 404
    assert admin_client.delete("/api/v1/companion/apps/nope", headers=H).status_code == 404
    r = admin_client.delete("/api/v1/companion/apps/newapp", headers=H)
    assert r.status_code == 200 and r.json()["purged"] == []
    assert "newapp" not in apps.APPS and "newapp" not in firmware.STEMS and apps.catalog("cores3") == []
    assert (reg / "fw" / "newapp.bin").is_file() and data_dir.is_dir()
    admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    assert apps.catalog("cores3")[0]["id"] == "newapp"
    r = admin_client.delete("/api/v1/companion/apps/newapp?purge=true", headers=H)
    assert r.status_code == 200 and "apps/newapp" in r.json()["purged"]
    assert not list((reg / "fw").glob("newapp*")) and not (reg / "apps" / "newapp").exists()
    assert "companion.app.unregister" in _actions()


# ---------------------------------------------------------------- 自動の更新


def test_registered_app_is_auto_imported_when_release_is_newer(admin_client, gh):
    """登録したアプリも、目録の問い合わせ（apps.refresh）で最新 Release の版が違えば取り込まれ、確かめた時刻が残る。
    目的: 新しい版を出すだけで時計へ届く。根拠: 2026-12-10 依頼 5（登録済みの全アプリに自動の更新）。"""
    from app.companion import apps, firmware

    release(gh, "souten-yd/NewApp", "newapp")
    admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    acts: list = []
    apps._checked.clear()
    assert apps.refresh("stopwatch", lambda i, a, m: acts.append((i, a))) == []        # 同じ版は取り込まない
    release(gh, "souten-yd/NewApp", "newapp", version="1.1.0", data=b"\xe9" + b"\x03" * 69_999)
    apps._checked.clear()
    assert apps.refresh("stopwatch", lambda i, a, m: acts.append((i, a))) == ["newapp"]
    assert firmware.info("newapp", "stopwatch")["version"] == "1.1.0" and ("newapp", "companion.app.auto_import") in acts


def test_check_now_imports_and_reports_per_app(admin_client, gh):
    """「今すぐ確かめる」: 登録済み全部を見て、版が違うものだけ取り込み、失敗は理由つきで返して他を止めない。
    目的: 画面のボタンの動き。根拠: 2026-12-10 依頼 5。"""
    from app.companion import firmware

    release(gh, "souten-yd/NewApp", "newapp")
    admin_client.post("/api/v1/companion/apps/register", json={"url": "souten-yd/NewApp"}, headers=H)
    release(gh, "souten-yd/NewApp", "newapp", version="1.2.0", data=b"\xe9" + b"\x04" * 69_999)
    r = admin_client.post("/api/v1/companion/apps/check", headers=H)
    assert r.status_code == 200, r.text
    res = {x["id"]: x for x in r.json()["results"]}
    assert res["newapp"]["imported"] is True and res["newapp"]["version"] == "1.2.0" and res["newapp"]["error"] == ""
    assert res["chaoswatch"]["error"]                       # 模擬に無い repo は失敗するが、他は続く
    assert firmware.info("newapp", "stopwatch")["version"] == "1.2.0"
    again = {x["id"]: x for x in admin_client.post("/api/v1/companion/apps/check", headers=H).json()["results"]}
    assert again["newapp"]["imported"] is False             # 同じ版は取り直さない
    assert "companion.app.auto_import_failed" in _actions()


def _m5os_elf(app_id, board):
    """Bounded synthetic ELF metadata and one executable load segment."""
    import struct

    ident = b"\x7fELF\x01\x01\x01" + bytes(9)
    body = f"M5OS-APP:1|{app_id}|{board}|\0".encode() + bytes(2048)  # Above the gzip threshold.
    return (struct.pack("<16sHHIIIIIHHHHHH", ident, 3, 94, 1, 84, 52, 0, 0, 52, 32, 1, 0, 0, 0)
            + struct.pack("<8I", 1, 84, 84, 84, len(body), len(body), 5, 4) + body)


def _release_m5os(gh, *, version="1.0.0", legacy=True, wrong_board=False, bad_digest=False, bad_body=False,
                  wrong_tag=False, elf_boards=("stopwatch", "cores3")):
    repo, mid = "souten-yd/ExampleM5OS", "mycompanion"
    bins = {"stopwatch": "mycompanion-launcher.bin"} if legacy else {}
    release(gh, repo, mid, version=version, boards=bins)
    latest = f"https://api.github.com/repos/{repo}/releases/latest"
    base = f"https://github.com/{repo}/releases/download/v{version}"
    release_meta = json.loads(gh["files"][latest])
    manifest = json.loads(gh["files"][f"{base}/manifest.json"])
    entries = manifest["elf"] = {}
    for board in elf_boards:
        name = f"{mid}-{board}.elf"
        data = _m5os_elf(mid, "stopwatch" if wrong_board and board == "cores3" else board)
        sha = hashlib.sha256(data).hexdigest()
        url = f"{base}/{name}"
        entries[board] = {"file": name, "sha256": sha, "size": len(data)}
        release_meta["assets"].append({"name": name,
                                       "browser_download_url": url.replace(f"/v{version}/", "/v0.0.1/") if wrong_tag else url,
                                       "size": len(data), "digest": "sha256:" + ("1"*64 if bad_digest else sha)})
        gh["files"][url] = data[:-1] + b"!" if bad_body else data
    gh["files"][latest] = json.dumps(release_meta).encode()
    gh["files"][f"{base}/manifest.json"] = json.dumps(manifest).encode()
    return repo, mid


def test_m5os_registered_catalog_is_backward_compatible(admin_client, gh, monkeypatch):
    """The actual legacy and M5OS device polling/download routes and real paired Bearer."""
    from app.companion import apps
    from tests.test_companion import _auth, _pair

    monkeypatch.setattr(apps, "AUTO_REFRESH", False)
    repo, mid = _release_m5os(gh)
    preview = admin_client.post("/api/v1/companion/apps/inspect", json={"url": repo}, headers=H).json()
    assert set(preview["elf_boards"]) == {"stopwatch", "cores3"}
    registered = admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H)
    assert registered.status_code == 201 and registered.json()["imported"], registered.text
    h = _auth(_pair(admin_client)["key"])
    route = "/api/v1/companion/device/apps"
    watch = admin_client.get(route, headers=h).json()["apps"][0]
    assert watch["url"] == f"{route}/{mid}/bin"
    assert admin_client.get(watch["url"], headers=h).content == IMG
    assert watch["elf"]["sha256"] != watch["sha256"]
    assert admin_client.get(f"{route}?board=cores3", headers=h).json()["apps"] == []
    assert admin_client.get(f"{route}?kind=m5os", headers=h).json()["apps"] == []
    assert admin_client.get(f"{route}?kind=m5os&board=other", headers=h).json()["apps"] == []
    assert admin_client.get(f"{route}?kind=other&board=cores3", headers=h).json()["apps"] == []
    row = admin_client.get(f"{route}?kind=m5os&board=cores3", headers=h).json()["apps"][0]
    assert row["id"] == mid and row["board"] == "cores3" and row["version"] == "1.0.0"
    assert row["size"] == row["elf"]["size"] and row["sha256"] == row["elf"]["sha256"]
    assert "url" not in row    # no legacy bin is synthesized
    url = row["elf"]["url"]
    assert url.startswith(f"{route}/{mid}/elf?board=cores3&sha256=")
    assert admin_client.get(url).status_code in (401, 403)
    response = admin_client.get(url, headers=h)
    assert response.content == _m5os_elf(mid, "cores3")
    assert response.headers["x-sha256"] == row["elf"]["sha256"]
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["content-encoding"] == "identity"
    assert int(response.headers["content-length"]) == row["elf"]["size"]
    assert admin_client.get(url.replace("board=cores3", "board=stopwatch"), headers=h).status_code == 404
    assert admin_client.get(url.replace(row["sha256"], "1"*64), headers=h).status_code == 404
    assert admin_client.get(f"{route}/{mid}/bin?board=cores3", headers=h).status_code == 404
    r = admin_client.delete(f"/api/v1/companion/apps/{mid}?purge=true", headers=H)
    assert r.status_code == 200 and f"elf/{mid}" in r.json()["purged"]
    assert admin_client.get(url, headers=h).status_code == 404


@pytest.mark.parametrize("fault", ["wrong_board", "bad_digest", "bad_body", "wrong_tag"])
def test_m5os_bad_release_leaves_both_legacy_and_elf_versions_intact(admin_client, gh, fault):
    from app.companion import apps, elf_assets, firmware

    repo, mid = _release_m5os(gh)
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H).json()["imported"]
    _release_m5os(gh, version="1.0.1", **{fault: True})
    failed = admin_client.post(f"/api/v1/companion/apps/{mid}/import", headers=H)
    assert failed.status_code == 422, failed.text
    assert firmware.info(mid)["version"] == "1.0.0"
    assert elf_assets.info(mid, "cores3", repo)["version"] == "1.0.0"
    assert apps.catalog("cores3", m5os=True)[0]["version"] == "1.0.0"


def test_elf_only_release_import_does_not_advertise_a_legacy_bin(admin_client, gh):
    from app.companion import apps

    repo, mid = _release_m5os(gh, legacy=False)
    response = admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H)
    assert response.status_code == 201 and response.json()["imported"], response.text
    again = admin_client.post(f"/api/v1/companion/apps/{mid}/import", headers=H)
    assert again.status_code == 200 and again.json()["boards"] == {}, again.text
    assert set(again.json()["elf_boards"]) == {"stopwatch", "cores3"}
    assert not apps.catalog("stopwatch")



def test_cores3_only_release_preserves_existing_watch_bin_without_offering_watch_elf(admin_client, gh, monkeypatch):
    """CoreS3-only Companion updates must not offer a persistent update on StopWatch."""
    from app.companion import apps
    from tests.test_companion import _auth, _pair

    monkeypatch.setattr(apps, "AUTO_REFRESH", False)
    repo, mid = _release_m5os(gh, elf_boards=("cores3",))
    added = admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H)
    assert added.status_code == 201 and added.json()["imported"]
    _release_m5os(gh, version="1.1.0", legacy=False, elf_boards=("cores3",))
    updated = admin_client.post(f"/api/v1/companion/apps/{mid}/import", headers=H)
    assert updated.status_code == 200 and updated.json()["boards"] == {}
    assert set(updated.json()["elf_boards"]) == {"cores3"}

    h = _auth(_pair(admin_client)["key"])
    route = "/api/v1/companion/device/apps"
    watch = admin_client.get(route, headers=h).json()["apps"][0]
    assert watch["version"] == "1.0.0" and "elf" not in watch
    assert admin_client.get(watch["url"], headers=h).content == IMG
    assert admin_client.get(f"{route}?kind=m5os&board=stopwatch", headers=h).json()["apps"] == []
    core = admin_client.get(f"{route}?kind=m5os&board=cores3", headers=h).json()["apps"][0]
    assert core["id"] == mid and core["version"] == "1.1.0"
    url = core["elf"]["url"]
    assert admin_client.get(url).status_code in (401, 403)
    assert admin_client.get(url, headers=h).content == _m5os_elf(mid, "cores3")
    assert admin_client.get(url.replace("board=cores3", "board=stopwatch"), headers=h).status_code == 404


def test_mixed_release_receipt_retries_and_skips_unavailable_kind(admin_client, gh):
    from app.companion import apps, elf_assets, firmware

    repo, mid = _release_m5os(gh, elf_boards=("cores3",))
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H).json()["imported"]
    old_bin = firmware.info(mid).copy()
    receipt = apps._receipt_path(mid)
    old_receipt = receipt.read_bytes()
    _release_m5os(gh, version="1.2.0", legacy=False, elf_boards=("cores3",), bad_body=True)
    api = f"/api/v1/companion/apps/{mid}/import"
    assert admin_client.post(api, headers=H).status_code == 422
    assert receipt.read_bytes() == old_receipt
    _release_m5os(gh, version="1.2.0", legacy=False, elf_boards=("cores3",))
    apps._checked.clear()
    assert mid in apps.refresh("cores3", m5os=True)
    assert receipt.read_bytes() != old_receipt
    assert firmware.info(mid) == old_bin
    assert elf_assets.info(mid, "cores3", repo)["version"] == "1.2.0"
    n = len(gh["urls"])
    for board, m5os in (("stopwatch", True), ("stopwatch", False), ("cores3", True)):
        apps._checked.clear()
        assert mid not in apps.refresh(board, m5os=m5os)
    checked = admin_client.post("/api/v1/companion/apps/check", headers=H).json()["results"]
    assert next(item for item in checked if item["id"] == mid) == {
        "id": mid, "version": "1.2.0", "imported": False, "error": "",
    }
    assert admin_client.post(api, headers=H).status_code == 200
    assert not any(u.endswith((".elf", ".bin")) for u in gh["urls"][n:])
    # Same tag with an amended manifest is a different release identity.
    manifest_url = f"https://github.com/{repo}/releases/download/v1.2.0/manifest.json"
    gh["files"][manifest_url] += b" "
    apps._checked.clear()
    assert mid in apps.refresh("stopwatch", m5os=True)
    assert any(u.endswith(".elf") for u in gh["urls"][n:])


def test_receipt_repairs_equal_size_elf_corruption(admin_client, gh):
    from app.companion import elf_assets
    from tests.test_companion import _auth, _pair

    repo, mid = _release_m5os(gh, legacy=False, elf_boards=("cores3",))
    assert admin_client.post("/api/v1/companion/apps/register", json={"url": repo}, headers=H).json()["imported"]
    auth = _auth(_pair(admin_client)["key"])
    route = "/api/v1/companion/device/apps?kind=m5os&board=cores3"
    url = admin_client.get(route, headers=auth).json()["apps"][0]["elf"]["url"]
    [elf] = list(elf_assets.root(mid).glob("*.elf"))
    data = elf.read_bytes()
    elf.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert admin_client.get(url, headers=auth).status_code == 404
    n = len(gh["urls"])
    checked = admin_client.post("/api/v1/companion/apps/check", headers=H).json()["results"]
    assert next(x for x in checked if x["id"] == mid)["imported"] is True
    assert sum(u.endswith(".elf") for u in gh["urls"][n:]) == 1
    assert admin_client.get(url, headers=auth).content == data
