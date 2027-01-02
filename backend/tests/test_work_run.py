"""コマンドの実行を機械へ配る、頼む側（作業場所を送る・枠の空いた機械が次を取る・落ちたらやり直す・止める・結果を受け取る）。

目的: 1 本の頼みで、この機械とほかの機械を一緒に使って早く終わり、どれかの機械が落ちても残りの機械で最後まで終わること。止めたら全部の機械で止まること。
評価: 約束（docs/distributed-work.md の「貸す側の口」）どおりに答える偽の貸す側（127.0.0.1 の HTTP。2 台まで）と、偽の箱（この機械の分）へ、本物の通信・git の束で頼む。
  仕事の長さと答えはコマンドの文字で決める（"ok 0.1" = 0.1 秒で通る）。届いた要求・機械ごとの数・残った記録を見る。
対象: feature:distributed-work, file:backend/app/work/run.py, file:backend/app/work/remote.py, file:backend/app/work/source.py, file:backend/app/placement/machines.py
根拠: 2026-12-28 利用者「MACから分散コンピュティング的に効率的に並行や単体など自由に切り替えて柔軟に実行できるようにしたい」。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。貸す側と箱の中身は test_work_box などが見る）。
"""
from __future__ import annotations

import asyncio
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.work.units import Needs, Prepare, Result, Unit
from tests.conftest import CSRF_HEADERS
from tests.test_addon_borrowing import WAKE, Lender, _sha
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

NPM = Prepare(command="npm ci", keep=["node_modules"])


def answer(command: str, tried: int = 1) -> tuple[float, dict]:
    """コマンドの文字から、(かかる秒, 結果)。"""
    word, seconds = (command.split() + ["0.02"])[:2]
    state = {"ok": "passed", "bad": "failed"}.get(word, "error")
    code = "" if state != "error" else word if tried == 1 or not word.startswith("once_") else ""
    if word.startswith("once_"):
        state, code = ("error", word.removeprefix("once_")) if tried == 1 else ("passed", "")
    return float(seconds), {"state": state, "exit_code": {"passed": 0, "failed": 1}.get(state), "code": code}


class WorkLender(Lender):
    """コマンドを任せられる偽の貸す側。cores の数だけ同時に動かし、越えたら work_full で断る。"""

    def __init__(self, cores: int = 4) -> None:
        super().__init__()
        self.cores, self.work, self.ready, self.speed = cores, True, "", 1.0
        self.trees: dict[str, dict] = {}
        self.units: dict[str, dict] = {}
        self.known = ""                                  # 前に受けた中身（have で答えるコミット）
        self.most = 0
        self.die_at = 0                                  # この数の仕事を受けたら落ちる
        self.collected: list[tuple[str, bytes]] = [("log.txt", b"ok\n")]

    def approve(self) -> None:
        for row in self.borrowers.values():
            row.update(state="approved", work=self.work, teams=False)

    def _route(self, method, path, query, content, request):
        if path == "/borrowers/me":
            code, body = super()._route(method, path, query, content, request)
            row = self.borrowers.get(request.headers.get("x-control-deck-lend", ""), {})
            return code, {**body, "work": row.get("work", False), "teams": False}
        if not path.startswith("/work/"):
            return super()._route(method, path, query, content, request)
        row = self.borrowers.get(request.headers.get("x-control-deck-lend", ""))
        if row is None or not row.get("work"):
            return self._no(403, "lend_not_allowed")
        return self._work(method, path.removeprefix("/work"), query, json.loads(content) if content else {})

    def _work(self, method: str, path: str, query: dict, body: dict) -> tuple:
        if path == "/machine":
            return 200, {"os": "linux", "arch": "x86_64", "cores": self.cores, "load": 0.1, "memory_free_gb": 60, "memory_total_gb": 64,
                         "slots": {"total": self.cores, "busy": 0}, "tools": {"python": "3.12.3"}, "ready": not self.ready, "reason": self.ready}
        if path == "/trees":
            self.trees["t1"] = {**body, "ready": body["base"] == self.known}
            return 200, {"tree": "t1", "ready": self.trees["t1"]["ready"], "have": self.known}
        if path == "/trees/t1/bundle":
            if self.trees["t1"].pop("refuse", False) or getattr(self, "forgot", False):
                self.forgot = False
                return self._no(409, "tree_base_missing")
            self.known, self.trees["t1"]["ready"] = self.trees["t1"]["base"], True
            return 200, {"ready": True}
        if (method, path) == ("POST", "/runs"):
            held = next((view for view in self.units.values() if view["body"]["key"] == body["key"]), None)
            if held is None:
                if body["tree"] not in self.trees:
                    return self._no(404, "tree_not_found")
                running = [view for view in self.units.values() if self._view(view)["state"] in ("preparing", "running")]
                if len(running) >= self.cores:
                    return self._no(409, "work_full", retry_after=0.05)
                self.most = max(self.most, len(running) + 1)
                seconds, result = answer(body["unit"]["command"], int(body["key"].rsplit(":", 1)[1]))
                held = self.units[f"r{len(self.units) + 1}"] = {"run": f"r{len(self.units) + 1}", "body": body, "end": time.monotonic() + seconds * self.speed,
                                                                "seconds": seconds * self.speed, "result": result, "canceled": False}
                if self.die_at and len(self.units) >= self.die_at:
                    self.down = True
            return 202, self._view(held)
        if path == "/runs":
            deadline = time.monotonic() + 0.03
            while time.monotonic() < deadline and all(self._view(view)["state"] == "running" for view in self.units.values()):
                time.sleep(0.005)
            return 200, {"revision": str(len(self.seen)), "runs": [self._view(view) for view in self.units.values() if not view.get("received")]}
        _empty, _runs, run, *rest = path.split("/")
        held = self.units[run]
        if rest == ["cancel"]:
            held["canceled"] = True
        elif rest == ["received"]:
            held["received"] = True
        elif rest:
            name, data = self.collected[int(rest[1][1:])]
            return name, _sha(data), data
        return 200, self._view(held)

    def _view(self, held: dict) -> dict:
        if held["canceled"]:
            return {"run": held["run"], "state": "canceled", "files": []}
        if time.monotonic() < held["end"]:
            return {"run": held["run"], "state": "running", "files": []}
        result = held["result"]
        return {"run": held["run"], "state": result["state"], "exit_code": result["exit_code"], "seconds": held["seconds"], "tail": "\x1b[31m終わり\x1b[0m\x07",
                "files": [{"id": f"f{n}", "name": name, "size": len(data), "sha256": _sha(data)} for n, (name, data) in enumerate(self.collected)],
                "error": {"code": result["code"], "message": "動かせません"} if result["code"] else None}


