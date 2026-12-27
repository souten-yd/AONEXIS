"""ほかの機械からコマンドの実行を任される側（app/work/lent.py と、その口）。

目的: 許可した相手の頼みだけを、送られた作業場所の姿に対して箱の中で動かし、結果を欠けずに渡す。相手の手違い・取り消し・再起動で、残り物も 2 度の実行も出さない。
評価: 借りる側の役から本物の口へ頼む。許可なし・許可を切った後は 403 で、控えも消える。束は確かめてから入り、2 回目は足りない分だけを求める。同じ key は同じ仕事。
  枠が無ければ 409。様子はまとめて 1 本で待てる。取り消し・受け取り・3 日と 7 日の掃除・再起動の中断が約束どおり。監査に、コマンドと出力は残らない。
  箱を使えない所では、箱の代わりにその場で動かす（箱そのものは test_work_box.py）。最後の 1 つだけは、使える所で本物の箱を通す。
対象: file:backend/app/work/lent.py file:backend/app/work/lent_router.py file:backend/app/addons/lending.py
根拠: docs/distributed-work.md の「貸す側の口」（2026-12-28、利用者「開発を Mac から分散して実行できるように」）。
"""
from __future__ import annotations

import asyncio
import json
import shlex
import subprocess
import threading
import time
from pathlib import Path

import pytest

from app.addons import lending
from app.commander import team_bundle
from app.models_mgmt import node_status
from app.work import container, lent, prepare, slots
from tests.conftest import CSRF_HEADERS
from tests.test_addon_lending import ADMIN, Borrower, audits, lent_rows, refused
from tests.test_team_bundle import git, work  # noqa: F401 - fixture

PROJECT = {"id": "ab" * 16, "name": "ひみつの企画"}


class WorkBorrower(Borrower):
    def ready(self, repo: Path, key: str = "w1") -> str:
        """作業場所の今の姿を送り、tree の id を返す。送った束の数は sent。"""
        self.sent = 0
        commit = team_bundle.snapshot(repo, key).commit
        tree = self.call("POST", "/work/trees", json={"key": key, "project": PROJECT, "base": commit, "have": ""}).json()
        if not tree["ready"]:
            out = repo.parent / "send.bundle"
            self.size = team_bundle.pack(repo, team_bundle.base_ref(key), out, have=tree["have"])
            self.sent, self.had = 1, tree["have"]
            assert self.call("POST", f"/work/trees/{tree['tree']}/bundle", json={"upload_id": self.send("work.bundle", out.read_bytes())}).json() == {"ready": True}
        return tree["tree"]

    def ask_run(self, tree: str, command: str, key: str = "", prepare: list | None = None, **unit):  # noqa: A002
        return self.call("POST", "/work/runs", json={"key": key or str(time.time_ns()), "tree": tree, "prepare": prepare or [],
                                                     "unit": {"id": "a1", "name": "試験 1/2", "command": command, **unit}})

    def ended(self, response) -> dict:
        assert response.status_code == 202, response.text
        run = response.json()
        for _ in range(20):
            if run["state"] not in ("preparing", "running"):
                return run
            run = self.call("GET", f"/work/runs/{run['run']}?after={run['revision']}&wait=5").json()
        raise AssertionError(run)


@pytest.fixture()
def lender(admin_client, monkeypatch):
    from app.alerts import events

    lending.reset_for_tests()
    lent.reset_for_tests()
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: None)
    monkeypatch.setattr(slots, "load", lambda: 0.0)
    monkeypatch.setattr(slots, "memory", lambda: (64.0, 64.0))
    monkeypatch.setattr(slots, "_held", {})
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    yield lambda name="司令塔": WorkBorrower(admin_client, key, name).approved((), work=True)
    for row in admin_client.get(ADMIN).json()["borrowers"]:
        admin_client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    lending.reset_for_tests()
    lent.reset_for_tests()


