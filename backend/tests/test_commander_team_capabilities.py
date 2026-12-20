"""Nexarch の能力（capability）による担い手の選び方の試験。

目的: 2026-12-05 実使用の不具合（画像生成を、読むだけの review の Codex に振って成果物を保存できず blocked／implement が全部 OpenCode で
Codex に任せられず blocked）を仕組みで防ぐ。
- needs の無い仕事は従来どおり（GLM → 無料 → ローカルの順）。能力専用の Codex（only_if_needed）は使わない・引き継ぎ先にもしない。
- needs: image_generation の仕事は Codex の担い手へ行く。読むだけの段に置かれても書ける役へ移す。
- 書ける役のどこにも満たす担い手がいなければ、blocked ではなく理由つき（設定の役割に Codex を足す）で断る／待つ。
- 既定の implement の secondary に Codex が 1 つ入る（既存の順序は保つ）。
根拠: 利用者（2026-12-05）「改善修正をチームを組織してすぐ対応して」。CLI は呼ばない（模擬）。
"""
from __future__ import annotations

import pytest

from app.commander import accounts, leader_mcp, team_roles, teams
from app.commander.leader_mcp import ToolError

GLM = {"kind": "headless", "cli": "opencode", "account": "default", "model": "opencode-go/glm-5.3", "effort": ""}
LOCAL = {"kind": "headless", "cli": "opencode", "account": "default", "model": "", "effort": ""}
CODEX = {"kind": "headless", "cli": "codex", "account": "default", "model": "", "effort": ""}
CODEX_ONLY = {**CODEX, "only_if_needed": True}


def _role(rid, name, primary=None, secondary=()):
    return {"id": rid, "name": name, "count": 3, "primary": primary, "secondary": list(secondary), "last_index": 0}


def _team(**kw):
    roles = [_role("rex", "explore", GLM), _role("rim", "implement", GLM, [LOCAL, CODEX_ONLY]),
             _role("rrv", "review", CODEX), _role("rhd", "hard", GLM)]
    return {"id": "tc", "roles": roles, "tasks": [], "members": [], "limits": {}, **kw}


def _task(role, **kw):
    return {"id": 1, "role": role, "status": "todo", "events": [], **kw}


def test_without_needs_the_order_is_unchanged_and_codex_for_needs_is_skipped():
    team = _team()
    task = _task("rim")
    mode, member = team_roles.pick_for_task(team, task)
    assert mode == "pick" and member["cli"] == "opencode" and member["model"] == "opencode-go/glm-5.3"
    # GLM・ローカルが上限でも、能力専用の Codex へは引き継がない
    role = team["roles"][1]
    assert [e["cli"] for e in team_roles.usable_chain(role)] == ["opencode", "opencode"]
    nxt = team_roles.next_after_limit(team, task, role, {team_roles.endpoint_key(GLM), team_roles.endpoint_key(LOCAL)}, 0.0)
    assert nxt is None


def test_image_generation_goes_to_a_codex_endpoint():
    team = _team()
    task = _task("rim", needs=["image_generation"])
    mode, member = team_roles.pick_for_task(team, task)
    assert mode == "pick" and member["cli"] == "codex"


def test_readonly_task_is_not_moved_and_reports_no_capable_endpoint():
    """読むだけの役（review の Codex は満たすが）に、読むだけの仕事として置かれた needs 付きの仕事は書ける役へ移さない。"""
    team = _team()
    team["roles"][2]["primary"] = LOCAL   # review に満たす担い手がいない
    task = _task("rrv", needs=["image_generation"], readonly=True)
    assert team_roles.pick_for_task(team, task) == ("nocap", None)
    assert "画像生成ができる担い手が書ける役にいません" in team_roles.no_capable_reason(["image_generation"])
    assert "Codex" in team_roles.no_capable_reason(["image_generation"])


def test_non_readonly_task_moves_to_another_writable_role_that_can():
    team = _team()
    team["roles"][1]["secondary"] = [LOCAL]          # implement には Codex がいない
    team["roles"][3]["secondary"] = [CODEX]          # hard にはいる
    task = _task("rim", needs=["image_generation"])
    mode, member = team_roles.pick_for_task(team, task)
    assert mode == "pick" and member["cli"] == "codex" and task["role"] == "rhd"


def test_no_writable_role_can_means_nocap_not_blocked():
    team = _team()
    team["roles"][1]["secondary"] = [LOCAL]
    task = _task("rim", needs=["image_generation"])
    assert team_roles.pick_for_task(team, task) == ("nocap", None)
    assert task["status"] == "todo"


def test_clean_needs_rejects_unknown_capability():
    assert team_roles.clean_needs(["image_generation", "image_generation"]) == ["image_generation"]
    assert team_roles.clean_needs(None) == []
    with pytest.raises(ValueError):
        team_roles.clean_needs(["web"])


def _patch_make(monkeypatch, team):
    monkeypatch.setattr(leader_mcp, "ensure_git", lambda tid: {"enabled": False})
    monkeypatch.setattr(leader_mcp, "_read", lambda tid: team)
    monkeypatch.setattr(leader_mcp, "_mutate", lambda tid, fn: fn(team))
    monkeypatch.setattr(teams, "_load", lambda: [team])
    monkeypatch.setattr(teams, "_save", lambda all_teams: None)


