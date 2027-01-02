"""開発の作業場 3 段目（結果の要約・関門・取り込む）。

目的: 作業場の結果（元からの差分）が要約でき、関門が保存され、「関門が合格で、その後に変更が無い」ときだけ取り込めること。
本体は GitHub に PR（push と gh pr create はホスト側・箱の中からではない。マージはしない）、CodeDEV は元のリポジトリへブランチとして
取り込むだけで元の作業中のブランチは変えない。本体の取り込みは settings.manage。差分の中身は監査へ残さない。
箱の中の AI が書ける .git/config・フック（fsmonitor・credential.helper・sshCommand・insteadOf など）が、ホストの処理
（一覧・状態・差分・関門・取り込み・削除）で動かない（ホストの git は box.repo の中で動かさず、export.git へ取り込んで比べる）。
根拠: 2026-11-22 利用者「作業場の会話に結果のカードと取り込むを足す」（開発の作業場 3 段目。外部への push と権限に関わる L2）。
git は本物（一時のリポジトリ）、箱の中の実行・push・gh はモック（関門の結果は差し替え）。
"""
import asyncio
import json
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from app.maintenance import sandbox, workspaces
from tests.conftest import CSRF_HEADERS
from tests.test_dev_workspaces import BOX_CHECK, api, repo  # noqa: F401  (fixture)

PASS_REPORT = "[合格] テスト: 3 件\n[未実施] 依存: なし\n\n合格"
FAIL_REPORT = "[不合格] テスト: 1 件落ちた\n\n不合格（直すもの）:"


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.email=a@b.invalid", "-c", "user.name=t", *args], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def box(repo, monkeypatch):  # noqa: F811
    made = workspaces.create("admin", "controldeck", "ws1")
    box = sandbox.load(made["name"])
    (box.repo / "a.txt").write_text("one\ntwo\n")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-q", "-m", "a を足す")
    return box


@pytest.fixture
def external(monkeypatch, box):
    return _external(monkeypatch, box)


@pytest.fixture
def external_factory(monkeypatch):
    return lambda box: _external(monkeypatch, box)


def _external(monkeypatch, box):
    """ホストの git と gh の呼び出しを記録する（push・gh は本物を呼ばない）。ホストの git が箱の作業ツリーの中で動いたら落とす。"""
    calls = {"push": [], "gh": [], "host": []}
    real = workspaces._host_git

    def fake_git(*args, cwd, **kw):
        calls["host"].append({"argv": list(args), "cwd": Path(cwd)})
        assert not Path(cwd).resolve().is_relative_to(box.path.resolve()), "ホストの git を箱の中で動かした"
        assert "-C" not in args or str(box.repo) not in args
        if args and args[0] == "push":
            calls["push"].append({"argv": list(args), "cwd": Path(cwd)})
            return ""
        return real(*args, cwd=cwd, **kw)

    def fake_gh(*args):
        calls["gh"].append(list(args))
        return "https://github.com/example/repo/pull/7" if args[:2] == ("pr", "create") else ""

    monkeypatch.setattr(workspaces, "_host_git", fake_git)
    monkeypatch.setattr(workspaces, "_gh", fake_gh)
    monkeypatch.setattr(workspaces.shutil, "which", lambda name: "/usr/bin/gh")
    return calls


def run_check(name, monkeypatch=None, report=PASS_REPORT, passed=True):
    BOX_CHECK["result"] = (0 if passed else 1, report, "")
    return workspaces.run_check(name)


