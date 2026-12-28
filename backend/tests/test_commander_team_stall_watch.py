"""Nexarch の実行の「無進行の見張り」（固まったら自動で止めて続きからやり直す）の試験。

目的: 担い手・チームリーダーのヘッドレスの実行が、プロセスは生きているのに何も進まない状態
（更新・ゲートウェイ・モデルの切り替えで、OpenCode がモデルの返事を待ったまま固まる）になったとき、
打ち切りの上限（担い手 2 時間・リーダー 6 時間）を待たずに見つけて止め、続きからやり直す。次を守る。
- 出力が来ず、かつ CPU も動かないときだけ「固まった」（stalled）とみなして止める。
- CPU を使って静かに動くもの（試験・ビルド）・出力を出し続けるものは止めない。
- リーダーが担い手や道具の呼び出しを待っている間は数えない（誤検知を避ける）。
- 担い手: todo＋resume_note で続きから。続けて 2 回固まったら blocked＋通知。終われば数え直す。
- リーダー: 自動再開と同じ回数（AUTO_RESUME_MAX）に数え、上限なら failed。
- 固まって止めた回数がチームの記録（timeline・stall_total）と診断レポートに出る。
根拠: 2026-11-29 更新でチームの実行が固まり、最大 2〜6 時間止まって見えた（docs/ISSUES.md）。
時間は試験で数秒に縮める（IDLE_TIMEOUT・IDLE_SAMPLE_INTERVAL）。既存の試験（t3a の再挑戦・出力の上限）は
無進行を見ていない（docs/test-catalog.md で確認）。
"""
from __future__ import annotations

import sys
import time

import pytest

from app.commander import leader_mcp, team_leader, team_runner, teams
from tests.test_commander_team_t3a import (  # noqa: F401 - fixture
    REPORT5, _clean_store, env, get_task, get_team, H, keys, mk_task, mk_team, sent)

IDLE = 1.0


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    monkeypatch.setattr(team_runner, "IDLE_TIMEOUT", IDLE)
    monkeypatch.setattr(team_runner, "IDLE_SAMPLE_INTERVAL", 0.1)
    # 窓が 1 秒だと、Python の起動の CPU（約 0.05 秒）が 1% を超える。本番は 30 分の窓で、起動は誤差
    monkeypatch.setattr(team_runner, "IDLE_CPU_RATIO", 0.1)
    monkeypatch.setattr(team_runner, "KILL_GRACE", 0.3)
    monkeypatch.setattr(team_runner, "POLL_INTERVAL", 0.05)
    yield
    with team_runner._active_lock:
        team_runner._active.clear()


def _run(monkeypatch, tmp_path, body: str, key=("t", 1)):
    script = tmp_path / f"cli-{abs(hash(body))}.py"
    script.write_text("import sys, time, json\nprint(json.dumps({'type':'system','subtype':'init'}), flush=True)\n" + body)
    monkeypatch.setattr(team_runner, "build_launch",
                        lambda member, text, cwd, last, **kw: ([sys.executable, str(script)], {"PATH": "/usr/bin:/bin"}, lambda: None))
    started = time.monotonic()
    result = team_runner._execute(key, {"cli": "claude"}, "x", tmp_path, timeout=60)
    return result, time.monotonic() - started


def test_silent_and_idle_process_is_stopped_as_stalled(monkeypatch, tmp_path):
    result, took = _run(monkeypatch, tmp_path, "time.sleep(60)\n")
    assert result["stalled"] is True and not result["timed_out"], result
    assert result["idle_seconds"] == IDLE and took < 10


def test_silent_but_busy_process_is_not_stopped(monkeypatch, tmp_path):
    """試験・ビルドのように CPU を使って静かに動くものは止めない（2.5 秒の間、窓 1 秒に対し CPU はほぼ 100%）。"""
    body = "end = time.time() + 2.5\nwhile time.time() < end:\n    pass\nprint(json.dumps({'type':'result','result':'ok'}))\n"
    result, _ = _run(monkeypatch, tmp_path, body)
    assert result["stalled"] is False and result["exit"] == 0, result


