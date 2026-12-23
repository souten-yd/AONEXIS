"""Nexarch の AI チーム: 確認のコマンドの誤りと、同じ失敗の繰り返しの試験（2026-11-29）。

目的: 「コードは正しいのに確認のコマンドが間違っていて、担い手が直せないまま再挑戦を繰り返す」罠を塞ぐ。
- `deck.sh test` に `backend/tests/...` と書いても動く（deck.sh と、確認を組む側の両方で backend/ を外す）。
- 落ちた確認を「コードの不合格」と「確認のコマンドの誤り」に分ける（pytest の終了コード 4・5・127 など）。誤りなら担い手へ再挑戦させず、
  blocked（check_command_error）でリーダーへ渡し、画面の履歴にも出す。リーダーは fix_checks で確認を直して確かめ直せる。
- 前回と同じ指紋の失敗は、残りの再挑戦を使わずリーダーへ回す（same_failure）。リーダーの「もう一度」も、同じ指紋が 2 巡続き指示も同じなら
  警告を返して再送しない。
- 本当の不合格で再挑戦が尽きたら一度だけ、より強い担い手（hard の役割の候補の順で前のもの）へ格上げする。local_only はローカルの中だけ。
根拠: 2026-11-29 本番のチーム t28316bd5 の仕事 #2。`./deck.sh test backend/tests/...` が終了コード 4 で落ち、コードは正しいのに
4 巡（実行 24 回・約 17 分）を空費した（docs/ISSUES.md）。
"""
from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.commander import leader_mcp, team_checks, team_dispatch, team_roles, teams
from tests.test_commander_team_t3a import _clean_store, env, get_task, get_team, sent  # noqa: F401 - fixture
from tests.test_commander_team_t3b import EP, _clean_settings_and_models  # noqa: F401 - fixture
from tests.test_commander_team_t3c import _default_fake, call, commit_seed, mk_leader_team, tier_roles  # noqa: F401 - fixture

PY = shlex.quote(sys.executable)
REPO = Path(__file__).resolve().parents[2]
# 毎回同じ出力の不合格（指紋が同じ）／毎回違う出力の不合格（本当のコードの不合格）
SAME = f"{PY} -c \"import sys; print('boom-same'); sys.exit(1)\""
VARY = f"{PY} -c \"import random, sys; print(''.join(random.choices('abcdefghijklmnop', k=16))); sys.exit(1)\""
# pytest の使い方の誤り（終了コード 4）を模す。コマンド行に pytest の語を含む
USAGE = f"{PY} -c \"import sys; print('ERROR: file or directory not found: backend/tests/x.py'); sys.exit(4)\" pytest"


# ---------------------------------------------------------------- deck.sh と正規化

def test_deck_sh_test_strips_backend_prefix(tmp_path):
    fake = tmp_path / "repo"
    (fake / "backend").mkdir(parents=True)
    (fake / ".venv" / "bin").mkdir(parents=True)
    shutil.copy(REPO / "deck.sh", fake / "deck.sh")
    # ensure_venv が pip で PyPI へ取りに行かないよう、依存の印を一致させておく
    req = fake / "backend" / "requirements.txt"
    req.write_text("none\n", encoding="utf-8")
    (fake / ".venv" / ".req-stamp").write_text(hashlib.sha256(req.read_bytes()).hexdigest() + "\n", encoding="utf-8")
    py = fake / ".venv" / "bin" / "python"
    py.write_text('#!/bin/bash\nfor a in "$@"; do echo "ARG:$a"; done\n', encoding="utf-8")
    py.chmod(0o755)
    env = {**os.environ, "PYTHON_BIN": sys.executable}        # Mac の /usr/bin/python3 は古く、deck.sh が断る
    out = subprocess.run(["bash", str(fake / "deck.sh"), "test", "backend/tests/a.py::t", "./backend/tests/b.py", "-k", "name", "tests/c.py"],
                         capture_output=True, text=True, check=False, cwd=fake, env=env).stdout
    args = [ln[4:] for ln in out.splitlines() if ln.startswith("ARG:")]
    assert args == ["-m", "pytest", "-q", "tests/a.py::t", "tests/b.py", "-k", "name", "tests/c.py"], out
    none = subprocess.run(["bash", str(fake / "deck.sh"), "test"], capture_output=True, text=True, check=False, cwd=fake, env=env).stdout
    assert [ln for ln in none.splitlines() if ln.startswith("ARG:")] == ["ARG:-m", "ARG:pytest", "ARG:-q"]