class Farm:
    """頼む側の一式。この機械（偽の箱・4 コアの半分 = 2 枠）と、偽の貸す側。"""

    def __init__(self, client, project: Path) -> None:
        self.client, self.project, self.lenders = client, project, {}
        self.boxes: list[str] = []
        self.here_now = self.here_most = 0
        self.stopped: list[str] = []
        self.speed = 1.0

    def add(self, name: str, *, cores: int = 4, power: dict | None = None, trust: str = "home_lan", work: bool = True) -> WorkLender:
        from app.models_mgmt import nodes

        lender = self.lenders[name] = WorkLender(cores)
        lender.work = work
        node = nodes.create(name=name, base_url=lender.url, api_key="gateway-key-1", trust=trust, trust_ack=trust == "home_lan", power=power, node_id=name)
        self.client.portal.call(nodes.probe, node)
        assert self.client.post(f"/api/v1/addon-borrow/machines/{name}/request", headers=CSRF_HEADERS).status_code == 200
        lender.approve()
        self.client.get(f"/api/v1/addon-borrow/machines/{name}")
        self.client.portal.call(self.machines)
        return lender

    async def machines(self) -> dict:
        from app.placement import machines

        return {row["id"]: row for row in await machines.listing(fresh=True)}

    def run(self, units, **options):
        from app.work import run

        async def go():
            return await run.run(self.project, units, **options)
        return self.client.portal.call(go)

    async def run_unit(self, _source, _commit, unit, prepare, *, folder, local_only=False, on_state=None):
        """偽の箱。"""
        if local_only and (unit.network != "none" or any(one.network != "none" for one in prepare)):         # 本物と同じ断り（前に作った支度は無い）
            return Result(state="error", code="work_protected", message="守る資料のプロジェクトなので、部品を取りに行きません")
        self.boxes.append(unit.id)
        self.here_now += 1
        self.here_most = max(self.here_most, self.here_now)
        try:
            on_state("preparing", "")
            on_state("running", "")
            seconds, result = answer(unit.command, self.boxes.count(unit.id))
            await asyncio.sleep(seconds * self.speed)
            (folder / "log.txt").write_text("ok\n")
            return Result(**{**result, "seconds": seconds * self.speed, "files": ["log.txt"]})
        except asyncio.CancelledError:
            self.stopped.append(unit.id)
            raise
        finally:
            self.here_now -= 1


def units(count: int, command: str = "ok 0.05", **more) -> list[Unit]:
    return [Unit(id=f"u{n}", name=f"試験 {n}", command=command, **more) for n in range(count)]


def by_machine(report) -> dict[str, int]:
    found: dict[str, int] = {}
    for row in report.rows:
        found[row.machine] = found.get(row.machine, 0) + 1
    return found


@pytest.fixture()
def farm(admin_client, mocks, monkeypatch, tmp_path):  # noqa: F811
    import app.work as work
    from app.addons import registry, remote, remote_run
    from app.models_mgmt import node_wake, nodes
    from app.placement import machines, store
    from app.work import remote as work_remote, run, source

    async def quiet(*_args, **_kwargs):
        return None

    project = tmp_path / "project"
    project.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "user.name", "t"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *args], cwd=project, check=True)
    (project / "a.txt").write_text("1\n")
    subprocess.run(["git", "add", "."], cwd=project, check=True)
    subprocess.run(["git", "commit", "-qm", "最初"], cwd=project, check=True)
    (tmp_path / "data").mkdir()
    for module in (registry, remote, machines, store, run, source):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")
    machines.reset_for_tests()
    remote.reset_for_tests()
    node_wake.reset()
    held = Farm(admin_client, project)
    tickets: list[str] = []

    def take(_needs, *, share=1.0):
        assert share == 0.5                                              # 司令塔は、画面の応答のために半分まで
        tickets.append("x")
        return "x" if len(tickets) <= 2 else tickets.pop() and ""

    monkeypatch.setattr(work, "box", SimpleNamespace(run_unit=held.run_unit), raising=False)
    monkeypatch.setattr(work, "slots", SimpleNamespace(take=take, give_back=lambda _ticket: tickets.pop()), raising=False)
    monkeypatch.setattr(machines, "own", lambda **_more: {
        "os": "mac", "arch": "arm64", "cores": 4, "load": 0.1, "memory_free_gb": 20, "memory_total_gb": 32, "slots": {"total": 4, "busy": 0},
        "tools": {"python": "3.12.3", "node": "26.1"}, "ready": True, "reason": ""})
    monkeypatch.setattr(run, "BUSY_S", 0.05)
    monkeypatch.setattr(nodes, "probe_all", quiet)
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.02)
    monkeypatch.setattr(node_wake, "_send_udp", lambda *_args: pytest.fail("起こすつもりの無い所で、合図を送った"))
    monkeypatch.setattr(remote, "RETRY_S", 0.02)
    monkeypatch.setattr(remote, "RECONNECT_S", 0.3)
    monkeypatch.setattr(run, "LOST_S", 0.3)
    monkeypatch.setattr(work_remote, "WAIT_S", 0)
    yield held
    for lender in held.lenders.values():
        lender.down = True
        lender.close()
    node_wake.reset()
    machines.reset_for_tests()


# ---- 配る ----

def test_one_queue_and_the_faster_machine_takes_more(farm):
    """目的: 1 本の列から、枠の空いた機械が次を取ること。評価: 同じ枠の数（2 つずつ）で、仕事が 8 倍速く終わる機械が、少なくとも 1.5 倍多く取る（頼む・受け取る手間の分は縮む）。作業場所は 1 回だけ送る。
    対象: run.run・Borrowed。根拠: 約束の「枠の空いた機械が次を取りに行く」。"""
    pc = farm.add("pc", cores=2)
    farm.speed = 8.0
    report = farm.run(units(30, "ok 0.1"), spread="many")
    assert report.passed and report.spread == "many" and report.state == "passed"
    counts = by_machine(report)
    assert set(counts) == {"local", "pc"} and counts["pc"] >= 1.5 * counts["local"]
    assert farm.here_most == 2 and pc.most == 2
    assert len(pc.calls("POST", "/work/trees")) == len(pc.calls("POST", "/work/trees/t1/bundle")) == len(pc.calls("POST", "/uploads")) == 1
    assert not pc.calls("GET", r"/work/runs/r\d+")                     # 待つのは、まとめて 1 本
    assert len(pc.calls("POST", r"/work/runs/r\d+/received")) == counts["pc"]
    row = next(row for row in report.rows if row.machine == "pc")
    assert row.result.tail == "終わり" and row.result.files == ["log.txt"]                    # 色と制御文字は落とす
    assert (report.folder / row.unit.id / "log.txt").read_text() == "ok\n"
    saved = json.loads((report.folder / "report.json").read_text())
    assert (saved["state"], saved["done"], saved["total"]) == ("passed", 30, 30) and saved["alone_seconds"] > 0
    assert (report.folder / "report.json").stat().st_mode & 0o777 == 0o600


