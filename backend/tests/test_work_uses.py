"""機械へ配る仕組みの使う所: Nexarch の確認・会話とリーダーの道具・ワークフローのノード（配る本体は偽物）。

目的: 確認のコマンドは、配り方がほかの機械を選んだときだけそこで動き、それ以外は今までどおりであること（合否・誤りの分け方・残りを流さない決まりを変えない）。
  道具とノードは、許可のある人の作業場所だけで動き、答えに機械の名前・終わった数・落ちた物の出力が入ること。
評価: 配る本体（work.run.run）を、コマンドの文字で答えを決める偽物に替え、頼んだ中身と、返った行・状態・Job・監査を見る。手元の確認は本物の小さなコマンドで、動いた跡のファイルを見る。
対象: feature:distributed-work, file:backend/app/work/uses.py, file:backend/app/addons/work_tools.py, file:backend/app/commander/team_checks.py, file:backend/app/commander/leader_mcp.py, file:backend/app/workflows/nodes.py
根拠: docs/distributed-work.md の「入口」。2026-12-28 利用者「自動で分散する方法と、手動で設定できる方法を持って」。同じ観点の試験は無い（./deck.sh test-catalog で確認）。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.addons import work_tools
from app.commander import leader_mcp, team_checks, teams
from app.database import SessionLocal
from app.home import summary
from app.jobs import service as jobs
from app.models import AuditLog, User
from app.models_mgmt.nodes import self_name
from app.placement import store
from app.placement.choose import Choice
from app.placement.store import Setting
from app.work import uses
from app.work.run import Report, Row, WorkError
from app.work.units import Result
from app.workflows import nodes, validation

PERMISSIONS = {"workflows.run", "project_lab.view", "project_lab.run"}


def git(folder, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args], cwd=folder, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path, monkeypatch):
    """支度のある git の作業場所。手元で動いた確認は ran.txt に跡を残す。"""
    folder = (tmp_path / "app").resolve()
    (folder / "web").mkdir(parents=True)
    (folder / "web" / "a.txt").write_text("a")
    (folder / ".gitignore").write_text(".controldeck/\nran.txt\n")
    git(folder.parent, "init", "-q", "app")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "1")
    (folder / ".controldeck").mkdir()
    (folder / ".controldeck" / "work.json").write_text('{"prepare": [{"command": "npm ci", "keep": ["node_modules"]}]}')
    monkeypatch.setattr(team_checks.workdir, "resolve_dir", lambda path: type(folder)(path).resolve(strict=True))
    return folder


@pytest.fixture
def away(tmp_path, monkeypatch):
    """偽の配る本体。推論 PC で動いたことにする。答えはコマンドの頭の語で決める。"""
    class Away:
        calls: list = []
        machines = ["pc"]
        refuse = ""
        answers = {"ok": Result(state="passed", exit_code=0, seconds=2, tail="12 passed"), "bad": Result(state="failed", exit_code=1, seconds=1, tail="1 failed: assert 1 == 2"),
                   "nomod": Result(state="failed", exit_code=1, tail="ModuleNotFoundError: No module named 'x'"), "none": Result(state="failed", exit_code=127, tail="not found"),
                   "late": Result(state="error", code="work_timeout", seconds=600, tail="..."), "box": Result(state="error", code="work_box", message="箱を作れません")}

    state = Away()
    state.calls = []
    (tmp_path / "runs").mkdir()

    async def run(top, units, **options):
        state.calls.append((top, units, options))
        if state.refuse:
            raise WorkError(state.refuse)
        report = Report("w1", options.get("kind", "run"), str(top), tmp_path / "runs", [Row(unit) for unit in units])
        report.machines["pc"] = {"id": "pc", "name": "推論 PC", "state": "ready", "said": "", "done": 0, "seconds": 0}
        for row in report.rows:
            word = row.unit.command.split()[0]
            row.machine, row.result = "pc", state.answers.get(word, state.answers["ok"])
            if row.unit.changes:
                (report.folder / row.unit.id).mkdir()
                (report.folder / row.unit.id / "changes.patch").write_text("+新しい行\n")
                row.result = row.result.model_copy(update={"files": ["log.txt", "changes.patch"]})
            row.state = row.result.state
            report.machines["pc"]["done"] += 1
            if options.get("on_change"):
                options["on_change"](report)
        report.ended = True
        return report

    async def pick(_kind, _units, **_options):
        return Choice(state.machines, "one", "", {}), {}

    async def listing():
        return [{"id": "local", "name": "司令塔"}, {"id": "pc", "name": "推論 PC"}]

    monkeypatch.setattr(uses.run, "run", run)
    monkeypatch.setattr(uses.pick, "pick", pick)
    monkeypatch.setattr(uses.machines, "listing", listing)
    store.put("check", Setting())
    yield state
    store.put("check", Setting())


def test_a_second_start_inside_does_not_take_the_loop_away(client):
    """評価: 動いている backend の中で別の起動が始まって終わっても、スレッドからの頼みは、動いているループへ届く。
    根拠: 2026-12-28 後から閉じたほうを覚えていて、配った仕事が「取り消し」になった（組を分けて流したときだけ落ちた）。"""
    from fastapi.testclient import TestClient

    from app.main import app

    async def where():
        return asyncio.get_running_loop()

    before = uses.on_loop(where())
    with TestClient(app):
        pass
    assert before.is_running() and uses.on_loop(where()) is before


HERE = "sh -c 'echo x >> ran.txt'"          # 手元で動いたら跡が残る


# ---- 確認 ----

@pytest.mark.parametrize("why", ["この機械に決めた", "git でない", "支度が無い", "行き先がこの機械だけ", "使える機械が無い", "検証の段が混ざる"])
def test_checks_stay_here_as_before_unless_the_placement_picks_another_machine(project, away, monkeypatch, tmp_path, why):
    """目的: 配らない場面では、確認が今までどおりこの機械で順に動き、落ちたら残りを流さないこと。
    評価: 場面ごとに、配る本体が呼ばれず、動いた跡・終了コード・機械の名前が残る。
    対象: file:backend/app/commander/team_checks.py
    根拠: 確認の合否は開発を進める判断なので、設定を足しただけで変わってはならない。"""
    folder = project
    if why == "この機械に決めた":
        store.put("check", Setting(mode="fixed", machines=["local"]))
    elif why == "git でない":
        folder = tmp_path / "plain"
        folder.mkdir()
    elif why == "支度が無い":
        (project / ".controldeck" / "work.json").unlink()
    elif why.startswith("行き先"):
        away.machines = ["local"]
    elif why.startswith("使える"):
        away.machines = []
    commands = [HERE, "false", HERE]
    if why == "検証の段が混ざる":
        monkeypatch.setattr(team_checks, "_run_lean", lambda entry, base: {"cmd": "lean", "exit_code": 0, "seconds": 0, "tail": ""})
        commands.insert(0, {"kind": "lean", "spec": "Spec.lean"})
    result = team_checks.run_commands(str(folder), commands)
    assert away.calls == [] and (folder / "ran.txt").read_text() == "x\n"
    assert result["status"] == "failed" and [row["exit_code"] for row in result["results"]][-2:] == [0, 1] and len(result["results"]) == len(commands) - 1
    assert {row["machine"] for row in result["results"]} == {self_name()}


def test_checks_run_on_the_chosen_machine_and_keep_the_shape_of_the_result(project, away):
    """目的: ほかの機械で動いた確認が、手元で動いたときと同じ形（コマンド・場所・終了コード・秒・出力の終わり）に機械の名前を足して返ること。
    評価: 場所つきの確認 2 つを頼み、送った仕事（場所・時間・支度・守る印・最初の不合格で止める）と、返った行・合否を見る。
    対象: file:backend/app/work/uses.py
    根拠: 画面・担い手への再挑戦の文・リーダーの判断が、この形を読んでいる。"""
    result = team_checks.run_commands(str(project), ["ok --all", {"command": "bad test", "cwd": "web"}], local_only=True)
    top, units, options = away.calls[0]
    assert (top, [(unit.command, unit.cwd, unit.timeout) for unit in units]) == (project, [("ok --all", ".", 600), ("bad test", "web", 600)])
    assert options["kind"] == "check" and options["local_only"] and options["fail_fast"] and options["prepare"]["c2"][0].command == "npm ci"
    assert result["status"] == "failed" and result["results"] == [
        {"cmd": "ok --all", "exit_code": 0, "seconds": 2, "tail": "12 passed", "machine": "推論 PC"},
        {"cmd": "bad test", "cwd": "web", "exit_code": 1, "seconds": 1, "tail": "1 failed: assert 1 == 2", "machine": "推論 PC"}]
    assert team_checks.run_commands(str(project), ["ok"])["status"] == "passed"
    assert not (project / "ran.txt").exists()
    late = team_checks.run_commands(str(project), ["late"])["results"][0]                  # 時間切れは、手元と同じ「-1 と理由」
    assert late["exit_code"] == -1 and "600 秒でタイムアウト" in late["tail"]


@pytest.mark.parametrize("command", ["nomod", "none", "box"])
def test_a_failure_that_smells_of_the_other_machine_is_confirmed_here_unless_the_machine_is_fixed(project, away, monkeypatch, command):
    """目的: 相手の機械に部品や道具が無いだけの失敗を、コードの不合格にしないこと。機械を決めてあるときは、黙ってこの機械で動かさないこと。
    評価: 自動ではこの機械で動かし直した結果になり、推論 PC に決めると、相手の答え（動かせないときは「実行できず」と理由）がそのまま返る。
    対象: file:backend/app/commander/team_checks.py
    根拠: 2026-11-29 確認のコマンドの誤りで担い手を 4 回まわした失敗。機械を決めたら黙って回さない（docs/distributed-work.md 1 節）。"""
    monkeypatch.setattr(team_checks, "_run_one", lambda cmd, cwd: {"cmd": cmd, "exit_code": 0, "seconds": 0, "tail": "here"})
    assert team_checks.run_commands(str(project), [command])["results"] == [{"cmd": command, "exit_code": 0, "seconds": 0, "tail": "here", "machine": self_name()}]
    store.put("check", Setting(mode="fixed", machines=["pc"]))
    fixed = team_checks.run_commands(str(project), [command])
    if command == "box":
        assert fixed["status"] == "error" and "推論 PC: 箱を作れません" in fixed["message"]
    else:
        assert fixed["status"] == "failed" and fixed["results"][0]["machine"] == "推論 PC"
    away.refuse = "使える機械がありません（推論 PC: 応答しません）"
    refused = team_checks.run_commands(str(project), [command])
    assert refused["status"] == "error" and "応答しません" in refused["message"]


def test_a_worktree_uses_the_preparation_of_the_main_folder_and_a_broken_one_does_not_stop_checks(project, away, tmp_path):
    """目的: 支度のファイルが git に入らないプロジェクトでも、チームの worktree の確認を配れること。支度の書き誤りで確認が止まらないこと。
    評価: worktree から頼むと元の作業場所の支度が渡る。壊れた支度なら、この機械で動く。
    対象: file:backend/app/work/uses.py
    根拠: この倉庫も .controldeck/ を git に入れない決まり。"""
    tree = tmp_path / "tree"
    git(project, "worktree", "add", "-q", "--detach", str(tree))
    assert team_checks.run_commands(str(tree), ["ok"])["results"][0]["machine"] == "推論 PC"
    assert away.calls[0][2]["prepare"]["c1"][0].command == "npm ci"
    (project / ".controldeck" / "work.json").write_text('{"prepare": [{"command": "npm ci"}]}')
    assert team_checks.run_commands(str(tree), [HERE])["results"][0]["machine"] == self_name() and len(away.calls) == 1
    with pytest.raises(WorkError, match="work.json"):
        uses.held(project)


def test_threads_hand_the_work_to_the_loop_of_the_backend(monkeypatch):
    """目的: 確認のスレッドから頼んでも、機械の覚えを持つ本体のループで動くこと。
    評価: ループを覚えさせ、別のスレッドから頼んだ処理が、そのループで動いて答えが返る。
    対象: file:backend/app/work/uses.py
    根拠: 機械の様子の覚えの鍵（asyncio.Lock）は、別のループと取り合うと壊れる。"""
    monkeypatch.setattr(uses, "_loop", None)
    monkeypatch.setattr(uses, "_thread", 0)

    async def where():
        return asyncio.get_running_loop(), threading.get_ident()

    async def main():
        uses.hold_loop()
        return asyncio.get_running_loop(), await asyncio.to_thread(lambda: uses.on_loop(where()))

    loop, (used, thread) = asyncio.run(main())
    assert used is loop and thread == threading.get_ident()
    assert uses.on_loop(where())[0] is not loop                  # 本体が止まった後・外では、その場で動く


# ---- 道具 ----

@pytest.fixture
def person(admin_client):
    with SessionLocal() as db:
        yield db, db.execute(select(User).where(User.username == "admin")).scalar_one()


def use(person, name, arguments, **options):
    db, user = person
    given = {"claims": {"project_id": "demo"}, "scope": None, "permissions": PERMISSIONS, **options}

    async def go():
        out = await work_tools.run(name, arguments, user=user, db=db, request=None, **given)
        while any(job.status in ("queued", "running") for job in jobs._jobs.values() if job.kind == uses.KIND):  # noqa: SLF001
            await asyncio.sleep(0.01)
        return out
    return asyncio.run(go())


def test_the_conversation_tool_runs_commands_and_answers_with_machines_and_counts(project, away, person, monkeypatch):
    """目的: 会話の道具で頼むと Job になり、答えに機械・終わった数・落ちた物の出力・差分が入り、持ち主だけが後から見られること。頼みは監査に残ること。
    評価: 通る頼みと落ちる頼みの答え、Job の状態と進み具合、ホームの一覧、ほかの人からの見え方、監査の中身を見る。
    対象: file:backend/app/addons/work_tools.py, file:backend/app/home/summary.py
    根拠: docs/distributed-work.md「会話・管制室・Jobs には、今と同じ Job として出る（機械の名前と、終わった数/全部の数）」。"""
    monkeypatch.setattr(work_tools.project_lab, "resolve_project", lambda pid: project)
    good = use(person, work_tools.RUN_TOOL, {"commands": ["ok 1", "ok 2"], "on": "推論 PC", "spread": "many", "changes": True})
    assert (good["state"], good["done"], good["total"], good["failed"]) == ("passed", 2, 2, 0) and good["machines"] == [{"name": "推論 PC", "done": 2, "seconds": 0}]
    assert good["changes"] == "+新しい行\n" * 2 and away.calls[0][2]["machines"] == ["pc"] and away.calls[0][2]["spread"] == "many"
    bad = use(person, work_tools.RUN_TOOL, {"commands": ["ok", "bad"]})
    assert bad["state"] == "failed" and bad["reason"] == "2 件のうち 1 件が通りませんでした" and bad["units"][0]["output"].startswith("1 failed") and away.calls[1][2]["machines"] is None
    job = jobs.get(bad["job_id"])
    assert (job.status, job.progress["completed"], job.progress["total"], job.progress["machines"]) == ("failed", 2, 2, "推論 PC")
    assert use(person, work_tools.STATUS_TOOL, {"job_id": bad["job_id"], "wait_s": 0})["state"] == "failed"
    db, user = person
    assert bad["job_id"] in [row["id"] for row in asyncio.run(summary._jobs(user))["items"]]  # noqa: SLF001
    with pytest.raises(LookupError):
        asyncio.run(uses.follow(bad["job_id"], owner=user.id + 1, wait=0))
    db.expire_all()
    row = db.execute(select(AuditLog).where(AuditLog.action == "work.run").order_by(AuditLog.id.desc())).scalars().first()
    assert json.loads(row.metadata_json)["commands"] == ["ok", "bad"] and row.resource_id == bad["job_id"]


def test_named_jobs_and_folders_bring_only_the_preparation_they_need(project, away, person, monkeypatch):
    """目的: 決まりにある仕事の名前で頼むと、決まりどおりに小分けされ、フォルダを決めたコマンドは、そこに要る支度だけで動くこと。
    評価: work.json の仕事を名前で、コマンドを web フォルダと一番上で頼み、送った仕事・場所・支度を見る。知らない名前・両方書いた頼みは理由つきで断る。
    対象: file:backend/app/work/uses.py
    根拠: 部品の用意は数分かかることがあり、関係の無い場所の分まで作ると、短いコマンドが待たされる。"""
    monkeypatch.setattr(work_tools.project_lab, "resolve_project", lambda pid: project)
    (project / "tests").mkdir()
    for name in ("a", "b", "c"):
        (project / "tests" / f"test_{name}.py").write_text("")
    (project / ".controldeck" / "work.json").write_text(json.dumps({
        "prepare": [{"name": "py", "command": "pip", "cwd": "tests", "keep": [".venv"]}, {"name": "web", "command": "npm ci", "cwd": "web", "keep": ["web/node_modules"]}],
        "jobs": {"unit": {"command": "ok {files}", "uses": ["py"], "split": {"glob": "tests/test_*.py", "size": 2}}}}))
    assert use(person, work_tools.RUN_TOOL, {"jobs": ["unit"], "spread": "many"})["total"] == 2
    assert [unit.command for unit in away.calls[0][1]] == ["ok tests/test_a.py tests/test_b.py", "ok tests/test_c.py"]
    assert [one.command for one in away.calls[0][2]["prepare"]["unit.1"]] == ["pip"]
    use(person, work_tools.RUN_TOOL, {"commands": ["ok"], "cwd": "web"})
    assert away.calls[1][1][0].cwd == "web" and [one.command for one in away.calls[1][2]["prepare"]["c1"]] == ["npm ci"]
    use(person, work_tools.RUN_TOOL, {"commands": ["ok"]})
    assert [one.command for one in away.calls[2][2]["prepare"]["c1"]] == ["pip", "npm ci"]
    assert "その名前の仕事はありません: lint（unit）" in use(person, work_tools.RUN_TOOL, {"jobs": ["lint"]})["reason"]
    for wrong in ({"jobs": ["unit"], "commands": ["ok"]}, {"jobs": ["unit"], "cwd": "web"}, {"commands": ["ok"], "cwd": "../x"}):
        with pytest.raises(HTTPException):
            use(person, work_tools.RUN_TOOL, wrong)
    assert len(away.calls) == 3


def test_the_conversation_tool_refuses_what_it_should_not_run(project, away, person, monkeypatch):
    """目的: 権限の無い人・知らない引数・外の場所・無い機械を断り、理由が読めること。断った頼みは 1 つも動かないこと。
    評価: それぞれの断りの番号と文、配る本体が呼ばれていないことを見る。
    対象: file:backend/app/addons/work_tools.py
    根拠: AGENTS.md「API は必ず認証・権限を検証する」。"""
    monkeypatch.setattr(work_tools.project_lab, "resolve_project", lambda pid: project)

    def refused(name, arguments, **options):
        with pytest.raises(HTTPException) as caught:
            use(person, name, arguments, **options)
        return caught.value.status_code

    ask = {"commands": ["ok"]}
    assert refused(work_tools.RUN_TOOL, ask, permissions={"workflows.run", "project_lab.view"}) == 403
    assert [refused(work_tools.RUN_TOOL, {**ask, **extra}) for extra in ({"env": {"A": "1"}}, {"wait_s": 9999}, {"spread": "all"}, {"commands": []})] == [422] * 4
    assert refused(work_tools.RUN_TOOL, ask, claims={}) == 422
    assert refused(work_tools.STATUS_TOOL, {"job_id": "nothing"}) == 404
    assert work_tools.definitions({"project_lab.view"}, worker=False) == [] and away.calls == []
    for arguments, reason in (({"commands": ["ok"], "on": "知らない機械"}, "選べるのは 司令塔・推論 PC"), ({"commands": ["ok 'x"]}, "引用符")):
        assert reason in use(person, work_tools.RUN_TOOL, arguments)["reason"]
    assert away.calls == []


def test_a_team_worker_runs_only_in_its_own_folder_and_keeps_the_closed_mark(project, away, person, monkeypatch):
    """目的: チームの担い手は自分の仕事の作業場所だけで動かせ、守る資料のチームの印が配る先まで届くこと。
    評価: ほかのプロジェクトを名指ししても自分の worktree で動き、印が渡る。引数の形にもプロジェクトの欄が無い。
    対象: file:backend/app/addons/work_tools.py
    根拠: 担い手の鍵はチームと仕事に縛る決まり（agent_mcp.worker_scope）。"""
    team = {"id": "t1", "local_only": True, "workdir": "/nowhere", "tasks": [{"id": 3, "cwd": str(project)}]}
    monkeypatch.setattr(teams, "_load", lambda: [team])
    out = use(person, work_tools.RUN_TOOL, {"commands": ["ok"], "project_id": "other"}, claims={}, scope={"team": "t1", "task": 3, "readonly": False})
    assert out["state"] == "passed" and away.calls[0][0] == project and away.calls[0][2]["local_only"] is True
    assert "project_id" not in work_tools.definitions(PERMISSIONS, worker=True)[0]["inputSchema"]["properties"]


def test_the_leader_tool_runs_in_the_team_folder_and_sees_only_its_own_jobs(project, away, admin_client, monkeypatch):
    """目的: リーダーがチームのブランチでコマンドを配れ、ほかのチームの頼みは見えないこと。確認の結果にも機械の名前が入ること。
    評価: work_run の答えと、別のチームからの work_status、run_checks の行を見る。
    対象: file:backend/app/commander/leader_mcp.py
    根拠: リーダーの口は token のチームだけに縛る決まり（leader_mcp の冒頭）。"""
    team = {"id": "t1", "local_only": False, "workdir": str(project), "tasks": [], "git": {"enabled": False, "checked": True, "team_wt": str(project)}}
    monkeypatch.setattr(leader_mcp, "_read", lambda team_id: {**team, "id": team_id})
    monkeypatch.setattr(leader_mcp, "ensure_git", lambda team_id: team["git"])
    monkeypatch.setattr(leader_mcp, "_workdir", lambda team: project)
    monkeypatch.setattr(leader_mcp, "_mutate", lambda team_id, change: change({"tasks": [], "timeline": []}))
    monkeypatch.setattr(leader_mcp, "clean_checks", lambda value: (list(value or []), []))
    out = leader_mcp.tool_work_run("t1", {"commands": ["ok 1", "bad 2"], "on": "here"})
    assert out["state"] == "failed" and out["total"] == 2 and away.calls[0][2]["machines"] == ["local"]
    assert leader_mcp.tool_work_status("t1", {"job_id": out["job_id"], "wait_s": 0})["state"] == "failed"
    for refused in (lambda: leader_mcp.tool_work_status("t2", {"job_id": out["job_id"], "wait_s": 0}), lambda: leader_mcp.tool_work_run("t1", {"commands": []}),
                    lambda: leader_mcp.tool_work_run("t1", {"commands": ["ok"], "shell": True})):
        with pytest.raises(leader_mcp.ToolError):
            refused()
    assert leader_mcp.tool_run_checks("t1", {"where": "team", "commands": ["ok"]})["results"][0]["machine"] == "推論 PC"
    assert {"work_run", "work_status"} <= {tool["name"] for tool in leader_mcp.tool_defs()} & set(leader_mcp.TOOLS)


# ---- ワークフロー ----

def node(project, monkeypatch, **config):
    monkeypatch.setattr(nodes, "_resolve_cwd", lambda config, ctx: str(project))
    return asyncio.run(nodes.node_work_run({"cwd": "app", **config}, {"up": {"output": {"name": "ok 3"}}}))


def test_the_workflow_node_runs_each_line_and_reports_failures_as_chosen(project, away, monkeypatch):
    """目的: ノードが 1 行に 1 つのコマンドを配り、落ちたときは選んだとおり（値で返す・ここで失敗にする）になり、動かせないときは必ず失敗になること。
    評価: 行の数・上流の値・機械・進み具合と、落ちたとき・動かせないときの返り値と失敗の種類を見る。
    対象: file:backend/app/workflows/nodes.py
    根拠: 落ちた試験で分岐するフローと、落ちたら止めるフローの両方がある。"""
    told = []
    monkeypatch.setattr(nodes, "report_progress", lambda *said: told.append(said))
    out = node(project, monkeypatch, commands="ok 1\n\n {{up.name}} \n", machine="pc", spread="many", timeout=30)
    assert [(unit.command, unit.timeout) for unit in away.calls[0][1]] == [("ok 1", 30), ("ok 3", 30)] and away.calls[0][2]["machines"] == ["pc"]
    assert (out["ok"], out["machines"], out["done"], out["total"], out["exit_code"], out["output"]) == (True, "推論 PC", 2, 2, 0, "12 passed")
    assert told[-1] == ("推論 PC で動かしています", 2, 2)
    bad = node(project, monkeypatch, commands="ok\nbad")
    assert (bad["ok"], bad["failed"], bad["exit_code"]) == (False, 1, 1) and bad["output"].startswith("1 failed")

    def fails(**config):
        with pytest.raises(nodes.NodeError) as caught:
            node(project, monkeypatch, **config)
        return caught.value.code, caught.value.retryable, str(caught.value)

    code, again, said = fails(commands="ok\nbad", stop_on_failure=True)
    assert (code, again) == ("WORK_FAILED", False) and "2 件のうち 1 件" in said
    assert fails(commands="box")[0] == "WORK_NOT_RUN" and fails(commands=" \n ")[0] == "WORK_NOT_STARTED"
    assert "選べるのは" in fails(commands="ok", machine="無い機械")[2]
    ran = len(away.calls)
    assert "鍵" in fails(commands="ok {{secrets.API_KEY}}")[2] and len(away.calls) == ran      # 鍵は、記録とほかの機械へ残るので渡さない


def test_the_workflow_node_is_declared_everywhere_and_closed_to_protected_data(admin_client):
    """目的: ノードが一覧・必須の検査・副作用・単体アプリの断りに載り、守るデータを読んだ後では動かないこと。
    評価: 空の設定の検査の指摘と、宣言の中身、守るデータの後に使ってよいノードの表を見る。
    対象: file:backend/app/workflows/node_metadata.py, file:backend/app/workflows/validation.py
    根拠: 実行の可否は backend を正とする（node_metadata の冒頭）。"""
    from app.flow_app import portable
    from app.workflows.node_metadata import metadata_by_type

    item = metadata_by_type()["work.run"]
    assert item["security"]["allowed_in_generated_app"] is False and "work.run" in portable.NON_PORTABLE_REASONS
    assert {"commands", "cwd"} == set(validation.REQUIRED_KEYS["work.run"]) and "work.run" not in nodes.PROTECTED_SAFE_NODES
