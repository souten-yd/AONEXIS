"""チームの git: 状態を確かに読めないときは、担い手の成果を消さない・「変更なし」や「競合」と言い換えない。

目的: 途中で git を動かせなくなっても、未コミットのファイルと取り込んでいないコミットが残り、理由が利用者に届く。
根拠: 2026-12-23 の再評価。担い手が共有の .git/config に変換フィルタを足すと、git を動かさない断りが「git の普通の失敗」に読まれ、
片付け（release）が一覧を空とみなしてチームの置き場ごと消した。作り直しも「別のブランチを指している」と読み違えて消した。
対象: file:backend/app/commander/team_git.py, file:backend/app/commander/team_leader.py, file:backend/app/commander/teams.py
評価: 本物の git を、設定の断り・読み取りの時間切れ・git の故障・git が無い・.git の破損の 5 通りで止め、どの操作の後もファイルが残る。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app.commander import team_git
from app.security import git_guard

TEAM = "t1"


def git(cwd: Path | str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class Team:
    """チームの作業場所: 仕事 1 は未コミットの成果、仕事 2 はコミット済みで未統合の成果を持つ。"""

    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir()
        git(path, "init", "-q", "-b", "main")
        (path / "a.txt").write_text("a\n")
        git(path, "add", ".")
        git(path, "commit", "-qm", "first")
        self.info = team_git.ensure_repo(str(path), TEAM)
        self.one, self.branch1 = map(str, team_git.create_item_worktree(str(path), self.info, TEAM, 1))
        self.two, self.branch2 = map(str, team_git.create_item_worktree(str(path), self.info, TEAM, 2))
        (Path(self.one) / "a.txt").write_text("changed\n")
        (Path(self.one) / "new.txt").write_text("result 1\n")
        (Path(self.two) / "done.txt").write_text("result 2\n")
        git(self.two, "add", ".")
        git(self.two, "commit", "-qm", "work 2")

    def intact(self) -> None:
        assert (Path(self.one) / "new.txt").read_text() == "result 1\n" and (Path(self.one) / "a.txt").read_text() == "changed\n"
        assert (Path(self.two) / "done.txt").read_text() == "result 2\n"
        assert Path(self.info["team_wt"]).is_dir()


@pytest.fixture()
def team(tmp_path, monkeypatch) -> Team:
    for key, value in {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(key, value)
    return Team(tmp_path / "work")


def _fake_git(team: Team, monkeypatch, body: str) -> None:
    folder = team.path.parent / "bin"
    folder.mkdir()
    real = subprocess.run(["/bin/sh", "-c", "command -v git"], capture_output=True, text=True, check=True).stdout.strip()
    (folder / "git").write_text(f"#!/bin/sh\n{body.format(real=real)}\n")
    (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{folder}:{os.environ['PATH']}")


def _filter(team: Team, monkeypatch) -> None:
    git(team.one, "config", "filter.x.clean", "cat")            # worktree の中からでも、共有の .git/config に書かれる


def _slow(team: Team, monkeypatch) -> None:
    monkeypatch.setattr(git_guard, "TIMEOUT", 1)
    git_guard._PARSED.clear()
    _fake_git(team, monkeypatch, 'case "$*" in *"--list -z"*) exec sleep 20;; esac\nexec {real} "$@"')


def _failing(team: Team, monkeypatch) -> None:
    _fake_git(team, monkeypatch, "echo 'dyld: broken' >&2\nexit 1")


def _missing(team: Team, monkeypatch) -> None:
    empty = team.path.parent / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


def _damaged(team: Team, monkeypatch) -> None:
    (team.path / ".git" / "HEAD").write_text("")
    (team.path / ".git" / "config").write_text("[broken\n")


BREAKS = {"filter": _filter, "timeout": _slow, "failing git": _failing, "no git": _missing, "damaged .git": _damaged}


@pytest.fixture(params=BREAKS)
def broken(request, team, monkeypatch) -> Team:
    BREAKS[request.param](team, monkeypatch)
    return team


@pytest.mark.parametrize("act", ["release", "cleanup"])
def test_clearing_up_keeps_everything_when_git_cannot_be_read(broken, act):
    result = getattr(team_git, act)(str(broken.path), TEAM)
    broken.intact()
    assert result.removed == 0 and result.kept and all(result.kept), "残した理由が無い"


def test_remaking_a_worktree_keeps_everything_when_git_cannot_be_read(broken):
    for act in (lambda: team_git.create_item_worktree(str(broken.path), broken.info, TEAM, 1), lambda: team_git.ensure_repo(str(broken.path), TEAM)):
        with pytest.raises(team_git.Unreadable) as stopped:
            act()
        assert str(stopped.value).strip()
        broken.intact()


def test_unreadable_is_never_reported_as_no_change_or_a_conflict(broken):
    """「変更なし」「競合」「main にありません」と言い換えず、理由をそのまま出す。"""
    info = broken.info
    for act in (lambda: team_git.commit_all(broken.one, "x"), lambda: team_git.numstat(info, broken.branch2), lambda: team_git.team_numstat(info),
                lambda: team_git.diff(info, broken.branch2), lambda: team_git.merge_into_team(info, broken.branch2, "x"),
                lambda: team_git.start_conflict_merge(broken.one, info["team_branch"]), lambda: team_git.fast_forward_base(str(broken.path), info)):
        with pytest.raises(team_git.Unreadable):
            act()
    landed = team_git.land(str(broken.path), info)
    assert landed["ok"] is False
    assert not [word for word in ("競合", "元のブランチ（", "未コミット") if word in landed["message"]], landed
    assert team_git.changes_summary(broken.one) in ("",) or "読めませんでした" in team_git.changes_summary(broken.one)
    broken.intact()


def test_the_reason_names_the_setting(team, monkeypatch):
    _filter(team, monkeypatch)
    with pytest.raises(team_git.Unreadable, match="filter.x.clean"):
        team_git.commit_all(team.one, "x")
    assert "filter.x.clean" in team_git.land(str(team.path), team.info)["message"]
    assert "filter.x.clean" in team_git.release(str(team.path), TEAM).kept[0]
    assert "filter.x.clean" in team_git.changes_summary(team.one)


def test_a_healthy_release_clears_only_what_is_safe(team):
    """未コミットの仕事 1 は残し、コミット済みの仕事 2 とチームの作業場所は片付ける（ブランチに残るので失われない）。"""
    result = team_git.release(str(team.path), TEAM)
    assert (Path(team.one) / "new.txt").read_text() == "result 1\n"
    assert not Path(team.two).exists() and not Path(team.info["team_wt"]).exists()
    assert result.removed == 2 and len(result.kept) == 1 and team.one in result.kept[0]
    assert git(team.path, "show", f"{team.branch2}:done.txt") == "result 2\n"
    git(team.one, "add", ".")
    git(team.one, "commit", "-qm", "work 1")
    again = team_git.release(str(team.path), TEAM)
    assert again.removed == 1 and not again.kept and not team_git.team_root(team.path, TEAM).exists()


def test_cleanup_keeps_branches_nobody_has_taken(team):
    """チームを消しても、どこにも取り込んでいないコミットのブランチは残す。取り込み済みの物は消す。"""
    team_git.merge_into_team(team.info, team.branch2, "merge")
    team_git.commit_all(team.one, "work 1")
    result = team_git.cleanup(str(team.path), TEAM)
    left = git(team.path, "for-each-ref", "--format=%(refname:short)", "refs/heads/nexarch").split()
    assert left == [team.info["team_branch"], team.branch1] and len(result.kept) == 2
    assert git(team.path, "show", f"{team.info['team_branch']}:done.txt") == "result 2\n"
    git(team.path, "merge", "-q", team.info["team_branch"], "-m", "land")
    git(team.path, "merge", "-q", team.branch1, "-m", "land")
    assert not team_git.cleanup(str(team.path), TEAM).kept
    assert git(team.path, "for-each-ref", "refs/heads/nexarch") == "" and not team_git.wt_root(team.path).exists()


def _untracked_hidden(team: Team) -> None:
    git(team.two, "config", "status.showUntrackedFiles", "no")
    (Path(team.two) / "more.txt").write_text("x")


def _change_hidden(team: Team) -> None:
    git(team.two, "update-index", "--assume-unchanged", "a.txt")
    (Path(team.two) / "a.txt").write_text("hidden\n")


def _detached(team: Team) -> None:
    git(team.two, "checkout", "-q", "--detach")
    git(team.two, "commit", "-q", "--allow-empty", "-m", "only here")


def _other_branch(team: Team) -> None:
    git(team.two, "checkout", "-q", "-b", "mine")
    (Path(team.two) / "more.txt").write_text("x")


def _unregistered(team: Team) -> None:
    """git の側の控えだけが消えた作業フォルダ（git worktree prune の後など）。"""
    import shutil

    shutil.rmtree(team.path / ".git" / "worktrees" / Path(team.two).name)


def _paused(team: Team) -> None:
    (Path(team.info["team_wt"]) / "done.txt").write_text("other\n")
    team_git.commit_all(team.info["team_wt"], "other")
    assert team_git.start_conflict_merge(team.two, team.info["team_branch"]) == ["done.txt"]


@pytest.mark.parametrize("change", [_untracked_hidden, _change_hidden, _detached, _other_branch, _unregistered, _paused])
def test_work_that_looks_clean_or_foreign_is_still_kept(team, change):
    change(team)
    result = team_git.release(str(team.path), TEAM)
    assert (Path(team.two) / "done.txt").exists() and any(team.two in reason for reason in result.kept), result
    try:
        team_git.create_item_worktree(str(team.path), team.info, TEAM, 2)
    except team_git.GitError:
        pass
    assert (Path(team.two) / "done.txt").exists()


def test_a_clean_leftover_of_another_branch_is_still_remade(team):
    """2026-12-05 の直し（前のチームの残りを踏まない）は残る: 中身が全部コミット済みなら、作り直して使う。"""
    git(team.two, "checkout", "-q", "-b", "elsewhere")
    wt, branch = team_git.create_item_worktree(str(team.path), team.info, TEAM, 2)
    assert wt == team.two and git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip() == branch
    assert git(team.path, "show", "elsewhere:done.txt") == "result 2\n"


def test_a_commit_that_fails_is_not_no_change(team, monkeypatch):
    """git は動くがコミットだけ失敗する（鍵のファイルが残っているなど）ときも、変更が無かったことにしない。"""
    assert team_git.commit_all(team.two, "x") is False
    lock = Path(git(team.one, "rev-parse", "--path-format=absolute", "--git-path", "index.lock").strip())
    lock.write_text("")
    with pytest.raises(team_git.GitError, match="index.lock"):
        team_git.commit_all(team.one, "x")
    with pytest.raises(team_git.GitError, match="index.lock|stash failed"):      # git 2.43（Ubuntu 24.04）は後ろの文だけを出す
        team_git.start_conflict_merge(team.one, team.branch2)


def test_landing_keeps_the_users_dependency_folders(tmp_path, monkeypatch):
    """担い手へ渡した node_modules・.venv のリンクがコミットされると、取り込みのとき git が利用者の本物のフォルダを消してリンクに替える。

    .gitignore の「node_modules/」（末尾の /）はリンクに当たらない。
    """
    from app.commander import team_inputs

    monkeypatch.setenv("HOME", str(tmp_path))
    work = tmp_path / "work"
    (work / "frontend" / "node_modules").mkdir(parents=True)
    (work / ".venv").mkdir()
    (work / "frontend" / "node_modules" / "lib.js").write_text("real\n")
    (work / ".venv" / "pyvenv.cfg").write_text("real\n")
    (work / ".gitignore").write_text("node_modules/\n.venv/\n")
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "t")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "t@example.com")
    git(work, "init", "-q", "-b", "main")
    git(work, "add", ".")
    git(work, "commit", "-qm", "first")
    info = team_git.ensure_repo(str(work), TEAM)
    wt, branch = team_git.create_item_worktree(str(work), info, TEAM, 1)
    team_inputs.share_worktree(str(work), str(wt))
    (Path(wt) / "result.txt").write_text("done\n")
    assert team_git.commit_all(wt, "work") is True
    assert team_git.merge_into_team(info, branch, "取り込み")["merged"] is True
    assert team_git.land(str(work), info)["ok"] is True
    assert (work / "result.txt").read_text() == "done\n"
    assert (work / "frontend" / "node_modules" / "lib.js").read_text() == "real\n" and not (work / "frontend" / "node_modules").is_symlink()
    assert (work / ".venv" / "pyvenv.cfg").read_text() == "real\n" and not (work / ".venv").is_symlink()


# ---------------------------------------------------------------- サブモジュールのあるリポジトリ・消した物の知らせ

@pytest.fixture()
def with_module(tmp_path, team) -> Path:
    """仕事 2 の作業フォルダに、サブモジュール lib を取り出した状態。返すのは lib の場所。"""
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q", "-b", "main")
    (source / "lib.txt").write_text("lib\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "lib")
    git(team.two, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(source), "lib")
    git(team.two, "commit", "-qm", "lib")
    return Path(team.two) / "lib"


def test_a_finished_folder_with_submodules_is_cleared(team, with_module):
    """控えの中にサブモジュールがあるだけの作業フォルダも、取り出してある作業フォルダも、失う物が無ければ片付ける。"""
    team_git.merge_into_team(team.info, team.branch2, "merge")
    team_git.commit_all(team.one, "work 1")
    result = team_git.release(str(team.path), TEAM)
    assert not result.kept and result.removed == 3 and not team_git.wt_root(team.path).exists()
    git(team.path, "merge", "-q", team.info["team_branch"], "-m", "land")
    git(team.path, "merge", "-q", team.branch1, "-m", "land")
    assert not team_git.cleanup(str(team.path), TEAM).kept and git(team.path, "for-each-ref", "refs/heads/nexarch") == ""


def _module_edit(lib: Path) -> None:
    (lib / "lib.txt").write_text("edited\n")


def _module_new_file(lib: Path) -> None:
    git(lib, "config", "status.showUntrackedFiles", "no")
    (lib / "new.txt").write_text("x")


def _module_hidden(lib: Path) -> None:
    git(lib, "update-index", "--assume-unchanged", "lib.txt")
    (lib / "lib.txt").write_text("hidden\n")


def _module_commit(lib: Path) -> None:
    """送っていないコミットを、親にも記録した（親の status には何も出ない）。"""
    git(lib, "commit", "-q", "--allow-empty", "-m", "only here")
    git(lib.parent, "commit", "-qam", "point")


def _module_other_branch(lib: Path) -> None:
    git(lib, "checkout", "-q", "-b", "side")
    git(lib, "commit", "-q", "--allow-empty", "-m", "only here")
    git(lib, "checkout", "-q", "main")


def _module_stash(lib: Path) -> None:
    (lib / "lib.txt").write_text("stashed\n")
    git(lib, "stash", "-q")


def _module_put_away(lib: Path) -> None:
    """取り出した物を片付けた後も、控えの中にだけ残るコミット。"""
    git(lib, "commit", "-q", "--allow-empty", "-m", "only here")
    git(lib.parent, "commit", "-qam", "point")
    git(lib.parent, "submodule", "deinit", "-q", "-f", "lib")


def _module_filter(lib: Path) -> None:
    git(lib, "config", "filter.x.clean", "cat")


def _module_not_empty(lib: Path) -> None:
    git(lib.parent, "submodule", "deinit", "-q", "-f", "lib")
    lib.mkdir(exist_ok=True)
    (lib / "left.txt").write_text("x")


@pytest.mark.parametrize("change", [_module_edit, _module_new_file, _module_hidden, _module_commit, _module_other_branch, _module_stash, _module_put_away,
                                    _module_filter, _module_not_empty])
def test_work_inside_a_submodule_is_kept(team, with_module, change):
    change(with_module)
    result = team_git.release(str(team.path), TEAM)
    assert Path(team.two).is_dir() and any(team.two in reason for reason in result.kept), result


def test_ignored_results_that_were_removed_are_counted(team):
    """.gitignore に当たる物は、コミットにも「変更」にも出ない。消したときは、数と例を知らせる。生成物・依存・写した物は数えない。"""
    two = Path(team.two)
    (team.path / ".env").write_text("same\n")
    for name, text in {"out/a.bin": "a", "out/deep/b.bin": "b", "report.log": "c", ".env": "same\n", "lib/__pycache__/x.pyc": "x", "node_modules/m/i.js": "x",
                       ".coverage": "x", "htmlcov/i.html": "x", ".gitignore": "out/\n*.log\n.env\nnode_modules/\n"}.items():
        (two / name).parent.mkdir(parents=True, exist_ok=True)
        (two / name).write_text(text)
    assert team_git.commit_all(two, "work") is True
    assert not git(two, "ls-files", ".coverage", "htmlcov")          # 混ざった生成物はコミットしない
    result = team_git.release(str(team.path), TEAM)
    assert not two.exists() and len(result.notes) == 1 and "3 件" in result.notes[0] and "out/a.bin" in result.notes[0], result


@pytest.mark.parametrize("ignored", [False, True])
@pytest.mark.parametrize("place", ["coverage", "Coverage", "frontend/coverage", "backend/coverage"])
def test_a_folder_named_coverage_is_an_ordinary_folder(team, place, ignored):
    """coverage/ は成果の置き場の名前にも使われる。普通のフォルダとしてコミットし、.gitignore にあれば、ほかの無視された物と同じに扱う。"""
    two = Path(team.two)
    (two / place).mkdir(parents=True)
    (two / place / "tool.py").write_text("x")
    (two / "result.txt").write_text("x")
    if ignored:
        (two / ".gitignore").write_text(f"{place}/\n")
    assert team_git.commit_all(two, "work") is True and git(two, "ls-files", "result.txt")
    assert bool(git(two, "ls-files", place)) is not ignored
    result = team_git.release(str(team.path), TEAM)
    assert not two.exists() and [place in note for note in result.notes] == [True] * ignored, result


def test_a_finished_team_leaves_no_empty_folder(team):
    team_git.commit_all(team.one, "work 1")
    assert not team_git.release(str(team.path), TEAM).kept and not team_git.wt_root(team.path).exists()


def _module_broken(lib: Path) -> None:
    """控えの設定のファイルだけが無い。"""
    git(lib.parent, "submodule", "deinit", "-q", "-f", "lib")
    stored = next((lib.parents[3] / ".git").glob("worktrees/*/modules/lib"))
    (stored / "config").unlink()


def test_a_broken_store_of_a_submodule_is_kept(team, with_module):
    _module_broken(with_module)
    result = team_git.release(str(team.path), TEAM)
    assert Path(team.two).is_dir() and any(team.two in reason for reason in result.kept), result


@pytest.mark.parametrize("place", ["coverage", "Coverage", "frontend/coverage"])
def test_results_beside_managed_files_in_coverage_are_committed(tmp_path, monkeypatch, team, place):
    """coverage/ に管理中のファイルがあるリポジトリでは、そこは成果の置き場。"""
    folder = team.path / place
    folder.mkdir(parents=True)
    (folder / "old.py").write_text("old\n")
    git(team.path, "add", ".")
    git(team.path, "commit", "-qm", "old")
    info = team_git.ensure_repo(str(team.path), "t2")
    wt, _branch = team_git.create_item_worktree(str(team.path), info, "t2", 1)
    git(wt, "merge", "-q", "main")
    (Path(wt) / place / "new.py").write_text("result\n")
    assert team_git.commit_all(wt, "work") is True and git(wt, "ls-files", f"{place}/new.py")
    (folder / "mine.py").write_text("x")
    assert f"{place}/mine.py" in git(team.path, "status", "--porcelain", "--untracked-files=all")


def test_the_users_own_status_is_not_hidden(tmp_path, team):
    """除外（info/exclude）は利用者の git status にも効く。coverage/ の下の利用者のファイルを、チームが動いている間も終わった後も隠さない。"""
    exclude = team.path / ".git" / "info" / "exclude"
    exclude.write_bytes(b"mine\r\n/other/\n\xff")
    team_git.ensure_repo(str(team.path), TEAM)
    assert exclude.read_bytes().startswith(b"mine\r\n/other/\n\xff\n.nexarch-wt/\n") and b"coverage/" not in exclude.read_bytes()
    before = exclude.read_bytes()
    team_git.ensure_repo(str(team.path), TEAM)
    assert exclude.read_bytes() == before
    for place in ("coverage", "frontend/coverage"):
        (team.path / place).mkdir(parents=True)
        (team.path / place / "mine.py").write_text("x")
    assert git(team.path, "status", "--porcelain", "--untracked-files=all").splitlines() == ["?? coverage/mine.py", "?? frontend/coverage/mine.py"]


@pytest.mark.parametrize("name", ["a\rb.txt", "a\tb.txt", 'a"b.txt', "a\u2028S b.txt"])
def test_a_hidden_change_is_seen_whatever_the_name_is(team, name):
    odd = Path(team.two) / name
    odd.write_text("one\n")
    git(team.two, "add", ".")
    git(team.two, "commit", "-qm", "odd")
    git(team.two, "update-index", "--skip-worktree", name)
    odd.write_text("hidden\n")
    result = team_git.release(str(team.path), TEAM)
    assert odd.read_text() == "hidden\n" and result.kept


def test_a_name_that_is_not_text_does_not_break_the_answers(team):
    """文字として読めない名前や出力があっても、画面と保存へ渡せる文になる。"""
    import json

    shown = git_guard.shown(b"a\xffb".decode("utf-8", "surrogateescape"))
    json.dumps(shown, ensure_ascii=False).encode("utf-8")
    str(team_git.GitError(b"\xff".decode("utf-8", "surrogateescape"))).encode("utf-8")
