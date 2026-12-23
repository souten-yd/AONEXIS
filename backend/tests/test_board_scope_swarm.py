"""目的: 掲示板の段 1 の残り 3 つ — 担当範囲の外の編集の阻止（board/scope_hook.py・scope_guard.py）・Nexarch の swarm を板の取得へ（board/swarm_claim.py）・環境と費用の記録（board/run_record.py）— を守る。
評価: ①担当の宣言（ファイル・ディレクトリ・*）の中は通し、外は warn（既定・通して警告）／block（deny）／off（見ない）。hook は Edit・Write と apply_patch の本文を読み、作業場の外は見ない。.github のような点で始まる範囲を壊さない
②担い手が board_claim した仕事は範囲を登録し、箱の参照フォルダへ配り、手放すと消える。ブランチ task/<uid24>-<token> から範囲を引く ③実行後の git 差分の監査が範囲外のファイルを拾う（シェルの書き込みも）
④Claude の実行の設定へ hooks が入り、モード off では入らない ⑤swarm の取得は既定で何もせず（今のまま）、入のときだけ送り箱→claim_next→この仕事でなければ手放して名指し・板が断れば待つ・板が使えなければ今まで通り・区分が public でないと送らない・done で関門、dropped で canceled
⑥実行の終わりに env・cost を task_uid つきで書く（課金の種類・定額の使用率・RunPod の累計）・秘密らしい値を含めない・範囲外は message で記録・結び付かない実行は何も書かない。
対象: file:backend/app/board/scope_hook.py, file:backend/app/board/scope_guard.py, file:backend/app/board/swarm_claim.py, file:backend/app/board/run_record.py, file:backend/app/board/settings.py, file:backend/app/integrations/opencode/plugins/controldeck-permission/index.mjs, route:mcp-board
根拠: docs/PLAN-board-and-skills.md 6.3（取得は助言でしかないので hooks で止める）・8（swarm を板の上へ。既定は今のまま）・9（env・cost）・利用者の決定「既定は警告、設定で阻止」。外へ通信しない（hub_link.call は偽物・git は一時リポジトリ）。
2026-12-21: 開発環境の Node.js が /usr/bin に無い場合も、検出した実行ファイルで試験する（子プロセスの環境隔離は維持）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.board import guard, heartbeat, outbox, run_record, scope_guard, scope_hook, settings, swarm_claim, tools
from app.news import hub_link

PLUGIN = Path(__file__).resolve().parents[1] / "app" / "integrations" / "opencode" / "plugins" / "controldeck-permission" / "index.mjs"


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    outbox.forget()
    monkeypatch.setattr(outbox, "path", lambda: tmp_path / "board" / "outbox.sqlite3")
    monkeypatch.setattr(settings, "_path", lambda: tmp_path / "board" / "settings.json")
    monkeypatch.setattr(scope_guard, "_path", lambda: tmp_path / "board" / "scopes.json")
    monkeypatch.setattr(swarm_claim, "_path", lambda: tmp_path / "board" / "swarm-links.json")
    monkeypatch.delenv("CONTROL_DECK_BOARD_SCOPE_MODE", raising=False)
    monkeypatch.delenv("CONTROL_DECK_BOARD_SWARM_CLAIM", raising=False)
    monkeypatch.setattr(hub_link, "ready", lambda state=None: True)
    monkeypatch.setattr(scope_guard, "scope_dirs", lambda: [])
    monkeypatch.setattr(guard, "check_content_sync", lambda texts: None)
    scope_guard._extra_dirs.clear()
    heartbeat._beats.clear()
    yield
    outbox.forget()
    heartbeat._beats.clear()


def posts(kind=None):
    rows = [json.loads(r[0]) for r in outbox._db().execute("SELECT body FROM posts ORDER BY seq")]  # noqa: SLF001
    return [p for p in rows if kind is None or p["kind"] == kind]


# ---- 1. 担当範囲 ----

def test_scope_matching_files_dirs_globs_and_dotted_paths():
    paths = ["backend/app/board", "docs/PLAN.md", "frontend/src/*.tsx", "./.github/workflows"]
    for ok in ("backend/app/board/x.py", "docs/PLAN.md", "frontend/src/A.tsx", ".github/workflows/ci.yml"):
        assert scope_hook.in_scope(paths, ok), ok
    for ng in ("backend/app/boardx.py", "docs/PLAN.md.bak", "backend/app/main.py", "github/workflows/ci.yml"):
        assert not scope_hook.in_scope(paths, ng), ng
    assert scope_hook.in_scope([], "anything")      # 空の宣言は制限なし


def hook(tmp_path, payload, mode="warn", scope=None):
    d = tmp_path / "scope"
    d.mkdir(exist_ok=True)
    (d / "config.json").write_text(json.dumps({"mode": mode}))
    (d / "active.json").unlink(missing_ok=True)
    if scope is not None:
        (d / "active.json").write_text(json.dumps({"paths": scope}))
    return scope_hook.main(["h", str(d)], json.dumps({"cwd": str(tmp_path), **payload}))


def test_hook_warn_block_off_and_outside_workdir(tmp_path):
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(tmp_path / "other" / "a.py")}}
    code, out = hook(tmp_path, edit, "warn", ["src"])
    ev = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and "permissionDecision" not in ev and ev["additionalContext"].startswith("警告")
    code, out = hook(tmp_path, edit, "block", ["src"])
    assert json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert hook(tmp_path, edit, "off", ["src"]) == (0, "")
    assert hook(tmp_path, {"tool_input": {"file_path": str(tmp_path / "src" / "a.py")}}, "block", ["src"]) == (0, "")      # 範囲の中
    assert hook(tmp_path, {"tool_input": {"file_path": "/etc/hosts"}}, "block", ["src"]) == (0, "")      # 作業場の外は見ない
    assert hook(tmp_path, edit, "block", None) == (0, "")      # 範囲が決まっていない実行は邪魔しない


def test_hook_reads_apply_patch_and_survives_garbage(tmp_path):
    patch = "*** Begin Patch\n*** Update File: src/a.py\n@@\n*** Add File: docs/new.md\n+x\n*** End Patch"
    code, out = hook(tmp_path, {"tool_name": "apply_patch", "tool_input": {"command": patch}}, "block", ["src"])
    assert "docs/new.md" in json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert scope_hook.main(["h", str(tmp_path)], "not json") == (0, "")      # hook の不具合で作業を止めない


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin", "HOME": str(cwd)})


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "src").mkdir()
    (r / "src" / "a.py").write_text("1")
    (r / "README.md").write_text("1")
    git(r, "add", "-A")
    git(r, "commit", "-q", "-m", "init")
    git(r, "switch", "-q", "-c", "task/abc123def456-4294967297")
    return r


def test_claim_registers_scope_and_branch_lookup_and_drop(repo, monkeypatch):
    dirs = [repo.parent / "sd"]
    dirs[0].mkdir()
    monkeypatch.setattr(scope_guard, "scope_dirs", lambda: dirs)
    scope_guard.register("abc123def456", 4294967297, {"paths": ["src"]})
    assert (dirs[0] / "abc123def456.json").is_file() and json.loads((dirs[0] / "config.json").read_text())["mode"] == "warn"
    assert scope_guard.lookup_by_branch(scope_guard.branch_of(repo))["paths"] == ["src"]
    # hook はブランチ名から範囲を引く
    payload = {"cwd": str(repo), "tool_input": {"file_path": str(repo / "README.md")}}
    code, out = scope_hook.main(["h", str(dirs[0])], json.dumps(payload))
    assert "警告" in out
    scope_guard.drop("abc123def456")
    assert not (dirs[0] / "abc123def456.json").exists() and scope_guard.lookup("abc123def456") is None


def test_audit_catches_uncommitted_and_committed_outside_files(repo):
    (repo / "src" / "b.py").write_text("x")
    (repo / "README.md").write_text("changed by shell")
    assert scope_guard.audit(repo, ["src"]) == ["README.md"]
    assert scope_guard.audit(repo, []) == []
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "w")
    assert scope_guard.audit(repo, ["src"]) == ["README.md"]


def test_stage_writes_hooks_only_when_not_off(tmp_path):
    sock = tmp_path / "sock"
    sock.mkdir()
    out = scope_guard.stage(sock, {"paths": ["src"]})
    cmd = out["hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    assert out["hooks"]["PreToolUse"][0]["matcher"] == "Edit|Write|MultiEdit|NotebookEdit" and (sock / "board-scope" / "scope_hook.py").is_file()
    assert str(sock / "board-scope") in cmd and json.loads((sock / "board-scope" / "active.json").read_text()) == {"paths": ["src"]}
    settings.update(scope_mode="off")
    assert scope_guard.stage(tmp_path / "sock2", None) == {}
    with pytest.raises(ValueError):
        settings.update(scope_mode="nope")


def test_claim_tool_registers_scope_and_heartbeat(monkeypatch):
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: {"task": {"uid": "abc123def456", "title": "t", "state": "claimed", "scope": {"paths": ["src"]}}, "token": 7, "branch": "task/x", "lease_until": "z", "definition": {}})
    tools.claim({"action": "next"})
    assert scope_guard.lookup("abc123def456")["paths"] == ["src"] and "abc123def456" in heartbeat.active()
    heartbeat.drop("abc123def456")
    assert scope_guard.lookup("abc123def456") is None      # 手放せば範囲も消える


@pytest.mark.skipif(shutil.which("node") is None, reason="node が無い")
def test_opencode_plugin_blocks_and_warns(tmp_path):
    # Use the same executable that the skip condition found; keep the subprocess environment isolated.
    node = shutil.which("node")
    assert node is not None
    d = tmp_path / "sd"
    d.mkdir()
    (d / "active.json").write_text(json.dumps({"paths": ["src", ".github/*"]}))
    script = f"""
      import {{ inScope }} from {json.dumps(PLUGIN.as_uri())};
      const r = {{}};
      r.in = [inScope(["src"], "src/a.py"), inScope(["src"], "srcx/a.py"), inScope([".github/*"], ".github/ci.yml"), inScope([], "x")];
      console.log(JSON.stringify(r));
    """
    out = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30, check=True)
    assert json.loads(out.stdout)["in"] == [True, False, True, True]
    for mode, want in (("block", "deny"), ("warn", "warn"), ("off", None)):
        (d / "config.json").write_text(json.dumps({"mode": mode}))
        script = f"""
          import {{ scopeCheck }} from {json.dumps(PLUGIN.as_uri())};
          const v = scopeCheck("edit", ["docs/a.md", "src/ok.py", "/etc/hosts"], {json.dumps(str(tmp_path))}, {json.dumps(str(d))});
          console.log(JSON.stringify(v));
        """
        res = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, timeout=30, check=True)
        got = json.loads(res.stdout)
        assert (got["effect"] if got else None) == want
        if got:
            assert "docs/a.md" in got["message"] and "src/ok.py" not in got["message"] and "hosts" not in got["message"]
    script = f"""import {{ scopeCheck }} from {json.dumps(PLUGIN.as_uri())}; console.log(JSON.stringify(scopeCheck("shell", ["x"], "/", {json.dumps(str(d))})));"""
    assert subprocess.run([node, "--input-type=module", "-e", script], capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"}, check=True).stdout.strip() == "null"


# ---- 2. swarm を板の取得へ ----

TEAM = {"id": "t0001", "swarm": True, "data_class": "public", "tasks": [{"id": 3, "title": "画面を直す", "goal": "ボタンを直す", "files": ["frontend/src/a.tsx"], "status": "todo"}]}
MEMBER = {"cli": "claude", "model": "sonnet", "account": "default"}


class Hub:
    def __init__(self, claims):
        self.calls, self.claims = [], list(claims)

    def __call__(self, method, path, **kw):
        self.calls.append((method, path, kw.get("json_body")))
        if path == "/board/claim":
            r = self.claims.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        return {"ok": True}


def got(uid, token=4294967297, paths=("frontend/src/a.tsx",)):
    return {"task": {"uid": uid, "scope": {"paths": list(paths)}}, "token": token, "branch": f"task/{uid}-{token}"}


def test_swarm_flag_default_off_does_nothing(monkeypatch):
    called = []
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: called.append(a))
    assert swarm_claim.acquire(TEAM, TEAM["tasks"][0], MEMBER)["mode"] == "none" and not called and not posts()
    from app.commander import team_dispatch
    assert team_dispatch._board_acquire(TEAM, TEAM["tasks"][0], MEMBER) == "none"      # noqa: SLF001


def test_swarm_claim_next_links_and_registers(monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    hub = Hub([got("nx-t0001-3")])
    monkeypatch.setattr(hub_link, "call", hub)
    monkeypatch.setattr(outbox, "flush", lambda **k: {})
    res = swarm_claim.acquire(TEAM, TEAM["tasks"][0], MEMBER)
    assert res["mode"] == "linked" and res["uid"] == "nx-t0001-3"
    task = posts("task")[0]
    assert task["uid"] == "nx-t0001-3" and task["body"]["scope"]["paths"] == ["frontend/src/a.tsx"] and task["body"]["work"] == "team:t0001" and "depends_on" not in task["body"]
    assert hub.calls[0][2]["task_uid"] == ""      # claim_next
    link = swarm_claim.link_of("t0001", 3)
    assert link["token"] == 4294967297 and link["paths"] == ["frontend/src/a.tsx"]
    assert "nx-t0001-3" in heartbeat.active() and scope_guard.lookup("nx-t0001-3")["paths"] == ["frontend/src/a.tsx"]


def test_swarm_other_task_is_released_and_this_one_claimed_by_name(monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    hub = Hub([got("other-task-1"), got("nx-t0001-3", 8589934593)])
    monkeypatch.setattr(hub_link, "call", hub)
    monkeypatch.setattr(outbox, "flush", lambda **k: {})
    assert swarm_claim.acquire(TEAM, TEAM["tasks"][0], MEMBER)["token"] == 8589934593
    paths = [c[1] for c in hub.calls]
    assert paths == ["/board/claim", "/board/tasks/other-task-1/transition", "/board/claim"] and hub.calls[1][2]["to"] == "resume" and hub.calls[2][2]["task_uid"] == "nx-t0001-3"


@pytest.mark.parametrize("err,mode", [(hub_link.HubError("[not_claimable] 担当の範囲が重なります", 409), "skip"), (hub_link.HubError("つながりません", 0), "none")])
def test_swarm_board_refusal_waits_and_outage_falls_back(monkeypatch, err, mode):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    monkeypatch.setattr(hub_link, "call", Hub([err, err]))
    monkeypatch.setattr(outbox, "flush", lambda **k: {})
    res = swarm_claim.acquire(TEAM, TEAM["tasks"][0], MEMBER)
    assert res["mode"] == mode and swarm_claim.link_of("t0001", 3) is None


def test_swarm_does_not_send_non_public_team_or_secret_goal(monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    monkeypatch.setattr(hub_link, "call", Hub([]))
    assert swarm_claim.acquire({**TEAM, "data_class": "dev"}, TEAM["tasks"][0], MEMBER)["mode"] == "none"
    leak = {**TEAM["tasks"][0], "goal": "token ghp_" + "a1B2c3D4" * 4}
    assert swarm_claim.acquire(TEAM, leak, MEMBER)["mode"] == "none" and not posts()


def test_swarm_needs_team_swarm_on(monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    assert swarm_claim.acquire({**TEAM, "swarm": False}, TEAM["tasks"][0], MEMBER)["mode"] == "none"


def test_settle_closes_done_and_dropped(monkeypatch):
    monkeypatch.setenv("CONTROL_DECK_BOARD_SWARM_CLAIM", "1")
    hub = Hub([])
    monkeypatch.setattr(hub_link, "call", hub)
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 5, "paths": []}, "t0001:4": {"uid": "nx-t0001-4", "token": 6, "paths": []}, "t0001:5": {"uid": "nx-t0001-5", "token": 7, "paths": []}})  # noqa: SLF001
    team = {"id": "t0001", "tasks": [{"id": 3, "status": "done"}, {"id": 4, "status": "dropped"}, {"id": 5, "status": "doing"}]}
    assert swarm_claim.settle(team) == 2
    assert ("POST", "/board/tasks/nx-t0001-3/gate", {"passed": ["done"]}) in hub.calls
    assert any(c[1].endswith("nx-t0001-4/transition") and c[2]["to"] == "canceled" for c in hub.calls)
    assert swarm_claim.link_of("t0001", 5) is not None and swarm_claim.link_of("t0001", 3) is None


def test_alive_heartbeat_lasts_while_run_is_active(monkeypatch):
    sent = []
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: sent.append(a))
    heartbeat.register("u1", 5, 900, alive=lambda: True)
    heartbeat._beats["u1"]["touched"] -= 3 * 3600      # noqa: SLF001 - 担い手は板の道具を呼ばない
    heartbeat._beats["u1"]["sent"] -= 1000             # noqa: SLF001
    assert heartbeat.tick_once() == 1 and "u1" in heartbeat.active()
    heartbeat.register("u2", 5, 900, alive=lambda: False)
    heartbeat._beats["u2"]["touched"] -= 3 * 3600      # noqa: SLF001
    heartbeat.tick_once()
    assert "u2" not in heartbeat.active()


# ---- 3. env・cost・監査 ----

class State:
    usage = {"input_tokens": 1200, "output_tokens": 300, "cost_usd": 0.42}
    is_error = False


@pytest.mark.parametrize("member,billing", [({"cli": "claude"}, "subscription"), ({"cli": "codex"}, "subscription"), ({"cli": "opencode", "model": "openrouter/x/y"}, "openrouter"),
                                           ({"cli": "opencode", "model": "opencode-go/glm-5.3"}, "zen"), ({"cli": "opencode", "model": "auto"}, "local"), ({"cli": "opencode", "runpod": True}, "runpod")])
def test_billing_kinds(member, billing):
    assert run_record.billing_of(member) == billing


def test_cost_body_subscription_quota_delta_runpod_and_metered(monkeypatch):
    from app.commander import usage
    windows = iter([{"five_hour": {"used_percent": 10.0}, "seven_day": {"used_percent": 3.0}}, {"five_hour": {"used_percent": 14.5}, "seven_day": {"used_percent": 3.4}}])
    monkeypatch.setattr(usage, "usage_for", lambda cli, account: next(windows))
    run_record._last_quota.clear()      # noqa: SLF001
    first = run_record.cost_body({"cli": "claude", "account": "a"}, State.usage)
    assert first["quota"] == {"five_hour_pct": 10.0, "seven_day_pct": 3.0} and first["api_equivalent_usd"] == 0.42 and "cost_usd" not in first
    second = run_record.cost_body({"cli": "claude", "account": "a"}, State.usage)
    assert second["quota"]["five_hour_delta_pct"] == 4.5 and second["quota"]["seven_day_delta_pct"] == 0.4
    assert run_record.cost_body({"cli": "opencode", "model": "openrouter/x"}, State.usage)["cost_usd"] == 0.42
    from app.models_mgmt import runpod
    monkeypatch.setattr(runpod, "spend_today", lambda: 1.23456)
    assert run_record.cost_body({"cli": "opencode", "runpod": True}, State.usage)["runpod_spend_today_usd"] == 1.2346


def test_after_run_writes_env_cost_and_violation_for_swarm_link(repo, monkeypatch):
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: {"ok": True})
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 5, "paths": ["src"]}})      # noqa: SLF001
    (repo / "README.md").write_text("out of scope")
    (repo / "src" / "a.py").write_text("in scope")
    res = run_record.after_run("t0001", 3, MEMBER, {"state": State(), "seconds": 61.234, "exit": 0}, repo)
    assert res["violations"] == ["README.md"] and res["outcome"] == "ok"
    env, cost, msg = posts("env")[0], posts("cost")[0], posts("message")[0]
    assert env["task_uid"] == cost["task_uid"] == msg["task_uid"] == "nx-t0001-3"
    assert env["body"]["cli"] == "claude" and env["body"]["seconds"] == 61.2 and env["body"]["host"] and env["body"]["work"] == "team:t0001"
    assert cost["body"]["tokens_in"] == 1200 and msg["body"]["scope_violation"] and msg["body"]["files"] == ["README.md"] and msg["body"]["mode"] == "warn"
    assert all(p["sens"] == "public" for p in posts())
    blob = json.dumps(posts())
    assert "sk-" not in blob and "token" not in env["body"]      # 鍵を載せない（アカウントは名前だけ）


def test_after_run_by_branch_and_nothing_when_not_linked(repo, monkeypatch):
    monkeypatch.setattr(scope_guard, "branch_of", lambda cwd: "main")
    assert run_record.after_run("t9", 1, MEMBER, {"exit": 0}, repo) == {} and not posts()
    monkeypatch.setattr(scope_guard, "branch_of", lambda cwd: "task/abc123def456-4294967297")
    scope_guard.register("abc123def456", 4294967297, {"paths": ["src"]})
    res = run_record.after_run("t9", 1, MEMBER, {"exit": 1, "seconds": 5}, repo)
    assert res["via"] == "claim" and res["outcome"] == "failed" and {p["kind"] for p in posts()} == {"env", "cost"}


def test_after_run_refuses_secret_like_values(repo, monkeypatch):
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 5, "paths": []}})      # noqa: SLF001
    monkeypatch.setattr(hub_link, "call", lambda *a, **k: {"ok": True})
    leaky = {**MEMBER, "model": "sk-" + "a1B2c3D4" * 4}
    res = run_record.after_run("t0001", 3, leaky, {"exit": 0, "seconds": 1}, repo)
    assert "env_cost" not in res and not posts("env")


def test_swarm_finish_run_transitions(monkeypatch):
    hub = Hub([])
    monkeypatch.setattr(hub_link, "call", hub)
    swarm_claim._save({"t0001:3": {"uid": "nx-t0001-3", "token": 5, "paths": []}})      # noqa: SLF001
    swarm_claim.finish_run("t0001", 3, "ok")
    assert hub.calls[-1][2]["to"] == "review" and swarm_claim.link_of("t0001", 3) is not None      # done まで持つ
    swarm_claim.finish_run("t0001", 3, "failed")
    assert hub.calls[-1][2]["to"] == "failed" and swarm_claim.link_of("t0001", 3) is None


def test_runner_hooks_are_empty_for_readonly_or_no_tools():
    from app.commander import team_runner
    assert team_runner._scope_hooks(None, None, False) == {} and team_runner._scope_hooks(None, {"team": "t", "task": 1}, True) == {}      # noqa: SLF001