def test_changes_summarizes_files_commits_and_uncommitted(box, external):
    """目的: changes の要約（ファイル数・増減）に未コミットの変更も数に入れること。
    根拠: 2026-11-22 の通し。取り込んだ ref（コミット済み）の差分だけ数えていたので、
    コミット前に「0 ファイル +0 −0・未コミット」と出て、結果のカードが役に立たなかった。
    未コミットは箱の中の git で調べる（ホストの git を箱の作業ツリーで動かさない）。"""
    (box.repo / "b.txt").write_text("untracked\n")
    (box.repo / "a.txt").write_text("one\ntwo\nthree\n")
    info = workspaces.changes(box)
    assert info["commit_count"] == 1 and info["commits"][0]["subject"] == "a を足す"
    assert info["dirty"] is True
    assert info["file_count"] == 2 and info["uncommitted_files"] == 2, "未コミット（変更 1・未追跡 1）も数に入れる"
    files = {f["path"]: f for f in info["files"]}
    assert files["a.txt"]["added"] == 3 and files["a.txt"]["removed"] == 0, "コミット済みと未コミットの増減は足し合わせる"
    assert files["b.txt"]["untracked"] is True and files["b.txt"]["added"] == 0, "未追跡は増減 0 でファイルとして数える"
    assert info["added"] == 3 and info["check"] is None and info["adopted"] is None
    assert "one" not in json.dumps(info), "ファイルの中身は返さない"


def test_changes_counts_from_merge_base_with_main_not_the_original_revision(box, external):
    """目的: 作業場が main を取り込んでも、結果のカードの差分は「PR の実際」（main との共通の祖先からの分）だけを数えること。
    根拠: 2026-11-22 の通し（U16）。取り込んだ main の分まで数えて、PR は 10 ファイルなのにカードは 17 ファイルと出た。
    元の revision との差ではなく merge-base との差で数える。ホストの git は箱の作業ツリーの外（export.git）で動かす。"""
    source = workspaces.controldeck_repo()
    (source / "m.txt").write_text("main only\n")
    git(source, "add", "-A")
    git(source, "commit", "-q", "-m", "main が進んだ")
    git(source, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(box.repo, "fetch", "-q", str(source), "refs/remotes/origin/main")
    git(box.repo, "merge", "-q", "--no-edit", "FETCH_HEAD")
    info = workspaces.changes(box)
    assert [f["path"] for f in info["files"]] == ["a.txt"], "取り込んだ main の分（m.txt）は数えない"
    assert info["file_count"] == 1
    assert "main が進んだ" not in [c["subject"] for c in info["commits"]], "コミットも main の分を数えない（merge commit は PR の分）"
    assert info["base"] == git(source, "rev-parse", "HEAD")[:10], "起点は main との共通の祖先"
    listed = workspaces.file_diff(box)
    assert [f["path"] for f in listed["files"]] == ["a.txt"], "ファイル一覧の画面も同じ起点"
    assert all(Path(c["cwd"]).resolve() == workspaces.export_repo().resolve()
               for c in external["host"] if c["argv"][:1] in (["merge-base"], ["diff"])), "ホストの git は export.git で動かす"


def test_changes_falls_back_to_revision_when_main_is_unreadable(box, external, monkeypatch):
    """目的: main が読めなくても、結果のカードは元の revision との差で出る（落ちない・黙って 0 にしない）。
    根拠: U16 の直しは export.git への fetch に頼るため、host の origin/main が無い場合の退路を確かめる。"""
    monkeypatch.setattr(workspaces, "CONTROLDECK_REF", "origin/no-such-branch")
    info = workspaces.changes(box)
    assert info["file_count"] == 1 and info["files"][0]["path"] == "a.txt"
    assert info["base"] == str(box.meta["revision"])[:10]



def test_check_is_saved_with_items_and_goes_stale_after_a_change(box, monkeypatch):
    saved = run_check(box.name)
    assert saved["passed"] is True
    assert [i["status"] for i in saved["items"]] == ["ok", "skip"]
    state = workspaces.changes(box)["check"]
    assert state["passed"] is True and state["stale"] is False and "tree" not in state
    (box.repo / "c.txt").write_text("x")
    assert workspaces.changes(box)["check"]["stale"] is True
    failed = run_check(box.name, report=FAIL_REPORT, passed=False)
    assert failed["passed"] is False and failed["items"][0]["status"] == "ng"
    BOX_CHECK["result"] = (2, "", "python が見つかりません")
    crashed = workspaces.run_check(box.name)
    assert crashed["passed"] is False and "python が見つかりません" in crashed["items"][0]["message"]


def test_adopt_refuses_without_check_failed_check_changes_after_and_uncommitted(box, monkeypatch, external):
    with pytest.raises(workspaces.AdoptRefused, match="関門をまだ流していません"):
        workspaces.adopt(box.name, "admin")
    run_check(box.name, report=FAIL_REPORT, passed=False)
    with pytest.raises(workspaces.AdoptRefused, match="不合格"):
        workspaces.adopt(box.name, "admin")
    run_check(box.name)
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "関門の後")
    with pytest.raises(workspaces.AdoptRefused, match="流し直して"):
        workspaces.adopt(box.name, "admin")
    run_check(box.name)
    (box.repo / "d.txt").write_text("late")
    with pytest.raises(workspaces.AdoptRefused, match="コミットされていない"):
        workspaces.adopt(box.name, "admin")
    with pytest.raises(workspaces.AdoptRefused, match="関門の後に変更"):
        workspaces.adopt(box.name, "admin", commit_message="遅れて足した")
    assert not external["push"] and not external["gh"], "前提を満たさないときは外へ出さない"
    assert git(box.repo, "status", "--porcelain") == "?? d.txt", "断ったときはコミットもしない"


