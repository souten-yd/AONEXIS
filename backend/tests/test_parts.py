"""1 つのコードの 2 つの形（全部・貸す専用。docs/design-one-code.md）。

目的: 貸す専用の形が、要る口だけを持ち、要らない部品を読み込まないこと。つながっている機械が画面の道を使ったら、その分だけ読み込んで答えること。控えの機械は貸す専用にならないこと。
評価: 貸す専用の形は別のプロセスで本物のアプリを起動の仕事ごと動かし、口の返事と、読み込まれた部品（sys.modules）を見る。表は、書いてある部品と道が本物と合うかを見る。
対象: feature:platform-core, file:backend/app/parts.py, file:backend/app/main.py, file:backend/app/addons/desk.py, file:backend/app/jobs/service.py
根拠: 2026-12-28 利用者「不要機能を無効化するなどで軽量化しつつ、同じ部品を使いまわせないか」。計った値は docs/design-one-code.md。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.routes_of import routes_of

BACKEND = Path(__file__).resolve().parents[1]
# 貸す専用の形のメモリを決めている、読み込まないはずの重い部品（numpy だけで 4 MB、知識・会話・Workflow・ニュースで 60 MB ほど）
HEAVY = ("numpy", "PIL", "alembic", "webauthn", "app.knowledge.store", "app.workflows.engine", "app.workflows.chat_persist", "app.project_lab.runs",
         "app.news.service", "app.patents.store", "app.monitoring.fan_control", "app.alerts.engine", "app.standby.link", "app.addons.at")

START = """
import json, sys, time
from app.bootstrap import create_admin, init_db, seed_roles
import subprocess
if "--ready" not in sys.argv:        # DB を先に別のプロセスで作る（ふだんの起動と同じ、DB がある形にする）
    init_db()
    from app.database import SessionLocal
    from app.models import ProjectRun
    with SessionLocal() as db:
        seed_roles(db)
        create_admin(db, "owner", "correct horse battery staple")
        for status in {runs}:
            db.add(ProjectRun(project_id="x", profile_id="p", profile_type="command", status=status, unit_name=status))
        if {left}:
            from app.models import Workflow, WorkflowExecution
            flow = Workflow(name="x", definition_json="{{}}")
            db.add(flow)
            db.flush()
            db.add(WorkflowExecution(workflow_id=flow.id, status="RUNNING", context_json="{{}}"))
        db.commit()
    sys.exit(subprocess.run([sys.executable, *sys.orig_argv[1:], "--ready"]).returncode)
from fastapi.testclient import TestClient
from app import parts
from app.main import app
from app.security.deps import ACTING, Acting

async def borrowed(scope, receive, send):      # 許可を確かめた後の、ほかの機械の要求（addons/desk.py が付ける印）
    names = [] if scope["type"] == "lifespan" else [k for k, _ in scope["headers"]]
    if b"x-borrowed" in names:
        scope = {{**scope, ACTING: Acting(1, "mac")}}
    if b"x-inside" in names:                    # この機械の中のプログラムの要求
        scope = {{**scope, "client": ("127.0.0.1", 1)}}
    await app(scope, receive, send)

loaded = lambda *names: [name for name in names if name in sys.modules]
get = lambda path, **headers: client.get("/api/v1" + path, headers=headers)
out = {{"lends": parts.lends()}}
with TestClient(borrowed) as client:
{body}
print("RESULT" + json.dumps(out, ensure_ascii=False))
"""


def run(tmp_path: Path, body: str, *, form: str = "lend", runs: tuple[str, ...] = (), left: bool = False, prepare=None) -> dict:
    data = tmp_path / "data"
    data.mkdir()
    if prepare:
        prepare(data)
    (tmp_path / "config.yaml").write_text(f"data_dir: {data}\nserver: {{form: {form}}}\nfiles: {{allowed_roots: [{tmp_path}], mount_roots: []}}\n", encoding="utf-8")
    env = {**os.environ, "HOME": str(tmp_path), "CONTROL_DECK_CONFIG": str(tmp_path / "config.yaml"), "CONTROL_DECK_ISOLATED": "1", "CONTROL_DECK_NO_DEVDATA": "1"}
    for name in ("CONTROL_DECK_DB_URL", "CONTROL_DECK_FORM"):
        env.pop(name, None)
    code = START.format(body="\n".join("    " + line for line in body.strip().splitlines()), runs=list(runs), left=left)
    (tmp_path / "start.py").write_text(code, encoding="utf-8")
    done = subprocess.run([sys.executable, str(tmp_path / "start.py")], cwd=BACKEND, env={**env, "PYTHONPATH": str(BACKEND)}, capture_output=True, text=True, timeout=120, check=False)
    line = next((line for line in done.stdout.splitlines() if line.startswith("RESULT")), None)
    assert line, done.stderr[-3000:]
    return {**json.loads(line[6:]), "log": done.stderr}


def test_lend_keeps_the_lending_entries_and_does_not_load_the_rest(tmp_path):
    """目的: 貸す口は動き、画面と重い部品は無いこと。司令塔が 30 秒ごとに様子を聞いても、軽いままであること。
    評価: 口の返事と sys.modules。様子（node）を聞いた後にもう一度見る。対象: file:backend/app/parts.py, api:GET /api/v1/llm/v1/node, file:backend/app/models_mgmt/node_status.py。"""
    out = run(tmp_path, f"""
