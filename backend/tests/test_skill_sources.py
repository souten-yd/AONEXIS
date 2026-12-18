"""スキルの出どころを広げる（設計書 docs/design-skill-system.md 7.1・7.3・段 3）。

目的（何を守るか）:
- GitHub の URL・ライブラリ・手元のフォルダのどれも、隔離 → 検査 → 許可の道を通る（目録の「検査して導入」の道 `install` は足したスキルに使えない）。
  branch・tag は取り込み時に commit（40 桁）へ直して固定する。外への取得は fetch.py（外への出口の関所）だけ（ホストは GitHub の API・archive のみ）。
- ライブラリの一覧は木だけを読み（中身は取らない）、1 日覚える。既定は anthropics/skills と obra/superpowers。
- 手元のフォルダは Files の許可ルートの中だけ・直下に SKILL.md・管理領域は不可。外へは送らない（精密検査の対象外）。
- 更新: 新しい commit は候補として覚えるだけで入れ替えない。差分（足した・消した・変わった行）が出て、再検査して許可すると入れ替わる。
  許可は引き継がない。前の版は残り、ハッシュが合えば戻せる。同じ commit なら候補は消える。
- Papercraft は目録に commit 固定で載り、取り込み → 検査 → 許可が通る。
根拠: 設計書 7.1・7.3・11 章の段 3・12 章の利用者の決定 3・4。外への通信・GitHub は全部差し替える（本物の取得はしない）。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.skills import catalog, fetch, registry, sources
from tests.conftest import CSRF_HEADERS
from tests.test_skill_scan import REF, _root, _tarball  # noqa: F401 - fixture

REF2 = "b" * 40
SKILL_V1 = {"skills/demo/SKILL.md": b"---\nname: demo\ndescription: Demo skill for tests\nlicense: MIT\n---\n# Demo\nUse it.\n",
            "skills/demo/references/a.md": b"alpha\nbeta\n", "skills/demo/old.md": b"gone soon\n"}
SKILL_V2 = {"skills/demo/SKILL.md": b"---\nname: demo\ndescription: Demo skill for tests\nlicense: MIT\n---\n# Demo\nUse it twice.\n",
            "skills/demo/references/a.md": b"alpha\nbeta\ngamma\n", "skills/demo/new.md": b"brand new\n"}


class FakeGithub:
    """GitHub の API と archive を差し替える。呼ばれた URL・ホストを残す。"""

    def __init__(self, monkeypatch):
        self.calls: list[tuple[str, tuple]] = []
        self.head = REF
        self.archives = {REF: SKILL_V1, REF2: SKILL_V2}
        self.trees = {REF: ["skills/demo/SKILL.md", "skills/demo/a.md", "README.md", "SKILL.md"],
                      REF2: ["skills/demo/SKILL.md", "skills/other/SKILL.md"]}
        monkeypatch.setattr(fetch.egress, "pinned_get_sync", self._get)
        # API は共通の口（github_api.get_sync・cache つき）を通る。そこも差し替えないと本物の GitHub へ出て 404 になる
        monkeypatch.setattr(fetch.github_api, "get_sync", self._get)

    def _get(self, url, *, hosts, limit, headers=None, timeout=20, max_redirects=5):
        self.calls.append((url, tuple(hosts)))
        if "/commits/" in url:
            ref = url.rsplit("/", 1)[1]
            if ref in ("HEAD", "main"):
                return self.head.encode()
            if ref == "nope":
                raise fetch.egress.EgressHttpError("404")
            raise fetch.egress.EgressHttpError("404")
        if "/git/trees/" in url:
            commit = url.split("/git/trees/")[1].split("?")[0]
            return json.dumps({"tree": [{"path": p, "type": "blob"} for p in self.trees[commit]] + [{"path": "skills", "type": "tree"}]}).encode()
        if url.endswith(".tar.gz"):
            commit = url.rsplit("/", 1)[1].removesuffix(".tar.gz")
            return _tarball(self.archives[commit], top=f"r-{commit}", comment=commit)
        raise AssertionError(url)


@pytest.fixture(autouse=True)
def _no_asset_fetch(monkeypatch):
    """Papercraft の部品（three.js）の取得は外へ出る。この試験は出どころの試験なので差し替える（部品は test_skill_assets.py）。"""
    monkeypatch.setattr(registry.assets, "ensure_pinned", lambda name, by="catalog": {})


@pytest.fixture()
def github(monkeypatch):
    return FakeGithub(monkeypatch)


def _add(github, ref=REF):
    return registry.add_custom(source="git", repository="https://github.com/o/r", ref=ref, path="skills/demo", by="admin")


# ---------------------------------------------------------------- URL の解決
def test_parse_github_url_forms():
    assert fetch.parse_github_url("https://github.com/o/r") == {"owner": "o", "repo": "r", "rest": ""}
    assert fetch.parse_github_url("https://github.com/o/r.git/") == {"owner": "o", "repo": "r", "rest": ""}
    assert fetch.parse_github_url("https://github.com/o/r/tree/main/skills/x")["rest"] == "main/skills/x"
    assert fetch.parse_github_url("https://github.com/o/r/blob/main/skills/x/SKILL.md")["rest"] == "main/skills/x/SKILL.md"
    for bad in ("http://github.com/o/r", "https://evil.example/o/r", "https://github.com/o", "git@github.com:o/r.git", "https://github.com.evil/o/r"):
        with pytest.raises(fetch.FetchError):
            fetch.parse_github_url(bad)


def test_branch_is_resolved_to_a_commit_through_the_api_gate(github):
    assert fetch.resolve_commit("o", "r", "main") == REF
    assert fetch.resolve_commit("o", "r", REF2) == REF2          # 40 桁はそのまま（問い合わせない）
    assert fetch.resolve_commit("o", "r", "") == REF
    url, hosts = github.calls[0]
    assert url == "https://api.github.com/repos/o/r/commits/main" and hosts == fetch.egress.GITHUB_API
    with pytest.raises(fetch.FetchError):
        fetch.resolve_commit("o", "r", "../etc")


def test_preview_lists_only_folders_with_skill_md_and_fixes_the_commit(github):
    result = sources.preview_github("https://github.com/o/r/tree/main/skills")
    assert result["commit"] == REF and result["repository"] == "https://github.com/o/r"
    assert [s["path"] for s in result["skills"]] == ["skills/demo"]      # 根の SKILL.md（path ""）は絞りで外れる
    whole = sources.preview_github("https://github.com/o/r")
    assert {s["path"] for s in whole["skills"]} == {"", "skills/demo"}
    assert next(s for s in whole["skills"] if s["path"] == "")["addable"] is False
    assert all(not url.endswith(".tar.gz") for url, _ in github.calls)        # 一覧では中身を取らない


def test_resolve_git_refuses_a_folder_without_skill_md(github):
    assert sources.resolve_git("https://github.com/o/r", "main", "skills/demo")["ref"] == REF
    with pytest.raises(sources.SourceError):
        sources.resolve_git("https://github.com/o/r", "main", "skills/missing")
    with pytest.raises(sources.SourceError):
        sources.resolve_git("https://github.com/o/r", "main", "")


# ---------------------------------------------------------------- ライブラリ
def test_library_defaults_cache_and_management(_root, github):
    root = registry.skills_root()
    assert sources.libraries(root) == ["anthropics/skills", "obra/superpowers"]
    first = sources.library_listing(root, "anthropics/skills", now=1000.0)
    assert first["cached"] is False and first["commit"] == REF
    n = len(github.calls)
    again = sources.library_listing(root, "anthropics/skills", now=1000.0 + 3600)
    assert again["cached"] is True and len(github.calls) == n                # 1 日は覚える
    sources.library_listing(root, "anthropics/skills", now=1000.0 + 25 * 3600)
    assert len(github.calls) > n
    assert sources.add_library(root, "https://github.com/me/mine") == ["anthropics/skills", "obra/superpowers", "me/mine"]
    assert sources.remove_library(root, "obra/superpowers") == ["anthropics/skills", "me/mine"]
    with pytest.raises(sources.SourceError):
        sources.library_listing(root, "obra/superpowers")                    # 登録していない
    with pytest.raises(sources.SourceError):
        sources.add_library(root, "not a slug")


# ---------------------------------------------------------------- 足す → 取り込み → 許可
def test_added_github_skill_goes_through_intake_and_approve(_root, github):
    added = _add(github)
    assert added["id"] == "demo" and added["custom"] and added["installed"] is False and added["available_version"] == REF[:12]
    with pytest.raises(registry.SkillError, match="許可"):
        registry.install("demo")                                       # 目録の自動の道は使えない
    result = registry.intake("demo", by="admin")
    assert result["verdict"] in ("合格", "要確認") and result["ref"] == REF
    assert registry.status("demo")["summary"] == "Demo skill for tests"       # 説明は取り込んで分かる
    assert registry.enabled_paths() == []
    done = registry.approve("demo", acknowledge=True, by="admin")
    assert done["installed"] and done["integrity"] == "ok" and done["installed_ref"] == REF and done["update_available"] is False
    assert (registry.skills_root() / "versions" / "demo" / REF[:12] / "demo" / "SKILL.md").is_file()
    assert len(registry.enabled_paths()) == 1 and any(i["id"] == "demo" for i in registry.list_skills())
    assert all(url.startswith("https://api.github.com") or url.endswith(".tar.gz") for url, _ in github.calls)


def test_add_custom_rejects_unpinned_catalog_names_and_conflicts(_root, github):
    with pytest.raises(registry.SkillError):
        registry.add_custom(source="git", repository="https://github.com/o/r", ref="main", path="skills/demo")      # commit 以外
    with pytest.raises(registry.SkillError, match="目録"):
        registry.add_custom(source="git", repository="https://github.com/xikhar/papercraft", ref=REF, path="skills/papercraft")
    with pytest.raises(registry.SkillError, match="目録のスキルの名前"):
        registry.add_custom(source="git", repository="https://github.com/o/r", ref=REF, path="x/blender-skills")
    _add(github)
    with pytest.raises(registry.SkillError, match="別の出どころ"):
        registry.add_custom(source="git", repository="https://github.com/other/r", ref=REF, path="skills/demo")
    assert _add(github)["id"] == "demo"            # 同じ出どころは重ねても 1 つ


def test_remove_forgets_a_custom_skill(_root, github):
    _add(github)
    registry.intake("demo")
    registry.approve("demo", acknowledge=True)
    registry.remove("demo")
    assert all(i["id"] != "demo" for i in registry.list_skills())
    assert registry.enabled_paths() == []


# ---------------------------------------------------------------- 更新
def _installed_v1(github):
    _add(github)
    registry.intake("demo")
    registry.approve("demo", acknowledge=True, by="admin")


def test_update_check_only_remembers_a_candidate_and_never_swaps(_root, github):
    _installed_v1(github)
    assert registry.check_update("demo")["state"] == "current"
    github.head = REF2
    result = registry.check_update("demo")
    assert result["state"] == "update" and result["candidate"]["ref"] == REF2
    status = registry.status("demo")
    assert status["update_available"] and status["installed_ref"] == REF and status["installed_version"] == REF[:12]
    assert len(registry.enabled_paths()) == 1 and REF[:12] in registry.enabled_paths()[0]          # 入れ替えていない
    github.head = REF
    assert registry.check_update("demo")["state"] == "current" and registry.status("demo")["candidate"] is None


def test_update_shows_the_diff_rescans_everything_and_swaps_on_approve(_root, github):
    _installed_v1(github)
    github.head = REF2
    registry.check_update("demo")
    result = registry.intake("demo", by="admin")                 # 新しい版を隔離へ（全部を検査し直す）
    assert result["ref"] == REF2 and result["file_count"] == 3
    view = registry.scan_result("demo")
    assert view["diff_available"] and view["update_from"]["ref"] == REF
    diff = registry.diff("demo")
    assert [a["path"] for a in diff["added"]] == ["demo/new.md"] and [r["path"] for r in diff["removed"]] == ["demo/old.md"]
    changed = {c["path"]: c for c in diff["changed"]}
    assert set(changed) == {"demo/SKILL.md", "demo/references/a.md"} and changed["demo/references/a.md"]["added_lines"] == 1
    assert "+gamma" in changed["demo/references/a.md"]["hunks"]
    assert diff["changed_paths"] == ["demo/SKILL.md", "demo/new.md", "demo/references/a.md"]
    assert diff["from"]["ref"] == REF and diff["to"]["ref"] == REF2
    done = registry.approve("demo", acknowledge=True, by="admin", scope=["opencode"])
    assert done["installed_ref"] == REF2 and done["grants"]["scope"] == ["opencode"]              # 許可は引き継がず、今回の範囲
    assert done["candidate"] is None and done["previous"]["ref"] == REF and done["update_available"] is False
    assert (registry.skills_root() / "versions" / "demo" / REF[:12]).is_dir()                      # 前の版は残る


def test_rollback_returns_to_the_previous_version_only_while_it_is_intact(_root, github):
    _installed_v1(github)
    github.head = REF2
    registry.check_update("demo")
    registry.intake("demo")
    registry.approve("demo", acknowledge=True)
    back = registry.rollback("demo")
    assert back["installed_ref"] == REF and back["previous"]["ref"] == REF2 and back["integrity"] == "ok"
    assert REF[:12] in registry.enabled_paths()[0]
    again = registry.rollback("demo")                             # もう一度押すと進む側へ（前の版は 1 つだけ）
    assert again["installed_ref"] == REF2
    old = registry.skills_root() / "versions" / "demo" / REF[:12] / "demo" / "SKILL.md"
    old.write_text("tampered")
    with pytest.raises(registry.SkillError, match="戻せません"):
        registry.rollback("demo")
    with pytest.raises(registry.SkillError):
        registry.rollback("papercraft")                           # 前の版が無い


def test_old_versions_beyond_the_previous_one_are_collected(_root, github):
    _installed_v1(github)
    github.archives["c" * 40] = {**SKILL_V2, "skills/demo/new.md": b"third\n"}
    github.trees["c" * 40] = ["skills/demo/SKILL.md"]
    for ref in (REF2, "c" * 40):
        github.head = ref
        registry.check_update("demo")
        registry.intake("demo")
        registry.approve("demo", acknowledge=True)
    names = {p.name for p in (registry.skills_root() / "versions" / "demo").iterdir()}
    assert names == {REF2[:12], ("c" * 40)[:12]}


# ---------------------------------------------------------------- 手元のフォルダ
@pytest.fixture()
def folder_root(tmp_path, monkeypatch):
    from app.files import service as files

    allowed = tmp_path / "work"
    allowed.mkdir()
    monkeypatch.setattr(files, "allowed_roots", lambda: [allowed.resolve()])
    return allowed.resolve()


def _skill_folder(root: Path, name="mine", body="hello"):
    folder = root / name
    folder.mkdir(exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: My own skill\n---\n{body}\n")
    return folder


def test_folder_must_be_inside_allowed_roots_and_hold_skill_md(_root, folder_root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("x")
    with pytest.raises(sources.SourceError):
        sources.validate_folder(str(outside))
    empty = folder_root / "empty"
    empty.mkdir()
    with pytest.raises(sources.SourceError, match="SKILL.md"):
        sources.validate_folder(str(empty))
    with pytest.raises(sources.SourceError):
        sources.validate_folder(str(_skill_folder(folder_root)), forbidden=folder_root)       # 管理領域（を模した場所）


def test_folder_skill_is_copied_into_quarantine_scanned_and_never_sent_out(_root, folder_root, github):
    folder = _skill_folder(folder_root)
    added = registry.add_custom(source="folder", origin_path=str(folder), by="admin")
    assert added["id"] == "mine" and added["available_version"].startswith("local-")
    result = registry.intake("mine", by="admin")
    assert result["verdict"] == "合格" and result["source"] == "folder"
    folder_changed = (folder / "SKILL.md").read_text()
    assert (registry.skills_root() / "quarantine" / "mine" / added["available_version"] / "content" / "mine" / "SKILL.md").read_text() == folder_changed
    ok, reason = registry.deep_scope(registry._entry("mine"))
    assert ok is False and "外へ出さない" in reason                 # 精密検査（クラウドの CLI）の対象外
    registry.approve("mine", by="admin")
    assert registry.status("mine")["installed"] and github.calls == []                               # 外へは何も出ていない


def test_folder_update_is_found_by_fingerprint_and_a_changed_folder_cannot_be_imported_stale(_root, folder_root, github):
    folder = _skill_folder(folder_root)
    registry.add_custom(source="folder", origin_path=str(folder), by="admin")
    registry.intake("mine")
    registry.approve("mine")
    assert registry.check_update("mine")["state"] == "current"
    (folder / "SKILL.md").write_text("---\nname: mine\ndescription: My own skill\n---\nchanged\n")
    found = registry.check_update("mine")
    assert found["state"] == "update" and found["candidate"]["version"].startswith("local-")
    registry.intake("mine")
    assert registry.diff("mine")["changed"][0]["path"] == "mine/SKILL.md"
    (folder / "SKILL.md").write_text("---\nname: mine\ndescription: My own skill\n---\nchanged again\n")
    with pytest.raises(registry.SkillError, match="変わっています"):
        registry.intake("mine")                                  # 確かめた後にさらに変わった中身は取り込まない


# ---------------------------------------------------------------- Papercraft
def test_papercraft_is_in_the_catalog_pinned_and_goes_through_the_scan(_root, github):
    entry = catalog.BY_ID["papercraft"]
    assert entry.repository == "https://github.com/xikhar/papercraft" and entry.subpaths == ("skills/papercraft",)
    assert entry.ref == "30e9aaff8aa244e2237f3ea8921952dcd2e8cda8" and entry.license == "MIT" and not entry.custom
    github.archives[entry.ref] = {"skills/papercraft/SKILL.md": b"---\nname: papercraft\ndescription: paper\nlicense: MIT\n---\n# P\n",
                                  "skills/papercraft/references/x.md": b"x\n"}
    result = registry.intake("papercraft", by="admin")
    assert result["ref"] == entry.ref and result["verdict"] == "合格"
    assert registry.status("papercraft")["installed"] is False                    # 導入は利用者が押す
    assert github.calls and github.calls[0][0] == f"https://github.com/xikhar/papercraft/archive/{entry.ref}.tar.gz"
    assert registry.approve("papercraft")["installed"] is True


def test_catalog_candidate_is_reviewed_not_auto_installed(_root, github):
    entry = catalog.BY_ID["papercraft"]
    github.archives[entry.ref] = {"skills/papercraft/SKILL.md": b"---\nname: papercraft\ndescription: p\nlicense: MIT\n---\nv1\n"}
    registry.install("papercraft", by="admin")
    github.head = REF2
    github.archives[REF2] = {"skills/papercraft/SKILL.md": b"---\nname: papercraft\ndescription: p\nlicense: MIT\n---\nv2\n"}
    assert registry.check_update("papercraft")["state"] == "update"
    status = registry.status("papercraft")
    assert status["update_available"] and status["candidate"]["version"] == f"0.7.0+{REF2[:7]}"
    assert registry.status("papercraft")["installed_ref"] == entry.ref
    assert registry.install("papercraft")["installed_ref"] == entry.ref            # 目録の道は固定の版のまま（候補を黙って入れない）
    registry.intake("papercraft")
    assert registry.diff("papercraft")["changed"][0]["added_lines"] >= 1
    assert registry.approve("papercraft", acknowledge=True)["installed_ref"] == REF2


# ---------------------------------------------------------------- API
def test_api_add_check_diff_and_audit(admin_client, _root, github):
    h = CSRF_HEADERS
    preview = admin_client.post("/api/v1/skills/sources/github", json={"url": "https://github.com/o/r/tree/main/skills"}, headers=h)
    assert preview.status_code == 200 and preview.json()["commit"] == REF
    bad = admin_client.post("/api/v1/skills/sources/github", json={"url": "https://evil.example/o/r"}, headers=h)
    assert bad.status_code == 400
    added = admin_client.post("/api/v1/skills/custom", json={"source": "github", "repository": "https://github.com/o/r", "ref": "main",
                                                            "path": "skills/demo"}, headers=h)
    assert added.status_code == 200 and added.json()["id"] == "demo" and added.json()["available_version"] == REF[:12]
    assert admin_client.post("/api/v1/skills/demo", json={"action": "install"}, headers=h).status_code == 400
    assert admin_client.post("/api/v1/skills/demo/intake", headers=h).status_code == 200
    assert admin_client.post("/api/v1/skills/demo/approve", json={"acknowledge": True}, headers=h).status_code == 200
    github.head = REF2
    checked = admin_client.post("/api/v1/skills/check-updates", headers=h).json()
    assert checked["items"][0]["state"] == "update"
    assert admin_client.get("/api/v1/skills/demo/diff").status_code == 400            # まだ取り込んでいない
    admin_client.post("/api/v1/skills/demo/intake", headers=h)
    assert admin_client.get("/api/v1/skills/demo/diff").json()["added"][0]["path"] == "demo/new.md"
    assert admin_client.get("/api/v1/skills/demo/scan").json()["diff_available"] is True
    admin_client.post("/api/v1/skills/demo/approve", json={"acknowledge": True}, headers=h)
    assert admin_client.post("/api/v1/skills/demo/rollback", headers=h).json()["installed_ref"] == REF
    libs = admin_client.get("/api/v1/skills/libraries").json()
    assert libs["items"] == ["anthropics/skills", "obra/superpowers"]
    assert admin_client.get("/api/v1/skills/libraries/anthropics/skills").json()["skills"][0]["name"] == "demo"
    assert admin_client.post("/api/v1/skills/libraries", json={"repository": "me/mine"}, headers=h).json()["items"][-1] == "me/mine"
    assert admin_client.delete("/api/v1/skills/libraries?repository=me/mine", headers=h).json()["items"] == libs["items"]


def test_api_source_endpoints_are_administrator_only(admin_client, _root):
    from fastapi.testclient import TestClient
    from app.main import app

    anonymous = TestClient(app)
    for method, url, payload in (("post", "/api/v1/skills/sources/github", {"url": "https://github.com/o/r"}),
                                 ("post", "/api/v1/skills/sources/folder", {"path": "/tmp"}),
                                 ("get", "/api/v1/skills/libraries", None), ("get", "/api/v1/skills/libraries/a/b", None),
                                 ("post", "/api/v1/skills/custom", {"source": "folder", "folder": "/tmp"}),
                                 ("post", "/api/v1/skills/check-updates", None), ("post", "/api/v1/skills/x/check-update", None),
                                 ("get", "/api/v1/skills/x/diff", None), ("post", "/api/v1/skills/x/rollback", None)):
        response = getattr(anonymous, method)(url, headers=CSRF_HEADERS, **({"json": payload} if payload is not None else {}))
        assert response.status_code in (401, 403), (url, response.status_code)