def test_normalize_check_command():
    n = teams.normalize_check_command
    assert n("env -u CONTROL_DECK_CONFIG ./deck.sh test backend/tests/x.py -q") == "env -u CONTROL_DECK_CONFIG ./deck.sh test tests/x.py -q"
    assert n("./deck.sh test backend/tests/x.py::name") == "./deck.sh test tests/x.py::name"
    assert n("./deck.sh test tests/x.py") == "./deck.sh test tests/x.py"       # 変わらなければそのまま
    assert n("pytest backend/tests/x.py") == "pytest backend/tests/x.py"       # deck.sh test 以外は触らない
    assert n("./deck.sh dev-check backend/x") == "./deck.sh dev-check backend/x"
    assert n("./deck.sh test 'unclosed") == "./deck.sh test 'unclosed"          # 割れない文字列は触らない
    assert teams.clean_checks(["./deck.sh test backend/tests/x.py"]) == ["./deck.sh test tests/x.py"]
    assert teams.clean_checks([{"command": "./deck.sh test backend/tests/x.py", "cwd": ""}]) == ["./deck.sh test tests/x.py"]
    assert leader_mcp.clean_checks(["./deck.sh test backend/tests/x.py"]) == (["./deck.sh test tests/x.py"], [])


# ---------------------------------------------------------------- 分類・指紋

@pytest.mark.parametrize("row,expected", [
    ({"cmd": "pytest -q", "exit_code": 4, "tail": "ERROR: file or directory not found: x"}, "command"),
    ({"cmd": "./deck.sh test x", "exit_code": 4, "tail": ""}, "command"),
    ({"cmd": "pytest -q", "exit_code": 5, "tail": "no tests ran"}, "command"),
    ({"cmd": "nosuchtool --x", "exit_code": 127, "tail": ""}, "command"),
    ({"cmd": "x", "exit_code": 126, "tail": ""}, "command"),
    ({"cmd": "nosuchtool", "exit_code": 1, "tail": "bash: nosuchtool: command not found"}, "command"),
    ({"cmd": "./run.sh", "exit_code": 2, "tail": "./run.sh: line 1: ./other: No such file or directory"}, "code"),
    ({"cmd": "./run.sh", "exit_code": 2, "tail": "run.sh: ./x: No such file or directory"}, "command"),
    ({"cmd": "pytest -q", "exit_code": 1, "tail": "FAILED tests/a.py::t - FileNotFoundError: No such file or directory: 'a'"}, "code"),
    ({"cmd": "pytest -q", "exit_code": 1, "tail": "1 failed, 3 passed"}, "code"),
    ({"cmd": "make", "exit_code": 4, "tail": "make: *** Error"}, "code"),   # pytest でなければ 4 は誤りと決めない
])
def test_classify_failure(row, expected):
    assert team_checks.classify_failure(row) == expected


def test_fingerprint_ignores_numbers_but_not_content():
    a = {"cmd": "pytest", "exit_code": 1, "tail": "1 failed in 3.21s\nboom at 0x7f12"}
    b = {"cmd": "pytest", "exit_code": 1, "tail": "1 failed in 4.80s\nboom at 0x7f99"}
    c = {"cmd": "pytest", "exit_code": 1, "tail": "2 failed in 3.21s\nother error"}
    assert team_checks.fingerprint(a) == team_checks.fingerprint(b) != team_checks.fingerprint(c)
    assert team_checks.fingerprint(a) != team_checks.fingerprint({**a, "cmd": "pytest -x"})


# ---------------------------------------------------------------- 担い手へ再挑戦させない・同じ失敗の打ち切り

def _headless_team(env, check):  # noqa: ARG001
    from tests.test_commander_team_t3a import H, keys, mk_task, mk_team

    team = mk_team([H("claude")])
    return team, mk_task(team, keys(team)[0], checks=[check])