out["heavy"] = loaded(*{HEAVY!r})
out["screen"] = client.get("/").json()["detail"]
out["codes"] = {{path: get(path).status_code for path in ("/health", "/llm/v1/models", "/llm/v1/node", "/files/roots", "/news/articles", "/patents/cases", "/workflows", "/chat/conversations", "/nothing")}}
key = client.post("/api/v1/auth/login", json={{"username": "owner", "password": "correct horse battery staple"}}, headers={{"X-Requested-With": "ControlDeck"}})
key = client.post("/api/v1/models/llm-gateway/key", headers={{"X-Requested-With": "ControlDeck"}}).json()["api_key"]
node = get("/llm/v1/node", Authorization=f"Bearer {{key}}")
out["node"] = [node.status_code, node.json()["schema"], node.json()["in_use"]]
out["own"] = get("/chat/conversations").status_code
out["after"] = loaded(*{HEAVY!r})
""")
    assert out["lends"] and out["heavy"] == [] and out["after"] == []
    assert "画面はありません" in out["screen"]
    # 無い口は 404。会話の口も、つながっている機械の要求でなければ（ログインしていても）読み込まない。ゲートウェイの 503 は、鍵をまだ作っていないから
    assert out["codes"] == {"/health": 200, "/llm/v1/models": 503, "/llm/v1/node": 503, "/files/roots": 401,
                            "/news/articles": 404, "/patents/cases": 404, "/workflows": 404, "/chat/conversations": 404, "/nothing": 404}
    assert out["own"] == 404
    assert out["node"][:2] == [200, "controldeck-node/1"] and not any("確かめられない" in why for why in out["node"][2])
    assert "Traceback" not in out["log"]


def test_a_connected_machine_loads_only_what_it_uses(tmp_path):
    """目的: 許可を確かめた後の要求だけが読み込みの引き金になり、使った道の分だけ増えること。
    評価: 会話の一覧を頼むと会話の口が答え、その見張りが動き、Project Lab はまだ読み込まれない。2 度目は読み込みの記録が増えない。対象: file:backend/app/parts.py。"""
    from app import parts

    out = run(tmp_path, """
out["first"] = get("/chat/conversations", **{"x-borrowed": "1"}).status_code
out["chat"] = loaded("app.workflows.chat_persist", "app.project_lab.runs")
out["loops"] = sorted({task.get_coro().__qualname__ for task in app.state.loops} & {"only_active", "orphan_watch_loop"})
out["again"] = get("/chat/conversations", **{"x-borrowed": "1"}).status_code
out["lab"] = get("/project-lab/projects", **{"x-borrowed": "1"}).status_code
out["view"] = client.get("/project-view/r/1/none/", headers={"x-borrowed": "1"}).status_code
out["other"] = get("/project-labs", **{"x-borrowed": "1"}).status_code
out["left"] = [route.path for route in app.router.routes if isinstance(route, parts.Later)]
""")
    assert (out["first"], out["again"], out["lab"], out["other"]) == (200, 200, 200, 404)
    assert out["chat"] == ["app.workflows.chat_persist"] and out["loops"] == ["only_active"]
    assert out["view"] in (403, 404) and out["left"] == ["/addon-frame", "/commander", "/workflows", parts.TOOLS]       # Add-on の画面の中継も、借りた機械が画面を出すまで読み込まない
    assert out["log"].count("/api/v1/chat を読み込みました") == 1


def test_the_consoles_of_a_lending_machine_can_be_listed(tmp_path):
    """目的: 手元の Nexarch の画面に、貸す専用の機械で動く CLI も並ぶこと（2 つの枝を合わせると、口が無くて 404 になった）。
    評価: つながった機械の要求では一覧が返り、外からの要求では今までどおり 404。リーダーの口は、読み込む前から同じに答える。対象: file:backend/app/parts.py, file:backend/app/addons/desk.py。"""
    out = run(tmp_path, """