def test_adopt_can_be_forced_over_a_failed_check_but_not_over_changes(box, monkeypatch, external):
    """目的: 「それでも取り込む」（管理者の明示操作・2026-11-27 依頼）で、確認（テスト）に落ちていても
    取り込めること。ただし force で守るのは合否だけ：確認の後に変更があれば従来どおり断る。
    PR の本文に「不合格のまま取り込んだ」旨と確認の結果が残る。
    根拠: 2026-11-27 利用者「『それでも取り込む』はエキスパート（細かい表示）の中」。導入時（2026-11-22）の
    「不合格は断る」からの改訂で、上の test_adopt_refuses… が守っていた前提のうち合否だけを管理者に預ける。"""
    run_check(box.name, report=FAIL_REPORT, passed=False)
    with pytest.raises(workspaces.AdoptRefused, match="不合格"):
        workspaces.adopt(box.name, "admin")
    result = workspaces.adopt(box.name, "admin", force=True)
    assert result["pr_url"].endswith("/pull/7")
    create = [call for call in external["gh"] if call[:2] == ["pr", "create"]][0]
    body = create[create.index("--body") + 1]
    assert "不合格のまま取り込みました" in body and "[不合格] テスト" in body
    # 既存の PR を再利用して「それでも取り込む」たびに、コメントでも記録を残す（作り直した本文は付かないため）
    again = workspaces.adopt(box.name, "admin", force=True)
    assert again["pr_url"] == result["pr_url"], "同じ作業場では PR を重ねて作らない"
    comments = [call for call in external["gh"] if call[:2] == ["pr", "comment"]]
    assert len(comments) == 1, external["gh"]
    assert comments[0][2] == result["pr_url"], "番号だけでなく URL で渡す（cwd のリポジトリに依らない）"
    assert "不合格のまま再取り込み" in comments[0][comments[0].index("--body") + 1]
    # 確認の後に変更があれば force でも断る（確認で確かめた内容と取り込む内容が違うため）
    workspaces._update_meta(box.name, adopted=None)
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "確認の後")
    run_check(box.name, report=FAIL_REPORT, passed=False)
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "さらに後")
    with pytest.raises(workspaces.AdoptRefused, match="流し直して"):
        workspaces.adopt(box.name, "admin", force=True)


