"""Nexarch を実際に使って見つけた不具合（2026-12-05 別リポジトリを作業場所にした 2 チーム）の再発防止。

目的:
- worktree の道がチームごとに分かれ、2 つ目のチームが 1 つ目の残りを踏まない（別のブランチを指す道は使わず作り直す・他のチームのものは消さない）。
  終わった（done）チームの worktree は片付くが結果のブランチは残る。blocked などは片付けない（続きがあり得る）。
- 担い手の箱の HOME にだけ作られた成果物（Codex の generated_images）は、箱を消す前にチームの保管へ写る（シンボリックリンクは写さない・上限つき）。
- Bearer だけの /addons/agent-mcp/ の呼び出しは CSRF で断られない。Cookie が付く呼び出し・他の口・Bearer 無しは従来どおり 403。
評価: 実際の git で 2 チームを続けて通し、保管への写しを実ファイルで確かめ、HTTP で CSRF の分岐を確かめる。
対象: file:backend/app/commander/team_git.py, file:backend/app/maintenance/cli_box.py, file:backend/app/main.py, route:agent-mcp
根拠: 2026-12-05 司令塔の実使用（チーム t30a112a8 の後に tb688d817 が invalid reference で blocked・成果物が箱の片付けで消えた・司令塔の鍵が CSRF で 403）。
隔離テストは env -u CONTROL_DECK_CONFIG で流す。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.commander import team_git
from app.maintenance import cli_box
from app.maintenance.cli_box import Run as RealRun   # conftest が cli_box.Run を偽物へ差し替える前の本物
from tests.conftest import CSRF_HEADERS


@pytest.fixture()
def repo(tmp_path):
    path = tmp_path / "work"
    path.mkdir()
    team_git.run(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a", encoding="utf-8")
    team_git.run(path, "add", "-A")
    team_git.run(path, "commit", "-q", "-m", "init")
    return path


def _branch_of(wt: str) -> str:
    return team_git.run(wt, "rev-parse", "--abbrev-ref", "HEAD")[1].strip()


def test_two_teams_use_separate_worktree_roads_and_release_keeps_branch(repo):
    one = team_git.ensure_repo(str(repo), "t30a112a8")
    team_git.create_item_worktree(str(repo), one, "t30a112a8", 5)
    two = team_git.ensure_repo(str(repo), "tb688d817")
    wt2, branch2 = team_git.create_item_worktree(str(repo), two, "tb688d817", 5)
    assert one["team_wt"] != two["team_wt"] and "/t30a112a8/" in one["team_wt"] and "/tb688d817/" in two["team_wt"]
    assert _branch_of(two["team_wt"]) == "nexarch/tb688d817" and _branch_of(wt2) == branch2 == "nexarch/tb688d817-5"
    # 1 つ目のチームが終わる: 自分の worktree だけ消え、ブランチは残り、2 つ目は無傷
    assert team_git.release(str(repo), "t30a112a8").removed == 2
    assert not Path(one["team_wt"]).exists() and Path(two["team_wt"]).is_dir() and Path(wt2).is_dir()
    branches = team_git.run(repo, "branch", "--list", "nexarch/*")[1]
    assert "nexarch/t30a112a8" in branches and "nexarch/t30a112a8-5" in branches
    # 終わったチームの続き（追加の依頼）はブランチから worktree を作り直せる
    again = team_git.ensure_repo(str(repo), "t30a112a8")
    assert Path(again["team_wt"]).is_dir() and _branch_of(again["team_wt"]) == "nexarch/t30a112a8"


def test_stale_road_pointing_at_another_branch_is_rebuilt_not_used(repo):
    # 以前の道（.nexarch-wt/team が別のチームのブランチ）が残っているだけでなく、同じ道が別のブランチを指している状態
    other = team_git.ensure_repo(str(repo), "told")
    road = team_git.team_root(repo, "tnew") / "team"
    road.parent.mkdir(parents=True)
    team_git.run(repo, "worktree", "add", "-b", "scratch", str(road), "HEAD")
    info = team_git.ensure_repo(str(repo), "tnew")
    assert Path(info["team_wt"]) == road and _branch_of(str(road)) == "nexarch/tnew"
    assert Path(other["team_wt"]).is_dir() and _branch_of(other["team_wt"]) == "nexarch/told"   # 他のチームは触らない


def test_running_team_on_legacy_road_keeps_its_worktree(repo):
    legacy = team_git.wt_root(repo) / "team"
    legacy.parent.mkdir(parents=True)
    team_git.run(repo, "worktree", "add", "-b", "nexarch/tlive", str(legacy), "HEAD")
    info = team_git.ensure_repo(str(repo), "tlive")
    assert Path(info["team_wt"]) == legacy   # 動いている旧い道のチームは壊さない
    team_git.release(str(repo), "tlive")
    assert not legacy.exists() and "nexarch/tlive" in team_git.run(repo, "branch", "--list", "nexarch/*")[1]


def test_cleanup_deletes_only_own_branches(repo):
    one = team_git.ensure_repo(str(repo), "t1")
    team_git.ensure_repo(str(repo), "t12")      # 前方一致の別のチーム
    team_git.cleanup(str(repo), "t1")
    branches = team_git.run(repo, "branch", "--list", "nexarch/*")[1]
    assert "nexarch/t12" in branches and "nexarch/t1\n" not in branches + "\n" and not Path(one["team_wt"]).exists()
    assert Path(team_git.team_root(repo, "t12") / "team").is_dir()


def test_box_outputs_are_copied_to_team_storage_before_the_box_is_erased(tmp_path):
    home = tmp_path / "box" / "home"
    images = home / ".codex" / "generated_images" / "sess"
    images.mkdir(parents=True)
    (images / "a.png").write_bytes(b"png")
    (home / ".codex" / "auth.json").write_text("secret", encoding="utf-8")        # ログインは保管へ写さない
    (images / "link.png").symlink_to(tmp_path / "box")
    keep = tmp_path / "keep" / "task1-x"
    fake = SimpleNamespace(keep_to=keep, home=home)
    assert RealRun.rescue_outputs(fake) == 1
    assert (keep / ".codex" / "generated_images" / "sess" / "a.png").read_bytes() == b"png"
    assert not (keep / ".codex" / "auth.json").exists() and not (keep / ".codex" / "generated_images" / "sess" / "link.png").exists()
    assert RealRun.rescue_outputs(SimpleNamespace(keep_to=None, home=home)) == 0


def test_box_output_copy_respects_file_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_box, "OUTPUT_KEEP_FILES", 2)
    folder = tmp_path / "h" / ".codex" / "generated_images"
    folder.mkdir(parents=True)
    for i in range(5):
        (folder / f"{i}.png").write_bytes(b"x")
    assert RealRun.rescue_outputs(SimpleNamespace(keep_to=tmp_path / "k", home=tmp_path / "h")) == 2


def test_team_outputs_dir_rejects_bad_ids():
    from app.commander import teams

    assert teams.outputs_dir("tb688d817").name == "tb688d817"
    with pytest.raises(teams.TeamError):
        teams.outputs_dir("../x")


# ---------------------------------------------------------------- CSRF

CALL = "/api/v1/addons/agent-mcp/call"


def _csrf(resp) -> bool:
    return resp.status_code == 403 and "CSRF" in resp.text


def test_agent_mcp_bearer_call_is_not_blocked_by_csrf(client):
    client.cookies.clear()   # session 共有の client に他の試験のログインの Cookie が残っていると、Cookie 付きとして従来どおり断られる
    resp = client.post(CALL, json={}, headers={"Authorization": "Bearer not-a-real-token"})
    assert not _csrf(resp)   # 鍵の検証（401 など）へ進む。CSRF では断られない


def test_csrf_still_applies_to_cookie_and_other_routes(client):
    client.cookies.clear()
    assert _csrf(client.post(CALL, json={}))                                                              # Bearer 無し
    assert _csrf(client.post(CALL, json={}, headers={"Authorization": "Bearer x", "Cookie": "session=abc"}))  # Cookie 付き
    assert _csrf(client.post(CALL, json={}, headers={"Authorization": "Basic x"}))
    assert _csrf(client.post("/api/v1/addons/other/call", json={}, headers={"Authorization": "Bearer x"}))  # 他の口へは広げない
    assert _csrf(client.post("/api/v1/companion/pairing-codes", json={}, headers={"Authorization": "Bearer x"}))
    assert not _csrf(client.post(CALL, json={}, headers={**CSRF_HEADERS, "Authorization": "Bearer x"}))


def test_done_releases_worktrees_but_blocked_keeps_them(repo, monkeypatch):
    from app.commander import leader_mcp, team_leader

    info = team_git.ensure_repo(str(repo), "tdone")
    team = {"id": "tdone", "workdir": str(repo), "git": info}
    monkeypatch.setattr(leader_mcp, "_read", lambda team_id: team)
    # blocked の間は片付けない（_set_status は status == "done" のときだけ release する）
    assert Path(info["team_wt"]).is_dir()
    team_leader.release_worktrees("tdone")        # done の経路
    assert not Path(info["team_wt"]).exists() and "nexarch/tdone" in team_git.run(repo, "branch", "--list", "nexarch/*")[1]


def test_set_status_releases_only_on_done(monkeypatch):
    from app.commander import leader_mcp, team_leader

    calls = []
    monkeypatch.setattr(team_leader, "release_worktrees", lambda team_id: calls.append(team_id))
    monkeypatch.setattr(leader_mcp, "_mutate", lambda team_id, fn: fn({"name": "t", "leader_run": {}}))
    for status in ("blocked", "failed", "stopped", "done"):
        team_leader._set_status("tx", status)
    assert calls == ["tx"]
