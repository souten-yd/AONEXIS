"""Nexarch の管制室の要約（app/commander/team_summary.py・GET /commander/teams?summary=true の room・
GET /commander/teams/attention・ホームの要対応の nexarch: の行）の試験。

目的: 全チームの一覧の 1 行（状態・要対応・進み・担い手の数・使用量）が、保存されたチームの形から正しく決まること。
人を待っているチーム（質問・止まった・仕事が止まった・取り込み待ち・下書き）が要対応に入り、片付けば消えること。
利用者が自分で止めたチームは要対応にしないこと。ナビの印とホームの要対応が同じ判定を使うこと。
評価: 状態ごとに作ったチームの形を summarize に通し、state・attention の種類・進みを確かめる。API は要約に room が付き、
全文より小さいこと、印の口が tmux を見ない（FakeManager を呼ばない）ことを確かめる。
根拠: 2026-12-04 利用者「Nexarch の機能が増えてきて、意味が分からなくなった。管制室みたいな物を」。チームを 1 つずつ
選ばないと、どれが質問で待っているか・止まっているかが分からなかった（docs/design-nexarch-control-room.md 案 E の段 1）。
対象: feature:nexarch, api:GET /commander/teams, api:GET /commander/teams/attention, file:backend/app/commander/team_summary.py
"""
from __future__ import annotations

import pytest

from app.alerts import home_notice
from app.commander import consoles, team_summary, teams

API = "/api/v1/commander/teams"


def _team(**extra) -> dict:
    return {"id": "t0000aaaa", "name": "棚卸しの CSV", "created_at": 100.0, "members": [], "tasks": [], **extra}


def _task(tid: int, status: str, **extra) -> dict:
    return {"id": tid, "title": f"仕事 {tid}", "status": status, "tier": "implement", **extra}


def test_state_idle_running_done():
    assert team_summary.summarize(_team())["state"] == "idle"
    running = _team(leader_run={"status": "running", "started_at": 5.0})
    row = team_summary.summarize(running)
    assert (row["state"], row["phase"], row["attention"]) == ("running", "plan", [])
    done = _team(leader_run={"status": "done"}, result={"outcome": "done", "summary": "作りました", "can_land": False, "landed": True})
    assert team_summary.summarize(done)["state"] == "done"
    # 担い手だけが動いている（チームリーダーは終わった）ときも進行中
    assert team_summary.summarize(_team(tasks=[_task(1, "doing")]))["state"] == "running"


def test_question_stop_stuck_land_draft_are_attention():
    asked = _team(leader_run={"status": "running"}, questions=[
        {"id": "q1", "question": "文字コードは?", "options": ["UTF-8", "Shift_JIS"], "asked_at": 9.0, "answer": None},
        {"id": "q0", "question": "済み", "options": [], "asked_at": 1.0, "answer": "はい"}])
    row = team_summary.summarize(asked)
    assert row["state"] == "attention"
    assert row["attention"] == [{"kind": "question", "id": "q1", "text": "文字コードは?", "options": ["UTF-8", "Shift_JIS"], "at": 9.0}]

    failed = team_summary.summarize(_team(leader_run={"status": "failed", "reason": "担い手が全部上限です"}))
    assert failed["attention"][0] == {"kind": "stopped", "status": "failed", "text": "担い手が全部上限です"}

    stuck = team_summary.summarize(_team(leader_run={"status": "running"}, tasks=[
        _task(1, "todo", blocked_reason="no_handoff"), _task(2, "blocked"), _task(3, "dropped", blocked_reason="no_handoff")]))
    assert [(a["kind"], a["task"], a["reason"]) for a in stuck["attention"]] == [("stuck", 1, "no_handoff"), ("stuck", 2, "blocked")]

    land = team_summary.summarize(_team(leader_run={"status": "done"}, result={
        "outcome": "done", "summary": "CSV を書き出せます", "can_land": True, "landed": False,
        "changes": {"count": 4}, "checks": {"status": "passed"}}))
    assert land["state"] == "attention"
    assert land["attention"] == [{"kind": "land", "text": "CSV を書き出せます", "changes": 4, "checks": "passed"}]

    draft = team_summary.summarize(_team(draft={"text": "依頼書", "at": 1}, origin={"conversation_id": "c1"}))
    assert draft["attention"] == [{"kind": "draft", "conversation_id": "c1"}]


