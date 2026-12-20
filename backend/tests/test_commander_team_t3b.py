"""Nexarch の AI チーム T3b（チームリーダー・役割・プライマリ／セカンダリ・モデルと考えるレベル）の試験。

目的: 利用者（2026-11-27）の要望を仕組みで守る。
- 「チームはチームリーダーが自動で作成して欲しい。ロールの設定をできるようにして、それに基づいて必要数を呼び出すイメージ」:
  目標からチームリーダーが JSON の計画を返し、brief・役割の数・タスクが板に入る（形が違えば 1 回だけ再実行・だめなら止めて通知・
  役割の名前の外は捨てる・数は 1〜4 に丸める・確認のコマンドは許す形だけ）。役割の数まで担い手を呼び出す。
- 「プライマリとセカンダリー。期限切れでセカンダリに移行しても回復後にはプライマリに戻れると良い」:
  上限で止まったらセカンダリへ移り、回復の時刻の後の次のタスクからプライマリへ戻る（走っているタスクは止めない）。
- 「トークンが尽きた場合、プライマリ（引き継ぎ先）の設定が無い場合は止まるが、そのコンソールの設定を押すと引き継ぎ先を選べる」:
  chain が尽きたら止まる（blocked・no_handoff）＋通知、引き継ぎ先を選ぶ API で再開し、チェックでセカンダリに足す。
- 「チームリーダーを任命する感じで」「既定のチームリーダー設定ができると良い」: チームのチームリーダー・既定のチームリーダーと既定の役割の写し。
- 「設定はコンソールとモデルを個別に設定できること。モデルは自動でリストアップし、考えるレベルも選べるように」:
  モデルの一覧（claude 固定・codex の models_cache・opencode のゲートウェイ）。鍵のファイル（auth.json）は読まない。
  model・effort を headless と console の引数へ渡し、不正な値（引数の取り違えになるもの）は断る。
根拠: 利用者の要望（2026-11-27）と docs/PLAN-nexarch-team.md T3。CLI は本物を呼ばない（T3a の試験と同じ偽の実行ファイル）。
隔離テストは env -u CONTROL_DECK_CONFIG で流す。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.commander import accounts, consoles, models, settings, team_dispatch, team_roles, team_leader, team_runner, teams
from tests.conftest import CSRF_HEADERS
from tests.test_commander_team_t3a import (  # noqa: F401 - fixture
    API, Env, FakeManager, _clean_store, env, get_task, get_team, hold, keys, mk_task, mk_team, sent,
)


_REAL_MAKE_WORKDIR = teams._make_workdir  # T3a の env が差し替える前の本物


def EP(cli: str, kind: str = "headless", **kw) -> dict:
    return {"kind": kind, "cli": cli, "account": "default", "model": "", "effort": "", **kw}


def role(name: str, count: int = 1, primary: dict | None = None, secondary: list[dict] | None = None, **kw) -> dict:
    return {"name": name, "count": count, "primary": primary, "secondary": secondary or [], "note": "", **kw}


def team_with_roles(*roles: dict, **settings_) -> dict:
    team = teams.create_team("役割班")
    if settings_:
        teams.update_team(team["id"], settings_)
    teams.set_roles(team["id"], list(roles))
    return get_team(team["id"])


@pytest.fixture(autouse=True)
def _clean_settings_and_models(tmp_path):
    models.clear_cache()
    path = settings._path()
    existed = path.read_text(encoding="utf-8") if path.exists() else None
    if path.exists():
        path.unlink()
    yield
    models.clear_cache()
    if existed is None:
        if path.exists():
            path.unlink()
    else:
        path.write_text(existed, encoding="utf-8")


def task_in(team_id: str, role_id: str, title: str = "題") -> int:
    return teams.create_task(team_id, {"title": title, "goal": "作る", "role": role_id}, "t")["id"]


# ---------------------------------------------------------------- モデルの一覧

def test_models_claude_fixed_aliases_and_efforts():
    out = models.list_models("claude")
    assert [m["id"] for m in out["models"]] == ["fable", "opus", "sonnet", "haiku"]
    assert out["efforts"] == ["low", "medium", "high", "xhigh", "max"] and out["free_input"] is True


def test_models_codex_reads_cache_only_never_key_files(tmp_path, monkeypatch):
    home = tmp_path / "codexhome"
    home.mkdir()
    (home / "models_cache.json").write_text(json.dumps({"identity": {"mail": "x@y"}, "models": [
        {"slug": "gpt-a", "display_name": "GPT A", "visibility": "list", "default_reasoning_level": "low",
         "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
        {"slug": "gpt-hidden", "visibility": "hide", "supported_reasoning_levels": [{"effort": "low"}]},
        {"slug": "bad slug;rm", "supported_reasoning_levels": []},
    ]}), encoding="utf-8")
    (home / "auth.json").write_text("SECRET-TOKEN", encoding="utf-8")
    (home / ".credentials.json").write_text("SECRET-TOKEN", encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    opened: list[str] = []
    real_read = Path.read_text

    def spy(self, *a, **kw):
        opened.append(self.name)
        return real_read(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", spy)
    out = models.list_models("codex")
    assert [m["id"] for m in out["models"]] == ["gpt-a"] and out["models"][0]["efforts"] == ["low", "high"]
    assert out["efforts"] == ["low", "high"] and out["source"] == "codex-cache"
    assert opened == ["models_cache.json"] and "SECRET-TOKEN" not in json.dumps(out)


def test_models_codex_unreadable_gives_empty_list_with_free_input(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "none"))
    out = models.list_models("codex")
    assert out["models"] == [] and out["free_input"] is True and out["source"] == "none"
    (tmp_path / "none").mkdir()
    (tmp_path / "none" / "models_cache.json").write_text("{broken", encoding="utf-8")
    models.clear_cache()
    assert models.list_models("codex")["models"] == []


def test_models_opencode_lists_gateway_and_connection_default(monkeypatch):
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "llm_instances", lambda **kw: [{"alias": "qwen-local"}, {"alias": "glm-x"}])
    monkeypatch.setattr(accounts, "opencode_connection", lambda account: {"name": account, "model": "auto"})
    out = models.list_models("opencode")
    ids = [m["id"] for m in out["models"]]
    assert ids[:3] == ["auto", "qwen-local", "glm-x"] and out["default_model"] == "auto" and out["efforts"] == []


def test_models_result_cached_five_minutes(tmp_path, monkeypatch):
    home = tmp_path / "h"
    home.mkdir()
    cache = home / "models_cache.json"
    cache.write_text(json.dumps({"models": [{"slug": "m1", "supported_reasoning_levels": []}]}), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    assert [m["id"] for m in models.list_models("codex")["models"]] == ["m1"]
    cache.write_text(json.dumps({"models": [{"slug": "m2", "supported_reasoning_levels": []}]}), encoding="utf-8")
    assert [m["id"] for m in models.list_models("codex")["models"]] == ["m1"]  # 覚えている
    models.clear_cache()
    assert [m["id"] for m in models.list_models("codex")["models"]] == ["m2"]


def test_models_api(admin_client):
    r = admin_client.get("/api/v1/commander/models", params={"cli": "claude"})
    assert r.status_code == 200 and r.json()["models"][1]["id"] == "opus"
    assert admin_client.get("/api/v1/commander/models", params={"cli": "gemini"}).status_code == 400


# ---------------------------------------------------------------- 役割用のモデルの統合一覧（B）

def test_role_choices_groups_and_endpoints(tmp_path, monkeypatch):
    """目的: 役割の設定で「モデル」を 1 つの選択肢から選べるようにする（B。2026-11-28 利用者
    「AI チームではモデルをどう指定するのか。CLI を開いて設定するのは面倒。使えるモデルを事前に抽出して
    選択肢から選べるように。役割を決める所でモデルを選べるとよい」）。
    - 種類ごとのまとまり（group）: local / opencode（Zen） / openrouter（外部） / claude / codex。
    - 選べば CLI・接続（endpoint の cli・account）が決まる。model・effort は既存の検証（clean_model・clean_effort）へそのまま渡せる形。
    - 外へは何も取りに行かない（既存の models.py の一覧の作り方をそのまま使う）。
    - id は CLI・接続・モデルで一意。"""
    from app.models_mgmt import local_llm

    home = tmp_path / "codexhome"
    home.mkdir()
    (home / "models_cache.json").write_text(json.dumps({"models": [
        {"slug": "gpt-x", "display_name": "GPT X", "supported_reasoning_levels": [{"effort": "low"}]}]}), encoding="utf-8")
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setattr(local_llm, "llm_instances", lambda **kw: [{"alias": "qwen-local"}])
    monkeypatch.setattr(accounts, "opencode_connection", lambda account: {"name": account, "model": "auto"})
    from app.integrations.opencode import provider

    monkeypatch.setattr(provider, "_cloud_models_for_opencode",
                        lambda: [{"id": "cloud:openrouter/deepseek/r1", "name": "DeepSeek R1 / OpenRouter", "provider": "openrouter"}])
    from app.integrations.opencode import zen

    monkeypatch.setattr(zen, "configured", lambda: True)
    models.clear_cache()
    out = models.role_choices()
    choices = out["choices"]
    groups = {c["group"] for c in choices}
    assert groups <= {"local", "opencode", "openrouter", "claude", "codex"}
    assert {"local", "opencode", "openrouter", "claude", "codex"} <= groups
    from app.integrations.opencode import model_choice

    assert len({c["id"] for c in choices}) == len(choices)
    by = {c["id"]: c for c in choices}
    # claude: 別名 4 つ・接続は既定・考えるレベルは固定
    claude = [c for c in choices if c["group"] == "claude"]
    assert {c["endpoint"]["model"] for c in claude} == {"fable", "opus", "sonnet", "haiku"}
    assert all(c["endpoint"]["cli"] == "claude" and c["endpoint"]["account"] == "default" for c in claude)
    assert claude[0]["efforts"] == ["low", "medium", "high", "xhigh", "max"]
    # codex: models_cache の slug と考えるレベルだけ（auth.json は読まない）
    codex = [c for c in choices if c["group"] == "codex"]
    assert [c["endpoint"]["model"] for c in codex] == ["gpt-x"] and codex[0]["efforts"] == ["low"]
    assert codex[0]["endpoint"]["cli"] == "codex"
    # local: ゲートウェイのモデル（OpenCode の既定の接続・外へ出ない）
    local = [c for c in choices if c["group"] == "local"]
    assert {c["endpoint"]["model"] for c in local} >= {"auto", "qwen-local"}
    assert all(c["endpoint"]["cli"] == "opencode" and c["endpoint"]["account"] == "default" for c in local)
    # opencode（Zen）と openrouter（外部）: 接続は既定・opencode の鍵があるときだけ Zen
    zen_choices = [c for c in choices if c["group"] == "opencode"]
    assert {c["endpoint"]["model"] for c in zen_choices} == set(model_choice.ZEN_MODELS)
    ext = [c for c in choices if c["group"] == "openrouter"]
    assert {c["endpoint"]["model"] for c in ext} == {"cloud:openrouter/deepseek/r1"}
    assert all(c["endpoint"]["cli"] == "opencode" for c in ext)
    # endpoint の形: 選んだものはそのまま役割の endpoint へ使える（kind・cli・account・model・effort）
    for c in choices:
        assert set(c["endpoint"]) == {"kind", "cli", "account", "model", "effort"}
        assert c["endpoint"]["kind"] == "headless" and c["endpoint"]["effort"] == ""
        assert isinstance(c["label"], str) and c["label"]
        assert isinstance(c["efforts"], list)
    assert isinstance(out["note"], str) and out["note"]


def test_role_choices_zen_without_key_not_listed(monkeypatch):
    """Zen の鍵が無いときは opencode（Zen）の group を出さない（起動できないものを選ばせない）。"""
    from app.integrations.opencode import zen

    monkeypatch.setattr(zen, "configured", lambda: False)
    monkeypatch.setattr(accounts, "opencode_connection", lambda account: {"name": account, "model": "auto"})
    from app.models_mgmt import local_llm

    monkeypatch.setattr(local_llm, "llm_instances", lambda **kw: [])
    models.clear_cache()
    out = models.role_choices()
    assert not [c for c in out["choices"] if c["group"] == "opencode"]


def test_role_choices_api(admin_client):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as anonymous:  # ログインしていない利用者には返さない
        assert anonymous.get("/api/v1/commander/model-choices").status_code == 401
    r = admin_client.get("/api/v1/commander/model-choices")
    assert r.status_code == 200
    body = r.json()
    assert {"choices", "note"} <= set(body)
    assert all({"id", "label", "group", "endpoint", "efforts"} <= set(c) for c in body["choices"])


# ---------------------------------------------------------------- 引数への反映と検証

def test_claude_argv_gets_model_and_effort_only_when_set(env):
    argv, _e, _ = team_runner.build_launch({"cli": "claude", "model": "opus", "effort": "xhigh"}, "本文", env.work, env.tmp / "l")
    assert argv[argv.index("--model") + 1] == "opus" and argv[argv.index("--effort") + 1] == "xhigh"
    plain, _e, _ = team_runner.build_launch({"cli": "claude"}, "本文", env.work, env.tmp / "l")
    assert "--model" not in plain and "--effort" not in plain


def test_codex_argv_gets_model_and_reasoning_effort(env):
    argv, _e, _ = team_runner.build_launch({"cli": "codex", "model": "gpt-a", "effort": "high"}, "本文", env.work, env.tmp / "l")
    assert argv[argv.index("-m") + 1] == "gpt-a" and argv[argv.index("-c") + 1] == "model_reasoning_effort=high"
    assert argv[-1] == "本文"
    plain, _e, _ = team_runner.build_launch({"cli": "codex"}, "本文", env.work, env.tmp / "l")
    assert "-m" not in plain and not any(a.startswith("model_reasoning_effort=") for a in plain)


def test_opencode_argv_model_and_variant(env, monkeypatch):
    monkeypatch.setattr(accounts, "opencode_connection", lambda account: {"name": account, "model": "auto"})
    argv, _e, _ = team_runner.build_launch({"cli": "opencode", "model": "qwen-local", "effort": "high"}, "本文", env.work, env.tmp / "l")
    assert argv[argv.index("--model") + 1] == "qwen-local#high"
    default, _e, _ = team_runner.build_launch({"cli": "opencode"}, "本文", env.work, env.tmp / "l")
    assert default[default.index("--model") + 1] == "auto"


@pytest.mark.parametrize("bad", ["-x", "a b", "a;rm", "$(x)", "x" * 81, "モデル", "a\nb"])
def test_endpoint_rejects_unsafe_model(env, bad):
    with pytest.raises(teams.TeamError):
        team_roles.clean_endpoint(EP("claude", model=bad))
    with pytest.raises(teams.TeamError):
        team_roles.clean_endpoint(EP("claude", effort=bad))


def test_endpoint_accepts_listed_and_free_values(env):
    ok = team_roles.clean_endpoint(EP("claude", model="claude-opus-4-1:beta/x#v", effort="max"))
    assert ok["model"] == "claude-opus-4-1:beta/x#v"
    with pytest.raises(teams.TeamError):
        team_roles.clean_endpoint(EP("gemini"))
    with pytest.raises(teams.TeamError):
        team_roles.clean_endpoint(EP("claude", kind="tmux"))
    with pytest.raises(teams.TeamError):
        team_roles.clean_endpoint(EP("claude", account="nope"))


def test_headless_member_keeps_model_and_validates(env):
    team = teams.create_team("班")
    done = teams.set_members(team["id"], [{"kind": "headless", "cli": "claude", "account": "default", "role": "developer",
                                           "label": "", "model": "opus", "effort": "high"}])
    assert done["members"][0]["model"] == "opus" and done["members"][0]["effort"] == "high"
    with pytest.raises(teams.TeamError):
        teams.set_members(team["id"], [{"kind": "headless", "cli": "claude", "role": "developer", "model": "-bad"}])


def test_console_command_gets_model_and_effort(env):
    command, _ = consoles._command_for(accounts.CLIS["claude"], str(env.work), None, "default", "opus", "high")
    assert "--model opus" in command and "--effort high" in command
    command, _ = consoles._command_for(accounts.CLIS["codex"], str(env.work), None, "default", "gpt-a", "high")
    assert "-m gpt-a" in command and "-c model_reasoning_effort=high" in command
    command, _ = consoles._command_for(accounts.CLIS["claude"], str(env.work), None, "default")
    assert "--model" not in command and "--effort" not in command


# ---------------------------------------------------------------- 役割

def test_new_team_gets_default_roles_and_leader_copy(env):
    team = teams.create_team("班")
    assert [(r["name"], r["count"]) for r in team["roles"]] == [("explore", 2), ("implement", 3), ("review", 1), ("hard", 1), ("prove", 1)]
    assert team["leader"] is None and all(r["secondary"] == [] for r in team["roles"])
    # 既定の設定を写す（id は新しい・設定は後から変えても既存のチームに響かない）
    ep = team_roles.clean_endpoint(EP("claude", model="sonnet"))
    cleaned = team_roles.clean_roles([role("設計", 3, primary=ep)])
    settings.set_team_defaults({**ep}, cleaned)
    copy = teams.create_team("写し")
    assert [r["name"] for r in copy["roles"]] == ["設計"] and copy["roles"][0]["id"] != cleaned[0]["id"]
    assert copy["roles"][0]["primary"]["model"] == "sonnet" and copy["leader"]["model"] == "sonnet"
    assert [r["name"] for r in get_team(team["id"])["roles"]] == ["explore", "implement", "review", "hard", "prove"]
    settings.set_team_defaults(None, [])
    assert [r["name"] for r in teams.create_team("戻し")["roles"]] == ["explore", "implement", "review", "hard", "prove"]


def test_set_roles_validation(env):
    team = teams.create_team("班")
    ok = teams.set_roles(team["id"], [role("A", 4, primary=EP("claude"), secondary=[EP("codex")] * 3)])
    assert ok["roles"][0]["count"] == 4 and len(ok["roles"][0]["secondary"]) == 3
    for bad in ([role("A", 0)], [role("A", 5)], [role("A", True)], [role("A"), role("A")], [role("A", secondary=[EP("codex")] * 4)],
                [role("")], [role("x" * 21)], [role("A", primary={"cli": "zzz"})], "x"):
        with pytest.raises(teams.TeamError):
            teams.set_roles(team["id"], bad)


def test_task_role_validated_and_dropped_with_role(env):
    team = team_with_roles(role("実装", 1, EP("claude")))
    rid = team["roles"][0]["id"]
    assert teams.create_task(team["id"], {"title": "t", "role": rid}, "t")["role"] == rid
    with pytest.raises(teams.TeamError):
        teams.create_task(team["id"], {"title": "t", "role": "nope"}, "t")
    teams.set_roles(team["id"], [])
    assert get_team(team["id"])["tasks"][0]["role"] == ""


def test_dispatcher_calls_up_to_role_count_and_makes_auto_members(env, monkeypatch):
    hold(monkeypatch)
    team = team_with_roles(role("実装", 2, EP("claude", model="sonnet", effort="high")), max_parallel=4)
    rid = team["roles"][0]["id"]
    ids = [task_in(team["id"], rid, f"題{i}") for i in range(3)]
    assert team_dispatch.dispatch_team(team["id"]) == 2
    current = get_team(team["id"])
    assert sorted(t["status"] for t in current["tasks"]) == ["doing", "doing", "todo"]
    autos = [m for m in current["members"] if m.get("auto")]
    assert len(autos) == 2 and all(m["role_id"] == rid and m["model"] == "sonnet" and m["effort"] == "high" for m in autos)
    assert len({teams.member_key(m) for m in autos}) == 2
    shown = next(t for t in teams.list_teams() if t["id"] == team["id"])
    assert shown["roles"][0]["running"] == 2 and shown["roles"][0]["active_index"] == 0
    # 終わった枠は使い回す（メンバーを増やし続けない）
    done = current["tasks"][0]
    teams.update_task(team["id"], done["id"], {"status": "done"}, "t")
    assert team_dispatch.dispatch_team(team["id"]) == 1
    assert len([m for m in get_team(team["id"])["members"] if m.get("auto")]) == 2
    assert ids  # 3 件作った


def test_run_passes_model_and_effort_from_role(env):
    team = team_with_roles(role("実装", 1, EP("claude", model="opus", effort="max")))
    task_in(team["id"], team["roles"][0]["id"])
    assert team_dispatch.dispatch_team(team["id"]) == 1
    argv = env.calls("claude")[0]["argv"]
    assert argv[argv.index("--model") + 1] == "opus" and argv[argv.index("--effort") + 1] == "max"


def test_role_without_endpoints_uses_legacy_pool(env):
    team = team_with_roles(role("実装", 1))
    teams.set_members(team["id"], [{"kind": "headless", "cli": "claude", "account": "default", "role": "developer", "label": "手動"}])
    tid = task_in(team["id"], team["roles"][0]["id"])
    assert team_dispatch.dispatch_team(team["id"]) == 1
    assert get_task(team["id"], tid)["status"] == "review"


def test_console_endpoint_opens_nexarch_console_in_team_workdir(env, monkeypatch):
    opened: list[dict] = []

    def fake_create(**kw):
        opened.append(kw)
        env.manager.sessions["aa000009"] = {"id": "aa000009", "alive": True, "commander_cli": kw["cli"].id, "program": kw["cli"].id}
        return {"opened": [{"id": "aa000009"}], "not_opened": 0, "reason": ""}

    monkeypatch.setattr(consoles, "create_consoles", fake_create)
    team = team_with_roles(role("実装", 1, EP("claude", kind="console", model="opus", effort="high")))
    tid = task_in(team["id"], team["roles"][0]["id"])
    assert team_dispatch.dispatch_team(team["id"]) == 1
    assert opened[0]["cwd"] == str(env.work) and opened[0]["model"] == "opus" and opened[0]["effort"] == "high"
    task = get_task(team["id"], tid)
    assert task["assignee"] == "aa000009" and task["status"] == "doing"
    assert any(i[0] == "aa000009" and "Nexarch タスク" in i[1] for i in env.manager.injected)


# ---------------------------------------------------------------- 上限で移る・回復で戻る・尽きたら止まる

def test_limit_moves_to_secondary_and_returns_to_primary_after_recovery(env, sent):
    env.mode("claude", "limit")
    team = team_with_roles(role("実装", 1, EP("claude"), [EP("codex")]))
    rid = team["roles"][0]["id"]
    first = task_in(team["id"], rid, "一つ目")
    assert team_dispatch.dispatch_team(team["id"]) == 1
    task = get_task(team["id"], first)
    assert task["status"] == "review" and [(r["cli"], r["result"]) for r in task["runs"]] == [("claude", "limited"), ("codex", "ok")]
    assert any("引き継ぎ" in h["event"] for h in task["history"]) and "【引き継ぎ】" in env.calls("codex")[0]["argv"][-1]
    assert any("引き継ぎました" in m for _t, m in sent)
    state = next(t for t in teams.list_teams() if t["id"] == team["id"])["roles"][0]
    assert state["on_secondary"] is True and state["active_index"] == 1
    # 回復の前の次のタスクはセカンダリ（上限のプライマリへは送らない）
    teams.update_task(team["id"], first, {"status": "done"}, "t")
    second = task_in(team["id"], rid, "二つ目")
    n_claude = len(env.calls("claude"))
    team_dispatch.dispatch_team(team["id"])
    assert len(env.calls("claude")) == n_claude and get_task(team["id"], second)["runs"][-1]["cli"] == "codex"
    # 回復の時刻が過ぎる → 次のタスクからプライマリへ戻る（履歴に残る）
    env.mode("claude", "ok")
    all_teams = teams._load()
    for entry in teams._find_team(all_teams, team["id"])["limits"].values():
        entry["until"] = 1.0
    teams._save(all_teams)
    teams.update_task(team["id"], second, {"status": "done"}, "t")
    third = task_in(team["id"], rid, "三つ目")
    team_dispatch.dispatch_team(team["id"])
    task3 = get_task(team["id"], third)
    assert task3["runs"][-1]["cli"] == "claude" and any("プライマリ（Claude Code）に戻りました" in h["event"] for h in task3["history"])
    assert get_task(team["id"], second)["runs"][-1]["cli"] == "codex"  # 走っていたものは止めない


def test_running_task_is_not_interrupted_when_primary_recovers(env, monkeypatch):
    hold(monkeypatch)
    team = team_with_roles(role("実装", 2, EP("claude"), [EP("codex")]))
    rid = team["roles"][0]["id"]
    all_teams = teams._load()
    t = teams._find_team(all_teams, team["id"])
    t["limits"] = {team_roles.endpoint_key(EP("claude")): {"until": 4_000_000_000.0, "at": 1.0}}
    t["roles"][0]["last_index"] = 1
    teams._save(all_teams)
    running = task_in(team["id"], rid, "走る")
    team_dispatch.dispatch_team(team["id"])
    assert get_task(team["id"], running)["status"] == "doing"
    all_teams = teams._load()
    teams._find_team(all_teams, team["id"])["limits"] = {}
    teams._save(all_teams)
    later = task_in(team["id"], rid, "次")
    team_dispatch.dispatch_team(team["id"])
    assert get_task(team["id"], running)["status"] == "doing" and get_task(team["id"], running)["runs"][-1]["cli"] == "codex"
    assert get_task(team["id"], later)["runs"][-1]["cli"] == "claude"


def test_chain_exhausted_blocks_with_notification_then_choose_handoff(env, sent):
    env.mode("claude", "limit")
    team = team_with_roles(role("実装", 1, EP("claude")))
    rid = team["roles"][0]["id"]
    tid = task_in(team["id"], rid)
    team_dispatch.dispatch_team(team["id"])
    task = get_task(team["id"], tid)
    assert task["status"] == "blocked" and task["blocked_reason"] == "no_handoff"
    assert any("引き継ぎ先なし" in h["event"] for h in task["history"])
    assert any("引き継ぎ先がありません" in m for _t, m in sent)
    view = next(t for t in teams.list_teams() if t["id"] == team["id"])["tasks"][0]
    assert view["blocked_reason"] == "no_handoff"
    # 引き継ぎ先を選ぶ → その場で再開し、チェックでセカンダリへ足す
    team_roles.choose_handoff(team["id"], tid, EP("codex", model="gpt-a", effort="high"), True, "t")
    done = get_task(team["id"], tid)
    assert done["status"] == "review" and done["runs"][-1]["cli"] == "codex"
    after = get_team(team["id"])
    assert [e["cli"] for e in after["roles"][0]["secondary"]] == ["codex"] and "blocked_reason" not in done
    argv = env.calls("codex")[0]["argv"]
    assert argv[argv.index("-m") + 1] == "gpt-a" and "【引き継ぎ】" in argv[-1]


def test_choose_handoff_without_adding_and_rejects_running(env, monkeypatch):
    env.mode("claude", "limit")
    team = team_with_roles(role("実装", 1, EP("claude")))
    tid = task_in(team["id"], team["roles"][0]["id"])
    team_dispatch.dispatch_team(team["id"])
    team_roles.choose_handoff(team["id"], tid, EP("codex"), False, "t")
    assert get_team(team["id"])["roles"][0]["secondary"] == []
    hold(monkeypatch)
    env.mode("claude", "ok")
    other = team_with_roles(role("実装", 1, EP("claude")))
    running = task_in(other["id"], other["roles"][0]["id"])
    team_dispatch.dispatch_team(other["id"])
    with pytest.raises(teams.TeamError):
        team_roles.choose_handoff(other["id"], running, EP("codex"), False, "t")


def test_wait_policy_keeps_same_endpoint(env):
    env.mode("claude", "limit")
    team = team_with_roles(role("実装", 1, EP("claude"), [EP("codex")]), on_limit="wait")
    tid = task_in(team["id"], team["roles"][0]["id"])
    team_dispatch.dispatch_team(team["id"])
    task = get_task(team["id"], tid)
    assert not env.calls("codex") and task.get("wait_until") and task["status"] == "doing"


def test_explicit_fallback_used_after_chain(env):
    env.mode("claude", "limit")
    team = team_with_roles(role("実装", 1, EP("claude")))
    teams.set_members(team["id"], [{"kind": "headless", "cli": "codex", "account": "default", "role": "developer", "label": "控え"}])
    spare = keys(get_team(team["id"]))[0]
    teams.update_team(team["id"], {"fallback": [spare]})
    tid = task_in(team["id"], team["roles"][0]["id"])
    team_dispatch.dispatch_team(team["id"])
    task = get_task(team["id"], tid)
    assert task["status"] == "review" and task["assignee"] == spare




def test_leader_resolution_team_then_default_then_installed(env):
    team = teams.create_team("班")
    assert team_roles.leader_endpoint(team)["cli"] == "claude"
    settings.set_team_defaults(EP("codex"), None)
    assert team_roles.leader_endpoint(team)["cli"] == "codex"
    # OpenCode のリーダーは箱の外で動くので任命できない（2026-12-20。test_guard_opencode_box.py）
    with pytest.raises(teams.TeamError):
        teams.set_leader(team["id"], EP("opencode"))
    teams.set_leader(team["id"], EP("claude"))
    assert team_roles.leader_endpoint(get_team(team["id"]))["cli"] == "claude"
    teams.set_leader(team["id"], None)
    assert get_team(team["id"])["leader"] is None
    with pytest.raises(teams.TeamError):
        teams.set_leader(team["id"], {"cli": "zzz"})



# ---------------------------------------------------------------- API

def test_api_roles_leader_auto_handoff_and_defaults(admin_client, env, monkeypatch):
    base = "/api/v1/commander"
    team = admin_client.post(API, headers=CSRF_HEADERS, json={"name": "班"}).json()
    assert len(team["roles"]) == 5
    r = admin_client.put(f"{API}/{team['id']}/roles", headers=CSRF_HEADERS,
                         json={"roles": [role("実装", 2, EP("claude", model="opus"), [EP("codex")])]})
    assert r.status_code == 200 and r.json()["roles"][0]["primary"]["model"] == "opus"
    assert admin_client.put(f"{API}/{team['id']}/roles", headers=CSRF_HEADERS, json={"roles": [role("A", 9)]}).status_code == 400
    r = admin_client.put(f"{API}/{team['id']}/leader", headers=CSRF_HEADERS, json={"leader": EP("claude", model="sonnet")})
    assert r.status_code == 200 and r.json()["leader"]["model"] == "sonnet"
    assert admin_client.put(f"{API}/{team['id']}/leader", headers=CSRF_HEADERS, json={"leader": None}).json()["leader"] is None
    listed = [t for t in admin_client.get(API).json()["teams"] if t["id"] == team["id"]][0]
    assert listed["roles"][0]["chain"][0]["label"].startswith("Claude Code") and listed["leader_effective"]["cli"] == "claude"
    task = admin_client.post(f"{API}/{team['id']}/tasks", headers=CSRF_HEADERS,
                             json={"title": "t", "role": listed["roles"][0]["id"]}).json()
    assert task["role"] == listed["roles"][0]["id"]
    r = admin_client.post(f"{API}/{team['id']}/tasks/{task['id']}/handoff", headers=CSRF_HEADERS,
                          json={"endpoint": EP("codex"), "add_to_secondary": False})
    assert r.status_code == 200
    assert admin_client.post(f"{API}/{team['id']}/tasks/{task['id']}/handoff", headers=CSRF_HEADERS,
                             json={"endpoint": {"cli": "zzz"}}).status_code == 400
    # 既定
    r = admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS,
                         json={"default_leader": EP("codex", model="gpt-a"), "default_roles": [role("設計", 2)]})
    assert r.status_code == 200 and r.json()["default_leader"]["model"] == "gpt-a"
    assert admin_client.get(f"{base}/settings").json()["default_roles"][0]["name"] == "設計"
    assert admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS, json={"default_leader": {"cli": "x"}}).status_code == 400
    # 自動で作る
    hold(monkeypatch)
    r = admin_client.post(f"{API}/auto", headers=CSRF_HEADERS, json={"goal": "目標の文"})
    assert r.status_code == 201 and r.json()["leader_run"]["status"] == "running" and r.json()["roles"][0]["name"] == "設計"
    assert admin_client.post(f"{API}/auto", headers=CSRF_HEADERS, json={"goal": ""}).status_code == 400
    assert admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS, json={}).status_code == 200


def test_api_consoles_accept_model_and_effort(admin_client, env, monkeypatch):
    seen: dict = {}

    def fake_create(**kw):
        seen.update(kw)
        return {"opened": [], "not_opened": 0, "reason": ""}

    monkeypatch.setattr(consoles, "create_consoles", fake_create)
    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS,
                          json={"cli": "claude", "cwd": str(env.work), "model": "opus", "effort": "high"})
    assert r.status_code == 201 and seen["model"] == "opus" and seen["effort"] == "high"


# ---------------------------------------------------------------- チームの保存先（team_root）と AI アシスタントから作るチーム
# 根拠: 利用者（2026-11-27）「チームの保存先は、AI アシスタントから呼び出すときは OpenCode（＝開発フォルダ）と同じで、
# それ以外の場合は、チームリーダーを Nexarch で指定する際に一度だけ設定すると、適切な位置にフォルダを設定すること」。

@pytest.fixture()
def real_workdir(env, monkeypatch):
    """T3a の偽の作業場所の代わりに、本物の _make_workdir（team_root・CodeDEV）を使う。"""
    from app.integrations.opencode import provider

    codedev = env.tmp / "root" / "CodeDEV"
    codedev.mkdir()
    monkeypatch.setattr(provider, "codedev_root", lambda: codedev)
    monkeypatch.setattr(teams, "_make_workdir", _REAL_MAKE_WORKDIR)
    return codedev


def test_team_root_validation(env, real_workdir):
    parent = env.tmp / "root" / "teams"
    parent.mkdir()
    assert settings.clean_team_root(str(parent)) == str(parent.resolve())
    assert settings.clean_team_root("") == "" and settings.clean_team_root(None) == ""
    for bad in ("/etc", "relative/dir", str(env.tmp / "root" / "missing"), 5):
        with pytest.raises(ValueError):
            settings.clean_team_root(bad)
    link = env.tmp / "root" / "link"
    link.symlink_to("/etc")
    with pytest.raises(ValueError):
        settings.clean_team_root(str(link))  # realpath で外へ出るものは断る
    from app.config import data_dir
    with pytest.raises(ValueError):
        settings.clean_team_root(str(data_dir()))


def test_team_root_creates_named_folder_with_manifest(env, real_workdir):
    import re

    parent = env.tmp / "root" / "teams"
    parent.mkdir()
    settings.set_team_defaults(team_root=settings.clean_team_root(str(parent)))
    team = teams.create_team("My Team 開発")
    folder = Path(team["workdir"])
    assert folder.parent == parent.resolve() and (folder / ".git").is_dir()
    assert re.fullmatch(r"My-Team-\d{8}-\d{6}", folder.name)
    manifest = json.loads((folder / ".controldeck" / "project.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "My Team 開発" and manifest["created_by"] == "team" and manifest["schemaVersion"] == 1
    again = teams.create_team("日本語だけ")  # 英数が無ければ team
    assert re.fullmatch(r"team-\d{8}-\d{6}(-\d+)?", Path(again["workdir"]).name) and Path(again["workdir"]) != folder
    assert settings.get()["team_root"] == str(parent.resolve())


def test_without_team_root_uses_codedev_as_before(env, real_workdir):
    team = teams.create_team("班")
    assert Path(team["workdir"]).parent == real_workdir.resolve() and Path(team["workdir"]).name.startswith("team-")


def test_vanished_team_root_falls_back_to_codedev(env, real_workdir):
    parent = env.tmp / "root" / "gone"
    parent.mkdir()
    settings.set_team_defaults(team_root=str(parent.resolve()))
    parent.rmdir()
    team = teams.create_team("班")
    assert Path(team["workdir"]).parent == real_workdir.resolve()


def test_assistant_team_uses_given_workdir_as_is(env, real_workdir):
    parent = env.tmp / "root" / "teams"
    parent.mkdir()
    settings.set_team_defaults(team_root=str(parent.resolve()))
    chat = env.tmp / "root" / "CodeDEV" / "chat-20261127-100000"
    chat.mkdir()
    before = sorted(p.name for p in real_workdir.iterdir())
    team = teams.create_team("会話のチーム", workdir_path=str(chat), created_by="assistant")
    assert team["workdir"] == str(chat.resolve()) and team["created_by"] == "assistant"
    assert sorted(p.name for p in real_workdir.iterdir()) == before and list(parent.iterdir()) == []  # 新しいフォルダは作らない
    for bad in ({"workdir_path": "", "created_by": "assistant"}, {"workdir_path": "/etc", "created_by": "assistant"},
                {"workdir_path": str(env.tmp / "root" / "nope"), "created_by": "assistant"}, {"created_by": "someone"}):
        with pytest.raises(teams.TeamError):
            teams.create_team("x", **bad)


def test_api_team_root_and_assistant_create(admin_client, env, real_workdir):
    base = "/api/v1/commander"
    parent = env.tmp / "root" / "teams"
    parent.mkdir()
    r = admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS, json={"team_root": str(parent)})
    assert r.status_code == 200 and r.json()["team_root"] == str(parent.resolve())
    assert admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS, json={"team_root": "/etc"}).status_code == 400
    assert admin_client.get(f"{base}/settings").json()["team_root"] == str(parent.resolve())
    made = admin_client.post(API, headers=CSRF_HEADERS, json={"name": "班"}).json()
    assert Path(made["workdir"]).parent == parent.resolve()
    chat = env.tmp / "root" / "CodeDEV" / "chat-1"
    chat.mkdir()
    ok = admin_client.post(API, headers=CSRF_HEADERS, json={"name": "会話", "workdir": str(chat), "created_by": "assistant"})
    assert ok.status_code == 201 and ok.json()["workdir"] == str(chat.resolve())
    for body in ({"name": "x", "created_by": "assistant"}, {"name": "x", "workdir": "/etc"}, {"name": "x", "created_by": "zzz"}):
        assert admin_client.post(API, headers=CSRF_HEADERS, json=body).status_code == 400
    # チームリーダーだけ変えても保存先は消えない・保存先を空で消すと今の動きへ戻る
    assert admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS,
                            json={"default_leader": EP("claude")}).json()["team_root"] == str(parent.resolve())
    assert admin_client.put(f"{base}/settings/team-defaults", headers=CSRF_HEADERS, json={"team_root": ""}).json()["team_root"] == ""