def test_process_that_keeps_printing_is_not_stopped(monkeypatch, tmp_path):
    # 窓 1 秒では、機械が重いときに 0.3 秒おきの出力が 1 秒途切れて落ちた（2026-12-26）。出力は計 3.6 秒なので、窓 3 秒でも
    # 「出力を進みと数えない」誤りは見つかる
    monkeypatch.setattr(team_runner, "IDLE_TIMEOUT", 3.0)
    body = "for _ in range(12):\n    print(json.dumps({'type':'assistant','message':{'content':[{'type':'text','text':'x'}]}}), flush=True)\n    time.sleep(0.3)\n"
    result, _ = _run(monkeypatch, tmp_path, body)
    assert result["stalled"] is False and result["exit"] == 0, result


def test_leader_waiting_for_workers_or_tools_is_not_counted(monkeypatch, tmp_path):
    body = "time.sleep(2.6)\n"   # 静かで CPU も使わない = 単独なら固まり
    with team_runner._active_lock:
        team_runner._active[("T", 0)] = {"proc": None, "stop": False, "live": {}}
        team_runner._active[("T", 7)] = {"proc": None, "stop": False, "live": {}}   # 同じチームの実行中の担い手
    result, _ = _run(monkeypatch, tmp_path, body, key=("T", 0))
    assert result["stalled"] is False and result["exit"] == 0, result
    with team_runner._active_lock:
        team_runner._active.pop(("T", 7))
        team_runner._active[("T", 0)]["busy"] = 1   # 待ちの道具の呼び出し中
    result, _ = _run(monkeypatch, tmp_path, body, key=("T", 0))
    assert result["stalled"] is False, result
    with team_runner._active_lock:
        team_runner._active[("T", 0)]["busy"] = 0   # 待ちが無ければ、同じ静けさは固まり
    result, _ = _run(monkeypatch, tmp_path, "time.sleep(60)\n", key=("T", 0))
    assert result["stalled"] is True, result


def test_tool_busy_marks_the_leader_only_during_a_call():
    with team_runner._active_lock:
        team_runner._active[("T", 0)] = {"proc": None}
    assert not team_runner._waiting_on_us(("T", 0))
    with team_runner.tool_busy("T"):
        assert team_runner._waiting_on_us(("T", 0))
    assert not team_runner._waiting_on_us(("T", 0))


def test_call_tool_wraps_the_call_in_tool_busy(monkeypatch):
    seen = []
    with team_runner._active_lock:
        team_runner._active[("T", 0)] = {"proc": None}
    monkeypatch.setitem(leader_mcp.TOOLS, "probe", lambda team_id, args: seen.append(team_runner._waiting_on_us(("T", 0))) or {})
    leader_mcp.call_tool("T", "probe", {})
    assert seen == [True] and not team_runner._waiting_on_us(("T", 0))


def _flaky_cli(env, stalls: int) -> None:
    """最初の stalls 回は静かに固まり、その後は報告を返す偽の claude。"""
    counter = env.tmp / "count"
    counter.write_text("0")
    env.scripts["claude"] = str(env.tmp / "fake-stall")
    (env.tmp / "fake-stall").write_text(
        f"#!{sys.executable}\nimport json, time\nc = int(open('{counter}').read()) + 1\nopen('{counter}', 'w').write(str(c))\n"
        "print(json.dumps({'type':'system','subtype':'init'}), flush=True)\n"
        f"if c <= {stalls}:\n    time.sleep(60)\n"
        f"print(json.dumps({{'type':'result','subtype':'success','is_error':False,'result':{REPORT5!r}}}))\n")
    (env.tmp / "fake-stall").chmod(0o755)


def test_worker_stall_resumes_from_where_it_stopped_then_finishes(env, sent):
    _flaky_cli(env, 1)
    team = mk_team([H("claude")])
    tid = mk_task(team, keys(team)[0])
    teams.dispatch_task(team["id"], tid, "t")
    task = get_task(team["id"], tid)
    assert task["status"] in ("review", "done", "doing") and "stall_count" not in task, task["status"]
    assert [r["result"] for r in task["runs"]][:2] == ["stalled", "ok"], task["runs"]
    assert any("出力が" in h["event"] and "続きからやり直す" in h["event"] for h in task["history"])
    assert get_team(team["id"])["stall_total"] == 1
    assert any(row["kind"] == "stall" for row in get_team(team["id"])["timeline"])
    assert not sent   # 1 回目は通知しない（自動で直る）


