"""OpenCode の箱・Nexarch のリーダーの守り（配線の統廃合 第 1 段 S3・S4・S5。2026-12-20）。

目的: ①OpenCode のチームリーダーは host network（箱の外）で動き、127.0.0.1 の ControlDeck の口へ鍵なしで届く
（docs/ISSUES.md 残り①）ので、箱へ移せるまで候補から外す ②OpenCode の箱にも Claude・Codex と同じ許可リストの関所を
チームごとに入・切できるようにする（全体の既定は切のまま） ③使い終わった設定のフォルダ（期限の短い MCP の鍵入り）が
48 個残っていたので、終わったら消し、掃除で古い物だけ消す（動いている物は残す）。
評価: S3 は任命・既定の保存が断られ、設定が OpenCode のチームは Codex に替わり理由が出て、MCP つきの OpenCode 起動は断られる。
S4 はチームの on/off が箱の起動の指定になり、無指定は全体の設定に従う。S5 は動いている物・生きた持ち主・作ったばかりを残し、
死んだ持ち主の物・印のない古い物を消す。
根拠: 利用者の決定（2026-12-20）・B-nexarch.md の候補 2・3・15。
対象: feature:nexarch, file:backend/app/commander/team_roles.py, file:backend/app/integrations/opencode/provider.py
"""
from __future__ import annotations

import os
import time

import pytest

from app.commander import team_roles, teams
from app.integrations.opencode import provider


def EP(cli: str) -> dict:
    return {"kind": "headless", "cli": cli, "account": "default", "model": "", "effort": ""}


# ---------------------------------------------------------------- S3

def test_opencode_cannot_be_named_leader(tmp_path):
    team = teams.create_team("班")
    with pytest.raises(teams.TeamError, match="OpenCode"):
        teams.set_leader(team["id"], EP("opencode"))
    with pytest.raises(teams.TeamError):
        team_roles.clean_leader_or_none(EP("opencode"))
    assert team_roles.clean_leader_or_none(EP("codex"))["cli"] == "codex"


def test_existing_opencode_leader_is_replaced_with_notice(monkeypatch):
    monkeypatch.setattr(team_roles.accounts, "is_installed", lambda cli: True)
    team = {"leader": EP("opencode")}
    ep, notice = team_roles.leader_resolution(team)
    assert ep["cli"] == "codex" and "OpenCode" in notice
    assert team_roles.leader_endpoint(team)["cli"] == "codex"
    # 既定のリーダーが OpenCode のときも同じ
    from app.commander import settings

    monkeypatch.setattr(settings, "default_leader", lambda: EP("opencode"))
    ep, notice = team_roles.leader_resolution({"leader": None})
    assert ep["cli"] == "codex" and notice
    # 普通のリーダーは理由が空
    assert team_roles.leader_resolution({"leader": EP("claude")})[1] == ""


def test_leader_chain_skips_opencode_in_hard_role():
    from app.commander import team_leader

    team = teams.create_team("班")
    roles = [{"name": "hard", "count": 1, "primary": EP("opencode"), "secondary": [EP("claude")]}]
    teams.set_roles(team["id"], roles)
    chain = team_leader._chain(teams._find_team(teams._load(), team["id"]))
    assert chain and all(e["cli"] != "opencode" for e in chain)


def test_build_launch_refuses_opencode_with_leader_mcp():
    from app.commander import team_runner

    member = {"cli": "opencode", "account": "default", "kind": "headless"}
    with pytest.raises(team_runner.LaunchError, match="OpenCode"):
        team_runner.build_launch(member, "x", __import__("pathlib").Path("/tmp"), __import__("pathlib").Path("/tmp/l"),
                                 mcp={"url": "http://127.0.0.1/x", "token": "t"})


# ---------------------------------------------------------------- S4

def test_team_override_maps_to_gate(monkeypatch):
    assert provider.team_egress_override("on") is True
    assert provider.team_egress_override("off") is False
    assert provider.team_egress_override("default") is None
    assert provider.team_egress_override(None) is None
    monkeypatch.setattr(provider, "get_settings", lambda: {"pod_egress_gate": False})
    assert provider.egress_gate_enabled(None) is False       # 全体の既定は切
    assert provider.egress_gate_enabled(True) is True        # 試す 1 チームだけ入
    monkeypatch.setattr(provider, "get_settings", lambda: {"pod_egress_gate": True})
    assert provider.egress_gate_enabled(None) is True
    assert provider.egress_gate_enabled(False) is False
    assert provider.DEFAULT_SETTINGS["pod_egress_gate"] is False