def test_work_that_is_slow_here_waits_for_the_other_machine(farm):
    """目的: 並べたとき、この機械では遅い仕事を抱えて最後まで待たせないこと。
    評価: この機械だけ 10 倍かかる仕事が 1 つと、同じ速さの仕事が 8 つ。前の記録があれば、遅い 1 つは推論 PC の枠が空くのを待って渡し、この機械はほかの仕事を取る。
    対象: run._Run._next。根拠: 2026-12-28 の実機で、2 台に並べた方が推論 PC だけより遅かった（この機械で 230 秒・推論 PC で 70 秒の組を、この機械に渡した）。"""
    from app.placement import store
    from app.work.source import Source

    farm.add("pc", cores=2)
    slow = Unit(id="slow", name="遅い", command="ok 0.3")
    rest = units(8, "ok 0.1")
    source = Source(farm.project, "past")
    store.remember(source.id, [(store.SEND, "pc", 0.1), ("遅い", "local", 3.0), ("遅い", "pc", 0.3), *((one.name, place, 0.1) for one in rest for place in ("local", "pc"))])
    source.close()
    report = farm.run([slow, *rest], spread="many")
    rows = {row.unit.id: row.machine for row in report.rows}
    assert report.passed and rows["slow"] == "pc" and set(rows.values()) == {"local", "pc"}


def test_alone_on_this_machine_sends_nothing(farm):
    """目的: 「この機械だけ」と「自動で 1 台で足りる」ときは、ほかの機械へ何も送らないこと。評価: 仕事の口への要求が 0。対象: run.run。"""
    pc = farm.add("pc")
    assert by_machine(farm.run(units(3), machines=["local"])) == {"local": 3}
    from app.placement import store
    from app.work import source

    store.remember(source.project_id(farm.project), [(f"試験 {n}", machine, 0.1) for n in range(3) for machine in ("local", "pc")])
    assert by_machine(farm.run(units(3))) == {"local": 3}
    assert not pc.calls("POST", "/work/.*")


def test_the_second_time_only_the_difference_is_sent(farm):
    """目的: 同じプロジェクトの 2 回目は、足りない分だけを送ること。評価: 変えていなければ送らず、少し変えたら小さな束。相手が前の中身を失っていたら、全部を送り直す。
    対象: Borrowed.send・source.Source。根拠: 約束の「同じ project の 2 回目は足りないコミットだけ」。"""
    pc = farm.add("pc")
    (farm.project / "big.bin").write_bytes(bytes(range(256)) * 400 + Path(__file__).read_bytes())
    assert farm.run(units(1), machines=["pc"]).passed
    assert farm.run(units(1), machines=["pc"]).passed
    sizes = [json.loads(call["body"])["size"] for call in pc.calls("POST", "/uploads")]
    assert len(sizes) == 1
    (farm.project / "a.txt").write_text("2\n")
    pc.forgot = True
    assert farm.run(units(1), machines=["pc"]).passed
    sizes = [json.loads(call["body"])["size"] for call in pc.calls("POST", "/uploads")]
    assert len(sizes) == 3 and sizes[1] < sizes[0] / 2 <= sizes[2]
    assert subprocess.run(["git", "for-each-ref", "refs/nexarch"], cwd=farm.project, capture_output=True, text=True).stdout == ""


def test_the_difference_is_accepted_by_the_real_receiver(farm, tmp_path):
    """目的: 差分だけの束（team_bundle.pack_change）を、受ける側の確かめ（accept）がそのまま入れられること。前の中身が無ければ断ること。
    評価: 前の姿だけを持つ bare へ入れ、変えた後の姿を取り出して見くらべる。履歴の無い shallow の clone でも同じ姿なら同じコミット。対象: team_bundle.pack_change・snapshot(history=False)。"""
    from app.commander import team_bundle

    ref = team_bundle.base_ref("w1")
    first = team_bundle.snapshot(farm.project, "w1", history=False)
    assert team_bundle.snapshot(farm.project, "w1", history=False).commit == first.commit
    whole, part = tmp_path / "whole", tmp_path / "part"
    team_bundle.pack(farm.project, ref, whole)
    (farm.project / "new.txt").write_text("新しい\n")
    second = team_bundle.snapshot(farm.project, "w1", history=False)
    team_bundle.pack_change(farm.project, ref, part, have=first.commit)
    (farm.project / "out").symlink_to("/etc")                 # 外を指すリンクは、断らずに抜いて名前を残す
    left = team_bundle.snapshot(farm.project, "w1", history=False)
    assert left.commit == second.commit and "out" in " ".join(left.left_out)

    bare = tmp_path / "bare.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    with pytest.raises(team_bundle.MissingBase):
        team_bundle.accept(bare, part, ref=ref, head=second.commit, bare=True)
    team_bundle.accept(bare, whole, ref=ref, head=first.commit, bare=True)
    team_bundle.accept(bare, part, ref=ref, head=second.commit, bare=True)
    shown = subprocess.run(["git", "--git-dir", str(bare), "show", f"{second.commit}:new.txt"], capture_output=True, text=True, check=True)
    assert shown.stdout == "新しい\n"


def test_a_full_machine_is_asked_again_later(farm):
    """目的: 相手の枠が埋まっていたら、失敗にせず空くのを待つこと。評価: 姿では 4 枠、実際は 1 枠の相手で全部が通り、やり直しに数えない。対象: Full。"""
    pc = farm.add("pc")
    pc.cores = 1
    keep, pc._work = pc._work, lambda method, path, *rest: (200, {**keep(method, path, *rest)[1], "cores": 4}) if path == "/machine" else keep(method, path, *rest)
    report = farm.run(units(6), machines=["pc"])
    assert report.passed and pc.most == 1 and {row.tries for row in report.rows} == {1}


# ---- 失敗とやり直し ----