out["outside"] = get("/commander/consoles").status_code
out["leader"] = get("/commander/leader-mcp").status_code
out["far"] = [get(path, **{"x-borrowed": "1"}).status_code for path in ("/commander/clis", "/commander/consoles")]
out["leader_after"] = get("/commander/leader-mcp").status_code
""")
    assert out["outside"] == 404 and out["far"] == [200, 200] and out["leader"] == out["leader_after"]


def test_the_tools_entry_loads_for_programs_on_this_machine(tmp_path):
    """目的: 任されたチームや OpenCode が使う道具の口が、貸す専用の形でも使えること。使わない間は、連れて来る知識の部品（11 MB）を持たないこと。
    根拠: 2026-12-28 道具の口が常に付くようになり、貸す専用の形が 103 → 114 MB に太った（docs/design-one-code.md）。
    評価: 外からの要求と鍵の無い要求では読み込まずに 404。中からの鍵つきの要求で読み込み、違う鍵は口が 401 で断る。対象: file:backend/app/parts.py, file:backend/app/addons/agent_mcp.py。"""
    out = run(tmp_path, """
ask = lambda **headers: [get("/addons/agent-mcp/tools", **headers).status_code, loaded("app.addons.agent_mcp", "app.knowledge.store")]
out["outside"] = ask(Authorization="Bearer x")
out["no_key"] = ask(**{"x-inside": "1"})
out["inside"] = ask(Authorization="Bearer x", **{"x-inside": "1"})
from app.addons.agent_mcp import issue_opencode_token
out["real"] = ask(Authorization="Bearer " + issue_opencode_token(1, "t"), **{"x-inside": "1"})
""")
    assert out["outside"] == out["no_key"] == [404, []]
    assert out["inside"][0] == 401 and out["inside"][1] and out["real"][0] == 200


def test_loading_survives_a_request_that_gives_up(monkeypatch):
    """目的: 読み込みを待つ要求が途中でやめても・同時に何件来ても、口と常駐の仕事が 1 回だけ付くこと。失敗した読み込みは、次の要求でやり直すこと。
    評価: 偽の部品を遅く読み込ませ、1 件を取り消し、残りを同時に待つ。1 回目の読み込みは失敗させる。対象: file:backend/app/parts.py。"""
    import asyncio
    import time

    from fastapi import APIRouter, FastAPI

    from app import parts

    calls: list[str] = []

    async def forever():
        calls.append("loop")
        await asyncio.sleep(60)

    def load(where):
        calls.append(where)
        time.sleep(0.05)
        if calls == ["x:router"]:
            raise ImportError("1 回目だけ失敗")
        return forever if where == "x:loop" else APIRouter()

    async def scenario():
        app = FastAPI()
        app.state.here, app.state.loops = set(), []
        later = parts.Later(app, "/x")
        app.router.routes.append(later)
        with pytest.raises(ImportError):
            await later.ready()
        calls.clear()
        calls.append("2 回目")
        gave_up = asyncio.create_task(later.ready())
        await asyncio.sleep(0.01)
        gave_up.cancel()
        await asyncio.gather(later.ready(), later.ready())
        await asyncio.sleep(0)
        assert later not in app.router.routes and len(app.state.loops) == 1 and calls.count("loop") == 1
        for task in app.state.loops:
            task.cancel()

    monkeypatch.setattr(parts, "ROUTERS", (parts.Router("x:router", "/x"),))
    monkeypatch.setattr(parts, "LOOPS", (parts.Loop("x:loop", "/x"),))
    monkeypatch.setattr(parts, "load", load)
    asyncio.run(scenario())


def test_a_run_left_by_the_last_start_is_watched_before_anyone_asks(tmp_path):
    """目的: 起動し直す前から動いている Project Lab の実行を、だれも画面を開かなくても見張ること（見張らないと「使用中」のままになり、この機械が眠れない）。
    評価: 動いている記録がある DB で起こすと、頼まれる前に Project Lab が読み込まれる。終わった記録だけなら読み込まれない。対象: file:backend/app/parts.py。"""
    body = """
for _ in range(100):
    if loaded("app.project_lab.runs"): break
    time.sleep(0.05 if {wait} else 0.01)
