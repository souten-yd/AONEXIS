"""Project Lab の「実行」を、ほかの機械で動かす（配る本体は偽物。test_work_uses.py と同じ）。

目的: 機械を選ぶと、そこで動いた答え（状態・終了コード・出力・機械の名前）が今までの実行の記録に入り、止められること。
  選ばないときは仕事の配り方に従い、支度の無いプロジェクトと、相手で動かすのに向かない物は、今までどおりこの機械で動くこと。
評価: 実行の API を呼び、配る本体へ渡った頼みと、返る記録・ログ・監査を見る。この機械の経路は、始めたことだけを記録する偽物に替える。
対象: feature:project-lab, file:backend/app/project_lab/far_runs.py, file:backend/app/project_lab/runs.py, api:POST /api/v1/project-lab/projects/{project_id}/runs,
  api:POST /api/v1/project-lab/projects/{project_id}/file-runs
根拠: 2026-12-28 の評価「Project Lab の『実行』に機械の選択が無い」。docs/distributed-work.md の「入口」。同じ観点の試験は無い（./deck.sh test-catalog で確認）。
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from app.models_mgmt.nodes import LOCAL_ID
from app.placement import store
from app.placement.choose import Choice
from app.placement.store import Setting
from app.project_lab import runs, service
from app.work import uses
from app.work.units import Result
from tests.conftest import CSRF_HEADERS
from tests.test_work_uses import away, project  # noqa: F401 - fixture

PROFILES = [
    {"id": "test", "label": "試験", "type": "test", "command": ["pytest", "-q"], "cwd": "web"},
    {"id": "site", "label": "画面", "type": "web", "command": ["python3", "-m", "http.server", "{port}"]},
    {"id": "env", "label": "環境", "type": "cli", "command": ["python3", "a.py"], "environment": {"MODE": "x"}},
    {"id": "venv", "label": "部品", "type": "cli", "command": [".venv/bin/python", "a.py"]},
]


@pytest.fixture
def lab(project, away, admin_client, monkeypatch):  # noqa: F811
    """実行できるプロジェクト。この機械で始めた実行は here に残る。"""
    here: list[str] = []
    (project / "a.py").write_text("print(1)\n")
    (project / ".controldeck" / "project.json").write_text(json.dumps({"schemaVersion": 1, "name": "app", "profiles": PROFILES}))
    monkeypatch.setattr(service, "project_root", lambda: project.parent)

    def local(db, *, profile_id, **_options):
        here.append(profile_id)
        raise runs.ProjectRunError("この機械で始めた")

    async def pick(_kind, _tasks=(), *, on=None, **_options):
        wanted = [on[0]] if on else away.machines
        return Choice(wanted, "one", "" if wanted else "使える機械がありません", {}), {"pc": {"name": "推論 PC"}, LOCAL_ID: {"name": "この機械"}}

    monkeypatch.setattr(runs, "_launch", local)
    monkeypatch.setattr(runs, "_resolve_executable", lambda command, *_: command)
    monkeypatch.setattr(uses.pick, "pick", pick)
    away.answers["pytest"] = Result(state="failed", exit_code=1, seconds=1, tail="1 failed")
    store.put("run", Setting())

    def start(target: str, on: str = ""):
        file = target.endswith(".py")
        return admin_client.post(f"/api/v1/project-lab/projects/app/{'file-runs' if file else 'runs'}", headers=CSRF_HEADERS,
                                 json={"path" if file else "profile_id": target, "on": on})

    start.client, start.here = admin_client, here
    yield start
    store.put("run", Setting())


def _end(client, run_id: int) -> dict:
    deadline = time.monotonic() + 10
    while (row := client.get(f"/api/v1/project-lab/runs/{run_id}").json())["status"] in ("QUEUED", "RUNNING"):
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return row


def test_a_file_runs_on_the_chosen_machine_and_answers_in_the_same_record(lab, away, project):  # noqa: F811
    away.answers["python3"] = Result(state="passed", exit_code=0, seconds=2, tail="結果 42")
    started = lab("a.py", "pc")
    assert started.status_code == 201 and started.json()["machine"] == "推論 PC"
    row = _end(lab.client, started.json()["id"])
    assert (row["status"], row["exitCode"], row["machine"], row["artifacts"]) == ("SUCCEEDED", 0, "推論 PC", [])
    top, units, options = away.calls[0]
    assert top == project and units[0].command == "python3 ./a.py" and units[0].changes and options["machines"] == ["pc"] and lab.here == []
    logs = lab.client.get(f"/api/v1/project-lab/runs/{row['id']}/logs").json()["logs"]
    assert logs.startswith("結果 42") and "この機械のプロジェクトには入れていません" in logs


def test_a_profile_runs_in_its_folder_and_a_failure_keeps_the_exit_code(lab, away):  # noqa: F811
    row = _end(lab.client, lab("test", "pc").json()["id"])
    assert (row["status"], row["exitCode"], row["error"]) == ("FAILED", 1, "") and away.calls[0][1][0].cwd == "web"


def test_without_a_choice_it_follows_the_placement(lab, away, project):  # noqa: F811
    """評価: 配り方が推論 PC を選べばそこへ、この機械を選ぶか支度が無ければ今までの経路へ。"""
    assert _end(lab.client, lab("a.py").json()["id"])["machine"] == "推論 PC"
    away.machines = [LOCAL_ID]
    assert lab("a.py").status_code == 409 and lab.here == ["file:a.py"]
    away.machines = ["pc"]
    (project / ".controldeck" / "work.json").unlink()                         # 支度の無いプロジェクトの写しには部品が無い
    assert lab("a.py").status_code == 409 and len(lab.here) == 2
    store.put("run", Setting(mode="fixed", machines=["pc"]))                  # 決めてあれば、支度が無くてもそこへ
    assert _end(lab.client, lab("a.py").json()["id"])["machine"] == "推論 PC"
    away.machines = []
    refused = lab("a.py")
    assert refused.status_code == 409 and "使える機械がありません" in refused.json()["detail"] and len(lab.here) == 2
    assert lab("a.py", LOCAL_ID).status_code == 409 and len(lab.here) == 3   # この機械を選んだとき


def test_what_only_runs_here_says_why(lab, away):  # noqa: F811
    detail = lab.client.get("/api/v1/project-lab/projects/app").json()["staysHere"]
    assert set(detail) == {"site", "env", "venv"} and "待ち受ける" in detail["site"]
    for target in detail:
        refused = lab(target, "pc")
        assert refused.status_code == 409 and refused.json()["detail"] == detail[target] and lab.here == []
        lab(target)
        assert lab.here.pop() == target
    assert away.calls == []


def test_a_folder_without_git_stays_here(lab, project, tmp_path, monkeypatch):  # noqa: F811
    plain = tmp_path / "other" / "app"
    plain.mkdir(parents=True)
    (plain / "a.py").write_text("print(1)\n")
    monkeypatch.setattr(service, "project_root", lambda: plain.parent)
    assert "git" in lab.client.get("/api/v1/project-lab/projects/app").json()["staysHere"][""]
    assert lab("a.py").status_code == 409 and lab.here == ["file:a.py"]


def test_it_shows_the_stage_and_can_be_stopped(lab, monkeypatch, tmp_path):  # noqa: F811
    """評価: 相手を起こしている間はその文が出力に出て、止めると Job も止まる。"""
    began, stopped = threading.Event(), threading.Event()

    async def slow(top, units, **options):
        report = uses.Report("w2", "run", str(top), tmp_path, [uses.run.Row(unit) for unit in units])
        report.machines["pc"] = {"id": "pc", "name": "推論 PC", "state": "opening", "said": "起こしています", "done": 0, "seconds": 0}
        options["on_change"](report)
        began.set()
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            stopped.set()
            raise

    monkeypatch.setattr(uses.run, "run", slow)
    row = lab("a.py", "pc").json()
    assert began.wait(5) and row["status"] == "RUNNING"
    assert lab.client.get(f"/api/v1/project-lab/runs/{row['id']}/logs").json()["logs"] == "推論 PC: 起こしています"
    assert "既に進行中" in lab("a.py", "pc").json()["detail"]
    ended = lab.client.post(f"/api/v1/project-lab/runs/{row['id']}/cancel", headers=CSRF_HEADERS).json()
    assert ended["status"] == "CANCELED" and stopped.wait(5)