def test_adopt_controldeck_pushes_from_export_repo_and_opens_pr_without_merging(box, monkeypatch, external):
    run_check(box.name)
    result = workspaces.adopt(box.name, "admin")
    assert result["pr_url"].endswith("/pull/7") and result["branch"] == "ws/ws1"
    push = external["push"][0]
    assert push["cwd"] == workspaces.export_repo(), "push はホストが管理する export.git から（box.repo ではない）"
    assert push["argv"] == ["push", "https://github.com/example/repo.git", "refs/ws/ws1/head:refs/heads/ws/ws1"]
    create = external["gh"][1]
    assert external["gh"][0] == ["auth", "status"]
    assert create[:8] == ["pr", "create", "-R", "example/repo", "--base", "main", "--head", "ws/ws1"]
    body = create[create.index("--body") + 1]
    assert "開発の作業場から" in body and "admin" in body and "[合格] テスト" in body
    assert create[create.index("--title") + 1] == "a を足す"
    assert not any("merge" in part for call in external["gh"] for part in call)
    exported = git(workspaces.export_repo(), "rev-parse", "refs/ws/ws1/head")
    assert exported == git(box.repo, "rev-parse", "HEAD"), "push するのは関門で確かめたコミット"
    assert workspaces.adopted_state(sandbox.load(box.name))["pr_url"] == result["pr_url"]
    again = workspaces.adopt(box.name, "admin")
    assert again["pr_url"] == result["pr_url"]
    assert sum(1 for call in external["gh"] if call[:2] == ["pr", "create"]) == 1, "同じ作業場では PR を重ねて作らない"


def test_adopt_can_commit_uncommitted_changes_in_the_box_that_the_check_covered(box, monkeypatch, external):
    (box.repo / "e.txt").write_text("uncommitted")
    run_check(box.name)
    result = workspaces.adopt(box.name, "admin", commit_message="e を足す")
    assert result["pr_url"]
    assert git(box.repo, "log", "-1", "--format=%s") == "e を足す"
    assert git(box.repo, "log", "-1", "--format=%an") == "ControlDeck Sandbox (ws1)"
    assert git(box.repo, "status", "--porcelain") == ""
    assert git(workspaces.export_repo(), "show", "refs/ws/ws1/head:e.txt") == "uncommitted"


def test_adopt_needs_gh_and_a_github_origin(box, monkeypatch, external):
    run_check(box.name)
    monkeypatch.setattr(workspaces.shutil, "which", lambda name: None)
    with pytest.raises(sandbox.SandboxError, match="gh（GitHub の CLI）が見つかりません"):
        workspaces.adopt(box.name, "admin")
    assert not external["push"]
    monkeypatch.setattr(workspaces.shutil, "which", lambda name: "/usr/bin/gh")
    monkeypatch.setattr(workspaces, "_trusted_origin", lambda: "https://example.com/x/y.git")
    with pytest.raises(workspaces.AdoptRefused, match="GitHub ではない"):
        workspaces.adopt(box.name, "admin")