def test_worker_second_consecutive_stall_blocks_and_notifies(env, sent):
    _flaky_cli(env, 5)
    team = mk_team([H("claude")])
    tid = mk_task(team, keys(team)[0])
    teams.dispatch_task(team["id"], tid, "t")
    task = get_task(team["id"], tid)
    assert task["status"] == "blocked" and task["stall_count"] == 2, task["status"]
    assert [r["result"] for r in task["runs"]] == ["stalled", "stalled"]
    assert get_team(team["id"])["stall_total"] == 2
    assert len(sent) == 1


def test_stall_resume_note_carries_handover(env):
    _flaky_cli(env, 5)
    team = mk_team([H("claude")])
    tid = mk_task(team, keys(team)[0])
    teams.dispatch_task(team["id"], tid, "t")
    prompts = [h["event"] for h in get_task(team["id"], tid)["history"]]
    assert any("止めた" in p for p in prompts)
    assert int((env.tmp / "count").read_text()) == 2   # 2 回目は「続きから」の本文で走った


def test_leader_stall_counts_toward_auto_resume_max(env):
    team = teams.create_team("班")
    for n in range(team_leader.AUTO_RESUME_MAX):
        assert team_leader._stall_resume(team["id"], 30) is True, n
    t = get_team(team["id"])
    assert sum(1 for row in t["auto_resume_log"] if row.get("stalled")) == team_leader.AUTO_RESUME_MAX
    assert team_leader._stall_resume(team["id"], 30) is False
    t = get_team(team["id"])
    assert t["leader_run"]["status"] == "failed" and t["stall_total"] == team_leader.AUTO_RESUME_MAX + 1
    assert any(row["kind"] == "stall" and "再開します" in row["text"] for row in t["timeline"])


def test_leader_loop_restarts_after_stall(env, monkeypatch):
    """_loop: 固まりの結果なら finish が無い限り _stall_resume を通り、続きから（resume=True）もう一度走る。"""
    team = teams.create_team("班")
    results = [{"stalled": True, "idle_seconds": 1800, "exit": -15}] + [{"exit": 0, "state": None}] * 5
    prompts: list[str] = []
    monkeypatch.setattr(team_leader, "_chain", lambda t: [{"cli": "claude", "account": "default"}])
    monkeypatch.setattr(team_leader, "_begin", lambda *a, **k: 1)
    monkeypatch.setattr(team_leader, "_record", lambda *a, **k: None)
    monkeypatch.setattr(team_leader, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(team_leader, "_set_status", lambda *a, **k: prompts.append("status:" + a[1]))
    monkeypatch.setattr(team_leader, "_attempt", lambda team_id, ep, text, *a: (prompts.append(text), results.pop(0))[1])
    team_leader._loop(team["id"], "目標", False)
    assert "再開です" in prompts[1] and get_team(team["id"])["stall_total"] == 1


def test_stall_is_audited_and_shown_in_diagnostics(client):
    from app.diagnostics import report

    team_runner.audit_stall("team-x", "task:3", 30, 2)
    events = report._nexarch_stalls()["events"]
    assert events and events[-1]["who"] == "task:3" and events[-1]["minutes"] == 30 and events[-1]["count"] == 2


def test_group_cpu_seconds_counts_descendants(tmp_path):
    import subprocess

    proc = subprocess.Popen([sys.executable, "-c", "import time\nend=time.time()+1.5\nwhile time.time()<end: pass"], start_new_session=True)
    try:
        time.sleep(1.0)
        assert (team_runner.group_cpu_seconds(proc.pid) or 0) > 0.3
    finally:
        proc.kill()
        proc.wait()
    assert team_runner.group_cpu_seconds(proc.pid) is None