@pytest.mark.parametrize("full", ["pc", "local"])
def test_a_machine_that_stays_full_does_not_hold_the_work(farm, monkeypatch, full):
    """評価: 前の記録では早い機械が手一杯のままなら、遅くても空いている機械が残りを動かす。
    根拠: 2026-12-28 の評価（断られるたびに「あと 2 秒で空く」と見て、空いている機械が 1 つも取らなかった）。"""
    import app.work as work
    from app.placement import store
    from app.work.source import Source

    pc, jobs, free = farm.add("pc", cores=2), units(3), "local" if full == "pc" else "pc"
    normal = pc._work
    if full == "pc":
        monkeypatch.setattr(pc, "_work", lambda method, path, query, body: pc._no(409, "work_full", retry_after=2)
                            if (method, path) == ("POST", "/runs") else normal(method, path, query, body))
    else:
        monkeypatch.setattr(work, "slots", SimpleNamespace(take=lambda *_a, **_k: "", give_back=lambda _ticket: None), raising=False)
    source = Source(farm.project, "past")
    store.remember(source.id, [("@send", "pc", 0.1), *((unit.name, full, 0.5) for unit in jobs), *((unit.name, free, 2.0) for unit in jobs)])
    source.close()
    report = farm.run(jobs, spread="many")
    assert report.passed and by_machine(report) == {free: 3}


def test_work_of_a_dead_machine_moves_to_another(farm):
    """目的: 途中で落ちた機械の仕事が、別の機械で 1 回だけやり直され、全部終わること。評価: 3 つ目を受けた所で落とす。全部通り、落ちた機械は理由つきで外れる。
    対象: _lose・_again。根拠: 約束の「機械が落ちた・切れたら、列へ戻し、別の機械で動かす」。"""
    pc = farm.add("pc")
    pc.die_at = 3
    report = farm.run(units(12, "ok 0.1"), spread="many")
    assert report.passed and by_machine(report) == {"local": 12} or by_machine(report)["local"] >= 9
    moved = [row for row in report.rows if row.tries == 2]
    assert moved and all(row.machine == "local" for row in moved)
    lost = report.machines["pc"]
    assert lost["state"] == "lost" and "通信が切れたまま" in lost["said"]


def test_work_on_a_machine_that_starts_a_game_moves_at_once(farm, monkeypatch):
    """目的: 仕事を任せた機械でゲームが始まったら、切れた機械を待つ長さ（1 分）を待たずに、その仕事を別の機械で 1 回だけやり直すこと。
    評価: 3 つ目を受けた所で「ゲーム中」と断り始める偽の機械。待つ長さを 30 秒にしても、数秒で全部通る。外した理由に「ゲーム中」と出る。
    対象: feature:distributed-work, file:backend/app/work/run.py（_lose・_again）, file:backend/app/addons/remote.py（PLAYING）。
    根拠: 2026-12-28 利用者「ゲーム開始されたらすぐに明け渡して、できてない仕事に関しては他の PC が受け継ぐ」。"""
    from app.addons import remote
    from app.work import run

    monkeypatch.setattr(remote, "RECONNECT_S", 30)
    monkeypatch.setattr(run, "LOST_S", 30)
    pc = farm.add("pc")
    work = pc._work

    def then_a_game(method, path, query, body):
        answer = work(method, path, query, body)
        if len(pc.units) >= 3:
            pc.busy = "gaming"
        return answer

    monkeypatch.setattr(pc, "_work", then_a_game)
    began = time.monotonic()
    report = farm.run(units(12, "ok 0.1"), spread="many")
    assert report.passed and time.monotonic() - began < 10
    moved = [row for row in report.rows if row.tries == 2]
    assert moved and all(row.machine == "local" for row in moved) and sorted(farm.boxes) == sorted(set(farm.boxes))      # 同じ仕事を、この機械で 2 度は動かさない
    assert report.machines["pc"]["state"] == "lost" and "ゲーム中" in report.machines["pc"]["said"]


def test_a_late_yes_from_a_machine_already_dropped_moves_the_work(farm, monkeypatch):
    """目的: 頼んだ仕事の「受け付けました」が届く前にその機械を外したとき、仕事を失敗にせず、別の機械でやり直すこと。
    評価: 3 つ目を受けた所でゲームが始まり、その 3 つ目の返事だけが 1 秒遅れる偽の機械。全部通り、遅れた仕事は手元で 2 回目に通る。
    対象: feature:distributed-work, file:backend/app/work/remote.py（Borrowed.run・stop）。
    根拠: 2027-01-01 Linux の全体試験。混んだ機械で 4 割ほど、「思わぬ失敗です（KeyError）」で仕事が終わった。"""
    from app.addons import remote
    from app.work import run

    monkeypatch.setattr(remote, "RECONNECT_S", 30)
    monkeypatch.setattr(run, "LOST_S", 30)
    pc = farm.add("pc")
    work, late = pc._work, []

    def slow_yes(method, path, query, body):
        answer = work(method, path, query, body)
        if (method, path) == ("POST", "/runs") and len(pc.units) >= 3 and not late:
            late.append(body["unit"]["id"])
            pc.busy = "gaming"
            time.sleep(1.0)
        return answer

    monkeypatch.setattr(pc, "_work", slow_yes)
    report = farm.run(units(8, "ok 0.3"), spread="many")
    assert report.passed, [(row.unit.id, row.state, row.result) for row in report.rows if row.state != "passed"]
    assert [(row.machine, row.tries) for row in report.rows if row.unit.id == late[0]] == [("local", 2)]


def test_work_that_talks_to_the_outside_is_not_done_twice(farm):
    """目的: 外へ通信する仕事（network が none でない）が動き出した後で機械が止まったら、自動ではやり直さず、理由を返して人に任せること。
    評価: 相手の再起動で中断した仕事。通信しない仕事は別の機械で通り、通信する仕事は 1 回で終わって文に理由が出る。
    対象: file:backend/app/work/run.py（_again）。根拠: 設計 4.2「外へ通信する設定の仕事は、同じ事が 2 度起きうるので、やり直さず人に聞く」。"""
    farm.add("pc")
    farm.boxes.append("u0")
    report = farm.run([Unit(id="u0", name="a", command="once_interrupted", network="packages")], machines=["pc", "local"], spread="one")
    row = report.rows[0]
    assert (row.state, row.result.code, row.tries, row.machine) == ("error", "interrupted", 1, "pc") and "自動ではやり直しません" in row.result.message


