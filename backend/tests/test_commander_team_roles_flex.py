"""Nexarch の役割を柔軟に変える道（司令塔の依頼の roles・リーダーの update_roles・司令塔の nexarch_team_roles）の試験。

目的: 利用者（2026-12-05）「チームの役割は柔軟に変えて下さい」。守りを弱めずに、仕事の中身に合わせて担い手を入れ替えられること。
- 司令塔の依頼の roles は名前で重ねる（書いていない役・他のチーム・既定は変わらない）。不正なら検査で断りチームを作らない。
- リーダーは、チームがいま使っている CLI・アカウントの中でだけ入れ替えられる。explore・review を書ける役にはできず、
  書く仕事が要るなら書ける役を新設する（新設の役は needs の仕事を受けられる）。変更は進み具合と監査に残る。
- 司令塔の道具 nexarch_team_roles は司令塔だけ（NEXARCH_TOOLS・監査の対象）。
根拠: 守り（読むだけは書けない）は task の tier が決める。CLI は呼ばない（模擬）。
"""
from __future__ import annotations

import pytest

from app.addons import agent_mcp
from app.commander import leader_mcp, team_leader, team_roles, teams
from app.commander.leader_mcp import ToolError

GLM = {"kind": "headless", "cli": "opencode", "account": "default", "model": "opencode-go/glm-5.3", "effort": ""}
LOCAL = {"kind": "headless", "cli": "opencode", "account": "default", "model": "", "effort": ""}
CODEX = {"kind": "headless", "cli": "codex", "account": "default", "model": "", "effort": ""}
CLAUDE = {"kind": "headless", "cli": "claude", "account": "default", "model": "", "effort": ""}


def _team():
    roles = [{"id": "rex", "name": "explore", "count": 2, "primary": GLM, "secondary": [], "last_index": 0},
             {"id": "rim", "name": "implement", "count": 3, "primary": GLM, "secondary": [LOCAL], "last_index": 0},
             {"id": "rrv", "name": "review", "count": 1, "primary": CODEX, "secondary": [], "last_index": 0}]
    return {"id": "t0123abcd", "roles": roles, "tasks": [], "members": [], "limits": {}, "timeline": []}


@pytest.fixture(autouse=True)
def _accounts(monkeypatch):
    from app.commander import accounts

    monkeypatch.setattr(accounts, "account_exists", lambda cli, account: True)


def test_set_primary_swaps_and_keeps_the_old_primary_as_secondary():
    team = _team()
    notes = team_roles.apply_role_changes(team, [{"op": "set_primary", "role": "implement", "endpoint": CODEX}], restrict_to_known=True)
    role = team_roles.find_role_by_name(team, "implement")
    assert role["primary"]["cli"] == "codex" and [e["model"] for e in role["secondary"]] == ["opencode-go/glm-5.3", ""]
    assert "プライマリ" in notes[0]


def test_leader_cannot_use_a_cli_account_the_team_does_not_use():
    team = _team()
    with pytest.raises(teams.TeamError, match="使っていない CLI"):
        team_roles.apply_role_changes(team, [{"op": "set_primary", "role": "implement", "endpoint": CLAUDE}], restrict_to_known=True)
    assert team_roles.find_role_by_name(team, "implement")["primary"]["cli"] == "opencode"      # 何も変わっていない
    team_roles.apply_role_changes(team, [{"op": "add_secondary", "role": "explore", "endpoint": CLAUDE}], restrict_to_known=False)  # 司令塔は可
    assert team_roles.find_role_by_name(team, "explore")["secondary"][0]["cli"] == "claude"


def test_readonly_roles_cannot_become_writable_but_a_writable_role_can_be_added():
    team = _team()
    with pytest.raises(teams.TeamError):
        team_roles.apply_role_changes(team, [{"op": "add_role", "role": "review", "primary": CODEX}], restrict_to_known=True)
    team_roles.apply_role_changes(team, [{"op": "add_role", "role": "artist", "primary": CODEX}], restrict_to_known=True)
    artist = team_roles.find_role_by_name(team, "artist")
    assert artist["writable"] is True and team_roles.is_writable_role(artist)
    assert not team_roles.is_writable_role(team_roles.find_role_by_name(team, "review"))
    # explore・review は writable を持たない（clean_roles を通しても書ける役にならない）
    team["roles"][0]["writable"] = True
    assert not team_roles.is_writable_role(team["roles"][0])