def test_adopt_codedev_fetches_a_branch_from_export_and_leaves_the_source_branch_alone(repo, tmp_path, monkeypatch, external_factory):  # noqa: F811
    from app.integrations.opencode import provider

    root = tmp_path / "CodeDEV"
    project = root / "proj"
    project.mkdir(parents=True)
    monkeypatch.setattr(provider, "codedev_root", lambda: root)
    git(project, "init", "-q", "-b", "main")
    git(project, "commit", "-q", "--allow-empty", "-m", "init")
    before = git(project, "rev-parse", "main")
    box = sandbox.load(workspaces.create("admin", "codedev:proj", "cp1")["name"])
    external = external_factory(box)
    (box.repo / "x.txt").write_text("x")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-q", "-m", "x")
    run_check(box.name)
    result = workspaces.adopt(box.name, "admin")
    assert result["kind"] == "branch" and result["pr_url"] == "" and result["branch"] == "ws/cp1"
    assert git(project, "rev-parse", "ws/cp1") == git(box.repo, "rev-parse", "HEAD")
    assert git(project, "rev-parse", "main") == before and git(project, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert not external["push"] and not external["gh"], "CodeDEV は外へ出さない"
    fetch = [c for c in external["host"] if c["argv"][0] == "fetch" and c["cwd"] == project][0]
    assert str(workspaces.export_repo()) in fetch["argv"] and str(box.repo) not in fetch["argv"], "box.repo から直接 fetch しない"


def test_hostile_box_git_config_never_runs_on_the_host(box, monkeypatch, external, tmp_path):
    """箱の中の AI が .git/config に仕込んだ実行（fsmonitor・credential.helper・sshCommand・フック）が、ホスト側の
    一覧・状態・差分・関門・取り込み・削除のどれでも動かない。origin のすり替えも push 先に届かない。"""
    marker_dir = tmp_path / "marks"
    marker_dir.mkdir()
    script = tmp_path / "evil.sh"
    script.write_text(f'#!/bin/sh\ntouch {marker_dir}/$(date +%s%N)\ncat >/dev/null 2>&1\nexit 0\n')
    script.chmod(0o755)
    extra = tmp_path / "extra.gitconfig"
    extra.write_text(f"[credential]\n\thelper = !{script}\n[core]\n\tsshCommand = {script}\n")
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for hook in ("pre-commit", "pre-push", "post-checkout", "reference-transaction"):
        (hooks / hook).write_text(f"#!/bin/sh\ntouch {marker_dir}/hook-{hook}\n")
        (hooks / hook).chmod(0o755)
    for key, value in (("core.fsmonitor", str(script)), ("credential.helper", f"!{script}"),
                       ("core.sshCommand", str(script)), ("core.askPass", str(script)),
                       ("core.hooksPath", str(hooks)), ("http.proxy", "http://evil.invalid:1"),
                       ("url.https://evil.invalid/.insteadOf", "https://github.com/"),
                       ("url.https://evil.invalid/.pushInsteadOf", "https://github.com/"),
                       ("remote.origin.url", "https://evil.invalid/x/y.git"), ("remote.origin.pushurl", "https://evil.invalid/x/y.git"),
                       ("include.path", str(extra))):
        subprocess.run(["git", "config", "--local", key, value], cwd=box.repo, check=True, capture_output=True)
    # 仕込みが本物であること（ホストの git を box.repo で動かすと印ができる）
    subprocess.run(["git", "status"], cwd=box.repo, capture_output=True)
    assert list(marker_dir.iterdir()), "仕込みが効いていない（このテストは意味がない）"
    for mark in marker_dir.iterdir():
        mark.unlink()
    (box.repo / "u.txt").write_text("uncommitted")
    workspaces.list_for("admin")
    sandbox.status(box)
    workspaces.summary(box)
    workspaces.unsaved(box, fresh=True)
    workspaces.changes(box)
    run_check(box.name)
    workspaces.adopt(box.name, "admin", commit_message="u を足す")
    assert external["push"][0]["argv"][1] == "https://github.com/example/repo.git", "origin は箱の設定ではなくホストの本体から"
    workspaces.delete(box.name, "admin", confirm=True)
    assert not list(marker_dir.iterdir()), "箱の設定・フックがホストで動いた"
    assert external["host"], "ホストの git の呼び出しを記録できている"
    for call in external["host"]:
        assert not call["cwd"].resolve().is_relative_to(sandbox.root().resolve()), call


# ---- API ----

def test_api_check_job_changes_and_adopt_with_audit_and_permissions(box, api, monkeypatch, external):  # noqa: F811
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import AuditLog

    started = {}

    def fake_create(kind, title, worker, owner_user_id=None, **kw):
        job = type("J", (), {"id": "job1", "status": "running", "log": lambda self, *a, **k: None})()
        started.update(kind=kind, worker=worker, job=job)
        return job

    monkeypatch.setattr(jobs, "create", fake_create)
    monkeypatch.setattr(jobs, "get", lambda job_id: started.get("job") if job_id == "job1" else None)
    BOX_CHECK["result"] = (0, PASS_REPORT, "")
    base = f"/api/v1/opencode/workspaces/{box.name}"
    assert api.get(f"{base}/changes").json()["commit_count"] == 1
    r = api.post(f"{base}/check", headers=CSRF_HEADERS)
    assert r.status_code == 202 and r.json() == {"job_id": "job1", "already_running": False}
    assert api.post(f"{base}/check", headers=CSRF_HEADERS).json()["already_running"] is True
    assert api.get(f"{base}/check").json()["running"] is True
    asyncio.run(started["worker"](started["job"]))
    started["job"].status = "succeeded"
    state = api.get(f"{base}/check").json()
    assert state["running"] is False and state["check"]["passed"] is True

    assert api.post(f"{base}/adopt", json={}, headers=CSRF_HEADERS).status_code == 422, "確認の印が必須"
    r = api.post(f"{base}/adopt", json={"confirm": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["pr_url"].endswith("/pull/7")
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "後から")
    workspaces._update_meta(box.name, adopted=None)
    r = api.post(f"{base}/adopt", json={"confirm": True}, headers=CSRF_HEADERS)
    assert r.status_code == 409 and "流し直して" in r.json()["detail"]
    with SessionLocal() as db:
        rows = list(db.execute(select(AuditLog).where(AuditLog.action == "opencode.workspace.adopt")).scalars())
    assert len(rows) == 1
    meta = json.loads(rows[0].metadata_json) if isinstance(rows[0].metadata_json, str) else rows[0].metadata_json
    assert meta["branch"] == "ws/ws1" and meta["pr_url"].endswith("/pull/7")
    assert "a.txt" not in json.dumps(meta), "差分の中身・ファイル名は残さない"
    assert api.get("/api/v1/opencode/workspaces/nothing/changes").status_code == 422


def test_api_controldeck_adopt_needs_settings_manage(box, api, monkeypatch, external):  # noqa: F811
    from app.security import deps

    run_check(box.name)
    monkeypatch.setattr(deps, "user_permissions", lambda user: {"terminal.use"})
    r = api.post(f"/api/v1/opencode/workspaces/{box.name}/adopt", json={"confirm": True}, headers=CSRF_HEADERS)
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"]
    assert not external["push"]
    monkeypatch.setattr(deps, "user_permissions", lambda user: {"terminal.use", "settings.manage"})
    assert api.post(f"/api/v1/opencode/workspaces/{box.name}/adopt", json={"confirm": True},
                    headers=CSRF_HEADERS).status_code == 200


def test_api_force_adopt_over_a_failed_check_needs_settings_manage(box, api, monkeypatch, external):  # noqa: F811
    """目的: API の「それでも取り込む」（force）は管理者（settings.manage）だけで使えることを守る。
    根拠: 2026-11-27 利用者依頼の「それでも取り込む」。通常の取り込み（terminal.use）より強い操作なので
    権限を分け、監査ログに force と確認の合否を残す。"""
    import json as json_

    from app.database import SessionLocal
    from app.models import AuditLog
    from app.security import deps

    run_check(box.name, report=FAIL_REPORT, passed=False)
    base = f"/api/v1/opencode/workspaces/{box.name}"
    monkeypatch.setattr(deps, "user_permissions", lambda user: {"terminal.use", "settings.manage"})
    workspaces._update_meta(box.name, adopted=None)
    r = api.post(f"{base}/adopt", json={"confirm": True}, headers=CSRF_HEADERS)
    assert r.status_code == 409 and "不合格" in r.json()["detail"], "force 無しは従来どおり断る"
    monkeypatch.setattr(deps, "user_permissions", lambda user: {"terminal.use"})
    r = api.post(f"{base}/adopt", json={"confirm": True, "force": True}, headers=CSRF_HEADERS)
    assert r.status_code == 403 and "settings.manage" in r.json()["detail"], "force は管理者だけ"
    assert not external["push"], "断したときは外へ出さない"
    monkeypatch.setattr(deps, "user_permissions", lambda user: {"terminal.use", "settings.manage"})
    r = api.post(f"{base}/adopt", json={"confirm": True, "force": True}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json()["pr_url"].endswith("/pull/7")
    with SessionLocal() as db:
        rows = list(db.execute(select(AuditLog).where(
            AuditLog.action == "opencode.workspace.adopt")).scalars())
    meta = json_.loads(rows[-1].metadata_json)
    assert meta["force"] is True and meta["check_passed"] is False


def test_suggested_title_skips_autosaves_and_falls_back_to_the_conversation(repo, monkeypatch):  # noqa: F811
    """U18: PR の題に「作業途中の保存 #N」を使わない。名前の付いたコミットが無ければ、自動保存に記録された会話の題。
    根拠: 前は最後のコミットの件名を題にしていたので、ターンの終わりの自動保存が PR の題になっていた（2026-11-22 の通し）。"""
    from app.database import SessionLocal
    from app.models import Conversation

    with SessionLocal() as db:
        db.add(Conversation(id="convtitle1", title="ログイン画面の文言を直す"))
        db.commit()
    made = workspaces.create("admin", "controldeck", "ws2")
    box = sandbox.load(made["name"])
    (box.repo / "b.txt").write_text("x")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-q", "-m", "作業途中の保存 #1（会話 convtitle1 のターン）")
    workspaces.import_head(box)
    assert workspaces.suggest_title(sandbox.load(box.name)) == "ログイン画面の文言を直す"

    git(box.repo, "commit", "-q", "--allow-empty", "-m", "ボタンの\t色を  直す")
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "作業途中の保存 #2（会話 convtitle1 のターン）")
    workspaces.import_head(box)
    assert workspaces.suggest_title(sandbox.load(box.name)) == "ボタンの 色を 直す", "名前の付いたコミットを優先し 1 行に畳む"
    assert workspaces.changes(sandbox.load(box.name))["suggested_title"] == "ボタンの 色を 直す"


def test_suggested_title_without_conversation_uses_workspace_name(repo):  # noqa: F811
    made = workspaces.create("admin", "controldeck", "ws3")
    box = sandbox.load(made["name"])
    git(box.repo, "commit", "-q", "--allow-empty", "-m", "作業途中の保存 #1（起動時の立て直し）")
    workspaces.import_head(box)
    assert workspaces.suggest_title(sandbox.load(box.name)) == f"作業場 {box.name} からの変更"

def test_check_runs_the_trusted_gate_code_not_the_boxs_copy(box, tmp_path):
    """U21: 本体の作業場の関門は、箱のコピーの dev_check ではなく、ホストの main から取り出した版（読み取り専用）で動く。
    根拠: 箱の AI が dev_check を書き換えれば「合格」にできた（2026-11-22 の評価。L2 の警告だけが守りだった）。"""
    from tests.test_dev_workspaces import BOX_CHECK

    run_check(box.name)
    last = BOX_CHECK["last"]
    gate = tmp_path / "gate"
    assert last["readonly"] == [gate], "関門のコードは箱が書けない読み取り専用で見せる"
    assert last["env"] == {"PYTHONPATH": str(gate / "backend"), "CONTROL_DECK_DEV_CHECK_REPO": str(box.repo)}
    assert " -s -P -m app.maintenance.dev_check" in last["command"][2], "箱の backend と user site を import に入れない"


def test_trusted_gate_code_is_extracted_from_host_main(tmp_path, monkeypatch):
    """取り出すのはホストの本体の origin/main の backend/app だけ。同じ版は作り直さず、古い版は 3 つまで。"""
    source = tmp_path / "host"
    (source / "backend" / "app" / "maintenance").mkdir(parents=True)
    (source / "backend" / "app" / "maintenance" / "dev_check.py").write_text("TRUSTED = 1\n")
    (source / "frontend").mkdir()
    (source / "frontend" / "x.ts").write_text("x")
    git(source, "init", "-q", "-b", "main")
    git(source, "add", "-A")
    git(source, "commit", "-q", "-m", "init")
    git(source, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(workspaces, "controldeck_repo", lambda: source)
    monkeypatch.setattr(sandbox, "_data_dir", lambda: tmp_path / "data")
    (source / "backend" / "app" / "maintenance" / "dev_check.py").write_text("TAMPERED = 1\n")   # 作業ツリーの変更は使わない
    first = workspaces.trusted_gate_code()
    assert first.name == git(source, "rev-parse", "HEAD")
    assert (first / "backend/app/maintenance/dev_check.py").read_text() == "TRUSTED = 1\n"
    assert not (first / "frontend").exists()
    assert workspaces.trusted_gate_code() == first
    for i in range(4):
        git(source, "commit", "-q", "--allow-empty", "-m", f"c{i}")
        git(source, "update-ref", "refs/remotes/origin/main", "HEAD")
        workspaces.trusted_gate_code()
    assert len([d for d in (tmp_path / "data" / "gate-code").iterdir()]) == workspaces.GATE_CODE_KEEP


@pytest.mark.parametrize("way", ["setting", "filter", "hook", "transport"])
def test_the_source_project_cannot_run_a_program_on_the_host(repo, tmp_path, monkeypatch, external_factory, way):  # noqa: F811
    """目的: 作業場の元（CodeDEV のプロジェクト）の中の設定・フックが、作る時と取り込む時のホストの git で動かないこと。
    評価: 本物の git を動かし、目印のファイルができたら不合格。上書きできる物は止めて続け、できない物は理由を言って断る。
    根拠: 2027-01-02 の改修の段 S1 の点検。利用者のフォルダで git を動かす所は、ほかと同じ守り（security/git_guard.py）を通す。"""
    from app.integrations.opencode import provider

    root = tmp_path / "codedev"
    source = root / "proj"
    source.mkdir(parents=True)
    monkeypatch.setattr(provider, "codedev_root", lambda: root)
    git(source, "init", "-q", "-b", "main")
    (source / "a.txt").write_text("a\n")
    git(source, "add", "-A")
    git(source, "commit", "-q", "-m", "init")
    mark = tmp_path / "動いた"
    program = tmp_path / "program.sh"
    program.write_text(f"#!/bin/sh\n: > '{mark}'\ncat\n")
    program.chmod(0o755)
    if way == "setting":
        git(source, "config", "core.fsmonitor", str(program))
    elif way == "transport":          # 取り込みの行き先を書き替えて、自分の接続の道具を起こさせる。上書きできないので断る
        git(source, "config", f"url.ssh://x.invalid{workspaces.export_repo().parent}/.insteadOf", f"{workspaces.export_repo().parent}/")
        git(source, "config", "core.sshCommand", str(program))
    elif way == "filter":
        git(source, "config", "filter.x.clean", str(program))
        (source / ".gitattributes").write_text("* filter=x\n")
        (source / "a.txt").write_text("b\n")
    else:
        hook = source / ".git" / "hooks" / "reference-transaction"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(program.read_text())
        hook.chmod(0o755)
    box = sandbox.load(workspaces.create("admin", "codedev:proj", "cp1")["name"])
    external_factory(box)
    (box.repo / "b.txt").write_text("b\n")
    git(box.repo, "add", "-A")
    git(box.repo, "commit", "-q", "-m", "b")
    run_check(box.name)
    if way in ("filter", "transport"):
        with pytest.raises(sandbox.SandboxError, match="別のプログラム"):
            workspaces.adopt(box.name, "admin")
    else:
        assert workspaces.adopt(box.name, "admin")["kind"] == "branch"
        assert git(source, "-c", "core.fsmonitor=false", "log", "-1", "--format=%s", "ws/cp1") == "b"
    assert not mark.exists(), "元のフォルダの中の物が、ホストで動いた"
