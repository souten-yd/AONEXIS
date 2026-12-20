"""AI アシスタントから Nexarch の全ての制御（設定・役割・会話のカードの操作・待ちの知らせ）の試験。

目的: 利用者（2026-12-20）「ネクサークは AI アシスタントで全ての制御ができるか。ごちゃごちゃしない程度で。最終的には
ネクサークで設定すれば良いが、基本は AI アシスタントで始めたらそこと同期してほしい」。次を守る。
- 設定の道具 nexarch_team_settings は画面と同じ関数（teams.update_team・set_leader・set_members）を呼び、確認（confirmed_by_user）
  が無ければ何も変えず「今の値→新しい値」だけ返す。守りの検査（OpenCode をリーダーにしない・守る資料を付けたチームの local_only・
  項目の範囲）は画面と同じに効き、断られた理由が返る。他の利用者のチーム・チームの担い手の鍵は 404。
- 役割の変更（nexarch_team_roles）も会話の鍵で出来るが、同じ 2 段の確認つき。司令塔の鍵は確認なし。
- 会話のカード・画面の redo/drop は道具と同じ team_actions を呼ぶ（状態に合わなければ 409）。
- 会話の LLM へ差す「待っている件数と種類」は attention の 5 種だけ（進行・報告・引き継ぎは入れない）。無ければ空。
- ＋の Nexarch の入切（code_team）は会話に持ち、別の端末でも同じ。
評価: 実際のチームの形（teams.json の 1 チーム）を各関数へ通し、保存された値・返り値・断りの状態コードを確かめる。
根拠: 利用者の依頼（2026-12-20）と調査（E: Nexarch と AI アシスタントの操作・知らせの洗い出し）。
対象: feature:nexarch, file:backend/app/commander/team_actions.py, file:backend/app/addons/agent_mcp.py, file:backend/app/commander/team_summary.py
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.addons import agent_mcp
from app.commander import leader_mcp, team_actions, team_dispatch, team_runner, team_summary, teams
from app.project_lab import service as project_lab
from tests.test_commander_team_t3a import _clean_store, env, get_team  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401 - fixture

PERMS = {"terminal.use"}
CHAT = {"sub": "opencode:chat-aaaaaaaaaaaa", "project_id": "chat-1", "actor_user_id": 7}
ORCH = {"sub": agent_mcp.ORCHESTRATOR_SUBJECT, "actor_user_id": 7}


def _run(name, args, claims=CHAT):
    return agent_mcp._run_nexarch(name, args, claims, PERMS)  # noqa: SLF001


def _code(name, args, claims=CHAT):
    with pytest.raises(HTTPException) as exc:
        _run(name, args, claims)
    return exc.value.status_code


@pytest.fixture()
def team_id(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(team_runner, "_spawn", lambda func, *args: None)
    chat = env.tmp / "root" / "CodeDEV" / "chat-1"
    chat.mkdir(parents=True)
    monkeypatch.setattr(project_lab, "resolve_project", lambda pid: chat)
    monkeypatch.setattr(agent_mcp, "_conversation_of", lambda claims: "conv-1")
    return _run(agent_mcp.NEXARCH_REQUEST_TOOL, {"goal": "核を作る"})["team_id"]


# ---------------------------------------------------------------- 設定の道具

def test_settings_need_confirmation_and_change_nothing(team_id):
    before = get_team(team_id)
    out = _run(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, "settings": {"autonomy": "ask", "max_parallel": 3}})
    assert out["needs_confirmation"] is True
    assert {c["field"]: c["to"] for c in out["changes"]} == {"autonomy": "ask", "max_parallel": 3}
    after = get_team(team_id)
    assert after.get("autonomy") == before.get("autonomy") and after.get("max_parallel") == before.get("max_parallel")


def test_confirmed_settings_are_saved_and_marked_as_this_team_only(team_id):
    out = _run(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, "confirmed_by_user": True,
                                                 "settings": {"autonomy": "ask", "max_parallel": 3, "notify": False}})
    assert out["ok"] and set(out["changed"]) == {"autonomy", "max_parallel", "notify"}
    team = get_team(team_id)
    assert (team["autonomy"], team["max_parallel"], team["notify"]) == ("ask", 3, False)
    assert {"autonomy", "max_parallel"} <= set(team.get("overrides") or [])        # 画面と同じ「このチームだけ」の印
    back = _run(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, "confirmed_by_user": True, "settings": {"reset": ["autonomy"]}})
    assert back["ok"] and "autonomy" not in (get_team(team_id).get("overrides") or [])


def test_settings_guards_are_the_same_as_the_screen(team_id):
    tool = lambda args, claims=CHAT: _code(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, **args}, claims)  # noqa: E731
    assert tool({"settings": {"autonomy": "wild"}}) == 400                         # 値の範囲（確認の前に断る）
    assert tool({"settings": {"max_parallel": 99}}) == 400
    assert tool({"settings": {"runpod": {"shape": "pod"}}}) == 422                  # 費用が動く項目は画面だけ
    assert tool({"settings": {}}) == 422 and tool({}) == 422                        # 何も渡さない
    assert tool({"leader": {"cli": "opencode", "account": "default", "model": "m"}}) == 400   # OpenCode はリーダーにしない
    assert tool({"settings": {"autonomy": "ask"}}, {**CHAT, "actor_user_id": 8}) == 404        # 他の人のチーム
    assert tool({"settings": {"autonomy": "ask"}}, {**CHAT, "sub": f"opencode:team-{team_id}-1"}) == 404   # 担い手の鍵
    assert get_team(team_id).get("leader") in (None, {})


def test_protected_attachment_keeps_local_only_even_with_confirmation(team_id):
    from app.commander import leader_mcp as lm

    lm._mutate(team_id, lambda t: t.update(local_only=True, attachments=[{"protected": True, "name": "規格"}]))  # noqa: SLF001
    assert _code(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, "confirmed_by_user": True, "settings": {"local_only": False}}) == 400
    assert get_team(team_id)["local_only"] is True


def test_orchestrator_settings_and_roles_need_no_confirmation(team_id):
    out = _run(agent_mcp.NEXARCH_SETTINGS_TOOL, {"team_id": team_id, "settings": {"auto_run": False}}, ORCH)
    assert out["ok"] and get_team(team_id)["auto_run"] is False


def test_roles_from_a_chat_key_need_the_same_two_steps(team_id):
    change = {"team_id": team_id, "changes": [{"op": "add_role", "role": "polish",
                                               "primary": {"cli": "codex", "account": "default", "model": "", "effort": ""}}]}
    names = lambda: {r["name"] for r in get_team(team_id)["roles"]}  # noqa: E731
    out = _run(agent_mcp.NEXARCH_ROLES_TOOL, change)
    assert out["needs_confirmation"] and out["changes"] and "polish" not in names()
    assert _run(agent_mcp.NEXARCH_ROLES_TOOL, {**change, "confirmed_by_user": True})["changed"]
    assert "polish" in names()
    assert _code(agent_mcp.NEXARCH_ROLES_TOOL, {"team_id": team_id, "changes": [{"op": "add_role", "role": "explore"}],
                                                "confirmed_by_user": True}) == 400     # 読むだけの役は書ける役にできない


def test_tools_are_listed_for_chat_keys_and_audited():
    names = {t["name"] for t in agent_mcp._nexarch_tools("p1", PERMS)}  # noqa: SLF001
    assert {agent_mcp.NEXARCH_SETTINGS_TOOL, agent_mcp.NEXARCH_ROLES_TOOL} <= names
    assert {agent_mcp.NEXARCH_SETTINGS_TOOL, agent_mcp.NEXARCH_ROLES_TOOL} <= set(agent_mcp.NEXARCH_MUTATING_TOOLS)
    assert agent_mcp.NEXARCH_SETTINGS_TOOL in agent_mcp._WORKER_WRITE_TOOLS      # noqa: SLF001 - 読み取りの担い手には渡さない


# ---------------------------------------------------------------- 会話のカード・画面と道具が同じ処理

def test_card_and_tool_share_redo_and_drop(monkeypatch):
    calls = []
    monkeypatch.setattr(leader_mcp, "_read", lambda tid: {"id": tid, "tasks": [
        {"id": 1, "status": "blocked", "leader_managed": True}, {"id": 2, "status": "done", "leader_managed": True}]})
    monkeypatch.setattr(leader_mcp, "_redo", lambda tid, task, note: calls.append(("redo", task, note)) or {"redone": True})
    monkeypatch.setattr(leader_mcp, "tool_drop_task", lambda tid, a: calls.append(("drop", a)) or {"dropped": a["run_ids"]})
    monkeypatch.setattr(team_dispatch, "kick", lambda tid: calls.append(("kick", tid)))
    assert team_actions.redo_task("t0123abcd", 1, "直して")["redone"]
    assert team_actions.drop_task("t0123abcd", 1, "不要")["dropped"] == [1]
    assert calls == [("redo", 1, "直して"), ("kick", "t0123abcd"), ("drop", {"run_ids": [1], "reason": "不要"})]
    for bad, status in (((2, "x"), 409), ((1, " "), 422), ((9, "x"), 404)):
        with pytest.raises(leader_mcp.ToolError) as exc:
            team_actions.redo_task("t0123abcd", *bad)
        assert exc.value.status == status


def test_card_routes_map_errors_to_http(admin_client, monkeypatch):
    monkeypatch.setattr(leader_mcp, "_read", lambda tid: {"id": tid, "tasks": [{"id": 2, "status": "done", "leader_managed": True}]})
    from tests.conftest import CSRF_HEADERS

    base = "/api/v1/commander/teams/t0123abcd/tasks"
    assert admin_client.post(f"{base}/2/redo", json={"note": "x"}, headers=CSRF_HEADERS).status_code == 409
    assert admin_client.post(f"{base}/9/drop", json={}, headers=CSRF_HEADERS).status_code == 404
    assert admin_client.post(f"{base}/2/redo", json={"note": ""}, headers=CSRF_HEADERS).status_code == 422


# ---------------------------------------------------------------- 会話に出す知らせの線引き

def _t(**extra):
    return {"id": "t0000aaaa", "name": "検索を速く", "created_at": 1.0, "members": [], "tasks": [],
            "origin": {"conversation_id": "c1"}, **extra}


def test_brief_has_only_the_five_attention_kinds():
    waiting = _t(leader_run={"status": "running"}, questions=[{"id": "q1", "question": "索引は?", "options": [], "asked_at": 1.0, "answer": None}],
                 tasks=[{"id": 1, "title": "a", "status": "blocked"}],
                 timeline=[{"at": 1, "kind": "report", "text": "担い手の報告"}, {"at": 2, "kind": "progress", "text": "進行"}])
    brief = team_summary.conversation_brief([waiting], "c1")
    assert "質問 1" in brief and "仕事の停止 1" in brief and "q1" in brief and "t0000aaaa" in brief
    assert "担い手の報告" not in brief and "進行" not in brief
    assert team_summary.conversation_brief([waiting], "other") == ""                      # 別の会話のチームは入れない
    assert team_summary.conversation_brief([_t(leader_run={"status": "running"})], "c1") == ""   # 待ちが無ければ空
    done = _t(leader_run={"status": "done"}, result={"outcome": "done", "summary": "ok", "can_land": True, "landed": False})
    assert "取り込み待ち 1" in team_summary.conversation_brief([done], "c1")


def test_room_row_carries_what_the_card_needs():
    row = team_summary.summarize(_t(leader_run={"status": "done"}, result={"outcome": "done", "summary": "直しました", "can_land": True, "landed": False},
                                    timeline=[{"at": 1, "kind": "report", "text": "報告"}, {"at": 2, "kind": "integrate", "text": "統合した"}]))
    assert (row["conversation_id"], row["last"], row["summary"], row["can_land"]) == ("c1", "統合した", "直しました", True)
    drafted = team_summary.summarize(_t(draft={"text": "## 目的\nx", "at": 1}))
    assert drafted["draft"].startswith("## 目的") and team_summary.summarize(_t())["draft"] == ""
    assert team_summary.waiting_count([_t(draft={"text": "x"})])["items"][0]["conversation_id"] == "c1"


def test_note_names_real_tools_and_waiting_note_reads_the_store(monkeypatch):
    import re

    from app.workflows import chat_persist

    named = set(re.findall(r"nexarch_team_[a-z]+", chat_persist.NEXARCH_TEAM_NOTE))
    assert {"nexarch_team_settings", "nexarch_team_roles"} <= named
    assert named <= {n.removeprefix("control_deck.") for n in agent_mcp.NEXARCH_TOOLS}
    monkeypatch.setattr(teams, "load_all", lambda: [_t(draft={"text": "x"})])
    assert "下書きの確認待ち 1" in chat_persist.team_waiting_note("c1") and chat_persist.team_waiting_note("c2") == ""


# ---------------------------------------------------------------- ＋の Nexarch の入切は会話に持つ

def test_code_team_toggle_lives_on_the_conversation(admin_client):
    from tests.conftest import CSRF_HEADERS

    conv = admin_client.post("/api/v1/chat/conversations", json={}, headers=CSRF_HEADERS).json()
    assert conv["code_team"] is False
    on = admin_client.patch(f"/api/v1/chat/conversations/{conv['id']}", json={"code_team": True}, headers=CSRF_HEADERS)
    assert on.status_code == 200 and on.json()["code_team"] is True
    # 別の端末が会話を開いても同じ（メッセージ一覧の conversation にも入る）
    opened = admin_client.get(f"/api/v1/chat/conversations/{conv['id']}/messages").json()["conversation"]
    assert opened["code_team"] is True
    assert admin_client.patch(f"/api/v1/chat/conversations/{conv['id']}", json={}, headers=CSRF_HEADERS).status_code == 422
    off = admin_client.patch(f"/api/v1/chat/conversations/{conv['id']}", json={"code_team": False}, headers=CSRF_HEADERS)
    assert off.json()["code_team"] is False