def test_added_writable_role_takes_capability_tasks():
    team = _team()
    team_roles.apply_role_changes(team, [{"op": "add_role", "role": "artist", "primary": CODEX}], restrict_to_known=True)
    assert team_roles.writable_role_with(team, ["image_generation"])["name"] == "artist"
    task = {"id": 1, "role": "rim", "status": "todo", "events": [], "needs": ["image_generation"]}
    mode, member = team_roles.pick_for_task(team, task)
    assert mode == "pick" and member["cli"] == "codex" and task["role"] == team_roles.find_role_by_name(team, "artist")["id"]


def test_change_limits_are_checked():
    team = _team()
    for bad in ([], "x", [{"op": "drop_role", "role": "implement"}], [{"op": "set_primary", "role": "nothing", "endpoint": CODEX}],
                [{"op": "add_secondary", "role": "implement", "endpoint": LOCAL}]):
        with pytest.raises(teams.TeamError):
            team_roles.apply_role_changes(team, bad, restrict_to_known=True)


def test_merge_overrides_touches_only_named_roles():
    current = _team()["roles"]
    merged = team_roles.merge_role_overrides(current, [{"name": "implement", "primary": CODEX}, {"name": "artist", "primary": CODEX}])
    cleaned = team_roles.clean_roles(merged)
    by = {r["name"]: r for r in cleaned}
    assert by["implement"]["primary"]["cli"] == "codex" and by["implement"]["secondary"][0]["model"] == ""     # secondary は元のまま
    assert by["explore"]["primary"]["model"] == "opencode-go/glm-5.3" and by["artist"].get("writable") is True
    assert current[1]["primary"]["cli"] == "opencode"                                                        # 元は変えない
    with pytest.raises(teams.TeamError):
        team_roles.merge_role_overrides(current, [{"name": "hard", "primary": CODEX}])     # この役は無い（段の名前は新設できない）
    with pytest.raises(teams.TeamError):
        team_roles.merge_role_overrides(current, [{"name": "implement", "model": "x"}])


def _store(monkeypatch, team):
    saved = []
    monkeypatch.setattr(teams, "_load", lambda: [team])
    monkeypatch.setattr(teams, "_save", lambda all_teams: saved.append(1))
    return saved


def test_leader_tool_records_progress_and_audit(monkeypatch):
    team = _team()
    saved = _store(monkeypatch, team)
    audited = []
    monkeypatch.setattr(leader_mcp, "_audit_roles", lambda tid, notes: audited.append((tid, notes)))
    out = leader_mcp.call_tool("t0123abcd", "update_roles", {"changes": [{"op": "set_primary", "role": "explore", "endpoint": LOCAL}]})
    assert out["changed"] and saved and audited and audited[0][0] == "t0123abcd"
    assert any(row["kind"] == "roles" and "チームリーダー" in row["text"] for row in team["timeline"])
    assert "roles" in team["overrides"]   # 既定の役割の変更で上書きしない印
    with pytest.raises(ToolError):
        leader_mcp.call_tool("t0123abcd", "update_roles", {"changes": [{"op": "set_primary", "role": "explore", "endpoint": CLAUDE}]})
    with pytest.raises(ToolError):
        leader_mcp.call_tool("t0123abcd", "update_roles", {"changes": [], "x": 1})
    assert "update_roles" in {t["name"] for t in leader_mcp.tool_defs()}