def test_a_standby_machine_steps_in(farm):
    """目的: 1 台で動かしていて落ちたとき、自動なら控えの機械が代わり、手で 1 台に決めていたら、ほかへ回さず理由を返すこと。
    対象: Choice.standby・_settle。根拠: 約束の「黙って別の機械へ回さない」。"""
    from app.placement import store
    from app.placement.store import Setting

    pc = farm.add("pc")
    pc.die_at = 1
    store.put("run", Setting(mode="fixed", machines=["pc"]))
    alone = farm.run(units(1))
    assert alone.state == "error" and alone.rows[0].result.code == "lender_lost" and farm.boxes == []
    pc.down = False
    pc.die_at = len(pc.units) + 1
    report = farm.run(units(1), machines=["pc", "local"], spread="one")
    assert report.passed and farm.boxes == ["u0"] and report.rows[0].tries == 2


@pytest.mark.parametrize(("wake", "games", "want", "tried", "asked"), [
    (True, False, None, 0, 0), (False, False, None, 0, 0),
    (True, True, None, 0, 0), (True, None, None, 0, 0), (False, True, None, 0, 0),      # 設定を選ぶ前は、前の版のとおり（ゲームをする機械は起こさない）
    (True, True, "auto", 0, 0), (True, None, "auto", 0, 0),                              # 選んだ後は、そこでしか出来ない仕事が残ったので起こす
    (True, True, "ask", 0, 1), (True, True, "never", 0, 0), (True, True, "ask", 12, 0),
    (True, False, "ask", 0, 1), (True, False, "never", 0, 0), (False, False, "auto", 0, 0),
    (True, False, None, 12, 0),                                             # その日の回数を使い切っている
])
def test_a_machine_that_fell_asleep_midway_is_woken_once_for_work_only_it_can_do(farm, monkeypatch, tmp_path, wake, games, want, tried, asked):
    """目的: 途中で眠った・電源が切れた機械でしか動かない仕事が残ったら、1 回だけ起こして続けること。起こしてよいかは wake.judge に聞き、だめなら起こさず、理由を返すこと。
    評価: 1 つ目を受けた所で落とし、起こす合図で戻す。設定・ゲームをする機械・その日の回数を変え、合図の数・数えた回数・残った問いを見る。対象: _settle・_lose。根拠: 途中で電源が切れると、起こし直さずに失敗した（2027-01-02 の通しの試し）。"""
    from app.models_mgmt import node_wake, nodes
    from app.placement import asks, store
    from app.placement.store import Setting

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    asks.reset_for_tests()
    store.put("run", Setting(wake=wake))
    if want:
        store.put_raw("prefs", {"wake": want})
    pc, sent = farm.add("pc", power=WAKE), []
    nodes.remember("pc", "games", games)
    nodes.remember("pc", "wake_tries", [{"at": time.time() - 60, "by": ""}] * tried)
    pc.die_at = 1

    def send(*args):
        sent.append(args)
        pc.die_at, pc.down = 0, False

    async def alive(*_):                     # 偽の機械は、落ちていても TCP だけは受ける
        return not pc.down

    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(node_wake, "_send_udp", send)
    report = farm.run([*units(2, needs=Needs(os="linux")), Unit(id="here", name="here", command="ok")], spread="many")
    linux = [row for row in report.rows if row.unit.id != "here"]
    assert report.rows[2].state == "passed"
    woken = not tried and (wake and games is not True if want is None else want == "auto")          # 種類ごとの「起こしてよい」は、設定を選んだ後は見ない
    assert len(nodes.get("pc")["wake_tries"]) == tried + woken and len(asks.listing(0, manager=True)) == asked
    assert ("残りの仕事を動かせる機械がほかにありません" in nodes.view(nodes.get("pc"))["wake_why"]) == (woken and games is not False and want is not None)
    asks.reset_for_tests()
    if woken:
        assert len(sent) == 1 and [row.state for row in linux] == ["passed", "passed"] and {row.machine for row in linux} == {"pc"}
    else:
        assert not sent and "error" in {row.state for row in linux}


@pytest.mark.parametrize("by", ["auto", "hand"])
def test_work_taken_just_before_the_machine_was_rested_goes_on_after_waking_it(farm, monkeypatch, by):
    """目的: この AONEXIS が自動で休ませた機械が、仕事を受けたまま眠ったら、つなぎ直しの上限（3 分）まで待たずに起こし、同じ仕事の続きを待つ（2 度は動かさない）。
      人が眠らせた機械は、今までどおり上限まで待つ。
    評価: 仕事を受けた所で落とし、起こす合図で戻す。上限は、自動なら 30 秒・人なら 1 秒にして、かかった秒と試した回数を見る。
    対象: file:backend/app/addons/remote.py（Link.patiently・_resting）, file:backend/app/models_mgmt/node_ops.py（rests_by_us）
    根拠: 2027-01-02 の通しの試し。眠る直前に受けた 2 秒の仕事に 213 秒かかった。"""
    from app.addons import remote
    from app.models_mgmt import node_ops, node_wake, nodes

    pc, sent = farm.add("pc", power=WAKE), []
    pc.die_at = 1
    monkeypatch.setattr(remote, "RECONNECT_S", 30 if by == "auto" else 1)
    monkeypatch.setattr(node_wake, "SETTLE_S", 0.1)

    def send(*args):
        sent.append(args)
        pc.die_at, pc.down = 0, False

    async def alive(*_):
        if pc.down:
            node_ops.log_power("pc", "sleep", by)
        return not pc.down

    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(node_wake, "_send_udp", send)
    node_ops.log_power("pc", "sleep", by)
    began = time.monotonic()
    report = farm.run(units(1, needs=Needs(os="linux")))
    assert report.passed and len(sent) == 1 and time.monotonic() - began < 15
    assert report.rows[0].tries == (1 if by == "auto" else 2)