def test_user_stopped_team_is_done_not_attention():
    """利用者が自分で止めたチームは「終わった」。要対応に残り続けない。"""
    row = team_summary.summarize(_team(leader_run={"status": "stopped", "reason": "利用者が止めました"}))
    assert (row["state"], row["attention"]) == ("done", [])


def test_progress_follows_plan_and_skips_dropped():
    team = _team(leader_run={"status": "running"},
                 plan={"items": [
                     {"id": "a", "status": "done", "task_id": 1}, {"id": "b", "status": "delegated", "task_id": 2},
                     {"id": "c", "status": "delegated", "task_id": 3}, {"id": "d", "status": "planned", "task_id": None},
                     {"id": "e", "status": "planned", "task_id": None, "removed": True}]},
                 tasks=[_task(1, "done", tier="explore"), _task(2, "doing", tier="review"), _task(3, "dropped")])
    row = team_summary.summarize(team, {"input_tokens": 1200, "output_tokens": 300, "cost_usd": 0.42})
    assert row["progress"] == {"done": 1, "total": 3}
    assert (row["phase"], row["active"], row["tokens"], row["cost_usd"]) == ("review", 1, 1500, 0.42)
    # 計画が無ければ仕事の数
    assert team_summary.progress(_team(tasks=[_task(1, "done"), _task(2, "todo"), _task(3, "dropped")])) == {"done": 1, "total": 2}


def test_notices_one_per_team_and_key_changes_per_item():
    team = _team(leader_run={"status": "failed", "reason": "上限"}, questions=[
        {"id": "q7", "question": "どちらにしますか", "options": [], "asked_at": 50.0, "answer": None}])
    rows = team_summary.notices([team, _team(id="t0000bbbb", name="空")])
    assert len(rows) == 1
    assert rows[0]["key"] == "nexarch:t0000aaaa:question:q7" and rows[0]["level"] == "attention"
    assert rows[0]["to"] == "/commander?view=team&team=t0000aaaa" and "棚卸しの CSV" in rows[0]["message"]
    assert rows[0]["level"] in home_notice.RANK
    # 下書きだけのチームはホームへ出さない（会話の画面が出す）
    assert team_summary.notices([_team(draft={"text": "x", "at": 1})]) == []


class _NoTmux:
    """印の口は tmux を見ない。呼ばれたら落とす。"""
    def __getattr__(self, name):
        raise AssertionError(f"tmux を見ました: {name}")


@pytest.fixture
def stored(monkeypatch, tmp_path):
    monkeypatch.setattr(teams, "_path", lambda: tmp_path / "teams.json")
    return tmp_path


def test_summary_api_has_room_and_attention_api_is_light(admin_client, stored, monkeypatch):
    with teams._lock:
        teams._save([
            _team(leader_run={"status": "running"}, questions=[{"id": "q1", "question": "文字コードは?", "options": [], "asked_at": 1.0, "answer": None}],
                  mcp_log=[{"tool": "x" * 50, "ok": True}] * 200),
            _team(id="t0000bbbb", name="発注の速度", leader_run={"status": "running"}),
        ])
    full = admin_client.get(API)
    summary = admin_client.get(f"{API}?summary=true")
    rows = summary.json()["teams"]
    assert [r["room"]["state"] for r in rows] == ["attention", "running"]
    assert "mcp_log" not in rows[0] and len(summary.content) < len(full.content)

    monkeypatch.setattr(teams, "manager", _NoTmux())
    monkeypatch.setattr(consoles, "manager", _NoTmux())
    got = admin_client.get(f"{API}/attention").json()
    assert got == {"teams": 1, "items": [{"team_id": "t0000aaaa", "name": "棚卸しの CSV", "kind": "question", "count": 1, "conversation_id": ""}]}


def test_home_notice_lists_waiting_team_only_with_permission(admin_client, stored):
    with teams._lock:
        teams._save([_team(leader_run={"status": "blocked", "reason": "完成できません"})])
    keys = [i["key"] for i in admin_client.get("/api/v1/home-notices").json()["items"]]
    assert "nexarch:t0000aaaa:stopped:" in keys
    assert home_notice._collect(None, None, lambda perm: False) == []
