"""AI アシスタントから Nexarch の仕事ごとの操作・取り込み・閉じる（nexarch_team_task・nexarch_team_finish）の試験。

目的: 利用者（2026-11-29）「基本的には AI アシスタントから全ての状態にアクセスでき、管理できるように」。
画面で「仕事『核…』が止まっています（確認が通らず、自動で直せませんでした）」と出ても、アシスタントはチーム全体の
止める・再開と伝言しかできなかった。次を守る:
- 各 action が既存の処理（leader_mcp・team_roles・team_runner・team_leader）を呼ぶ（新しい処理を並べて作らない）。
- 他の利用者のチーム・チームリーダーの仕事でないものには触れない。状態が合わない仕事は 409 で断る。
- status に止まった理由（blocked_reason）と確認の失敗の出力の末尾が出る。
- 取り込み・閉じるは利用者の確認（confirmed_by_user）が無ければ何も変えず、内容だけ返す。状態を変える道具は監査の対象。
根拠: 利用者の依頼（2026-11-29）と、本番の画面で止まった仕事をアシスタントから直接扱えなかったこと。
既存の試験（t3c の assistant_tools）は status・message・control だけで、これらは見ていない（docs/test-catalog.md で確認）。
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.addons import agent_mcp
from app.commander import leader_mcp, models as model_list, team_leader, team_roles, team_runner
from app.project_lab import service as project_lab
from tests.test_commander_team_t3a import _clean_store, env, get_team  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401 - fixture

PERMS = {"terminal.use"}
CLAIMS = {"project_id": "chat-1", "actor_user_id": 7}


def _run(name, args, claims=CLAIMS):
    return agent_mcp._run_nexarch(name, args, claims, PERMS)  # noqa: SLF001


def _task(i, status, **extra):
    return {"id": i, "title": f"仕事{i}", "status": status, "leader_managed": True, "events": [], "tier": "implement", **extra}


@pytest.fixture()
def board(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(team_runner, "_spawn", lambda func, *args: None)
    chat = env.tmp / "root" / "CodeDEV" / "chat-1"
    chat.mkdir(parents=True)
    monkeypatch.setattr(project_lab, "resolve_project", lambda pid: chat)
    monkeypatch.setattr(agent_mcp, "_conversation_of", lambda claims: "conv-1")
    team_id = _run(agent_mcp.NEXARCH_REQUEST_TOOL, {"goal": "核を作る"})["team_id"]
    failed = {"status": "failed", "results": [{"cmd": "deck.sh test backend/x", "exit_code": 4, "tail": "ERROR: file not found: backend/backend/x"}]}

    def seed(team):
        team.pop("draft", None)
        team["leader_run"] = {"status": "stopped", "goal": "核を作る"}
        team["tasks"] = [_task(1, "blocked", blocked_reason="check_command_error", checks=["deck.sh test backend/x"], checks_result=failed),
                         _task(2, "todo"), _task(3, "doing"), _task(4, "done"),
                         {**_task(5, "blocked"), "leader_managed": False}]

    leader_mcp._mutate(team_id, seed)  # noqa: SLF001
    return team_id


def test_status_shows_why_a_task_is_blocked(board):
    """画面と同じ「止まった理由」を、アシスタントが読めること（理由・次の手の案内・確認の失敗の出力の末尾）。"""
    rows = {t["id"]: t for t in _run(agent_mcp.NEXARCH_STATUS_TOOL, {"team_id": board})["tasks"]}
    assert rows[1]["blocked_reason"] == "check_command_error" and "fix_checks" in rows[1]["blocked_note"]
    assert rows[1]["failed_check"]["exit_code"] == 4 and "backend/backend/x" in rows[1]["failed_check"]["tail"]
    assert "blocked_reason" not in rows[2] and "failed_check" not in rows[4]


def test_each_task_action_calls_the_existing_function(board, monkeypatch):
    calls = []
    monkeypatch.setattr(leader_mcp, "tool_drop_task", lambda tid, a: calls.append(("drop", tid, a)) or {"dropped": [1]})
    monkeypatch.setattr(leader_mcp, "tool_fix_checks", lambda tid, a: calls.append(("fix", tid, a)) or {"status": "done"})
    monkeypatch.setattr(leader_mcp, "_redo", lambda tid, task, note: calls.append(("redo", tid, task, note)) or {"task": task, "redone": True})
    monkeypatch.setattr(team_runner, "stop_run", lambda tid, task: calls.append(("stop", tid, task)) or True)
    monkeypatch.setattr(team_roles, "choose_handoff", lambda *a: calls.append(("handoff", *a)) or {"id": 1, "status": "todo", "assignee": "x"})
    monkeypatch.setattr(model_list, "role_choices", lambda: {"choices": [
        {"id": "opencode:default:m", "label": "M", "group": "local", "endpoint": {"cli": "opencode", "model": "m"}}]})
    from app.commander import team_dispatch
    monkeypatch.setattr(team_dispatch, "kick", lambda tid: calls.append(("kick", tid)))
    task = lambda action, **kw: _run(agent_mcp.NEXARCH_TASK_TOOL, {"team_id": board, "action": action, **kw})  # noqa: E731

    assert task("drop", task_id=1, reason="不要")["dropped"] == [1]
    asked = task("fix_checks", task_id=1, checks=["deck.sh test x", "a && b"])
    assert asked["needs_confirmation"] is True and asked["checks"] == ["deck.sh test x"] and len(asked["dropped"]) == 1 and len(calls) == 1, "確認が無ければ、動く物を見せるだけ"
    assert task("fix_checks", task_id=1, checks=["deck.sh test x"], confirmed_by_user=True)["status"] == "done"
    assert task("redo", task_id=1, note="直して")["redone"] is True
    assert task("stop", task_id=3)["ok"]
    assert task("candidates")["candidates"][0]["choice_id"] == "opencode:default:m"
    assert task("reassign", task_id=1, choice_id="opencode:default:m")["ok"]
    assert [c[0] for c in calls] == ["drop", "fix", "redo", "kick", "stop", "handoff"]
    assert calls[0][2] == {"run_ids": [1], "reason": "不要"} and calls[1][2] == {"run_id": 1, "checks": ["deck.sh test x"]}
    assert calls[2][2:] == (1, "直して") and calls[5][1:4] == (board, 1, {"cli": "opencode", "model": "m"})


def test_task_actions_refuse_wrong_state_and_foreign_things(board):
    task = lambda args, claims=CLAIMS: _run(agent_mcp.NEXARCH_TASK_TOOL, {"team_id": board, **args}, claims)  # noqa: E731

    def code(args, claims=CLAIMS):
        with pytest.raises(HTTPException) as exc:
            task(args, claims)
        return exc.value.status_code

    assert code({"action": "drop", "task_id": 3, "reason": "x"}) == 409           # 走っている仕事は取り下げない
    assert code({"action": "fix_checks", "task_id": 2, "checks": ["deck.sh test x"]}) == 409   # 確認の失敗で止まっていない
    assert code({"action": "stop", "task_id": 2}) == 409                          # 実行中ではない
    assert code({"action": "redo", "task_id": 4, "note": "x"}) == 409             # 統合済み
    assert code({"action": "redo", "task_id": 1, "note": ""}) == 422
    assert code({"action": "reassign", "task_id": 1, "choice_id": "nope"}) == 422
    assert code({"action": "drop", "task_id": 5, "reason": "x"}) == 404            # チームリーダーの仕事ではない
    assert code({"action": "drop", "task_id": 99, "reason": "x"}) == 404
    assert code({"action": "drop", "reason": "x"}) == 422                           # task_id が無い
    assert code({"action": "land"}) == 422 and code({"action": "stop", "task_id": 3, "zzz": 1}) == 422
    assert code({"action": "stop", "task_id": 3}, {**CLAIMS, "actor_user_id": 8}) == 404   # 他の人のチーム
    assert get_team(board)["tasks"][2]["status"] == "doing"


def test_real_drop_and_redo_change_the_board(board):
    """既存の処理を通した結果が板に出ること（取り下げは dropped・理由つき。やり直しは todo＋指示）。"""
    out = _run(agent_mcp.NEXARCH_TASK_TOOL, {"team_id": board, "action": "drop", "task_id": 1, "reason": "不要になった"})
    assert out["dropped"] == [1] and get_team(board)["tasks"][0]["status"] == "dropped"
    from app.commander import team_dispatch
    # redo は git の worktree を要するので、既存の _redo の入口（状態の判断）まで通ることだけ確かめる
    import app.commander.leader_mcp as lm
    seen = {}
    orig = lm._redo
    lm._redo = lambda tid, task, note: seen.update(args=(tid, task, note)) or {"task": task, "redone": True}  # noqa: SLF001
    kick = team_dispatch.kick
    team_dispatch.kick = lambda tid: None
    try:
        _run(agent_mcp.NEXARCH_TASK_TOOL, {"team_id": board, "action": "redo", "task_id": 2, "note": "もう一度"})
    finally:
        lm._redo = orig
        team_dispatch.kick = kick
    assert seen["args"] == (board, 2, "もう一度")


def test_finish_needs_user_confirmation_then_calls_land_and_close(board, monkeypatch):
    calls = []
    monkeypatch.setattr(team_leader, "land", lambda tid: calls.append(("land", tid)) or {"result": {"landed": True}})
    monkeypatch.setattr(team_leader, "close", lambda tid, summary, landed=False: calls.append(("close", tid, summary, landed)) or {"leader_run": {"status": "done"}})
    finish = lambda **kw: _run(agent_mcp.NEXARCH_FINISH_TOOL, {"team_id": board, **kw})  # noqa: E731

    preview = finish(action="close")
    assert preview["needs_confirmation"] is True and {t["id"] for t in preview["open_tasks"]} == {1, 2, 3} and calls == []
    assert finish(action="land", confirmed_by_user=False)["needs_confirmation"] is True and calls == []
    assert finish(action="land", confirmed_by_user="yes")["needs_confirmation"] is True and calls == []   # true 以外は確認にならない
    assert finish(action="land", confirmed_by_user=True)["ok"]
    assert finish(action="close", confirmed_by_user=True, summary="済み", landed_outside=True)["state"] == "done"
    assert calls == [("land", board), ("close", board, "済み", True)]
    with pytest.raises(HTTPException) as exc:
        _run(agent_mcp.NEXARCH_FINISH_TOOL, {"team_id": board, "action": "close"}, {**CLAIMS, "actor_user_id": 8})
    assert exc.value.status_code == 404
    with pytest.raises(HTTPException):
        finish(action="delete", confirmed_by_user=True)


def test_land_refuses_when_nothing_to_land(board):
    """取り込める結果が無いチームは、確認があっても既存の land が 409 で断る。"""
    with pytest.raises(HTTPException) as exc:
        _run(agent_mcp.NEXARCH_FINISH_TOOL, {"team_id": board, "action": "land", "confirmed_by_user": True})
    assert exc.value.status_code == 409


def test_tools_are_listed_and_mutations_are_audited():
    assert [t["name"] for t in agent_mcp._nexarch_tools("chat-1", PERMS)] == list(agent_mcp.NEXARCH_TOOLS)  # noqa: SLF001
    assert {agent_mcp.NEXARCH_TASK_TOOL, agent_mcp.NEXARCH_FINISH_TOOL} <= set(agent_mcp.NEXARCH_MUTATING_TOOLS)
    assert agent_mcp.NEXARCH_STATUS_TOOL not in agent_mcp.NEXARCH_MUTATING_TOOLS
    assert {agent_mcp.NEXARCH_TASK_TOOL, agent_mcp.NEXARCH_FINISH_TOOL} <= agent_mcp._WORKER_WRITE_TOOLS  # noqa: SLF001


def test_close_stops_running_worker_and_leader_runs(board, monkeypatch):
    """目的: チームを閉じるとき、走っている担い手・リーダーの実行を止めてから閉じる（画面もアシスタントの道具も同じ処理）。
    根拠: 2026-11-29 本番 t28316bd5 で、閉じても仕事 #10 の実行が止まらず動き続け、手で止めた（docs/ISSUES.md）。"""
    import threading
    import time

    stopped = []
    with team_runner._active_lock:  # noqa: SLF001
        team_runner._active[(board, 3)] = {"stop": False, "proc": None}  # noqa: SLF001
    real_stop_run = team_runner.stop_run

    def stop_run(team_id, task_id):
        stopped.append((team_id, task_id))
        ok = real_stop_run(team_id, task_id)
        threading.Timer(0.2, lambda: team_runner._active.pop((team_id, task_id), None)).start()  # noqa: SLF001
        return ok

    monkeypatch.setattr(team_runner, "stop_run", stop_run)
    out = _run(agent_mcp.NEXARCH_FINISH_TOOL, {"team_id": board, "action": "close", "confirmed_by_user": True, "summary": "閉じる"})
    assert out["ok"] and (board, 3) in stopped
    assert not any(k[0] == board for k in team_runner._active)  # noqa: SLF001
    assert get_team(board)["leader_run"]["status"] == "done"
    time.sleep(0.3)

    # 止まらない実行があれば、閉じずに 409
    with team_runner._active_lock:  # noqa: SLF001
        team_runner._active[(board, 3)] = {"stop": False, "proc": None}  # noqa: SLF001
    monkeypatch.setattr(team_runner, "stop_run", lambda t, k: True)
    monkeypatch.setattr(team_runner, "stop_team_and_wait", lambda t, timeout=10.0: False)
    with pytest.raises(HTTPException) as exc:
        _run(agent_mcp.NEXARCH_FINISH_TOOL, {"team_id": board, "action": "close", "confirmed_by_user": True})
    assert exc.value.status_code == 409
    team_runner._active.pop((board, 3), None)  # noqa: SLF001


@pytest.mark.parametrize("trusted", [True, False])
def test_a_team_on_another_machine_asks_before_running_checks_too(monkeypatch, trusted):
    """ほかの機械のチームでも、確認のコマンドは見せてから動かす。確認を省けるのは司令塔の鍵だけ。"""
    from app.commander import remote_teams

    sent = []

    async def tell(_team, body):
        sent.append(body["arguments"])
        return {"needs_confirmation": True}

    monkeypatch.setattr(remote_teams, "_tell", tell)
    monkeypatch.setattr(remote_teams, "kick", lambda _id: None)
    team = {"id": "t0123abcd", "remote": {"team": "t1", "name": "x"}}
    for action in ("fix_checks", "redo"):
        remote_teams.tool(team, agent_mcp.NEXARCH_TASK_TOOL, {"team_id": "t0123abcd", "action": action, "task_id": 1}, trusted=trusted)
    assert [one.get("confirmed_by_user") for one in sent] == [True if trusted else None, None]