@pytest.mark.parametrize(("want", "games", "more", "code"), [
    ("auto", False, {}, ""), ("auto", True, {}, ""),                       # ゲームをする機械でも、受けた仕事はそこにしか無い
    ("never", False, {}, "never"), ("ask", False, {}, "ask"), ("ask", True, {}, "ask"),
    ("auto", False, {"skip": True}, "skip"), ("auto", False, {"tried": 12}, "limit"), ("auto", False, {"kept": True}, "kept"),
])
def test_waking_it_again_asks_the_same_table(farm, monkeypatch, tmp_path, want, games, more, code):
    """目的: 仕事を受けたまま眠った機械の起こし直しも、起こしてよいかの表（wake.judge）が「よい」と言う時だけにすること。だめなら、切れた線として待ち、起こさない訳を利用者に見せること。
    評価: 設定・「起こさずに」の頼み・その日の回数・機械ごとの切り替えを変え、起こす合図の数・残った問い・待っている間の文と終わりの文を見る。対象: file:backend/app/addons/remote.py（Link.patiently）
    根拠: 2027-01-02 の別のチームの点検。この道だけが表を通らず、どの設定でも起こした。"""
    from app.addons import remote
    from app.models_mgmt import node_ops, node_wake, node_words, nodes
    from app.placement import asks, prefs, store
    from app.power import policy

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    asks.reset_for_tests()
    store.put_raw("prefs", {"wake": want})
    pc, sent, said = farm.add("pc", power={**WAKE, "keep_asleep": more.get("kept", False)}), [], []
    nodes.remember("pc", "games", games)
    nodes.remember("pc", "wake_tries", [{"at": time.time() - 60, "by": ""}] * more.get("tried", 0))
    pc.die_at = 1
    monkeypatch.setattr(remote, "RECONNECT_S", 30 if not code else 1)
    monkeypatch.setattr(node_wake, "SETTLE_S", 0.1)

    def send(*args):
        sent.append(args)
        pc.die_at, pc.down = 0, False

    async def alive(*_):
        if pc.down:
            node_ops.log_power("pc", "sleep", "auto")
        return not pc.down

    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(node_wake, "_send_udp", send)
    node_ops.log_power("pc", "sleep", "auto")
    token = prefs._skip.set(more.get("skip", False))  # noqa: SLF001
    try:
        report = farm.run(units(1, needs=Needs(os="linux")), on_change=lambda now: said.append(now.machines["pc"]["said"]))
    finally:
        prefs._skip.reset(token)  # noqa: SLF001
    questions = asks.listing(0, manager=True)
    asks.reset_for_tests()
    assert len(sent) == (not code) and report.passed == (not code)
    assert bool(questions) == (code in ("ask", "kept"))
    if code:
        why = node_words.NO_WAKE[code].format(limit=policy.DAILY_LIMIT, addon=0)
        assert any(one.startswith(remote.cut("pc")) and why in one for one in said) and why in report.rows[0].result.message, (said, report.rows[0].result.message)


@pytest.mark.parametrize(("command", "state", "code", "tries", "machine"), [
    ("bad", "failed", "", 1, "pc"),                            # コマンドの答え。やり直さない
    ("work_timeout", "error", "work_timeout", 1, "pc"),
    ("once_interrupted", "passed", "", 2, "local"),            # 相手の再起動。別の機械で
    ("once_work_box", "passed", "", 2, "local"),
    ("work_prepare", "error", "work_prepare", 2, "local"),     # どちらでも作れない支度。2 回で諦める
])
def test_only_failures_of_the_machine_are_retried(farm, command, state, code, tries, machine):
    """コマンドが失敗しただけ・時間切れなら 1 回で終わり、機械の側の失敗だけが別の機械で 1 回やり直される。"""
    farm.add("pc")
    if command.startswith("once_"):
        farm.boxes.append("u0")                                # この機械では、2 回目として通る
    report = farm.run([Unit(id="u0", name="a", command=command)], machines=["pc", "local"], spread="one", prepare=[NPM])
    row = report.rows[0]
    assert (row.state, row.result.code, row.tries, row.machine) == (state, code, tries, machine)


def test_protected_work_never_goes_out_for_parts(farm):
    """目的: 守る資料の仕事では、この機械で動かす分も部品の配布元へ通信しないこと。支度を前に作ってある機械があれば、そこで動くこと。
    評価: この機械には支度の覚えが無く、相手にはある。支度の要る仕事は相手で通り、要らない仕事はこの機械でも動く。通信の要る仕事は、やり直さずに理由つきで終わる。
    対象: _here・UNABLE。根拠: 約束の「守る資料が入ったプロジェクトは…部品の配布元へも通信しない」。"""
    pc = farm.add("pc")
    needy = [Unit(id=f"n{n}", name=f"n{n}", command="ok") for n in range(5)]
    report = farm.run([*needy, *units(5)], machines=["local", "pc"], spread="many", local_only=True, prepare={one.id: [NPM] for one in needy})
    rows = {row.unit.id: row for row in report.rows}
    assert {rows[one.id].machine for one in needy} == {"pc"} and all(rows[one.id].state == "passed" for one in needy)
    assert all(rows[f"u{n}"].state == "passed" for n in range(5)) and report.machines["local"]["state"] == "ready"
    assert all(run["body"]["local_only"] is True for run in pc.units.values())
    asks = farm.run(units(1, network="packages"), machines=["local", "pc"], spread="one", local_only=True).rows[0]
    assert (asks.state, asks.result.code, asks.tries, asks.machine) == ("error", "work_protected", 1, "local")


def test_a_broken_supply_only_stops_the_work_that_needs_it(farm):
    """目的: 支度を作れない機械でも、その支度の要らない仕事は続けられること。評価: 支度の要る物だけが error になり、その支度を何度も試さない。対象: _Place.unable。"""
    pc = farm.add("pc")
    needy = [Unit(id=f"n{n}", name=f"n{n}", command="work_prepare") for n in range(6)]
    report = farm.run([*needy, *units(4)], machines=["pc"], prepare={one.id: [NPM] for one in needy})
    states = {row.unit.id: row.state for row in report.rows}
    assert all(states[one.id] == "error" for one in needy) and all(states[f"u{n}"] == "passed" for n in range(4))
    assert sum(run["body"]["unit"]["id"].startswith("n") for run in pc.units.values()) <= 4      # 同時に始めた分だけ
    assert report.state == "error" and report.machines["pc"]["state"] == "ready"


def test_nothing_can_run_it(farm):
    """目的: どの機械でも動かせない仕事だけが、理由つきで終わること。対象: _settle・WorkError。"""
    from app.work.run import WorkError

    farm.add("pc")
    with pytest.raises(WorkError, match="cargo がありません"):
        farm.run(units(2, needs=Needs(tools=["cargo"])))
    report = farm.run([*units(2), Unit(id="mac", name="mac", command="ok", needs=Needs(tools=["cargo"]))])
    assert [row.state for row in report.rows] == ["passed", "passed", "error"] and "cargo がありません" in report.rows[2].result.message
    (farm.project / "a.txt").unlink()
    with pytest.raises(WorkError, match="動かす仕事がありません"):
        farm.run([])


# ---- 止める ----