def test_orchestrator_roles_tool_and_request_roles(monkeypatch):
    claims = {"sub": agent_mcp.ORCHESTRATOR_SUBJECT, "actor_user_id": 1}
    perms = {"terminal.use"}
    team = _team()
    _store(monkeypatch, team)
    monkeypatch.setattr(agent_mcp, "_team_for", lambda tid, c: team)
    out = agent_mcp._run_nexarch(agent_mcp.NEXARCH_ROLES_TOOL, {"team_id": "t0123abcd",
                                 "changes": [{"op": "add_secondary", "role": "explore", "endpoint": CLAUDE}]}, claims, perms)
    assert out["changed"] and any(r["name"] == "explore" and "Claude Code" in r["chain"][-1] for r in out["roles"])   # 司令塔は新しい CLI も可
    assert agent_mcp.NEXARCH_ROLES_TOOL in agent_mcp.NEXARCH_ORCHESTRATOR_TOOLS and agent_mcp.NEXARCH_ROLES_TOOL in agent_mcp.NEXARCH_TOOLS and agent_mcp.NEXARCH_ROLES_TOOL in agent_mcp.NEXARCH_MUTATING_TOOLS
    names = {t["name"] for t in agent_mcp._nexarch_tools(None, perms, orchestrator=True)}
    assert agent_mcp.NEXARCH_ROLES_TOOL in names
    request = next(t for t in agent_mcp._nexarch_tools(None, perms, orchestrator=True) if t["name"] == agent_mcp.NEXARCH_REQUEST_TOOL)
    assert "roles" in request["inputSchema"]["properties"]
    # 会話の鍵（司令塔でない）にも道具が出る（2026-12-20 利用者「AI アシスタントで全ての制御を」）。ただし利用者の確認の 2 段が要る
    plain = {t["name"] for t in agent_mcp._nexarch_tools("p1", perms)}
    assert agent_mcp.NEXARCH_ROLES_TOOL in plain
    chat = {"sub": "opencode:chat-1", "project_id": "p1", "actor_user_id": 1}
    change = {"team_id": "t0123abcd", "changes": [{"op": "add_role", "role": "polish", "primary": CODEX}]}
    before = [dict(r) for r in team["roles"]]
    preview = agent_mcp._run_nexarch(agent_mcp.NEXARCH_ROLES_TOOL, change, chat, perms)
    assert preview["needs_confirmation"] and preview["changes"] and team["roles"] == before   # 確認なしでは何も変えない
    done = agent_mcp._run_nexarch(agent_mcp.NEXARCH_ROLES_TOOL, {**change, "confirmed_by_user": True}, chat, perms)
    assert done["changed"]
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:        # チームの担い手の鍵は触れない
        agent_mcp._run_nexarch(agent_mcp.NEXARCH_ROLES_TOOL, change, {"sub": "opencode:team-t0123abcd-1", "project_id": "p1"}, perms)
    assert exc.value.status_code == 404
    # 依頼の roles は create_and_start へ渡る
    got = {}
    monkeypatch.setattr(team_leader, "create_and_start", lambda goal, name="", work_path="", **kw: got.update(kw) or {"id": "t0123abcd", "name": "n"})
    agent_mcp._run_nexarch(agent_mcp.NEXARCH_REQUEST_TOOL, {"goal": "g", "workdir": "/w", "roles": [{"name": "implement", "primary": CODEX}]}, claims, perms)
    assert got["roles"] == [{"name": "implement", "primary": CODEX}]


def test_create_and_start_applies_roles_only_to_the_new_team(monkeypatch):
    created = {}
    monkeypatch.setattr(team_roles, "new_team_roles", lambda: _team()["roles"])
    monkeypatch.setattr(teams, "create_team", lambda title, **kw: {"id": "t0123abcd", "name": title})
    monkeypatch.setattr(teams, "set_roles", lambda tid, roles: created.update(roles=roles))
    monkeypatch.setattr(team_leader, "start", lambda tid, text, **kw: {"id": tid})
    team_leader.create_and_start("目的", "n", "", roles=[{"name": "implement", "primary": CODEX}])
    assert next(r for r in created["roles"] if r["name"] == "implement")["primary"]["cli"] == "codex"
    created.clear()
    with pytest.raises(teams.TeamError):
        team_leader.create_and_start("目的", "n", "", roles=[{"name": "implement", "primary": {"cli": "nope"}}])
    assert not created      # 不正ならチームを作らない
    team_leader.create_and_start("目的", "n", "")
    assert not created      # roles が無ければ何も変えない
