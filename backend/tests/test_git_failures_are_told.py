"""git を動かせなかったことを、呼び手が「変更なし」「範囲の外なし」「見つからない」と言い換えない。

目的: 取得済みアプリ・Project Lab・担当範囲の監査・チームの画面と記録で、読めなかった理由が利用者へ届く。
根拠: 2026-12-23 の再評価。チームの git と同じ「失敗を空と読む」形が、git を呼ぶほかの場所にもあった。
対象: file:backend/app/gitrepos/service.py, file:backend/app/board/scope_guard.py, file:backend/app/project_lab/team_view.py,
      file:backend/app/commander/team_leader.py, file:backend/app/commander/teams.py, file:backend/app/commander/leader_mcp.py
評価: 本物の git を 5 通りで止め（test_team_git_keeps_work と同じ道具）、戻り値と記録に理由が出る。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.board import scope_guard
from app.commander import leader_mcp, team_git, team_leader, teams
from app.gitrepos import service as gitsvc
from app.project_lab import team_view
from tests.test_team_git_keeps_work import TEAM, broken, git, team  # noqa: F401 - fixture


def _record(monkeypatch, work, **fields) -> dict:
    """チームの記録（板）を 1 つの辞書で置き換える。"""
    record = {"id": TEAM, "name": "t", "workdir": str(work.path), "git": dict(work.info, enabled=True, checked=True), "tasks": [], "timeline": [], **fields}
    monkeypatch.setattr(leader_mcp, "_read", lambda _id: record)
    monkeypatch.setattr(leader_mcp, "_mutate", lambda _id, change: change(record))
    return record


def test_saved_apps_tell_why_they_cannot_be_read(broken, monkeypatch):
    monkeypatch.setattr(gitsvc, "repos_dir", lambda: broken.path.parent)
    path = str(broken.path)
    state = gitsvc.status(path)
    assert state["ok"] is False and state["error"].strip() and "dirty" not in state
    for act in (lambda: gitsvc.log(path), lambda: gitsvc.save(path, "x"), lambda: gitsvc.revert(path, "a" * 40), lambda: gitsvc.update(path)):
        with pytest.raises(gitsvc.GitError) as stopped:
            act()
        assert "見つかりません" not in str(stopped.value) and "変更はありません" not in str(stopped.value)


def test_saving_an_app_tells_when_files_could_not_be_added(team, monkeypatch):
    monkeypatch.setattr(gitsvc, "repos_dir", lambda: team.path.parent)
    (team.path / "b.txt").write_text("b")
    (team.path / ".git" / "index.lock").write_text("")
    with pytest.raises(gitsvc.GitError, match="index.lock"):
        gitsvc.save(str(team.path), "x")


def test_an_empty_repository_is_still_readable(tmp_path, monkeypatch):
    monkeypatch.setattr(gitsvc, "repos_dir", lambda: tmp_path)
    (tmp_path / "app").mkdir()
    git(tmp_path / "app", "init", "-q", "-b", "main")
    state = gitsvc.status(str(tmp_path / "app"))
    assert state["ok"] and state["branch"] == "main" and state["commit"] == "" and state["dirty"] is False
    assert gitsvc.log(str(tmp_path / "app")) == []


def test_the_scope_audit_reports_what_it_could_not_check(broken):
    outside = scope_guard.audit(Path(broken.one), ["docs/"])
    assert len(outside) == 1 and "確かめられません" in outside[0]


def test_the_scope_audit_of_a_plain_folder_and_a_healthy_repository(team, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert scope_guard.audit(plain, ["docs/"]) == []
    assert scope_guard.audit(Path(team.one), ["a.txt"]) == ["new.txt"]


def test_the_branch_of_a_claimed_task_is_known_even_when_git_is_stopped(broken):
    """枝の名前で担当範囲を引くので、読めないと監査ごと飛ばされる。"""
    assert scope_guard.branch_of(Path(broken.one)) == broken.branch1


def test_the_team_screen_tells_that_changes_could_not_be_read(broken):
    record = {"id": TEAM, "workdir": str(broken.path), "git": dict(broken.info, enabled=True), "tasks": []}
    seen = team_view.summary_of(record)
    assert seen["files"] == [] and seen["files_error"].strip()
    with pytest.raises(KeyError) as stopped:
        team_view.file_diff_of(record, "done.txt")
    assert "一覧にありません" not in str(stopped.value)


def test_a_healthy_team_screen_has_no_error(team):
    team_git.merge_into_team(team.info, team.branch2, "m")
    record = {"id": TEAM, "workdir": str(team.path), "git": dict(team.info, enabled=True), "tasks": []}
    seen = team_view.summary_of(record)
    assert [f["path"] for f in seen["files"]] == ["done.txt"] and seen["files_error"] == ""


def test_a_finished_team_says_what_was_left_behind(broken, monkeypatch):
    record = _record(monkeypatch, broken, result={"summary": "ok"})
    team_leader.release_worktrees(TEAM)
    broken.intact()
    assert record["result"]["kept"] and any("片付け" in row["text"] for row in record["timeline"])


def test_deleting_a_team_returns_what_was_left_behind(broken, monkeypatch):
    record = {"id": TEAM, "name": "t", "workdir": str(broken.path), "git": dict(broken.info, enabled=True), "members": [], "tasks": []}
    monkeypatch.setattr(teams, "_load", lambda: [record])
    monkeypatch.setattr(teams, "_save", lambda _all: None)
    assert teams.delete_team(TEAM)["kept"]
    broken.intact()


@pytest.mark.parametrize("was_git", [True, False])
def test_the_result_says_that_changes_could_not_be_read(broken, monkeypatch, was_git):
    """読めなかった変更を「なし」にせず、直した後に取り込めるよう「取り込む」も残す。"""
    record = _record(monkeypatch, broken, leader_run={"finish": {"summary": "s", "outcome": "done"}}, notify=False)
    record["git"]["origin_was_git"] = was_git
    team_leader._finalize(TEAM)  # noqa: SLF001
    result = record["result"]
    assert result["changes"] is None and result["changes_error"].strip() and result["landed"] is False
    assert result["can_land"] is was_git


def test_the_leader_is_told_the_reason(broken, monkeypatch):
    task = {"id": 1, "title": "one", "status": "review", "tier": "implement", "leader_managed": True, "branch": broken.branch1, "cwd": broken.one, "runs": []}
    record = _record(monkeypatch, broken, tasks=[task])
    row = leader_mcp._result(record, task, record["git"])  # noqa: SLF001
    for act in (lambda: leader_mcp._redo(TEAM, 1, "again"),  # noqa: SLF001
                lambda: leader_mcp.call_tool(TEAM, "read_result", {"run_id": "1", "what": "files"}),
                lambda: leader_mcp.call_tool(TEAM, "read_result", {"run_id": "1", "what": "diff"})):
        with pytest.raises(leader_mcp.ToolError) as stopped:
            act()
        assert str(stopped.value).strip() and stopped.value.status == 409
    assert row["changes_error"]
    assert task["status"] == "review"