def test_canceling_reaches_every_machine(farm):
    """目的: 頼みを取り消すと、この機械の箱も相手の仕事も止まり、記録には取り消しと残ること。評価: 両方で動き始めてから取り消す。対象: run の取り消し・Borrowed.stop。"""
    from app.work import run

    pc = farm.add("pc")

    async def go():
        held = []
        task = asyncio.create_task(run.run(farm.project, units(12, "ok 30"), spread="many", on_change=lambda report: held.append(report)))
        while not (farm.here_now and any(row.machine == "pc" and row.state == "running" for row in (held[-1].rows if held else []))):
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return held[-1]

    report = farm.client.portal.call(go)
    assert report.state == "canceled" and {row.state for row in report.rows} == {"canceled"}
    assert len(farm.stopped) == 2 and pc.units and all(run["canceled"] for run in pc.units.values())
    assert json.loads((report.folder / "report.json").read_text())["state"] == "canceled"


def test_canceled_work_is_stopped_when_the_sleeping_machine_comes_back(farm, monkeypatch):
    """目的: 相手が眠っている間に取り消したコマンドと試験も、起こさずに控えへ残し、起きた時に全部止めること。続きを動かさせない。
    評価: 仕事を受けた相手を眠らせてから頼みを取り消し、合図が 0、起きた後の健康確認 1 回で相手の仕事が全部止まり、結果も片付く事を見る。対象: Borrowed.stop・stops。根拠: 2027-01-02 の v0.492 の点検。"""
    from app.addons import remote
    from app.models_mgmt import node_ops, node_wake, nodes
    from app.work import run

    pc, sent = farm.add("pc", power=WAKE), []
    monkeypatch.setattr(node_wake, "_send_udp", lambda *args: sent.append(args))
    monkeypatch.setattr(remote, "RECONNECT_S", 1.0)

    async def alive(*_):
        return not pc.down

    async def go():
        task = asyncio.create_task(run.run(farm.project, units(3, "ok 30"), machines=["pc"]))
        while len(pc.units) < 3:
            await asyncio.sleep(0.01)
        pc.down = True
        monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: pc.down)
        monkeypatch.setattr(nodes, "machine_alive", alive)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(1.5)
        kept = len(remote.load().get("stops", []))
        pc.down = False
        await nodes.probe(nodes.get("pc"))
        for _ in range(200):
            if not remote.load().get("stops"):
                break
            await asyncio.sleep(0.02)
        return kept

    assert farm.client.portal.call(go) == 3 and sent == [] and not remote.load()["stops"]
    assert len(pc.units) == 3 and all(one["canceled"] and one.get("received") for one in pc.units.values())


def test_fail_fast_stops_the_rest(farm):
    """目的: fail_fast なら、1 つ落ちた所で残りを全部の機械で止めること。対象: _finish。"""
    pc = farm.add("pc")
    report = farm.run([Unit(id="bad", name="bad", command="bad 0.1"), *units(20, "ok 30")], spread="many", fail_fast=True)
    states = {row.unit.id: row.state for row in report.rows}
    assert report.state == "failed" and states.pop("bad") == "failed" and set(states.values()) == {"canceled"}
    assert all(run["canceled"] or run["result"]["state"] == "failed" for run in pc.units.values())


def test_nothing_keeps_running_afterwards(farm):
    """目的: 終わったら、待つ通信もタスクも残らないこと（常駐のループを足さない）。評価: 終わった後の 0.3 秒に要求が 1 つも来ず、run のタスクが無い。"""
    pc = farm.add("pc")
    farm.run(units(4), spread="many")
    count = len(pc.seen)

    async def left():
        await asyncio.sleep(0.3)
        return [task.get_coro().__qualname__ for task in asyncio.all_tasks()]

    names = farm.client.portal.call(left)
    assert len(pc.seen) == count
    assert not [name for name in names if re.match(r"_Run|Borrowed|stop|came|_deliver|_tell", name)]


# ---- 寝ている機械 ----

def test_a_sleeping_gaming_machine_is_woken_only_by_name(farm, monkeypatch):
    """目的: ゲームをする機械が寝ていて「自動で起こす」が切で、ほかの機械でも出来る仕事なら、長さの分からない仕事がたくさんあっても自動では起こさない。人が選んだとき・「自動で起こす」が入のときは起こす。
    評価: 同じ寝ている機械で、切・名指し・入を比べ、候補に残るかと外した理由を見る。対象: machines._node の facts・wake._before（設定を選ぶ前の行）。根拠: 1 節の wake。"""
    from app.models_mgmt import nodes
    from app.placement import choose
    from app.placement.store import Setting

    pc = farm.add("pc", power=WAKE)
    pc.down = True
    farm.client.portal.call(nodes.probe, nodes.get("pc"))
    jobs = [choose.Task(f"t{n}") for n in range(40)]
    real = nodes.get("pc")

    def asked(setting, *, games, auto):
        monkeypatch.setattr(nodes, "list_nodes", lambda *a, **k: [{**real, "games": games, "power": {**real["power"], "auto_wake": auto}}])
        found = choose.choose(list(farm.client.portal.call(farm.machines).values()), jobs, setting, kind="run")
        return "pc" in found.machines, found.refused.get("pc", "")

    many = Setting(spread="many")
    assert asked(many, games=False, auto=False) == (True, "")
    assert asked(many, games=None, auto=False) == (True, "")                     # まだ確かめていない機械は、前の版のとおり起こす
    assert asked(many, games=True, auto=True) == (True, "")
    assert asked(many, games=True, auto=False) == (False, "応答がありません（休んでいるか、電源が切れています）。ゲームをする機械なので、起こすのは、人の待つ仕事がほかの機械では足りないときだけです")
    assert asked(Setting(mode="fixed", machines=["pc"]), games=True, auto=False) == (True, "")


