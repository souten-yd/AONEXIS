"""ホームの「作業と分岐」の区画（GET /api/v1/home/summary の work・app/home/work.py）。

目的: 動いている作業が 1 件ずつ、分かれた仕事（子エージェント・チームの仕事・配ったコマンド）と機械・モデル・git の枝つきで出ること。本人の物だけが見え、秘密の会話の中身が出ないこと。
評価: Job・会話・チーム・配ったコマンドの記録を作り物で置き、返す形を確かめる。git は試験のフォルダに作った本物のリポジトリで読む。
対象: feature:shell, api:GET /api/v1/home/summary, file:backend/app/home/work.py, file:backend/app/home/branches.py
根拠: 2027-01-02 利用者「実行中の作業や分岐状況や PC の状況がわかるようにして」（docs/design-home-three-machines.md 4）。ほかの人の作業・秘密の会話の題・作業場所の道が
ホームへ漏れる、git が固まってホームが止まる、分からない値を作って出す、を落とす。
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest

from app.commander import team_git, teams
from app.database import SessionLocal
from app.home import branches, work
from app.jobs import service as jobs
from app.models import ChatMessage, Conversation, ProjectRun, User, Workflow, WorkflowExecution, utcnow
from app.models_mgmt import node_router, nodes, usage_placement
from app.terminals import activity
from app.terminals.manager import manager
from app.work import run
from tests.conftest import only_in

INFER = {"id": "infer", "name": "推論機", "base_url": "http://192.0.2.5:8000/v1", "kind": "linux", "models": ["m-far"], "enabled": True}
SAID = "内緒の相談の書き出し"


@pytest.fixture(autouse=True)
def world(client, monkeypatch, tmp_path):
    """何も動いていない状態から始める。行き先は、m-far だけが推論機。"""
    branches.reset()
    monkeypatch.setattr(jobs, "_jobs", type(jobs._jobs)())
    monkeypatch.setattr(teams, "load_all", lambda: [])
    monkeypatch.setattr(run, "runs_dir", lambda: tmp_path / "runs")
    monkeypatch.setattr(manager, "list_sessions", lambda: [])
    monkeypatch.setattr(nodes, "list_nodes", lambda: [INFER])
    monkeypatch.setattr(node_router, "look", lambda model, usage, **_: node_router.Outlook(INFER if model == "m-far" else None, model))
    monkeypatch.setattr(node_router, "_answers", {})
    with SessionLocal() as db:
        # 消さずに「ずっと前に終わった」にする。CI は全部の試験が 1 つの DB を使い、ほかの試験の記録がこの行を指している（消すと外部キーで落ちる）
        for table in (ProjectRun, WorkflowExecution):
            db.query(table).update({"status": "CANCELED", "finished_at": datetime(2000, 1, 1, tzinfo=timezone.utc)})
        db.commit()


@pytest.fixture()
def me(client):
    with SessionLocal() as db:
        return db.query(User).filter(User.username == "admin").one().id


def _job(kind: str, owner, title="仕事", status="running", **values) -> jobs.Job:
    job = jobs.Job(id=uuid.uuid4().hex[:12], kind=kind, title=title, status=status, owner_user_id=owner, **values)
    jobs._jobs[job.id] = job
    return job


def _chat(owner, meta: dict, *, title="設計の相談", secret=False, model="m-here", **values) -> jobs.Job:
    conversation, message = uuid.uuid4().hex, uuid.uuid4().hex
    with SessionLocal() as db:
        db.add(Conversation(id=conversation, title=title, owner_user_id=owner, confidential_at=utcnow() if secret else None))
        db.flush()
        db.add(ChatMessage(id=message, conversation_id=conversation, role="assistant", status="generating", model=model, meta_json=json.dumps(meta)))
        db.commit()
    return _job("chat.completion", owner, f"AI: {title}", idempotency_key=message, **values)


def _repo(path, branch="feat/x"):
    path.mkdir()
    for args in (["init", "-q", "-b", "main"], ["commit", "-q", "--allow-empty", "-m", "0"], ["checkout", "-q", "-b", branch]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=path, check=True)
    (path / "a.txt").write_text("1")
    subprocess.run(["git", "add", "a.txt"], cwd=path, check=True)
    return path


def _items(user, admin=True):
    return work.collect(user, admin=admin)["items"]


def test_code_chat_with_children_and_branch(me, tmp_path):
    """OpenCode の会話は、返事を作っている機械・git の枝・予定の進みを持ち、子エージェントが枝になる。"""
    repo = _repo(tmp_path / "my-app")
    _chat(me, {"mode": "code", "project_path": str(repo), "answered": {"machine": "推論機", "model": "m-far", "away": True},
               "todos": [{"content": "読む", "status": "completed"}, {"content": "直す", "status": "in_progress"}],
               "tools": [{"id": "t0", "name": "read", "status": "completed"},
                         {"id": "t1", "name": "task", "status": "completed", "input": {"description": "調べる", "subagent_type": "explore"}},
                         {"id": "t2", "name": "task", "status": "running", "model": "controldeck/m-far", "input": {"description": "見直す"},
                          "child": {"steps": [{"name": "bash", "title": "pytest", "status": "running"}]}}]})
    [item] = _items(me)
    assert (item["kind"], item["title"], item["status"], item["machine"], item["model"]) == ("code", "設計の相談", "running", "infer", "m-far")
    assert item["progress"] == {"done": 1, "total": 2, "text": "直す"} and item["to"].startswith("/assistant?conversation=")
    assert item["branch"] == {"repo": "my-app", "name": "feat/x", "base": None, "changes": 1}
    assert [(part["title"], part["status"], part["machine"]) for part in item["parts"]] == [("見直す", "running", "infer"), ("調べる", "done", "infer")]
    assert item["parts"][0]["progress"]["text"] == "bash pytest" and str(tmp_path) not in json.dumps(item)


def test_waiting_chat_and_auto_model(me):
    """許可・質問で止まっている会話は「待っている」。まだ返事が無く「自動」で頼んだ会話のモデルは null（作り話をしない）。"""
    _chat(me, {"mode": "code", "permissions": [{"status": "pending"}]}, model="auto")
    _chat(me, {"mode": "code", "tools": [{"id": "q", "name": "question", "status": "running"}]})
    _chat(me, {}, model="auto")
    found = work.collect(me, admin=True)
    assert [item["status"] for item in found["items"]] == ["running", "waiting", "waiting"] and (found["running"], found["waiting"]) == (1, 2)
    assert found["items"][0]["model"] is None and {item["progress"]["text"] for item in found["items"][1:]} == {"許可を待っています", "答えを待っています"}


def test_secret_chat_shows_no_words(me):
    """秘密の会話は、題・予定・子の仕事の文を出さない。会話の記録が読めないときも、発言の頭が入った Job の題は出さない。"""
    _chat(me, {"mode": "code", "todos": [{"content": SAID, "status": "in_progress"}], "progress": [{"label": SAID}],
               "tools": [{"id": "t", "name": "task", "status": "running", "input": {"description": SAID, "subagent_type": "reviewer"}, "child": {"steps": [{"name": "bash", "title": SAID, "status": "running"}],
                                                                                                                                             "todos": [{"content": SAID, "status": "pending"}]}}]},
          title=SAID, secret=True)
    _job("chat.completion", me, f"AI: {SAID}", idempotency_key="gone")
    found = _items(me)
    assert SAID not in json.dumps(found, ensure_ascii=False) and {item["title"] for item in found} == {"秘密の会話", "会話"}
    assert next(item for item in found if item["parts"])["parts"][0]["title"] == "reviewer"


def test_users_do_not_see_each_other(me):
    """ほかの人の物は、管理者にも見せない。だれの物でもない物は、管理者にだけ見せる。"""
    with SessionLocal() as db:
        row = Workflow(name="毎朝の集計")
        db.add(row), db.flush()
        db.add(WorkflowExecution(workflow_id=row.id, status="RUNNING"))
        db.commit()
    _chat(me, {}), _job("knowledge.import", None, "自動の取り込み"), _job("patents.survey", me + 999, "ほかの人の調査")
    assert {item["kind"] for item in _items(me)} == {"chat", "tool", "workflow"} and "ほかの人の調査" not in json.dumps(_items(me), ensure_ascii=False)
    assert [item["kind"] for item in _items(me, admin=False)] == ["chat"]
    assert [item["title"] for item in _items(me + 999, admin=False)] == ["ほかの人の調査"]


def test_recent_and_order(me):
    """動いている → 待っている → 直前に終わった物（30 分以内・3 件まで）。取り消した物・いつ始まるか分からない自動の物は出さない。"""
    now = time.time()
    for minutes in (1, 2, 3, 4, 40):
        _job("patents.survey", me, f"済み{minutes}", "succeeded", finished_at=now - minutes * 60)
    _job("patents.survey", me, "取り消し", "canceled", finished_at=now), _job("news.docs_sync", None, "自動", "queued", wait_reason=jobs.MEMORY_WAIT)
    _job("patents.survey", me, "待ち", "queued"), _job("patents.survey", me, "途中", progress={"status": "読んでいます", "completed": 3, "total": 9})
    found = work.collect(me, admin=True)
    assert [item["title"] for item in found["items"]] == ["途中", "待ち", "済み1", "済み2", "済み3"] and (found["running"], found["waiting"]) == (1, 1)
    assert found["items"][0]["progress"] == {"done": 3, "total": 9, "text": "読んでいます"}


def test_addon_tool_is_one_item(me, monkeypatch):
    """Add-on の道具は、Add-on の側が作る Job と 2 つに見せない。借りている Add-on は、動く機械を出す。"""
    from app.addons import registry

    monkeypatch.setattr(registry, "machine_of", lambda addon: "infer")
    monkeypatch.setattr(registry, "status", lambda addon: {"contributions": {"navigation": [{"id": "main", "route": None}]}})
    _job("addon.agent_tool.example-addon.image_make", me, "絵を作る"), _job("addon.runtime.example-addon", me, "内側")
    [item] = _items(me)
    assert (item["kind"], item["machine"], item["to"]) == ("media", "infer", "/x/example-addon/main")


def test_work_run_splits_by_machine(me, tmp_path):
    """配ったコマンドは、仕事ごとに動いている機械が付く。まだ決まっていない仕事の機械は空。"""
    job = _job("work.run", me, "試験", progress={"status": "動かしています", "completed": 1, "total": 3})
    folder = tmp_path / "runs" / "w0000000a"
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps({"id": "w0000000a", "job_id": job.id, "state": "passed", "started_at": time.time(), "project": "", "units": [
        {"id": "1", "name": "a", "state": "passed", "machine": "local"}, {"id": "2", "name": "b", "state": "running", "machine": "infer"}, {"id": "3", "name": "c", "state": "waiting", "machine": ""}]}))
    [item] = _items(me)
    assert item["kind"] == "command" and [(part["title"], part["status"], part["machine"]) for part in item["parts"]] == [("b", "running", "infer"), ("c", "queued", ""), ("a", "done", "local")]


def _team(owner, tmp_path, **values):
    return {"id": "team1", "name": "決済の改修", "owner_user_id": owner, "created_at": time.time(), "workdir_name": "my-app", "leader_run": {"status": "running", "model_label": "Codex", "started_at": time.time()},
            "git": {"enabled": True, "base_branch": "main", "team_branch": "nexarch/team1"}, **values,
            "tasks": [{"id": 1, "title": "画面を直す", "status": "doing", "branch": "nexarch/team1/1", "cwd": str(tmp_path / "wt"), "runs": [{"cli": "claude", "model_label": "Claude sonnet"}]},
                      {"id": 2, "title": "裏側を直す", "status": "done", "branch": "nexarch/team1/2"}, {"id": 3, "title": "取り下げ", "status": "dropped"}]}


def test_team_parts_and_remote_team(me, tmp_path, monkeypatch):
    """チームは仕事ごとに枝・モデルを持つ。手元の枝は変わった数まで読み、ほかの機械で動くチームは、その機械と枝の名前だけ（数は null）。"""
    _repo(tmp_path / "wt", "nexarch/team1/1")
    subprocess.run(["git", "branch", "nexarch/team1", "main"], cwd=tmp_path / "wt", check=False)
    monkeypatch.setattr(teams, "load_all", lambda: [_team(me, tmp_path)])
    [item] = _items(me)
    assert (item["kind"], item["status"], item["machine"], item["model"], item["progress"]["done"], item["progress"]["total"]) == ("team", "running", "local", "Codex", 1, 2)
    assert [(part["title"], part["status"], part["model"], part["via"]) for part in item["parts"]] == [("画面を直す", "running", "Claude sonnet", "Claude Code"), ("裏側を直す", "done", None, None)]
    assert item["parts"][0]["branch"]["name"] == "nexarch/team1/1" and item["parts"][1]["branch"]["changes"] is None
    monkeypatch.setattr(teams, "load_all", lambda: [_team(me, tmp_path, machine="infer")])
    monkeypatch.setattr(team_git, "read", lambda *a, **k: pytest.fail("ほかの機械のチームの場所で git を呼んだ"))
    [item] = _items(me)
    assert item["machine"] == "infer" and {part["machine"] for part in item["parts"]} == {"infer"} and item["branch"] == {"repo": "my-app", "name": "nexarch/team1", "base": "main", "changes": None}
    assert _items(me + 999, admin=False) == [] == _items(me + 999)


def test_lent_team_and_secret_team(me, tmp_path, monkeypatch):
    """ほかの機械から任されたチームは管理者にだけ lent で出す。秘密の会話から作ったチームは、名前も仕事の題も出さない。"""
    monkeypatch.setattr(teams, "load_all", lambda: [_team(me, tmp_path, lent_to="b1", lent={"at": 1})])
    assert [item["kind"] for item in _items(me)] == ["lent"] and _items(me, admin=False) == []
    job = _chat(me, {}, secret=True, title=SAID)
    with SessionLocal() as db:
        origin = {"conversation_id": db.get(ChatMessage, job.idempotency_key).conversation_id}
    monkeypatch.setattr(teams, "load_all", lambda: [_team(me, tmp_path, origin=origin)])
    item = next(item for item in _items(me) if item["kind"] == "team")
    assert item["title"] == "秘密の会話のチーム" and {part["title"] for part in item["parts"]} == {"仕事 1", "仕事 2"}


def test_terminals_tell_working_from_waiting(me, monkeypatch):
    """端末は管理者にだけ見せる。返事を待っているだけの AI の CLI は、消さずに idle で出し、「待っている」には数えない。静かなエディターは出さない。道は出さない。"""
    row = {"alive": True, "pid": 0, "created_at": time.time(), "cwd": "/srv/private/my-app"}
    monkeypatch.setattr(manager, "list_sessions", lambda: [{**row, "id": ident, "program": program} for ident, program in (("a", "make"), ("b", "claude"), ("c", "node"), ("d", "vim"), ("e", "claude"))])
    monkeypatch.setattr(activity, "look", lambda: activity.Look({"a": "working", "b": "working", "c": "waiting", "d": "waiting", "e": "limited"}, {"b": "claude", "c": "codex", "e": "claude"}, Counter()))
    answer = work.collect(me, admin=True)
    assert {(item["id"], item["kind"], item["title"], item["status"]) for item in answer["items"]} == {
        ("terminal:a", "terminal", "make（my-app）", "running"), ("terminal:b", "code", "claude（my-app）", "running"),
        ("terminal:c", "code", "codex（my-app）", "idle"), ("terminal:e", "code", "claude（my-app）", "idle")}
    assert (answer["running"], answer["waiting"]) == (2, 0) and "上限" in json.dumps(answer, ensure_ascii=False)
    assert "/srv/private" not in json.dumps(answer) and _items(me, admin=False) == []


def test_git_is_reused_and_bounded(tmp_path, monkeypatch):
    """git は 60 秒使い回し、1 回の時間切れは 2 秒。時間を使い切ったら、残りは読まない。"""
    calls = []
    real = team_git.read
    monkeypatch.setattr(team_git, "read", lambda *a, **k: (calls.append(k["timeout"]), real(*a, **k))[1])
    repo = _repo(tmp_path / "r")
    assert branches.Reader().of(str(repo), "main") == {"repo": "r", "name": "feat/x", "base": "main", "changes": 1}
    count = len(calls)
    assert branches.Reader().of(str(repo), "main")["changes"] == 1 and len(calls) == count and set(calls) == {2}
    spent = branches.Reader()
    spent._until = 0
    assert spent.of(str(tmp_path)) is None and len(calls) == count
    assert branches.Reader().of(str(tmp_path / "無い")) is None


def test_one_broken_source_keeps_the_rest(me, monkeypatch):
    """1 つの元が壊れていても、ほかの作業は出る。形の壊れた会話の記録は、題を伏せて残す。"""
    monkeypatch.setattr(teams, "load_all", lambda: [{"壊れた": 1}])
    _chat(me, {"tools": [{"name": "task", "input": {"description": SAID}, "child": [SAID]}]}, title=SAID), _job("patents.survey", me, "調査")
    found = _items(me)
    assert {item["title"] for item in found} == {"作業", "調査"}


def test_outside_model_is_told(me):
    """機械の外で動くモデルは、機械を偽らず、どこの物か（via）を添える。"""
    _chat(me, {}, model="cloud:openrouter/vendor/model")
    [item] = _items(me)
    assert (item["machine"], item["via"]) == ("local", "OpenRouter")


def test_ask_times_and_links(me):
    """質問・許可で止まっている会話は、何を待っているかを ask に出す（命令の中身は出さない。秘密の会話は決まり文句だけ）。分かれた仕事は、始まりと終わりの時刻と、開く画面を持つ。"""
    now = time.time()
    _chat(me, {"mode": "code", "permissions": [{"status": "pending", "action": "bash", "resources": ["rm -rf /private/x"]}]})
    _chat(me, {"mode": "code", "tools": [{"id": "q", "name": "question", "status": "running", "input": {"questions": [{"question": "色はどれにしますか"}]}},
                                         {"id": "t", "name": "task", "status": "completed", "input": {"description": "調べる"}, "started_at": now - 60, "ended_at": now - 30}]})
    _chat(me, {"mode": "code", "tools": [{"id": "q", "name": "question", "status": "running", "input": {"questions": [{"question": SAID}]}}]}, secret=True)
    found = _items(me)
    assert {item["ask"] for item in found} == {"bash の許可を待っています", "色はどれにしますか", "答えを待っています"}
    assert "rm -rf" not in json.dumps(found) and SAID not in json.dumps(found, ensure_ascii=False)
    item = next(item for item in found if item["parts"])
    assert (item["parts"][0]["started_at"], item["parts"][0]["finished_at"], item["parts"][0]["to"], item["parts"][0]["ask"]) == (int(now - 60), int(now - 30), item["to"], None)


def test_finished_work_reaches_back_a_day_only_when_idle(me):
    """終わった物は、動いている物があれば 30 分以内の 3 件、無ければ 24 時間以内の 6 件。"""
    now = time.time()
    for index in range(8):
        _job("model.download", me, f"終わり {index}", status="succeeded", created_at=now - 9000, finished_at=now - 60 - index * 600)
    _job("model.download", me, "おととい", status="succeeded", created_at=now - 200_000, finished_at=now - 90_000)
    assert [item["title"] for item in _items(me)] == [f"終わり {index}" for index in range(6)]
    _job("model.download", me, "いま")
    assert [item["title"] for item in _items(me)] == ["いま", "終わり 0", "終わり 1", "終わり 2"]


def test_hung_disk_is_left_alone(me, tmp_path, monkeypatch):
    """外付けが固まり、フォルダの確認も返らないとき: 要約は返り、枝は null。同じディスクの 2 つ目の場所や次の要約では触らない（スレッドは 1 本のまま）。別の場所は読める。
    固まった場所が多くても、残るスレッドは上限まで。戻れば、休みの後にまた読む。"""
    gate, touched, real = threading.Event(), [], Path.is_dir

    def is_dir(self, **kwargs):
        if str(self).startswith("/Volumes/hung"):
            touched.append(str(self))
            gate.wait(20)
            return False
        return real(self, **kwargs)

    monkeypatch.setattr(Path, "is_dir", is_dir)
    monkeypatch.setattr(branches, "BUDGET_S", .3)
    try:
        began = time.monotonic()
        assert branches.Reader().of("/Volumes/hung/app") is None and time.monotonic() - began < 1
        assert branches.Reader().of("/Volumes/hung/app") is None and branches.Reader().of("/Volumes/hung/other") is None
        assert touched == ["/Volumes/hung/app"]
        monkeypatch.setattr(branches, "BUDGET_S", 5.0)
        repo = _repo(tmp_path / "r")
        assert branches.Reader().of(str(repo))["name"] == "feat/x"
        monkeypatch.setattr(branches, "BUDGET_S", .05)
        for index in range(branches.MAX_STUCK + 3):
            branches.Reader().of(f"/Volumes/hung{index}/app")
        assert len(touched) == branches.MAX_STUCK
    finally:
        gate.set()


def test_git_time_is_shared_by_the_calls(tmp_path, monkeypatch):
    """git の時間切れは、1 回ごとに満額ではなく、残りの時間を渡す（遅い git が 3 回続いても、決めた時間で終わる）。"""
    given = []

    def read(cwd, *args, timeout):
        given.append(timeout)
        time.sleep(.2)
        return "# branch.head x\n" if args[0] == "status" else str(tmp_path / ".git")

    monkeypatch.setattr(team_git, "read", read)
    monkeypatch.setattr(branches, "WORK_S", .5)
    branches.Reader().of(str(tmp_path), "main")
    assert given == sorted(given, reverse=True) and given[0] <= .5 and given[-1] <= .15


def test_reading_git_does_not_write_the_users_index(tmp_path):
    """git status は、見るついでに .git/index を書き直す。ホームが読んでも、利用者の索引は 1 バイトも・更新時刻も変わらない。"""
    repo = _repo(tmp_path / "r")
    index, later = repo / ".git" / "index", time.time() + 5
    os.utime(repo / "a.txt", (later, later))
    before = (index.read_bytes(), index.stat().st_mtime_ns, index.stat().st_ino)
    assert branches.Reader().of(str(repo))["changes"] == 1
    assert (index.read_bytes(), index.stat().st_mtime_ns, index.stat().st_ino) == before


def test_running_auto_is_drawn_where_it_runs(me, monkeypatch):
    """「自動」の会話・OpenCode・子エージェントは、実際に送った機械に描く。次の依頼の行き先（node_router.look）が別の機械でも、動いている作業は動かさない。
    始まる前の記録・終わった後の記録・ほかの用途の記録は使わず、そのときは look の答え。断られる依頼は、機械を決めない（空の文字）。"""
    monkeypatch.setattr(nodes, "get", lambda ident: INFER if ident == "infer" else None)
    now, next_one = time.time(), [node_router.Outlook(None, "m-here")]
    monkeypatch.setattr(node_router, "look", lambda model, usage, **_: next_one[0])
    child = {"id": "t1", "name": "task", "status": "running", "input": {"description": "調べる"}, "started_at": now - 5}
    code = _chat(me, {"mode": "code", "model_ref": "auto", "tools": [child]}, title="作る", created_at=now - 60)
    chat = _chat(me, {"model_ref": "auto"}, title="話す", created_at=now - 60)

    def seen() -> list[str]:
        rows = {row["id"]: row for row in _items(me)}
        return [rows[f"job:{code.id}"]["machine"], rows[f"job:{code.id}"]["parts"][0]["machine"], rows[f"job:{chat.id}"]["machine"]]

    assert seen() == ["local", "local", "local"]
    node_router.note_answer("opencode", "auto", "infer")
    assert seen() == ["infer", "local", "local"]
    node_router.note_answer("subagent", "auto", "infer")          # 子の依頼は、親とは別の用途で記録される
    assert seen() == ["infer", "infer", "local"]
    node_router.note_answer("assistant", "auto", "infer")
    assert seen() == ["infer", "infer", "infer"]
    next_one[0] = node_router.Outlook(INFER, "m-far")
    for usage in ("opencode", "subagent", "assistant"):
        node_router.note_answer(usage, "auto", "local")
    assert seen() == ["local", "local", "local"]
    monkeypatch.setattr(node_router, "_answers", {(usage, "auto"): (now - 600, "local", "") for usage in ("opencode", "subagent", "assistant")})
    assert seen() == ["infer", "infer", "infer"]
    next_one[0] = node_router.Outlook(None, "", "refuse")
    assert seen() == ["", "", ""]


def test_child_row_names_the_model_the_placement_switches_to(me, monkeypatch):
    """子の割り当てがモデルも選ぶとき、子の行のモデルは動くモデルの名前。終わった後の記録が無い・断られるときは出さない（親のモデルの名前を残さない）。割り当てが無ければ今までどおり。"""
    monkeypatch.setattr(nodes, "get", lambda ident: INFER if ident == "infer" else None)
    now, next_one, on = time.time(), [node_router.Outlook(INFER, "small")], [False]
    monkeypatch.setattr(node_router, "look", lambda model, usage, **_: next_one[0])
    monkeypatch.setattr(node_router, "placed_target", lambda usage, model: [("infer", "small")])
    monkeypatch.setattr(usage_placement, "wants_nodes", lambda usage: on[0] and usage == "subagent")
    going = {"id": "t1", "name": "task", "status": "running", "input": {"description": "調べる"}, "model": "controldeck/big", "started_at": now - 5}
    over = {**going, "id": "t2", "status": "completed", "started_at": now - 500, "ended_at": now - 400}
    code = _chat(me, {"mode": "code", "model_ref": "controldeck/big", "tools": [going, over]}, title="作る", created_at=now - 600)

    def seen() -> dict[str, str | None]:
        return {part["id"]: part["model"] for part in next(row for row in _items(me) if row["id"] == f"job:{code.id}")["parts"]}

    assert seen() == {"t1": "big", "t2": "big"}
    on[0] = True
    assert seen() == {"t1": "small", "t2": None}
    node_router.note_answer("subagent", "big", "infer", "other")          # 実際に送った記録が先
    assert seen() == {"t1": "other", "t2": None}
    node_router._answers.clear()  # noqa: SLF001
    next_one[0] = node_router.Outlook(None, "", "refuse")
    assert seen() == {"t1": None, "t2": None}
    monkeypatch.setattr(node_router, "placed_target", lambda usage, model: [("infer", model)])          # どの候補も同じ名前: 分かっている
    assert seen() == {"t1": "big", "t2": "big"}


def test_old_branch_is_marked(tmp_path, monkeypatch):
    """読み直せない間の枝は、前の値に stale: true を付ける（いまの値と見せない）。読めれば印は消える。"""
    repo, clock, real = _repo(tmp_path / "r"), [0.0], time.monotonic
    fresh = branches.Reader().of(str(repo))
    assert fresh["name"] == "feat/x" and "stale" not in fresh
    only_in(monkeypatch, branches, "time", monotonic=lambda: real() + clock[0])
    clock[0] = branches.KEEP_S + 1
    monkeypatch.setattr(branches, "_resting", lambda disk, now: True)
    assert branches.Reader().of(str(repo)) == {**fresh, "stale": True}
    monkeypatch.undo()
    monkeypatch.setattr(branches, "KEEP_S", 0.0)
    assert branches.Reader().of(str(repo)) == fresh
