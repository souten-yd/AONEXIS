"""ほかの機械で動かしている Nexarch のチーム（借りる側）の試験。

目的: 会話で作った依頼書を推論 PC へ任せ、進み具合・質問・変更を、手元のチームと同じ板・同じ操作で扱えること。通信が切れても、両側が起動し直しても、
2 度走らせず・取りこぼさず・利用者の作業場所を壊さないこと。
評価: 約束（docs/remote-teams.md）どおりに答える偽の貸す側（127.0.0.1 の HTTP。束の受け渡しは本物の git）へ、本物の通信の部品で頼み、板・手元の git・届いた要求を見る。
対象: file:backend/app/commander/remote_teams.py, file:backend/app/commander/team_machines.py, file:backend/app/commander/team_copy.py,
  api:GET /api/v1/commander/team-machines, api:PUT /api/v1/commander/settings/team-machine, api:POST /api/v1/commander/teams/{team_id}/draft/start
根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」。任される側は test_lent_teams.py。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path

import pytest

from app.commander import remote_teams, team_bundle, team_copy, team_leader, team_machines, teams
from app.models_mgmt import nodes
from tests.conftest import CSRF_HEADERS
from tests.test_addon_borrowing import WAKE, Lender, World, _wakes, mocks, no_local, world  # noqa: F401 - fixture
from tests.test_commander_team_t3a import _clean_store, env, get_team  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401 - fixture
from tests.test_team_bundle import git, work  # noqa: F401 - fixture

API = "/api/v1/commander"
THEIRS = "t0000beef"
BRIEF = {"goal": "色を付ける", "acceptance": "青くなっている"}


def _file_id(path: str) -> str:
    return "out-" + hashlib.sha256(path.encode()).hexdigest()[:24]


class TeamLender:
    """偽の貸す側の `/teams`。束は本物の git で受け、試験が commit() と say() で進める。"""

    def __init__(self, base: Lender, folder: Path) -> None:
        self.base, self.folder = base, folder
        self.offer = {"ready": True, "reason": "", "closed_reason": "ローカル LLM のチームリーダーがいません", "note": "",
                      "choices": [{"id": "claude:default:opus", "label": "Opus", "group": "claude", "efforts": [], "endpoint": {"kind": "headless", "cli": "claude", "account": "default", "model": "opus", "effort": ""}}]}
        self.team: dict | None = None
        self.state: dict = {}
        self.head, self.revision = "", 0
        self.outputs: dict[str, bytes] = {}
        self.told: list[dict] = []
        self.gone, self.forgot_store, self.received = False, False, 0
        self.busy = False              # 動いている最中（再開は断る）
        self._super = base._route
        base._route = self._route  # type: ignore[method-assign]

    # ---- 試験が動かす ----
    def say(self, **state) -> None:
        self.state.update(state)
        self.revision += 1

    def commit(self, name: str, text: str) -> str:
        git(self.dest, "config", "user.email", "t@example.com")
        git(self.dest, "config", "user.name", "t")
        if git(self.dest, "branch", "--show-current").strip() != f"nexarch/{THEIRS}":
            git(self.dest, "checkout", "-q", "-b", f"nexarch/{THEIRS}")
        (self.dest / name).write_text(text)
        git(self.dest, "add", "-A")
        git(self.dest, "commit", "-qm", "team")
        self.head = git(self.dest, "rev-parse", "HEAD").strip()
        self.revision += 1
        return self.head

    def finish(self, **more) -> None:
        self.say(leader_run={"status": "done", "n": 1}, result={"summary": "できました", "outcome": "done", "finished_at": time.time(), "can_land": True, **more})

    # ---- 答える ----
    def _route(self, method: str, path: str, query: dict, content: bytes, request) -> tuple:
        if not path.startswith("/teams"):
            return self._super(method, path, query, content, request)
        me = self.base.borrowers.get(request.headers.get("x-control-deck-lend", ""))
        if me is None or me["state"] != "approved":
            return self.base._no(403, "lend_not_approved")
        if not me.get("teams"):
            return self.base._no(403, "lend_not_allowed")
        if path == "/teams/choices":
            return 200, self.offer
        if path == "/teams":
            return self._start(json.loads(content))
        if self.team is None or self.gone or path.split("/")[2] != THEIRS:
            return self.base._no(404, "team_not_found")
        rest = path.split("/")[3:]
        if rest == ["tool"]:
            body = json.loads(content)
            if self.busy and body["arguments"].get("action") == "resume":
                return self.base._no(409, "team_refused")
            if body["key"] not in [row["key"] for row in self.told]:
                self.told.append(body)
                self._tool(body["name"].rsplit("_", 1)[1], body["arguments"])
            return 200, {"ok": True, "note": "伝えました"}
        if rest == ["received"]:
            self.received += 1
            return 200, {"ok": True}
        if rest == ["bundle"]:
            out = self.folder / "back.bundle"
            team_bundle.pack(self.dest, f"refs/heads/nexarch/{THEIRS}", out, have=json.loads(content)["have"])
            data = out.read_bytes()
            return 200, {"file": "back", "size": len(data), "sha256": hashlib.sha256(data).hexdigest(), "head": self.head, "ref": f"refs/heads/nexarch/{THEIRS}"}
        if rest[:1] == ["files"]:
            data = (self.folder / "back.bundle").read_bytes() if rest[1] == "back" else next(v for k, v in self.outputs.items() if _file_id(k) == rest[1])
            return "x", hashlib.sha256(data).hexdigest(), data
        return 200, self._now(query)

    def _tool(self, name: str, arguments: dict) -> None:
        if name == "message" and arguments["kind"] == "answer":
            self.say(questions=[{**q, "answer": arguments["text"]} for q in self.state["questions"]])
        if name == "control":
            self.say(leader_run={"status": "stopped" if arguments["action"] == "stop" else "running", "n": 1})
        if name == "finish":
            self.say(leader_run={"status": "done", "n": 1}, tasks=[])

    def _now(self, query: dict) -> dict:
        if query.get("after") == [str(self.revision)]:
            time.sleep(max(0.03, float((query.get("wait") or ["0"])[0])))          # 変わるまで待つ
        return {"team": THEIRS, "revision": str(self.revision), "head": self.head, "state": self.state,
                "outputs": [{"file": _file_id(key), "path": key, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()} for key, data in self.outputs.items()]}

    def _start(self, body: dict) -> tuple:
        if self.team is None:
            store, ref = self.folder / "store.git", team_bundle.base_ref(body["key"])
            if self.forgot_store and body["bundle"] and not self.offer.get("again"):
                self.offer["again"] = True
                return self.base._no(409, "bundle_incomplete")
            sent = None
            if body["bundle"]:
                sent = self.folder / "got.bundle"
                sent.write_bytes(self.base.uploads[body["bundle"]]["data"])
            self.dest = self.folder / f"lent-{body['key']}"
            team_bundle.keep(store, sent, ref=ref, base=body["base"])
            team_bundle.checkout(store, self.dest, ref=ref, branch=body["branch"])
            self.team, self.head = body, body["base"]
            self.say(name=body["name"], leader_run={"status": "running", "n": 1}, tasks=[], questions=[], timeline=[{"at": 1.0, "kind": "progress", "text": "計画しています"}])
        return 201, self._now({})


class Board:
    """借りる側の板と画面の口。"""

    def __init__(self, world: World, lender: TeamLender, work: Path) -> None:  # noqa: F811
        self.world, self.lender, self.work, self.client = world, lender, work, world.client

    def draft(self, conversation: str = "") -> str:
        return team_leader.create_draft_for_assistant(BRIEF, str(self.work), owner_user_id=self.world.user_id, conversation_id=conversation)["id"]

    def post(self, path: str, **body):
        return self.client.post(f"{API}/teams/{path}", json=body, headers=CSRF_HEADERS)

    def start(self, team: str, **body):
        return self.post(f"{team}/draft/start", machine="pc", **body)

    def until(self, team: str, check, seconds: float = 15) -> dict:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check(now := get_team(team)):
                return now
            time.sleep(0.02)
        raise AssertionError(json.dumps(get_team(team), ensure_ascii=False)[-3000:] + str(remote_teams._live))  # noqa: SLF001

    def running(self, team: str) -> dict:
        return self.until(team, lambda t: (t.get("remote") or {}).get("step") == "running")

    def reboot(self) -> None:
        """AONEXIS を起動し直す（覚えていた物を捨て、板だけから続ける）。"""
        async def again() -> None:
            for task in [*remote_teams._tasks.values(), *self._watch]:  # noqa: SLF001
                task.cancel()
            remote_teams.reset_for_tests()
            self._watch = [asyncio.get_running_loop().create_task(remote_teams.watch_loop())]
        self.world.call(again)

    _watch: list = []

    def permit(self, teams_allowed: bool = True) -> None:
        for row in self.world.lender.borrowers.values():
            row["teams"] = teams_allowed




@pytest.fixture()
def board(world, env, work, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(remote_teams, "GAP_S", 0.01)
    monkeypatch.setattr(remote_teams, "CHECK_S", 0.05)
    monkeypatch.setattr(remote_teams, "RETRY_S", 0.02)
    monkeypatch.setattr(remote_teams, "RETRY_MAX_S", 0.05)
    monkeypatch.setattr(remote_teams, "WAIT_S", 0)
    monkeypatch.setattr("app.addons.remote.RECONNECT_S", 0.3)
    monkeypatch.setattr(team_machines, "FRESH_S", 0.0)
    (tmp_path / "far").mkdir()
    lender = TeamLender(world.lender, tmp_path / "far")
    world.borrow(power=WAKE)
    (env.tmp / "root").mkdir(exist_ok=True)
    here = Board(world, lender, work.rename(env.tmp / "root" / "work"))
    here.permit()
    here.reboot()
    yield here

    async def stop() -> None:
        for task in [*remote_teams._tasks.values(), *here._watch]:  # noqa: SLF001
            task.cancel()
        remote_teams.reset_for_tests()
    world.call(stop)


def _picture(work: Path) -> tuple:  # noqa: F811
    """利用者から見える作業場所の姿（index はバイトまで）。"""
    return (git(work, "status", "--porcelain=v1", "--ignored"), git(work, "rev-parse", "HEAD"), git(work, "branch", "--show-current"), (work / ".git" / "index").read_bytes(),
            git(work, "stash", "list"), {p.name: p.read_bytes() for p in work.iterdir() if p.is_file()})


def test_from_draft_to_landed(board, monkeypatch):
    """目的: 下書きを任せると束が届き、質問・変更・成果物・取り込み・閉じて片付くまでが、手元のチームと同じ操作で通ること。
    評価: 未コミットの変更ごと渡り、作業場所は 1 バイトも変わらない。質問は 1 度だけ知らせ、答えは相手へ届く。変更は nexarch/<チーム> に入り、取り込むと元のブランチへ入る。
    対象: remote_teams.start・tool・watch_loop。根拠: docs/remote-teams.md の「借りる側の動き」。"""
    from app.commander import team_runner

    told: list[dict] = []
    monkeypatch.setattr(team_runner, "_notify", told.extend)
    (board.work / "a.txt").write_text("not committed\n")
    before = _picture(board.work)
    team = board.draft()
    answer = board.start(team, text="## 目的\n青くする")
    assert answer.status_code == 200, answer.text
    now = board.running(team)
    assert _picture(board.work) == before
    assert now["machine"] == "pc" and now["leader_run"]["status"] == "running" and now["remote"]["uncommitted"] is True and "draft" not in now
    sent = board.lender.team
    assert sent["key"] == team and sent["text"] == "## 目的\n青くする" and sent["branch"] == "main" and sent["local_only"] is False
    assert (board.lender.dest / "a.txt").read_text() == "not committed\n"
    assert str(board.work) not in json.dumps(sent, ensure_ascii=False)                  # 手元の道は渡さない

    board.lender.say(questions=[{"id": "q1", "question": "色は？", "options": ["青"], "required": True, "answer": None, "asked_at": 1.0}])
    board.until(team, lambda t: t.get("questions"))
    row = next(t for t in board.client.get(f"{API}/teams?summary=true").json()["teams"] if t["id"] == team)
    assert row["room"]["attention"] and row["remote"]["name"] == "推論 PC" and row["remote"]["lost"] == ""
    assert board.post(f"{team}/questions/q1/answer", answer="青").json() == {"ok": True}
    assert get_team(team)["questions"][0]["answer"] == "青"                              # 押した結果が、すぐ板に出る
    assert board.lender.told[-1]["arguments"] == {"kind": "answer", "question_id": "q1", "text": "青"}

    board.lender.outputs["図/色.svg"] = b"<svg/>"
    board.lender.commit("blue.txt", "blue\n")
    board.lender.finish()
    done = board.until(team, lambda t: (t.get("result") or {}).get("can_land"))
    assert git(board.work, "rev-parse", f"nexarch/{team}").strip() == board.lender.head == done["git"]["head"]
    assert _picture(board.work) == before and (teams.outputs_dir(team) / "図" / "色.svg").read_bytes() == b"<svg/>"
    assert [e["notify_kind"] for e in told] == ["team_question", "team_finish"]
    from app.project_lab import team_view

    assert [f["path"] for f in team_view.summary_of(done)["files"]] == ["blue.txt"]       # 渡した時の変更（a.txt）は、チームの変更に数えない

    git(board.work, "commit", "-qam", "mine")
    assert board.post(f"{team}/leader/land").status_code == 200
    assert (board.work / "blue.txt").read_text() == "blue\n" and (board.work / "a.txt").read_text() == "not committed\n"
    assert board.post(f"{team}/close", summary="受け取りました").status_code == 200
    closed = board.until(team, lambda t: t["remote"].get("closed"))
    assert closed["leader_run"]["status"] == "done" and closed["result"]["landed"] is True and board.lender.received == 1
    refused = board.post(f"{team}/leader/run", goal="もう少し")
    assert refused.status_code == 409 and "閉じて" in refused.json()["detail"]
    assert board.client.delete(f"{API}/teams/{team}", headers=CSRF_HEADERS).status_code == 200
    assert "refs/nexarch" not in git(board.work, "for-each-ref") and board.lender.received == 1


def test_wakes_a_sleeping_machine_and_shows_the_steps(board, monkeypatch):
    """目的: 寝ている機械を選んでも、起こしてから任せ、途中の段が札に出ること。
    評価: 一覧は寝ている機械を起こさず前の答えで選べると出す。任せると合図を 1 回送り、起こしています → 始まる。
    対象: team_machines.overview・remote_teams.view。根拠: 約束の「起こす → 送る → 頼む」。"""
    assert [m["id"] for m in board.client.get(f"{API}/team-machines").json()["machines"]] == ["pc"]
    board.world.sleep()
    offered = board.client.get(f"{API}/team-machines").json()["machines"][0]
    assert offered["ready"] is True and offered["asleep"] is True
    seen: list[str] = []
    keep = remote_teams._say  # noqa: SLF001
    monkeypatch.setattr(remote_teams, "_say", lambda team, said, done=None, total=None: (seen.append(said), keep(team, said, done, total)))
    sent = _wakes(board.world, monkeypatch)
    team = board.draft()
    assert board.start(team).json()["remote"]
    board.running(team)
    assert sent and "起こしています" in seen and "資料を送っています" in seen and seen[-1] == "始めています"


@pytest.mark.parametrize("when", ["before", "after"])
def test_the_same_request_twice_makes_one_team(board, when):
    """目的: 頼んだ返事が届かなくても、2 つ目のチームを作らないこと。
    評価: 最初の頼みを、届く前・届いた後に切る。同じ key で聞き直し、相手のチームは 1 つ。
    対象: remote_teams._ask。根拠: 約束の「同じ key は同じチームを返す」。"""
    board.world.lender.cut.append((when, "POST", "/teams"))
    team = board.draft()
    board.start(team)
    board.running(team)
    keys = [json.loads(c["body"])["key"] for c in board.world.lender.calls("POST", "/teams")]
    assert keys == [team, team] and board.lender.team["key"] == team


def test_a_cut_line_is_shown_and_continues_after_a_restart(board, monkeypatch):
    """目的: 通信が切れてもチームは動き続け、札に「つながりません」と出し、戻ったら・起動し直しても続きから写すこと。
    評価: 切る → lost が出て、板の記録は「実行中」のまま。押した操作はすぐ理由つきで断る。AONEXIS を起動し直し（板だけから）、線を戻すと、切れている間の変更が届く。起動時の回収は触らない。
    対象: remote_teams.watch_loop。根拠: 約束の 7・8。"""
    from app.commander import team_dispatch, team_runner, team_watch

    team = board.draft()
    board.start(team)
    board.running(team)
    board.world.lender.down = True
    board.until(team, lambda t: remote_teams.view(t)["lost"])
    assert get_team(team)["leader_run"]["status"] == "running"
    monkeypatch.setattr("app.addons.remote.RECONNECT_S", 30.0)
    monkeypatch.setattr(remote_teams, "PRESS_S", 0.2)
    async def still_up(_node):               # 切れた直後の健康確認は、まだ起きている扱い（何度か続けて外れるまで変えない）
        nodes.state("pc").healthy = True
        return {"ok": False}

    monkeypatch.setattr(nodes, "probe", still_up)
    pressed = time.monotonic()
    refused = board.post(f"{team}/leader/note", text="伝えて")
    assert refused.status_code == 503 and "もう一度押してください" in refused.text and time.monotonic() - pressed < 5, refused.text   # 押した人を 3 分待たせない
    board.reboot()
    assert team_leader.recover_interrupted()["leaders"] == 0
    team_runner.recover_interrupted()
    team_dispatch.tick()
    team_watch.tick()
    assert get_team(team)["leader_run"]["status"] == "running" and "stop_requested" not in get_team(team)["leader_run"]
    board.lender.commit("late.txt", "late\n")
    board.lender.finish()
    board.world.lender.down = False
    done = board.until(team, lambda t: (t.get("result") or {}).get("can_land"))
    assert remote_teams.view(done)["lost"] == "" and git(board.work, "show", f"nexarch/{team}:late.txt") == "late\n"


@pytest.mark.parametrize("setting", ["auto", "ask", "never"])
def test_a_machine_that_falls_asleep_midway_is_woken_once(board, monkeypatch, tmp_path, setting):
    """目的: チームの途中で機械が眠ったら、だれかが起こすまで待ち続けず、起こしてよいかの表を通して 1 回だけ起こし、続きから写すこと。「聞いてから」なら 1 度だけ聞き、「起こさない」なら訳を札に出して待つこと。
    評価: 動いている途中で眠らせ、合図の数・問いの数・札の文を見る。起きた後にもう 1 度眠らせても、同じ頼みでは起こさない。人が起こせば、どの設定でも続きが届く。
    対象: remote_teams._rouse。根拠: 2027-01-02 の点検（途中で眠ると待ち続ける）。"""
    from app.placement import asks, store

    team = board.draft()
    board.start(team)
    board.running(team)
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    store.put_raw("prefs", {"wake": setting})
    asks.reset_for_tests()

    async def alive(_node, _seconds=0):          # 偽の機械は、寝ていても TCP だけは受ける
        return not board.world.lender.down

    monkeypatch.setattr(nodes, "machine_alive", alive)
    nodes.remember("pc", "games", False)
    sent = _wakes(board.world, monkeypatch)
    board.world.sleep()
    if setting == "auto":
        board.until(team, lambda t: sent and not remote_teams.view(t)["lost"])
        board.world.sleep()
    why = {"auto": "つながりません", "ask": "起こす前に聞く設定です", "never": "起こさない設定です"}[setting]
    board.until(team, lambda t: why in remote_teams.view(t)["lost"] if setting != "auto" else remote_teams.view(t)["lost"])
    time.sleep(0.5)                              # 何度かつなぎ直しても、増えない
    assert len(sent) == (setting == "auto") and len(asks._asks) == (setting == "ask")  # noqa: SLF001
    assert get_team(team)["leader_run"]["status"] == "running"
    board.lender.commit("late.txt", "late\n")
    board.lender.finish()
    board.world.lender.down = False
    done = board.until(team, lambda t: (t.get("result") or {}).get("can_land"))
    assert remote_teams.view(done)["lost"] == ""
    asks.reset_for_tests()


def test_the_card_recovers_as_soon_as_the_line_is_back(board, monkeypatch):
    """目的: 線が戻ったら、相手に変化が無くても、すぐ「つながりません」を消すこと。
    評価: 変わるまで 4 秒待つ相手で、切って戻す → 2 秒以内に lost が消える。
    対象: backend/app/commander/remote_teams.py
    根拠: 2026-12-28 実機で、代理が戻ってから消えるまで 27 秒かかった。"""
    team = board.draft()
    board.start(team)
    board.running(team)
    board.world.lender.down = True
    board.until(team, lambda t: remote_teams.view(t)["lost"])
    monkeypatch.setattr(remote_teams, "WAIT_S", 4)
    board.world.lender.down = False
    back = time.monotonic()
    board.until(team, lambda t: not remote_teams.view(t)["lost"])
    assert time.monotonic() - back < 2


def test_restart_while_starting(board):
    """目的: 始めている途中で AONEXIS を起動し直しても、2 つに増えず、下書きにも戻らず、続きから始まること。
    評価: 線を切ったまま任せ、束の姿を決めた所で起動し直し、線を戻す。
    対象: remote_teams._prepare・_begin。根拠: 約束の 7。"""
    board.world.lender.cut.extend([("after", "POST", "/teams")] * 3)
    team = board.draft()
    board.start(team)
    board.until(team, lambda t: (t.get("remote") or {}).get("step") == "asking")
    base = get_team(team)["remote"]["base"]
    (board.work / "b.txt").write_text("changed after\n")
    board.reboot()
    now = board.running(team)
    assert now["remote"]["base"] == base == board.lender.team["base"] and (board.lender.dest / "b.txt").read_text() == "b\n"


def test_refusals_come_back_to_the_draft(board, monkeypatch):
    """目的: 任せられなかったら、直した文を残して下書きに戻り、理由が札に出ること。
    評価: 相手に Claude/Codex が無い・鍵のファイルがある・守る会話。どれも束を送らず、作業場所に印を残さない。
    対象: remote_teams._back_to_draft・team_bundle.check_contents。根拠: 約束の 1・4。"""
    team = board.draft()
    board.lender.offer.update(ready=False, reason="チームリーダーになる Claude Code が入っていないか、ログインしていません")
    board.start(team, text="## 目的\n直した文")
    back = board.until(team, lambda t: t.get("draft"))
    assert back["draft"]["text"] == "## 目的\n直した文" and "ログインしていません" in back["draft"]["error"] and not back.get("machine") and not back.get("leader_run")
    machines = board.client.get(f"{API}/team-machines").json()
    assert machines["machines"][0]["ready"] is False and "ログイン" in machines["machines"][0]["reason"] and machines["recommended"] == ""

    board.lender.offer.update(ready=True, reason="")
    (board.work / ".env").write_text("KEY=1\n")
    board.start(team)
    back = board.until(team, lambda t: ".env" in (t.get("draft") or {}).get("error", ""))
    (board.work / ".env").unlink()

    monkeypatch.setattr(remote_teams, "_confidential", lambda team: True)
    board.start(team)
    back = board.until(team, lambda t: "ローカル LLM" in (t.get("draft") or {}).get("error", ""))
    assert back["local_only"] is True
    assert not board.world.lender.uploads and board.lender.team is None and "refs/nexarch" not in git(board.work, "for-each-ref")
    board.lender.offer["closed_reason"] = ""
    board.start(team)
    board.running(team)
    assert board.lender.team["local_only"] is True


def test_only_a_machine_at_hand_gets_the_folder(board):
    """目的: 作業場所の中身を渡すのは、手元の機械だけ。許可が無い機械は、選ぶ所にも出さないこと。
    評価: 手元と扱わない機械は理由つきで選べない・頼んでも 403。チームの許可を外すと一覧から消え、頼めない。
    対象: team_machines.overview・known。根拠: 約束の 4 と「許可」。"""
    nodes.update("pc", {"trust": "external"})
    offered = board.client.get(f"{API}/team-machines").json()["machines"][0]
    assert offered["ready"] is False and "手元の機械" in offered["reason"]
    team = board.draft()
    assert board.start(team).status_code == 403 and get_team(team)["draft"]
    nodes.update("pc", {"trust": "home_lan", "trust_ack": True})
    board.permit(False)
    assert board.client.get(f"{API}/team-machines").json()["machines"] == []
    board.start(team)
    assert "許可" in board.until(team, lambda t: (t.get("draft") or {}).get("error"))["draft"]["error"] or "lend_not_allowed" in get_team(team)["draft"]["error"]
    assert board.post(f"{team}/draft/start", machine="nowhere").status_code == 409


def test_default_and_recommended_machine(board, monkeypatch):
    """目的: 既定の機械を選べ、この機械にリーダーになれる CLI が無い時は、動かせる機械を勧めること。
    評価: この機械で動かせる → 勧めは空。動かせない → pc。既定を pc にすると、いつも pc。知らない機械は断る。
    対象: team_machines.overview・set_default。根拠: 約束の要点「既定は設定、札で 1 回ごとに変えられる」。"""
    monkeypatch.setattr(team_leader, "unavailable", lambda team: "")
    first = board.client.get(f"{API}/team-machines").json()
    assert first["here"]["ready"] is True and first["default"] == "" and first["recommended"] == ""
    monkeypatch.setattr(team_leader, "unavailable", lambda team: "CLI がありません")
    assert board.client.get(f"{API}/team-machines").json()["recommended"] == "pc"
    monkeypatch.setattr(team_leader, "unavailable", lambda team: "")
    put = lambda machine: board.client.put(f"{API}/settings/team-machine", json={"machine": machine}, headers=CSRF_HEADERS)  # noqa: E731
    assert put("nowhere").status_code == 409 and put("pc").status_code == 200
    chosen = board.client.get(f"{API}/team-machines").json()
    assert chosen["default"] == chosen["recommended"] == "pc"
    assert put("").status_code == 200 and board.client.get(f"{API}/team-machines").json()["recommended"] == ""


def test_revoked_or_forgotten_team_stops_here_too(board):
    """目的: 相手が許可を取り消した・片付けたチームを、いつまでも「実行中」にしないこと。受け取った変更は残ること。
    評価: 変更を受け取った後に取り消す → 止まった理由が出て、見張りが終わり、ブランチは残る。閉じる・消すは手元だけでできる。
    対象: remote_teams._gone・before_delete。根拠: 約束の「許可を取り消したら、その相手のチームを止める」。"""
    team = board.draft()
    board.start(team)
    board.running(team)
    head = board.lender.commit("half.txt", "half\n")
    board.until(team, lambda t: t["git"].get("head") == head)
    board.world.lender.borrowers.clear()
    stopped = board.until(team, lambda t: t["leader_run"]["status"] == "stopped")
    assert stopped["remote"]["gone"] and stopped["remote"]["problem"] and git(board.work, "rev-parse", f"nexarch/{team}").strip() == head
    done = board.client.delete(f"{API}/teams/{team}", headers=CSRF_HEADERS)
    assert done.status_code == 200 and "まだ取り込んでいない" in done.json()["kept"][0]


def test_stop_before_it_starts(board):
    """目的: 送っている途中でも止められ、下書きに戻ること。
    評価: 相手が寝ていて起きない間に止める → 頼まずに下書きへ戻る。走った後の止める・続けるは相手へ届く。
    対象: remote_teams.tool・_still_wanted。根拠: 札の「止める」。"""
    held = remote_teams._send  # noqa: SLF001
    gate = asyncio.Event()

    async def slow(*args):
        await asyncio.wait_for(gate.wait(), 10)
        return await held(*args)

    remote_teams._send = slow  # noqa: SLF001
    try:
        team = board.draft()
        board.start(team)
        board.until(team, lambda t: (t.get("remote") or {}).get("base"))
        early = board.client.delete(f"{API}/teams/{team}", headers=CSRF_HEADERS)
        assert early.status_code == 409 and get_team(team)["remote"]["stop"]
        assert board.post(f"{team}/leader/stop").json() == {"stopped": True}
        board.world.call(gate.set)
        back = board.until(team, lambda t: t.get("draft"))
    finally:
        remote_teams._send = held  # noqa: SLF001
    assert "止めました" in back["draft"]["error"] and board.lender.team is None
    board.start(team)
    board.running(team)
    assert board.post(f"{team}/leader/stop").status_code == 200 and get_team(team)["leader_run"]["status"] == "stopped"
    assert board.post(f"{team}/leader/resume").status_code == 200
    board.lender.commit("x.txt", "x\n")
    board.lender.finish()
    board.until(team, lambda t: (t.get("result") or {}).get("can_land"))


def _asleep(board, monkeypatch, tmp_path, setting: str) -> list:
    """動いているチームの機械を、この AONEXIS が休ませた形にする。答えは、送った合図の並び。"""
    from app.models_mgmt import node_ops
    from app.placement import asks, store

    async def alive(_node, _seconds=0):          # 偽の機械は、寝ていても TCP だけは受ける
        return not board.world.lender.down

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path)
    store.put_raw("prefs", {"wake": setting})
    asks.reset_for_tests()
    monkeypatch.setattr(nodes, "machine_alive", alive)
    monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: board.world.lender.down)
    monkeypatch.setattr("app.addons.remote_run.CANCEL_WAIT_S", 0.3)
    nodes.remember("pc", "games", False)
    sent = _wakes(board.world, monkeypatch)
    board.world.sleep()
    return sent


def _lines(board) -> list[str]:
    """相手に届いた control の操作。"""
    return [row["arguments"]["action"] for row in board.lender.told if row["name"].endswith("_control")]


@pytest.mark.parametrize("setting", ["auto", "ask", "never"])
def test_stopping_a_team_on_a_sleeping_machine_does_not_wake_it(board, monkeypatch, tmp_path, setting):
    """目的: 止めるためだけには、眠っている機械を起こさず、聞きもしない。どの設定でも「次に起きた時に止めます」と分かり、起きたら続きを動かす前に止まる。本体を起動し直しても忘れない。
    評価: 眠らせてから止め、合図と問いが 0 のまま、返事・道具の答え・画面へ渡す形に「待ち」が出る。起動し直した後、人が起こすと相手に stop が 1 回だけ届き、板が止まる。
    対象: remote_teams._stop・_rouse・view、stops.TEAM、api:POST /api/v1/commander/teams/{team_id}/leader/stop。根拠: 2027-01-03 の点検（自動なら起こし、聞く・起こさない設定では止めたい事がどこにも残らなかった）。"""
    from app.addons import remote
    from app.placement import asks

    team = board.draft()
    board.start(team)
    board.running(team)
    sent = _asleep(board, monkeypatch, tmp_path, setting)
    pressed = time.monotonic()
    answer = board.post(f"{team}/leader/stop")
    assert answer.status_code == 200 and answer.json()["stopped"] is False and "次に起きた時に止めます" in answer.json()["note"], answer.text
    assert time.monotonic() - pressed < 5
    told = remote_teams.tool(get_team(team), "control_deck.nexarch_team_control", {"team_id": team, "action": "stop"}, trusted=False)
    assert told["stopped"] is False and "次に起きた時に止めます" in told["note"]
    board.until(team, lambda t: remote_teams.view(t)["lost"])
    board.reboot()
    remote.reset_for_tests()
    time.sleep(0.6)                              # 見張りが何度かつなぎ直しても、起こさない
    assert sent == [] and asks._asks == {} and remote_teams.view(get_team(team))["stopping"] is True and _lines(board) == []  # noqa: SLF001
    board.world.lender.down = False
    done = board.until(team, lambda t: t["leader_run"]["status"] == "stopped")
    assert _lines(board) == ["stop"] and remote_teams.view(done)["stopping"] is False and not remote.load().get("stops")
    asks.reset_for_tests()


@pytest.mark.parametrize("how", ["resume", "note", "redo"])
def test_going_on_throws_the_old_stop_away(board, monkeypatch, tmp_path, how):
    """目的: 眠っている間に止めた後で、再開・伝言・やり直しをしたら、前の「止める」が後から届いて、続けた仕事を止めないこと。まだ動いていると断られた再開は、断りを見せずに続ける。
    評価: 眠らせて止め、続ける操作をする（人の頼みなので起こす）。相手に stop は届かず、控えが消え、動いたまま。対象: remote_teams._go_on、stops.forget。根拠: 2027-01-03 の点検。"""
    from app.addons import remote

    team = board.draft()
    board.start(team)
    board.running(team)
    sent = _asleep(board, monkeypatch, tmp_path, "auto")
    assert board.post(f"{team}/leader/stop").json()["stopped"] is False
    board.lender.busy = how == "resume"
    answer = board.post(f"{team}/leader/resume") if how == "resume" else board.post(f"{team}/leader/note", text="続けて") if how == "note" else \
        remote_teams.tool(get_team(team), "control_deck.nexarch_team_task", {"team_id": team, "action": "redo", "task_id": 1}, trusted=True)
    assert how == "redo" or answer.status_code == 200, answer.text
    board.until(team, lambda t: not remote_teams.view(t)["lost"])
    board.world.call(nodes.probe, nodes.get("pc"))
    time.sleep(0.3)
    assert sent and "stop" not in _lines(board) and not remote.load().get("stops")
    assert get_team(team)["leader_run"]["status"] == "running" and remote_teams.view(get_team(team))["stopping"] is False


def test_a_stop_stands_when_going_on_could_not_be_told(board, monkeypatch, tmp_path):
    """目的: 続ける操作を伝えられなければ、前の「止める」は生きたまま。動かす機械を変えない操作（設定など）でも消えない。
    評価: 起こさない設定で眠らせて止め、再開を押して断らせる。控えが残り、起きたら止まる。対象: remote_teams._go_on、stops.again。"""
    team = board.draft()
    board.start(team)
    board.running(team)
    _asleep(board, monkeypatch, tmp_path, "never")
    assert board.post(f"{team}/leader/stop").json()["stopped"] is False
    assert board.post(f"{team}/leader/resume").status_code == 503
    assert remote_teams.view(get_team(team))["stopping"] is True
    board.world.lender.down = False
    board.until(team, lambda t: t["leader_run"]["status"] == "stopped")
    assert _lines(board) == ["stop"]


def test_stop_while_asking_a_machine_that_fell_asleep(board, monkeypatch, tmp_path):
    """目的: 頼んだ返事を受け取れないまま眠った機械のチームも、止めるために起こさない。次に起きた時に番号を聞き、止める。
    評価: 頼みが届いた後に眠らせて止め、合図 0。起こすと、チームは 1 つのままで、stop が届いて止まる。対象: remote_teams._begin。根拠: 2027-01-03 の点検（始める途中の停止も同じ道だった）。"""
    from app.placement import store

    keep = board.lender._start  # noqa: SLF001

    def start(body):
        keep(body)
        board.world.lender.down = True                # 受けた直後に眠り、返事は届かない
        return 503, {}

    board.lender._start = start  # noqa: SLF001
    team = board.draft()
    board.start(team)
    board.until(team, lambda _t: board.lender.team)
    sent = _asleep(board, monkeypatch, tmp_path, "never")          # 押す前から進んでいる頼みには、起こさせない
    assert board.post(f"{team}/leader/stop").status_code == 200 and remote_teams.view(get_team(team))["stopping"] is True
    time.sleep(0.5)
    store.put_raw("prefs", {"wake": "auto"})
    time.sleep(0.6)
    assert sent == []
    board.lender._start = keep  # noqa: SLF001
    board.world.lender.down = False
    board.until(team, lambda t: t["leader_run"]["status"] == "stopped")
    assert _lines(board) == ["stop"]


def test_an_older_answer_does_not_undo_a_stop(board, caplog):
    """目的: 止めた結果を出した後に、止める前に頼んだ様子が届いても、「実行中」へ戻らないこと。
    評価: 走っている様子を取っておき、止めた後にそれを重ねる → 止まったまま。止めた後に頼んだ様子は重なる。
    対象: remote_teams._adopt・_pressed。根拠: 2027-01-01 Linux の全部の試験で、止めた直後に running と読めた（16 回に 3 回）。"""
    import copy

    team = board.draft()
    board.start(team)
    board.running(team)
    before, old = remote_teams._pressed.get(team, 0), copy.deepcopy(board.lender.state)  # noqa: SLF001
    assert board.post(f"{team}/leader/stop").status_code == 200 and get_team(team)["leader_run"]["status"] == "stopped"
    remote_teams._adopt(team, {"state": old, "revision": "old"}, "", before)  # noqa: SLF001
    assert get_team(team)["leader_run"]["status"] == "stopped" and get_team(team)["remote"]["revision"] != "old"
    remote_teams._adopt(team, {"state": old, "revision": "new"}, "", remote_teams._pressed[team])  # noqa: SLF001
    assert get_team(team)["leader_run"]["status"] == "running"
    assert "進められません" not in caplog.text        # 見張りの中の間違いは、やり直しで隠れる（結果だけでは分からない）


def test_bad_changes_and_outputs_are_refused(board):
    """目的: 相手から来た物を信じず、作業場所の外・.git へ書かず、受け取れない変更は理由を出すこと。
    評価: 成果物の名前に .. と隠しファイル・大きさの違い。枝に外を指すリンク。どれも置かれず、チームは見え続ける。直した変更は、次に受け取れる。
    対象: remote_teams._output_path・_receive_branch。根拠: 約束の 6。"""
    team = board.draft()
    board.start(team)
    board.running(team)
    board.lender.outputs |= {"../out.txt": b"x", "a/../../b": b"x", ".hidden/x": b"x", "task1-ab/.codex/auth.json": b"x", "task1-ab/.codex/generated_images/.x": b"x",
                             "task1-ab/.codex/generated_images/絵.png": b"png", "ok.txt": b"ok"}
    (board.lender.dest / "evil").symlink_to("/etc/passwd")
    board.lender.commit("x.txt", "x\n")
    now = board.until(team, lambda t: t["remote"].get("problem"))
    assert "evil" in now["remote"]["problem"] and not (now.get("git") or {}).get("enabled") and "nexarch/" not in git(board.work, "branch", "--list")
    board.until(team, lambda t: (teams.outputs_dir(team) / "ok.txt").is_file())
    board.until(team, lambda t: (teams.outputs_dir(team) / "task1-ab/.codex/generated_images/絵.png").is_file())        # 箱の中で作った画像の決まった場所（2026-12-28 実機）
    assert sorted(p.name for p in teams.outputs_dir(team).rglob("*") if p.is_file()) == ["ok.txt", "絵.png"]
    git(board.lender.dest, "checkout", "-q", "-B", f"nexarch/{THEIRS}", board.lender.team["base"])
    head = board.lender.commit("y.txt", "y\n")
    fine = board.until(team, lambda t: (t.get("git") or {}).get("head") == head)
    assert fine["remote"]["problem"] == ""


def test_next_team_sends_only_the_difference(board):
    """目的: 同じ作業場所から続けて任せるとき、全部を送り直さないこと。相手が前の物を失っていたら、初めから送り直すこと。
    評価: 2 つ目の束に、前に送ったコミットが前提として書かれている。3 つ目は bundle_incomplete の後、前提の無い束になる。
    対象: remote_teams._previous_base・_ask。根拠: 約束の「足りない分を送る」。"""
    first = board.draft()
    board.start(first)
    base = board.running(first)["remote"]["base"]
    board.lender.team = None
    second = board.draft()
    board.start(second)
    board.running(second)
    assert board.lender.team["bundle"] == "" and board.lender.team["base"] == base               # 同じ姿なら、束は要らない
    (board.work / "c.txt").write_text("c\n")
    board.lender.team, board.lender.forgot_store = None, True
    third = board.draft()
    board.start(third)
    board.running(third)
    heads = [row["data"].split(b"\n\n")[0].decode() for row in board.world.lender.uploads.values()]
    assert f"-{base}" in heads[1] and "\n-" not in heads[2] and (board.lender.dest / "c.txt").read_text() == "c\n"


def test_folder_without_git(board, env):  # noqa: F811
    """目的: git でない作業場所も任せられ、できた物がそのまま入ること。鍵がある時は、git にする前に断ること。
    評価: 鍵あり → .git も作られない。鍵なし → 終わると変更が作業場所に入る（手元のチームと同じ）。
    対象: remote_teams._fast_forward・team_bundle.check_folder。根拠: 手元のチームの git の決まり。"""
    plain = board.work.parent / "plain"
    plain.mkdir()
    (plain / "memo.txt").write_text("memo\n")
    (plain / "id_rsa").write_text("x\n")
    board.work = plain
    team = board.draft()
    board.start(team)
    board.until(team, lambda t: "id_rsa" in (t.get("draft") or {}).get("error", ""))
    assert not (plain / ".git").exists()
    (plain / "id_rsa").unlink()
    board.start(team)
    board.running(team)
    board.lender.commit("made.txt", "made\n")
    board.lender.finish()
    done = board.until(team, lambda t: (t.get("result") or {}).get("landed"))
    assert (plain / "made.txt").read_text() == "made\n" and not done["result"]["can_land"]


def test_board_and_settings_of_a_far_team(board):
    """目的: 画面の操作のうち、動いている機械で行う物は届き、板を手で動かす物は理由つきで断ること。
    評価: 設定・役割・リーダー・やり直し・取り下げ・依頼は相手の道具になる。メンバー・手の仕事は 409。通知は手元だけ。選べるモデルは相手の物。
    対象: commander/router.py の _elsewhere・_only_here。根拠: 約束の 3（道具）。"""
    team = board.draft()
    board.start(team)
    board.running(team)
    board.lender.say(tasks=[{"id": 1, "title": "塗る", "status": "blocked", "leader_managed": True, "blocked_reason": "色が無い"}])
    board.until(team, lambda t: t.get("tasks"))
    url = f"{API}/teams/{team}"
    client, h = board.client, CSRF_HEADERS
    assert client.put(url, json={"brief": "青く", "max_parallel": 2}, headers=h).status_code == 200
    assert board.lender.told[-1]["arguments"] == {"settings": {"brief": "青く", "max_parallel": 2}, "confirmed_by_user": True}
    assert client.put(f"{url}/roles", json={"roles": [{"name": "implement"}]}, headers=h).status_code == 200
    assert client.put(f"{url}/leader", json={"leader": {"cli": "claude"}}, headers=h).status_code == 200
    assert board.post(f"{team}/tasks/1/redo", note="青で").status_code == 200 and board.post(f"{team}/tasks/1/drop").status_code == 200
    assert board.post(f"{team}/tasks/1/handoff", endpoint={"cli": "claude", "account": "default", "model": "opus"}).status_code == 200
    assert board.lender.told[-1]["arguments"] == {"action": "reassign", "task_id": 1, "choice_id": "claude:default:opus"}
    sent = len(board.lender.told)
    assert client.put(f"{url}/notify", json={"notify": False}, headers=h).status_code == 200 and get_team(team)["notify"] is False
    for answer in (client.put(f"{url}/members", json={"members": []}, headers=h), board.post(f"{team}/tasks", title="手で"), client.delete(f"{url}/tasks/1", headers=h)):
        assert answer.status_code == 409 and "推論 PC" in answer.json()["detail"]
    assert len(board.lender.told) == sent
    client.get(f"{API}/team-machines")
    assert [c["id"] for c in client.get(f"{API}/model-choices?team={team}").json()["choices"]] == ["claude:default:opus"]
    listed = next(t for t in client.get(f"{API}/teams").json()["teams"] if t["id"] == team)
    assert listed["remote"]["machine"] == "pc" and "draft" not in listed["remote"] and "text" not in listed["remote"]


def test_the_assistant_uses_the_same_tools(board):
    """目的: 会話のアシスタントの道具が、チームがどちらで動いていても同じ名前・同じ形で使えること。
    評価: 状態と結果は手元の写しから、伝言は相手へ、取り込みは手元の git で。設定の変更は、確認なしでは相手も変えない。
    対象: agent_mcp._run_nexarch・remote_teams.goes_there。根拠: 約束の「道具」。"""
    from app.addons import agent_mcp

    team = board.draft()
    board.start(team)
    board.running(team)
    claims = {"project_id": "x", "actor_user_id": board.world.user_id}
    monkey = pytest.MonkeyPatch()
    monkey.setattr(agent_mcp, "_nexarch_tools", lambda *a, **k: [{}])
    monkey.setattr(agent_mcp, "_team_for", lambda team_id, claims: get_team(team_id))
    try:
        run = lambda name, **args: agent_mcp._run_nexarch(f"control_deck.nexarch_team_{name}", {"team_id": team, **args}, claims, set())  # noqa: E731, SLF001
        assert run("status")["state"] and run("message", kind="note", text="青で")["ok"]
        assert board.lender.told[-1]["arguments"] == {"kind": "note", "text": "青で"}
        run("settings", settings={"max_parallel": 2})
        assert "confirmed_by_user" not in board.lender.told[-1]["arguments"]
        board.lender.commit("z.txt", "z\n")
        board.lender.finish()
        board.until(team, lambda t: (t.get("result") or {}).get("can_land"))
        assert [f["path"] for f in run("result")["files"]] == ["z.txt"]
        told = len(board.lender.told)
        assert run("finish", action="land")["needs_confirmation"] and run("finish", action="land", confirmed_by_user=True)["landed"]
        assert len(board.lender.told) == told and (board.work / "z.txt").is_file()
    finally:
        monkey.undo()


def test_mirror_keeps_the_board_readable():
    """目的: 相手の版が違う・壊れた写しでも、手元の一覧が落ちないこと。守りは相手の返事で弱まらないこと。
    評価: 形の違う欄は前のまま。local_only は偽で上書きされない。相手のチームの番号は自分の番号に読み替わる。
    対象: team_copy.adopt。根拠: 約束の「写す欄」。"""
    team = {"id": "t11111111", "name": "x", "tasks": [], "questions": [], "local_only": True, "notify": False, "git": {"origin_was_git": True, "base_branch": "main"}}
    team_copy.adopt(team, {"tasks": "壊れ", "questions": [{"id": 1}], "local_only": False, "notify": True, "leader_run": {"status": "running", "reason": f"nexarch/{THEIRS}-2"}}, theirs=THEIRS)
    assert team["tasks"] == [] and team["questions"] == [] and team["local_only"] is True and team["notify"] is False
    assert team["leader_run"]["reason"] == "nexarch/t11111111-2"