def test_a_sleeping_machine_is_woken_only_when_used(farm, monkeypatch):
    """目的: 様子を見るだけ・起きている機械で足りるときは起こさず、使うと決めたら起こし、起きるまでの間も先に進むこと。
    評価: 寝かせてから、少ない仕事・たくさんの仕事を頼む。起こす合図の数と、起きる前に終わった仕事を見る。対象: machines.listing・_borrow・machines.woke。"""
    from app.models_mgmt import node_wake, nodes

    pc = farm.add("pc", power=WAKE)
    nodes.remember("pc", "games", False)
    pc.down = True
    farm.client.portal.call(nodes.probe, nodes.get("pc"))
    shown = farm.client.portal.call(farm.machines)["pc"]
    assert (shown["awake"], shown["wakeable"], shown["cores"], shown["os"]) == (False, True, 4, "linux")        # 寝ている間は、最後に見た値
    assert by_machine(farm.run(units(2))) == {"local": 2}
    sent, before = [], []

    def send(*args):
        sent.append(args)
        before.append(len(farm.boxes))
        threading.Timer(0.3, lambda: setattr(pc, "down", False)).start()

    monkeypatch.setattr(node_wake, "_send_udp", send)
    farm.boxes.clear()
    report = farm.run(units(40, "ok 0.1"), spread="many")
    assert report.passed and sent and set(by_machine(report)) == {"local", "pc"}
    first = min(run["end"] for run in pc.units.values())
    assert first and len(farm.boxes) > 4                              # 起きるのを待つ間も、この機械は進んでいる
    assert farm.client.portal.call(farm.machines)["pc"]["wake_s"] is not None


# ---- 守る物 ----

def test_secrets_and_protected_work_stay_here(farm):
    """目的: 鍵らしいファイルのある作業場所・守る資料の仕事が、送ってよい機械より外へ出ないこと。
    評価: .env があれば自動はこの機械だけ・相手を名指しすれば理由を出して断る。守る仕事は、手元でない機械へ行かない。対象: Source.refusal・choose。"""
    from app.work.run import WorkError

    far = farm.add("far", trust="external")
    report = farm.run(units(20), local_only=True, spread="many")
    assert set(by_machine(report)) == {"local"} and "手元の機械として扱われていない" in report.refused[0]["reason"]
    (farm.project / ".env").write_text("TOKEN=x\n")
    assert set(by_machine(farm.run(units(20), spread="many"))) == {"local"}
    with pytest.raises(WorkError, match=r"\.env"):
        farm.run(units(2), machines=["far"])
    assert not far.calls("POST", "/work/.*") and not far.calls("POST", "/uploads")


@pytest.mark.parametrize("name", ["../x", "/etc/x", "a/../../x", ".git/config"])
def test_names_from_the_other_machine_are_not_trusted(farm, name):
    """相手が返したファイルの名前で、記録の置き場の外へ書かせない。中身の違う物も受け取らない。"""
    pc = farm.add("pc")
    pc.collected = [(name, b"x")]
    report = farm.run(units(1, changes=True), machines=["pc"])
    assert report.state == "error" and report.rows[0].result.code == "lender_invalid_response"
    assert [path.name for path in report.folder.rglob("*") if path.is_file()] == ["report.json"]


def test_a_machine_without_the_permission_is_shown_and_skipped(farm):
    """目的: コマンドの許可が無い・箱が使えない機械は、理由つきで一覧に出て、仕事は行かないこと。対象: machines._ask。"""
    pc, game = farm.add("pc", work=False), farm.add("game")
    game.ready = "箱の部品が入っていません"
    shown = farm.client.portal.call(farm.machines)
    assert shown["pc"]["allows"]["work"] is False and shown["game"]["reasons"] == {"work": "箱の部品が入っていません"}
    report = farm.run(units(20), spread="many")
    assert set(by_machine(report)) == {"local"}
    assert {row["name"]: row["reason"] for row in report.refused} == {"pc": "コマンドを動かす許可がありません", "game": "箱の部品が入っていません"}
    assert not pc.calls("GET", "/work/machine")


def test_progress_goes_to_the_job(farm):
    """目的: Job を渡すと、機械の名前と終わった数が進み具合に出ること。守る会話の Job なら、印が無くても手元だけになること。対象: run(job=…)。"""
    farm.add("far", trust="external")
    seen = []
    job = SimpleNamespace(local_only=False, set_progress=lambda *row: seen.append(row))
    assert farm.run(units(8), spread="many", job=job).passed
    assert seen[-1] == ("この機械・far で動かしています", 8, 8) and seen[0][1] == 0
    job.local_only = True
    assert set(by_machine(farm.run(units(8), spread="many", job=job))) == {"local"}


def test_work_without_a_job_is_seen_only_while_its_process_lives(farm):
    """目的: 端末から頼んだ仕事（Job が無い）を、動いている間だけ、何を・どの機械で・いくつ終わったかまで、ほかのプロセスから見られること。
    評価: 本物の回を動かしながら読む。別のプロセス・落ちたプロセス・番号だけ同じ新しいプロセス・Job が見せている回の記録を置き、最初の 1 つだけが出る。
    対象: file:backend/app/work/run.py, file:backend/app/work/uses.py
    根拠: 2026-12-28 の評価の指摘 6（./deck.sh work の 38 秒の間、Home に何も出なかった）。"""
    import os

    from app.work import run, uses

    farm.add("pc")
    seen = []
    assert farm.run(units(6, "ok 0.3"), machines=["pc"], on_change=lambda _report: seen.extend(uses.going())).passed
    assert (seen[-1]["title"], seen[-1]["kind"], seen[-1]["status"]) == ("試験 0 ほか 5 件", "work.run", "running")
    assert seen[-1]["progress"]["total"] == 6 and seen[-1]["progress"]["machines"] == "pc" and uses.going() == []

    shown = {"kind": "run", "state": "running", "done": 1, "total": 2, "started_at": time.time(), "units": [{"name": "backend.1"}, {"name": "backend.2"}],
             "machines": [{"id": "pc", "name": "推論 PC", "state": "ready", "said": "", "done": 1, "seconds": 3}]}
    with subprocess.Popen(["/bin/sleep", "30"]) as other:
        for run_id, change in {"w0000000a": {"pid": other.pid}, "w0000000b": {"pid": 2 ** 22 + 1}, "w0000000c": {"pid": os.getpid(), "started_at": 1.0},
                               "w0000000d": {"pid": other.pid, "job_id": "j1"}, "w0000000e": {"pid": other.pid, "units": None}, "w0000000f": {"pid": {}}}.items():          # 後の 2 つは、形の壊れた記録
            (run.runs_dir() / run_id).mkdir(parents=True)
            (run.runs_dir() / run_id / "report.json").write_text(json.dumps({"id": run_id, **shown, **change}))
        assert [(row["id"], row["title"], row["progress"]) for row in uses.going()] == [
            ("w0000000a", "backend.1 ほか 1 件", {"status": "推論 PC で動かしています", "completed": 1, "total": 2, "machines": "推論 PC"})]
        assert {view["id"]: view["state"] for view in run.saved()}["w0000000c"] == "lost"
        other.kill()
        other.wait()
        assert uses.going() == []