def test_command_error_blocks_without_retrying_the_worker(env, sent):
    team, tid = _headless_team(env, USAGE)
    teams.dispatch_task(team["id"], tid, "t")
    task = get_task(team["id"], tid)
    assert task["status"] == "blocked" and task["blocked_reason"] == team_checks.BLOCK_COMMAND_ERROR
    assert len(env.calls("claude")) == 1 and int(task.get("attempts") or 0) == 0   # 再挑戦させていない
    assert task["checks_result"]["kind"] == "command_error"
    assert any("確認のコマンドの誤り（コードの不合格ではない）" in h["event"] for h in task["history"])
    assert len(sent) == 1


def test_same_fingerprint_stops_remaining_retries(env, sent):
    team, tid = _headless_team(env, SAME)
    teams.dispatch_task(team["id"], tid, "t")
    task = get_task(team["id"], tid)
    # 1 回目の失敗 → 再挑戦 1 回 → 同じ失敗なので残りの 1 回は使わない（通常は 3 回走る）
    assert len(env.calls("claude")) == 2
    assert task["status"] == "blocked" and task["blocked_reason"] == team_checks.BLOCK_SAME_FAILURE and task["attempts"] == 1
    assert task["checks_result"]["kind"] == "code"


def test_different_failures_still_use_both_retries(env, sent):
    team, tid = _headless_team(env, VARY)
    teams.dispatch_task(team["id"], tid, "t")
    task = get_task(team["id"], tid)
    assert len(env.calls("claude")) == 3 and task["status"] == "blocked" and "blocked_reason" not in task


# ---------------------------------------------------------------- リーダーの道具

def test_leader_sees_reason_and_fix_checks_reruns(env, sent):
    team = mk_leader_team()
    commit_seed(team)
    run = call(team["id"], "delegate", title="作る", instructions="作る", tier="implement", checks=[USAGE])
    waited = call(team["id"], "wait", run_ids=[run["run_id"]])
    row = waited["results"][0]
    assert row["state"] == "blocked" and row["blocked_reason"] == "check_command_error" and "fix_checks" in row["blocked_note"]
    assert row["checks_result"]["kind"] == "command_error"
    status = call(team["id"], "team_status")
    assert status["tasks"][0]["blocked_reason"] == "check_command_error"
    calls_before = len(env.calls())
    fixed = call(team["id"], "fix_checks", run_id=run["run_id"], checks=[f"{PY} -c \"import sys; sys.exit(0)\""])
    assert fixed["checks"] == "passed" and fixed["status"] == "review"
    task = get_task(team["id"], int(run["run_id"]))
    assert task["status"] == "review" and "blocked_reason" not in task and len(env.calls()) == calls_before  # 担い手は走らせない


def test_fix_checks_refuses_other_states_and_empty(env):
    team = mk_leader_team()
    commit_seed(team)
    run = call(team["id"], "delegate", title="作る", instructions="作る", tier="implement")
    call(team["id"], "wait", run_ids=[run["run_id"]])
    leader_mcp._mutate(team["id"], lambda t: t["tasks"][0].update(status="doing"))  # noqa: SLF001
    with pytest.raises(leader_mcp.ToolError):
        call(team["id"], "fix_checks", run_id=run["run_id"], checks=["true"])
    with pytest.raises(leader_mcp.ToolError):
        call(team["id"], "fix_checks", run_id=run["run_id"], checks=["a && b"])   # 通る形がなければ断る


def test_redo_with_same_note_after_two_same_failures_warns(env, sent):
    team = mk_leader_team()
    commit_seed(team)
    run = call(team["id"], "delegate", title="作る", instructions="作る", tier="implement", checks=[SAME])
    call(team["id"], "wait", run_ids=[run["run_id"]])
    tid = int(run["run_id"])
    t0 = get_task(team["id"], tid)
    assert t0["blocked_reason"] == "same_failure", (t0["status"], [h["event"] for h in t0["history"]], t0.get("checks_result"))
    # 計画の項目として振った仕事の「もう一度」は delegate(item_id, note)。_redo を直接呼んで確かめる
    first = leader_mcp._redo(team["id"], tid, "もう一度")   # noqa: SLF001
    assert first["redone"] is True
    team_dispatch.kick(team["id"])
    assert get_task(team["id"], tid)["blocked_reason"] == "same_failure"   # 同じ失敗で、すぐまた止まる（再挑戦なし）
    second = leader_mcp._redo(team["id"], tid, "もう一度")  # noqa: SLF001
    assert second["redone"] is False and "同じ失敗が続いています" in second["warning"]
    assert get_task(team["id"], tid)["status"] == "blocked"      # 黙って再送しない
    changed = leader_mcp._redo(team["id"], tid, "別の指示で直して")  # noqa: SLF001
    assert changed["redone"] is True                              # 指示を変えれば通る