out["loaded"] = loaded("app.project_lab.runs")
"""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    assert run(tmp_path / "a", body.replace("{wait}", "True"), runs=("SUCCEEDED", "RUNNING"))["loaded"] == ["app.project_lab.runs"]
    assert run(tmp_path / "b", body.replace("{wait}", "False"), runs=("SUCCEEDED",))["loaded"] == []


@pytest.mark.parametrize("form", ["lend", "full"])
def test_a_workflow_left_running_is_settled_in_both_forms(tmp_path, form):
    """目的: 途中で落ちて「実行中」のまま残った Workflow が、どちらの形でも締まり、しかも貸す専用の形を軽いままにすること。
    評価: 残った行を作って起こす。貸す専用は、つながった機械が初めて Workflow を使った時の答えより前に締まる。対象: file:backend/app/parts.py, file:backend/app/main.py。"""
    out = run(tmp_path, """
from app.database import SessionLocal
from app.models import WorkflowExecution
def status():
    with SessionLocal() as db:
        return [row.status for row in db.query(WorkflowExecution)]
out["before"], out["engine"] = status(), loaded("app.workflows.engine")
out["code"] = get("/workflows", **{"x-borrowed": "1"}).status_code
out["after"] = status()
""", form=form, left=True)
    assert out["after"] == ["FAILED"] and (out["before"], out["engine"]) == ((["RUNNING"], []) if form == "lend" else (["FAILED"], ["app.workflows.engine"]))


def test_a_machine_in_a_standby_pair_stays_full(tmp_path):
    """目的: 控えの組にいる機械に貸す専用と書いても、代わりを務められる全部の形で起き、理由が記録に残ること。
    評価: 相手のいる standby.json を置いて起こす。対象: file:backend/app/parts.py, file:backend/app/standby/role.py。"""
    out = run(tmp_path, 'out["codes"] = get("/workflows").status_code',
              prepare=lambda data: (data / "standby.json").write_text(json.dumps({"role": "active", "epoch": 1, "instance_id": "a", "peer": {"node": "pc"}}), encoding="utf-8"))
    assert out["lends"] is False and out["codes"] == 401
    assert "全部の形で起動します" in out["log"]


def test_the_table_matches_the_real_parts():
    """目的: 表に書いた部品がどれも在り、初めて使われたときに読む道が、その口の本当の道と合い、ほかの機械に開けた道（desk の ROUTES）が貸す専用の形でも全部答えられること。
    評価: 表の全部の行を本物から取り出し、道の始まりを比べる。対象: file:backend/app/parts.py, file:backend/app/addons/desk.py。"""
    from app import parts
    from app.addons import desk

    rows = {row: {route.path for route in routes_of(parts.load(row.where).routes)} for row in (*parts.ROUTERS, *parts.OPENCODE)}
    assert all(callable(parts.load(row.where)) for row in parts.LOOPS)
    for row, paths in rows.items():
        assert row.lend in ("", parts.NOW) or any(f"{path}/".startswith(f"{row.lend}/") for path in paths), row.where
    served = {path.split("/")[1] for row, paths in rows.items() if row.lend == parts.NOW for path in paths} | {row.lend[1:] for row in rows if row.lend.startswith("/")}
    asked = {path.split("/")[0] for _kind, _method, path, _pattern in desk._TABLE}
    assert asked <= served
    assert {row.lend for row in parts.LOOPS} <= {row.lend for row in rows}


@pytest.mark.parametrize("lends", [False, True])
def test_jobs_of_parts_that_are_not_loaded_are_kept(client, monkeypatch, lends):
    """目的: 全部の形で止まった Job の続きの記録を、貸す専用の形の起動が捨てないこと（全部の形では、知らない種類は今までどおり捨てる）。
    評価: 登録の無い種類の記録を置いて集める。対象: file:backend/app/jobs/service.py。"""
    import time

    from app import parts
    from app.database import SessionLocal
    from app.jobs import service as jobs
    from app.models import Job

    job_id = f"{'a' * 31}{int(lends)}"
    with SessionLocal() as db:
        db.merge(Job(id=job_id, kind="gone.kind", title="t", status="interrupted"))
        db.commit()
    path = jobs._resume_dir() / f"{job_id}.json"
    path.write_text(json.dumps({"schema": 1, "kind": "gone.kind", "title": "t", "params": {}, "owner_user_id": None, "attempts": 0, "created_at": time.time()}), encoding="utf-8")
    monkeypatch.setattr(parts, "lends", lambda: lends)
    try:
        assert jobs._collect_resume_candidates() == []
        assert path.exists() is lends
    finally:
        path.unlink(missing_ok=True)