def test_make_task_moves_a_readonly_tier_to_a_writable_role_with_the_capability(monkeypatch):
    team = _team()
    _patch_make(monkeypatch, team)
    task = leader_mcp._make_task("tc", item=None, title="絵", instructions="描く", tier="review", files=[], checks=[],
                                 needs=["image_generation"])
    assert task["tier"] == "implement" and task["readonly"] is False and task["needs"] == ["image_generation"]
    assert task["role"] == "rim"


def test_make_task_explains_when_no_writable_role_can(monkeypatch):
    team = _team()
    team["roles"][1]["secondary"] = [LOCAL]
    _patch_make(monkeypatch, team)
    with pytest.raises(ToolError) as exc:
        leader_mcp._make_task("tc", item=None, title="絵", instructions="描く", tier="implement", files=[], checks=[],
                              needs=["image_generation"])
    assert "書ける役にいません" in str(exc.value) and "Codex を足してください" in str(exc.value)


def test_delegate_tool_rejects_unknown_needs(monkeypatch):
    team = _team()
    _patch_make(monkeypatch, team)
    with pytest.raises(ToolError):
        leader_mcp.tool_delegate("tc", {"title": "t", "instructions": "i", "tier": "implement", "needs": ["web"]})
    names = {t["name"]: t for t in leader_mcp.tool_defs()}
    assert "needs" in names["delegate"]["inputSchema"]["properties"]


def test_suggested_implement_has_codex_for_needs_last(monkeypatch):
    from app.integrations.opencode import zen

    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)
    monkeypatch.setattr(zen, "configured", lambda: True)
    roles = {r["name"]: r for r in team_roles.suggested_roles()}
    chain = [roles["implement"]["primary"], *roles["implement"]["secondary"]]
    assert [(e["cli"], e["model"]) for e in chain] == [
        ("opencode", "opencode-go/glm-5.3"), ("opencode", "opencode/hy4-flash-free"), ("opencode", ""), ("codex", "")]
    assert chain[-1].get("only_if_needed") is True and not any(e.get("only_if_needed") for e in chain[:-1])
    assert [e["cli"] for e in team_roles.usable_chain(roles["implement"])] == ["opencode"] * 3


# ---- リーダーへ「担い手には ControlDeck の MCP（Add-on の道具）が付く」と伝える（2026-12-09）
# 目的: リーダーが自分の道具に無い Add-on の道具（MediaForge の画像生成など）を「呼べない」と記録して終わらず、担い手に呼ばせる。
# 評価: 橋が渡る（owner あり・口あり）ときだけ説明が出る・名前の一覧は上限つき・橋が無いときは出ない（コンテキストを増やさない）。
# 対象: file:backend/app/commander/team_leader.py
# 根拠: 2026-12-09 ChaosDiving の素材生成の 1 回目（リーダーが「道具が無い」と終えた）。docs/ISSUES.md。
def test_leader_prompt_tells_about_worker_addon_tools_only_when_bridge_mounts(monkeypatch):
    from app.commander import team_leader, team_runner

    team = {"id": "t12345678", "owner_user_id": 7}
    monkeypatch.setattr(team_leader, "_addon_tool_names", lambda: ["media.sprite.generate", "sonic.generate"])
    monkeypatch.setattr(team_runner, "_agent_mcp_mounted", lambda: True)
    text = team_leader.build_prompt("画像を作る", resume=False, follow_up=False, team=team)
    assert "【担い手の道具（AONEXIS の MCP）】" in text and "media.sprite.generate" in text
    assert "実際に呼んで" in text and "explore・review" in text
    assert text.index("【担い手の道具") < text.index("【依頼】")

    monkeypatch.setattr(team_runner, "_agent_mcp_mounted", lambda: False)          # 口が無い
    assert "担い手の道具" not in team_leader.build_prompt("x", resume=False, follow_up=False, team=team)
    monkeypatch.setattr(team_runner, "_agent_mcp_mounted", lambda: True)
    assert "担い手の道具" not in team_leader.build_prompt("x", resume=False, follow_up=False, team={"id": "t1"})  # 作成者が不明
    assert "担い手の道具" not in team_leader.build_prompt("x", resume=False, follow_up=False)                    # team なし


def test_worker_addon_tool_names_are_capped_and_failure_safe(monkeypatch):
    from app.addons import execution
    from app.commander import team_leader

    many = [{"id": f"tool.{i:02d}", "addon_id": "a"} for i in range(40)]
    monkeypatch.setattr(execution, "discover", lambda kind, perms: many)
    assert len(team_leader._addon_tool_names()) == team_leader.WORKER_TOOLS_NAMES_MAX  # noqa: SLF001

    def boom(kind, perms):
        raise RuntimeError("x")

    monkeypatch.setattr(execution, "discover", boom)
    assert team_leader._addon_tool_names() == []  # noqa: SLF001
