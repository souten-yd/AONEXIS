"""Project Lab から Nexarch の AI チームの成果物を見る（読むだけ）。

2026-11-28 利用者「チームの作業場所って設定したと思うんだけど、プロジェクトラボでその成果物とか見れないんでしょうか。
今後チームを使うことがあると思うので見れるようにしてほしい」。

プロジェクト（CodeDEV の中のフォルダ）が、あるチームの作業場所なら、そのチームの状態・仕事・チームのブランチの
変更ファイルと差分を返す。チームの成果は作業場所の中の別のブランチ（nexarch/<チーム>）にあるので、プロジェクトの
ファイルの一覧（元のブランチ）には出ない。

守り: git は読むだけ（diff・numstat）・shell なし（team_git.run）。差分を出すファイルは numstat の一覧にあるものだけ
（利用者の入力のパスをそのまま git に渡さない）。差分は大きさの上限つき。
"""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

DIFF_MAX = 256 * 1024
FILES_MAX = 300


def _team_of(path: Path, sees: Callable[[object], bool] | None = None) -> dict | None:
    """この場所で動くチーム。sees（security/deps.py の sight）を渡すと、見せてよい物だけ。"""
    from app.commander import teams

    real = os.path.realpath(path)
    for team in teams.list_teams():
        if sees is not None and not sees(team.get("owner_user_id")):
            continue
        workdir = str(team.get("workdir") or "")
        if workdir and os.path.realpath(workdir) == real:
            return team
    return None


def _numstat(workdir: str, base: str, branch: str) -> list[dict]:
    """変更ファイルの一覧。読めなければ team_git.Unreadable（空の一覧にしない）。"""
    from app.commander import team_git

    rows: list[dict] = []
    for path, added, removed in team_git.changed_lines(workdir, f"{base}...{branch}"):
        rows.append({"path": path, "added": added, "removed": removed})
    return rows[:FILES_MAX]


def _outputs_of(team_id: str) -> list[dict]:
    """チームの保管（担い手・リーダーの箱から写した絵など）。作業場所のブランチには入らないので、別に出す。"""
    from app.commander import teams

    return teams.list_outputs(str(team_id))


def team_summary(project_path: Path, sees: Callable[[object], bool]) -> dict | None:
    """このプロジェクトがチームの作業場所なら、チームの状態・仕事・変更ファイル。違えば None。"""
    team = _team_of(project_path, sees)
    if team is None:
        return None
    return summary_of(team)


def summary_of(team: dict) -> dict:
    """1 つのチームの状態・仕事・変更ファイル（会話の AI アシスタントの道具からも使う・2026-11-29）。"""
    git = team.get("git") or {}
    leader = team.get("leader_run") or {}
    result = team.get("result") or {}
    tasks = [{
        "id": task.get("id"), "title": str(task.get("title") or "")[:200], "status": task.get("status"),
        "tier": task.get("tier") or "", "model": task.get("model_label") or "", "branch": task.get("branch") or "",
    } for task in team.get("tasks", []) if task.get("status") != "dropped"]
    from app.commander import team_git

    files: list[dict] = []
    unread = ""
    if git.get("enabled") and git.get("base_branch") and git.get("team_branch"):
        try:
            files = _numstat(str(team["workdir"]), team_git.since(git), str(git["team_branch"]))
        except team_git.GitError as exc:
            unread = str(exc)[:300]
    return {
        "id": team["id"], "name": team.get("name") or "", "leader_status": leader.get("status") or "",
        "goal": str(leader.get("goal") or "")[:2000], "summary": str(result.get("summary") or "")[:4000],
        "landed": bool(result.get("landed")), "base_branch": git.get("base_branch") or "",
        "team_branch": git.get("team_branch") or "", "tasks": tasks, "files": files, "files_error": unread,
        "outputs": _outputs_of(team["id"]),
        "added": sum(f["added"] or 0 for f in files), "removed": sum(f["removed"] or 0 for f in files),
    }


def output_file(project_path: Path, rel: str, sees: Callable[[object], bool]) -> Path:
    """チームの保管（箱の成果物。絵など）の 1 ファイルの実体。保管の一覧にあるものだけ（利用者の入力の道をそのまま開かない）。"""
    from app.commander import teams

    team = _team_of(project_path, sees)
    if team is None:
        raise KeyError("チームの作業場所ではありません")
    if rel not in {row["path"] for row in teams.list_outputs(str(team["id"]), limit=10_000)}:
        raise KeyError("保管の一覧にありません")
    path = teams.outputs_dir(str(team["id"])) / rel
    if path.is_symlink() or not path.is_file():
        raise KeyError("保管の一覧にありません")
    return path


def team_file_diff(project_path: Path, file_path: str, sees: Callable[[object], bool]) -> dict:
    """チームのブランチの 1 ファイルの差分（元のブランチから）。ファイルは変更ファイルの一覧にあるものだけ。"""
    team = _team_of(project_path, sees)
    if team is None:
        raise KeyError("チームの作業場所ではありません")
    return file_diff_of(team, file_path)


def file_diff_of(team: dict, file_path: str) -> dict:
    """1 つのチームのブランチの 1 ファイルの差分。ファイルは変更ファイルの一覧にあるものだけ。"""
    from app.commander import team_git

    git = team.get("git") or {}
    base, branch = team_git.since(git), str(git.get("team_branch") or "")
    if not (git.get("enabled") and base and branch):
        raise KeyError("チームのブランチがありません")
    try:
        known = {row["path"] for row in _numstat(str(team["workdir"]), base, branch)}
        if file_path not in known:
            raise KeyError("変更ファイルの一覧にありません")
        body = team_git.read(str(team["workdir"]), "diff", f"{base}...{branch}", "--", file_path)
    except team_git.GitError as exc:
        raise KeyError(f"差分を読めませんでした: {exc}") from exc
    return {"path": file_path, "diff": body[:DIFF_MAX], "truncated": len(body) > DIFF_MAX}