# ---------------------------------------------------------------- 格上げ

def test_escalates_once_to_stronger_hard_endpoint(env, sent):
    roles = tier_roles(implement=EP("codex"), hard=EP("claude"), explore=EP("codex"), review=EP("codex"))
    team = mk_leader_team(roles)
    commit_seed(team)
    run = call(team["id"], "delegate", title="作る", instructions="作る", tier="implement", checks=[VARY])
    call(team["id"], "wait", run_ids=[run["run_id"]])
    task = get_task(team["id"], int(run["run_id"]))
    clis = [r["cli"] for r in task["runs"]]
    assert clis == ["codex"] * 3 + ["claude"] * 3, clis    # 3 回落ちて、一度だけ hard の claude へ。claude も 2 回再挑戦して落ち、それ以上は格上げしない
    assert task["escalated"] is True and task["status"] == "blocked"
    assert any("格上げ" in h["event"] for h in task["history"])


def test_no_escalation_when_hard_is_not_stronger(env, sent):
    roles = tier_roles(**{t: EP("claude") for t in team_roles.TIERS})   # 同じ担い手しかいない
    team = mk_leader_team(roles)
    commit_seed(team)
    run = call(team["id"], "delegate", title="作る", instructions="作る", tier="implement", checks=[VARY])
    call(team["id"], "wait", run_ids=[run["run_id"]])
    task = get_task(team["id"], int(run["run_id"]))
    assert [r["cli"] for r in task["runs"]] == ["claude"] * 3 and "escalated" not in task and task["status"] == "blocked"


def test_escalation_picks_only_earlier_candidates_and_keeps_local_only(monkeypatch):
    hard = {"id": "hh", "name": "hard", "count": 1, "primary": EP("claude"), "secondary": [EP("codex"), EP("opencode")], "note": ""}
    impl = {"id": "ii", "name": "implement", "count": 1, "primary": EP("codex"), "secondary": [], "note": ""}
    team = {"id": "t", "roles": [impl, hard], "members": [], "limits": {}, "tasks": []}
    member = {"id": "h1", "kind": "headless", "cli": "codex", "account": "default", "model": "", "effort": ""}
    team["members"].append(member)
    task = {"id": 1, "role": "ii", "assignee": teams.member_key(member)}
    got = team_checks._stronger_member(team, task)   # noqa: SLF001
    assert got is not None and got["cli"] == "claude"          # codex より前（claude）だけ
    # すでに hard の先頭にいる → より強い担い手はいない
    first = {"id": "h2", "kind": "headless", "cli": "claude", "account": "default", "model": "", "effort": ""}
    team["members"].append(first)
    assert team_checks._stronger_member(team, {"id": 1, "role": "ii", "assignee": teams.member_key(first)}) is None  # noqa: SLF001
    # local_only: ローカルでない候補は使わない（ローカルの中だけで格上げ）
    team["local_only"] = True
    monkeypatch.setattr(teams, "endpoint_local_problem", lambda ep: "" if ep["cli"] == "opencode" else "ローカルではない")
    last = {"id": "h3", "kind": "headless", "cli": "opencode", "account": "default", "model": "", "effort": ""}
    team["members"].append(last)
    assert team_checks._stronger_member(team, {"id": 1, "role": "ii", "assignee": teams.member_key(last)}) is None  # noqa: SLF001
    assert team_checks._stronger_member(team, task) is None   # codex は hard の 2 番目。それより前（claude）はローカルでないので使わない
    other = {"id": "h4", "kind": "headless", "cli": "opencode", "account": "other", "model": "", "effort": ""}
    team["members"].append(other)   # hard の候補に載っていない担い手 → 使える最初の候補（ローカルの opencode）
    got = team_checks._stronger_member(team, {"id": 1, "role": "ii", "assignee": teams.member_key(other)})  # noqa: SLF001
    assert got is not None and got["cli"] == "opencode"