@pytest.fixture()
def bare_hands(monkeypatch):
    """箱の代わりに、写しの中でそのまま動かす（取り消しと時間切れでは止める）。"""
    async def execute(place, job, log):
        process = await asyncio.create_subprocess_exec(*job.command, cwd=place.tree / job.cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            async with asyncio.timeout(job.timeout):
                while chunk := await process.stdout.read(4096):
                    log.add(chunk)
                return await process.wait()
        except TimeoutError:
            return None
        finally:
            if process.returncode is None:
                process.kill()
                await process.wait()

    monkeypatch.setattr(container, "examine", lambda: ({"python": "3.12"}, ""))
    monkeypatch.setattr(container, "execute", execute)


def left(borrower: str) -> list[str]:
    return sorted(path.name for path in (container.root("lent") / borrower).glob("*")) if (container.root("lent") / borrower).is_dir() else []


def test_a_unit_runs_on_what_was_sent_and_the_results_come_back(lender, bare_hands, work, admin_client):  # noqa: F811
    mac = lender()
    (work / "new.txt").write_text("まだ commit していない\n")
    tree = mac.ready(work)
    asked = mac.ask_run(tree, "sh -c 'cat new.txt; echo made > made.txt; echo b >> a.txt'", collect=["*.txt"], changes=True)
    assert asked.status_code == 202 and asked.json()["state"] in ("preparing", "running")
    run = mac.ended(asked)
    assert (run["state"], run["exit_code"], run["tail"], run["error"]) == ("passed", 0, "まだ commit していない\n", None)
    files = {item["name"]: item for item in run["files"]}
    assert set(files) == {"log.txt", "changes.patch", "collect/a.txt", "collect/b.txt", "collect/made.txt", "collect/new.txt"}
    got = mac.call("GET", f"/work/runs/{run['run']}/files/{files['collect/made.txt']['id']}")
    assert got.content == b"made\n" and got.headers["x-content-sha256"] == files["collect/made.txt"]["sha256"]
    rest = mac.call("GET", f"/work/runs/{run['run']}/files/{files['changes.patch']['id']}", headers={"Range": "bytes=5-"})
    assert rest.status_code == 206 and b"+b\n" in rest.content
    assert node_status._lent_work() == ["受け取り待ちの仕事 1 件"]  # noqa: SLF001
    assert mac.call("POST", f"/work/runs/{run['run']}/received").json() == mac.call("POST", f"/work/runs/{run['run']}/received").json() == {"ok": True}
    refused(mac.call("GET", f"/work/runs/{run['run']}/files/{files['log.txt']['id']}"), 410, "already_received")
    assert lent.in_use() == [] and mac.call("GET", "/work/runs").json() == {"revision": 0, "runs": []}
    audit = audits("work.lend.run")[-1][2]
    assert audit["project"] == "ひみつの企画" and audit["name"] == "試験 1/2" and audit["state"] == "passed"
    assert "cat" not in json.dumps(audit, ensure_ascii=False) and "commit していない" not in json.dumps(audit, ensure_ascii=False)
    failed = mac.ended(mac.ask_run(tree, "sh -c 'exit 7'"))
    assert (failed["state"], failed["exit_code"], failed["error"]) == ("failed", 7, None)


def test_only_what_is_missing_is_asked_for_the_second_time(lender, bare_hands, work):  # noqa: F811
    mac = lender()
    first = mac.ready(work, "w1")
    assert mac.sent == 1 and mac.had == ""
    assert mac.ready(work, "w1") == first and mac.sent == 0
    assert mac.ready(work, "w2") != first and mac.sent == 0                 # 同じ姿なら、別の頼みでも送らない
    (work / "a.txt").write_text("変えた\n")
    tree = mac.ready(work, "w3")
    assert mac.sent == 1 and mac.had == git(work, "rev-parse", "HEAD").strip()
    assert mac.ended(mac.ask_run(tree, "cat a.txt"))["tail"] == "変えた\n" and mac.ended(mac.ask_run(first, "cat a.txt"))["tail"] == "a\n"
    other = lender("別の機械")
    assert other.call("POST", "/work/trees", json={"key": "w1", "project": PROJECT, "base": mac_base(work), "have": ""}).json()["have"] == ""      # 別の相手の物は見えない
    refused(other.ask_run(tree, "true"), 404, "tree_not_found")


def mac_base(repo: Path) -> str:
    return git(repo, "rev-parse", team_bundle.base_ref("w3")).strip()


def test_a_bundle_is_not_trusted(lender, bare_hands, work, tmp_path):  # noqa: F811
    mac = lender()
    commit = git(work, "rev-parse", "HEAD").strip()
    tree = mac.call("POST", "/work/trees", json={"key": "w1", "project": PROJECT, "base": commit}).json()
    assert tree["ready"] is False
    refused(mac.ask_run(tree["tree"], "true"), 409, "tree_not_ready")
    put = lambda data: mac.call("POST", f"/work/trees/{tree['tree']}/bundle", json={"upload_id": mac.send("x", data)})  # noqa: E731
    refused(put(b"not a bundle"), 422, "bundle_refused")
    git(work, "bundle", "create", "-q", str(tmp_path / "x"), "main")          # 決めた物と違う ref
    refused(put((tmp_path / "x").read_bytes()), 422, "bundle_refused")
    refused(mac.call("POST", f"/work/trees/{tree['tree']}/bundle", json={"upload_id": "0" * 32}), 404, "upload_not_found")
    (work / "a.txt").write_text("2\n")
    git(work, "commit", "-qam", "2")
    snap = team_bundle.snapshot(work, "w2")
    later = mac.call("POST", "/work/trees", json={"key": "w2", "project": PROJECT, "base": snap.commit}).json()
    team_bundle.pack(work, team_bundle.base_ref("w2"), tmp_path / "thin", have=commit)
    thin = mac.call("POST", f"/work/trees/{later['tree']}/bundle", json={"upload_id": mac.send("x", (tmp_path / "thin").read_bytes())})
    refused(thin, 409, "bundle_incomplete")
    for bad in ({"key": "../x"}, {"base": "HEAD"}, {"project": {"id": "../..", "name": "x"}}):
        refused(mac.call("POST", "/work/trees", json={"key": "w1", "project": PROJECT, "base": commit, **bad}), 422, "invalid_request")


def test_work_is_a_separate_permission_and_losing_it_leaves_nothing(lender, bare_hands, work, admin_client):  # noqa: F811
    mac = lender()
    assert mac.call("GET", "/borrowers/me").json()["work"] is True and mac.call("GET", "/addons").json()["work"] is True
    machine = mac.call("GET", "/work/machine").json()
    assert machine["ready"] is True and machine["slots"]["total"] >= 1 and not {"id", "name", "here", "awake"} & set(machine)
    tree = mac.ready(work)
    run = mac.ask_run(tree, "sleep 60").json()
    assert lent.in_use() == ["任された仕事 1 件"]
    assert admin_client.get(ADMIN).json()["borrowers"][0]["active_runs"] == 1 and lent_rows(admin_client) == [("試験 1/2", "司令塔 から · コマンド（ひみつの企画）")]
    page = admin_client.put(f"{ADMIN}/{mac.id}", json={"teams": True}, headers=CSRF_HEADERS).json()        # コマンドだけを切る
    assert [(row["teams"], row["work"]) for row in page["borrowers"]] == [(True, False)]
    for method, path in (("GET", "/work/machine"), ("GET", "/work/runs"), ("GET", f"/work/runs/{run['run']}"), ("POST", f"/work/runs/{run['run']}/cancel")):
        refused(mac.call(method, path), 403, "lend_not_allowed")
    refused(mac.ask_run(tree, "true"), 403, "lend_not_allowed")
    assert lent.in_use() == [] and left(mac.id) == [] and slots._held == {} and lent_rows(admin_client) == []  # noqa: SLF001
    assert audits("work.lend.run")[-1][2]["state"] == "canceled"
    rows = json.loads((lending.grants.lending_root() / "borrowers.json").read_text())
    for row in rows["borrowers"]:
        del row["work"]                                                       # この許可が無かった版の記録
    (lending.grants.lending_root() / "borrowers.json").write_text(json.dumps(rows))
    assert mac.call("GET", "/borrowers/me").json()["work"] is False


def test_the_same_key_is_the_same_run_and_slots_are_limited(lender, bare_hands, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(slots, "cores", lambda: 2)
    mac = lender()
    tree = mac.ready(work)
    first = mac.ask_run(tree, "sleep 60", key="k1").json()
    assert mac.ask_run(tree, "sleep 60", key="k1").json()["run"] == first["run"]
    second = mac.ask_run(tree, "sleep 60", key="k2").json()
    assert second["run"] != first["run"]
    assert refused(mac.ask_run(tree, "true", key="k3"), 409, "work_full")["retry_after"] > 0
    assert mac.ask_run(tree, "sleep 60", key="k2").json()["run"] == second["run"]          # 手一杯でも、前に始めた物は答える
    stopped = mac.call("POST", f"/work/runs/{first['run']}/cancel").json()
    assert stopped["state"] == "canceled" and mac.call("POST", f"/work/runs/{first['run']}/cancel").json()["state"] == "canceled"
    assert mac.ended(mac.ask_run(tree, "true", key="k3"))["state"] == "passed"
    refused(mac.call("POST", f"/work/runs/{second['run']}/received"), 409, "run_not_finished")
    mac.call("POST", f"/work/runs/{second['run']}/cancel")
    late = mac.ended(mac.ask_run(tree, "sleep 60", timeout=1))
    assert (late["state"], late["error"]["code"]) == ("error", "work_timeout") and slots._held == {}  # noqa: SLF001


def test_many_runs_are_followed_with_one_request(lender, bare_hands, work):  # noqa: F811
    mac = lender()
    tree = mac.ready(work)
    slow, quick = mac.ask_run(tree, "sh -c 'echo 途中; exec sleep 60'").json(), mac.ask_run(tree, "sh -c 'sleep 1'").json()
    seen, page = [], {"revision": ""}
    for _ in range(20):
        page = mac.call("GET", f"/work/runs?after={page['revision']}&wait=10").json()
        now = {run["run"]: run for run in page["runs"]}
        assert set(now) == {slow["run"], quick["run"]}
        seen.append(page["revision"])
        if now[quick["run"]]["state"] == "passed":
            break
    assert seen == sorted(set(seen)) and now[slow["run"]]["state"] == "running" and now[slow["run"]]["tail"] == "途中\n"
    began = time.monotonic()
    quiet = mac.call("GET", f"/work/runs?after={page['revision']}&wait=1").json()
    assert quiet["revision"] == page["revision"] and time.monotonic() - began >= 0.9
    threading.Timer(0.3, lambda: mac.call("POST", f"/work/runs/{slow['run']}/cancel")).start()
    ended = mac.call("GET", f"/work/runs/{slow['run']}?after={now[slow['run']]['revision']}&wait=20").json()
    assert ended["state"] == "canceled" and time.monotonic() - began < 15


def test_a_restart_ends_what_was_running(lender, bare_hands, work, admin_client):  # noqa: F811
    mac = lender()
    tree = mac.ready(work)
    run = mac.ask_run(tree, "true")
    mac.ended(run)
    path = container.root("lent") / mac.id / "runs" / run.json()["run"] / "run.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "state": "running"}))
    lent.reset_for_tests()
    now = mac.call("GET", f"/work/runs/{run.json()['run']}").json()
    assert (now["state"], now["error"]["code"]) == ("error", "interrupted") and now["revision"] > run.json()["revision"]
    assert mac.ended(mac.ask_run(tree, "true"))["state"] == "passed"           # 作業場所は残っている


def test_old_results_and_places_are_swept(lender, bare_hands, work, monkeypatch):  # noqa: F811
    monkeypatch.setattr(lent, "PACKS_MAX", 0)
    mac = lender()
    old = mac.ready(work, "w1")
    run = mac.ended(mac.ask_run(old, "true"))
    (work / "a.txt").write_text("変えた\n")
    tree = mac.ready(work, "w2")
    later = time.time() + lent.KEEP_SECONDS + 100
    lent.sweep(later)
    refused(mac.call("GET", f"/work/runs/{run['run']}"), 404, "run_not_found")
    assert mac.ended(mac.ask_run(tree, "cat a.txt"))["tail"] == "変えた\n"     # まとめ直した控えからも、取り出せる
    trees = container.root("lent") / mac.id / "trees.json"
    trees.write_text(json.dumps({key: {**row, "used_at": 0} if key == old else row for key, row in json.loads(trees.read_text()).items()}))
    lent.sweep()
    refused(mac.ask_run(old, "true"), 404, "tree_not_found")
    assert mac.ended(mac.ask_run(tree, "cat a.txt"))["state"] == "passed"
    lent.sweep(time.time() + lent.TREE_SECONDS + 100)
    assert left(mac.id) == ["runs", "trees.json"]
    asyncio.run(lending.sweep())                                              # 5 分ごとの掃除から呼ばれる


def test_supplies_are_kept_apart_by_borrower(lender, bare_hands, work, monkeypatch):  # noqa: F811
    """同じ支度でも、別の相手が作った物は使わない（支度は、key のほかのファイルにも左右されうる）。"""
    monkeypatch.setattr(prepare.host.__class__, "clone_tree", lambda _self, source, target: bool(__import__("shutil").copytree(source, target)))
    make = [{"command": "sh -c 'mkdir deps; echo made > deps/x; echo 作った'", "keep": ["deps"], "key": ["a.txt"], "network": "none"}]
    outputs = []
    for mac in (lender(), lender("別の機械")):
        tree = mac.ready(work)
        outputs += [mac.ended(mac.ask_run(tree, "cat deps/x", prepare=make))["tail"] for _ in range(2)]
    assert [("作った" in text, text.endswith("made\n")) for text in outputs] == [(True, True), (False, True)] * 2


def test_a_real_box_answers_through_the_gate(lender, work):  # noqa: F811
    _tools, reason = container.examine()
    if reason:
        pytest.skip(f"ここでは箱を起こせない: {reason[:150]}")
    mac = lender()
    code = "import os, socket\ntry: socket.create_connection(('192.0.2.1', 443), 1)\nexcept OSError: print('closed', open('a.txt').read(), os.getcwd() != '/')"
    run = mac.ended(mac.ask_run(mac.ready(work), "python3 -c " + shlex.quote(code)))
    assert (run["state"], run["tail"]) == ("passed", "closed a\n True\n"), run
    going = mac.ask_run(mac.ready(work), "sleep 60").json()
    assert mac.call("POST", f"/work/runs/{going['run']}/cancel").json()["state"] == "canceled" and list(container.root("box").iterdir()) == []