def test_team_setting_validated_and_saved():
    team = teams.create_team("班")
    out = teams.update_team(team["id"], {"opencode_egress": "on"})
    assert out["opencode_egress"] == "on"
    from app.commander import team_runner

    assert team_runner._team_egress_gate({"team": team["id"]}) is True
    with pytest.raises(teams.TeamError):
        teams.update_team(team["id"], {"opencode_egress": "yes"})
    out = teams.update_team(team["id"], {"opencode_egress": "default"})
    assert "opencode_egress" not in out
    assert team_runner._team_egress_gate({"team": team["id"]}) is None
    assert team_runner._team_egress_gate(None) is None


def test_runtime_config_passes_gate_to_link(monkeypatch, tmp_path):
    monkeypatch.setattr(provider, "isolation_mode", lambda: "box")
    monkeypatch.setattr(provider, "is_gateway_url", lambda url: True)
    seen = {}
    from app.maintenance import cli_box

    def new_link(config):
        link = cli_box.AssistantLink(name="n", relay_port=1)
        seen["link"] = link
        return link

    monkeypatch.setattr(cli_box, "new_assistant_link", new_link)
    config = provider._runtime_config("team-t1-1", "http://127.0.0.1:1/api/v1/llm/v1", "auto", egress_gate=True)
    try:
        assert seen["link"].gate is True
    finally:
        provider._discard_runtime_config("v2", config)


def test_opencode_profile_allows_only_zen_host():
    from app.maintenance import egress_proxy

    assert egress_proxy.decide("opencode", "opencode.ai:443")[0]
    assert not egress_proxy.decide("opencode", "example.com:443")[0]
    assert not egress_proxy.decide("opencode", "registry.npmjs.org:443")[0]


# ---------------------------------------------------------------- S5

def _make(name: str, *, owner: int | None, age: float) -> object:
    root = provider._integration_dir() / f"{provider.TEAM_CONFIG_PREFIX}{name}"
    (root / "opencode").mkdir(parents=True)
    (root / "opencode" / "opencode.json").write_text('{"mcp": {"token": "secret"}}')
    if owner is not None:
        (root / provider.OWNER_MARKER).write_text(str(owner))
    past = time.time() - age
    for path in (root / "opencode" / "opencode.json", root / "opencode", root):
        os.utime(path, (past, past))
    return root


def _real_config(job: str):
    return provider._runtime_config(job, "http://127.0.0.1:1/api/v1/llm/v1", "auto")


def test_discard_removes_token_file_and_dir():
    config = _real_config("team-abc-1")
    assert str(config) in provider._LIVE_CONFIGS
    provider._discard_runtime_config("v2", config)
    assert not config.exists() and str(config) not in provider._LIVE_CONFIGS


def test_sweep_removes_stale_keeps_running():
    dead = 2 ** 22 + 12345      # 存在しない pid（pid_max より大きい）
    stale_dead = _make("a-dead", owner=dead, age=3600)
    young_dead = _make("b-young", owner=dead, age=5)
    other_alive = _make("c-alive", owner=os.getppid(), age=99999)
    legacy_old = _make("d-legacy-old", owner=None, age=9 * 3600)
    legacy_young = _make("e-legacy-young", owner=None, age=3600)
    live = _real_config("team-live-1")
    leaked = _make("f-leaked-self", owner=os.getpid(), age=3600)     # 自分が作って外し忘れた物（使用中の一覧に無い）
    result = provider.sweep_team_configs()
    assert not stale_dead.exists() and not legacy_old.exists() and not leaked.exists()
    assert young_dead.exists() and other_alive.exists() and legacy_young.exists() and live.exists()
    assert result["removed"] == 3
    # dry-run は何も消さない
    again = provider.sweep_team_configs(dry_run=True, legacy_age=60)
    assert legacy_young.exists() and again["dry_run"] and again["removed"] >= 1
    provider._discard_runtime_config("v2", live)


def test_sweep_is_a_maintenance_task():
    from app.maintenance import service

    assert "sweep_opencode_configs" in service.TASKS
    assert service._sweep_opencode_configs()["removed"] >= 0
