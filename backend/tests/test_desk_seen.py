"""ほかの機械の作業の一覧を、相手が休んでも残す（app/addons/desk_seen.py・/llm/v1/lend/desk/work・app/home/work.py）。

目的: 司令塔のホームに、作業場の端末・CLI・実行・会話が並び、作業場が休んでも消えず「最後に見た様子」で残る。読むために起こさない・使用中にしない。
  画面の文字・打ったコマンド・会話の題・秘密の名前が、控えにも一覧にも入らない。
評価: 相手の口は、1 つのアプリを 2 台の役にして本物の通信で読む。休む・戻る・消えるは、作り物の答えと時計で確かめる。
対象: file:backend/app/addons/desk_seen.py, file:backend/app/home/work.py, api:GET /api/v1/llm/v1/lend/desk/work
根拠: 2027-01-02 利用者「基本 Mac 側で JOB を管理したい」（docs/design-remote-dev.md 4）。それまで、遠くの作業はホームに出ず、相手が休むと何が開いていたか分からなかった。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import Counter
from types import SimpleNamespace

import pytest

from app.addons import desk, desk_seen, remote
from app.home import work
from app.jobs import service as jobs
from app.models_mgmt import node_ops, nodes
from app.terminals import activity
from app.terminals.manager import manager
from tests.conftest import only_in
from tests.test_desk import LEND, served, two  # noqa: F401 - fixture（2 台の役）

PC = {"id": "pc", "name": "作業場", "base_url": "http://192.0.2.5:8000/v1", "created_at": "2027-01-01", "enabled": True, "models": []}
SAID, KEY = "内緒の相談の書き出し", "sk-ant-api03-" + "a1B2c3D4" * 6


# ---------------------------------------------------------------- 相手の側（読まれる口）
@pytest.fixture()
def far(two, monkeypatch):
    """作業場の役に、端末 3 つと仕事を置く。"""
    row = {"alive": True, "pid": 0, "created_at": time.time(), "cwd": "/srv/private/my-app"}
    monkeypatch.setattr(manager, "list_sessions", lambda: [{**row, "id": "aaaaaaaa", "program": "claude"}, {**row, "id": "bbbbbbbb", "program": "make"}, {**row, "id": "cccccccc", "program": "claude", "cwd": f"/srv/{KEY}"}])
    monkeypatch.setattr(activity, "look", lambda: activity.Look({"aaaaaaaa": "waiting", "bbbbbbbb": "working", "cccccccc": "limited"}, {"aaaaaaaa": "claude", "cccccccc": "claude"}, Counter()))
    monkeypatch.setattr(jobs, "_jobs", type(jobs._jobs)())
    monkeypatch.setattr(desk, "_last", {})
    two.work = lambda: two.http.get(f"{LEND}/work", headers=two.lend())
    return two


def _job(kind: str, title: str, owner: int, **values) -> None:
    job = jobs.Job(id=uuid.uuid4().hex[:12], kind=kind, title=title, status="running", owner_user_id=owner, progress={"status": SAID}, **values)
    jobs._jobs[job.id] = job


def _chat(owner: int, *, secret: bool) -> None:
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation, utcnow

    conversation, message = uuid.uuid4().hex, uuid.uuid4().hex
    _job("chat.completion", f"AI: {SAID}", owner, idempotency_key=message)
    with SessionLocal() as db:
        db.add(Conversation(id=conversation, title=SAID, owner_user_id=owner, confidential_at=utcnow() if secret else None))
        db.flush()
        db.add(ChatMessage(id=message, conversation_id=conversation, role="assistant", status="generating", model="m", meta_json="{}", job_id=next(reversed(jobs._jobs))))
        db.commit()


def _me() -> int:
    from app.database import SessionLocal
    from app.models import User

    with SessionLocal() as db:
        return db.query(User).filter(User.username == "admin").one().id


def test_rows_have_names_only(far):
    """題は、種類の言葉・プログラム・フォルダーの名前だけ。会話の題・Job の題と進みの文・フォルダーの道・秘密らしい名前は渡さない。鍵つきの会話・ほかの種類の仕事は、行そのものが無い。"""
    me = _me()
    _chat(me, secret=False), _chat(me, secret=True)
    _job("files.copy", f"{SAID} を写す", me), _job("patents.survey", SAID, me)
    answer = far.work()
    assert answer.status_code == 200, answer.text
    body = answer.json()
    assert body["boot"] > 0
    assert {(row["id"].partition(":")[0], row["kind"], row["title"], row["status"]) for row in body["rows"]} == {
        ("terminal", "code", "claude（my-app）", "idle"), ("terminal", "terminal", "make（my-app）", "running"), ("terminal", "code", "AI の CLI", "idle"),
        ("job", "chat", "会話", "running"), ("job", "tool", "ファイルの作業", "running")}
    for private in (SAID, "/srv", KEY):
        assert private not in answer.text
    assert [row["limited"] for row in body["rows"] if row["ref"] == "cccccccc"] == [True]


def test_terminals_need_their_own_permit_and_reading_is_not_using(far):
    """端末の許可が無ければ端末の行は無い。見るだけの口なので、読んでも「使用中」にならない（読まれ続けて眠れなくならない）。許可が無ければ断る。"""
    assert far.work().status_code == 200 and not desk._last and not desk.in_use()
    far.allow(desk=True, shell=False)
    assert far.work().json()["rows"] == []
    far.allow(desk=False, shell=False, power=True)
    assert far.work().status_code == 403


def test_the_reader_takes_the_real_answer(far, monkeypatch, tmp_path):
    """手元の側が、本物の口の答えをそのまま読める（両側の形が合っている）。"""
    monkeypatch.setattr(desk_seen, "data_dir", lambda: tmp_path)
    desk_seen.reset()
    nodes.state("pc").healthy = True
    try:
        asyncio.run(remote.check_permission("pc"))
        asyncio.run(desk_seen.tick())
        assert {row["title"] for row in desk_seen.rows()} == {"claude（my-app）", "make（my-app）", "AI の CLI"}
    finally:
        desk_seen.reset()
        nodes.state("pc").healthy = None


# ---------------------------------------------------------------- 手元の側（覚える）
class Far:
    """作り物の作業場。rows を答える。asleep の間に頼まれたら、試験を落とす。"""

    def __init__(self) -> None:
        self.rows: list[dict] = []
        self.boot, self.asked, self.error = 1000, 0, None
        self.cut, self.terminals = False, True

    def answer(self):
        self.asked += 1
        if self.error:
            raise self.error
        return {"boot": self.boot, "rows": self.rows, "cut": self.cut, "terminals": self.terminals}


@pytest.fixture()
def world(client, monkeypatch, tmp_path):
    """作業場 1 台を登録し、画面と端末を許してもらった司令塔。時計は進められる。"""
    it = SimpleNamespace(far=Far(), now=time.time(), file=tmp_path / "desk-seen.json", permit={"state": "approved", "allows": {"desk": True, "shell": True}}, nodes=[PC], writes=0)

    class Link:
        def __init__(self, node):
            assert nodes.state(node["id"]).healthy, "休んでいる機械に頼んだ"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def call(self, method, path, **_request):
            assert (method, path) == ("GET", "/desk/work")
            return it.far.answer()

    real = desk_seen.write_json

    def write(*args, **kw):
        it.writes += 1
        real(*args, **kw)

    monkeypatch.setattr(desk_seen, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(desk_seen, "write_json", write)
    monkeypatch.setattr(remote, "Link", Link)
    monkeypatch.setattr(remote, "permission", lambda _node: it.permit)
    monkeypatch.setattr(nodes, "list_nodes", lambda: it.nodes)
    monkeypatch.setattr(nodes, "_states", {})
    only_in(monkeypatch, desk_seen, "time", time=lambda: it.now, monotonic=lambda: it.now)
    nodes.state("pc").healthy = True

    def tick(seconds: float = 30.0) -> list[dict]:
        it.now += seconds
        asyncio.run(desk_seen.tick())
        return desk_seen.rows()

    it.tick = tick
    desk_seen.reset()
    yield it
    desk_seen.reset()


def _row(ident="terminal:aaaaaaaa", **values):
    return {"id": ident, "kind": "code", "title": "claude（my-app）", "status": "idle", "ref": "aaaaaaaa", "started_at": 100, "finished_at": None, "branch": None, "limited": False, **values}


def test_rows_stay_while_the_machine_rests(world):
    """休むと、行は最後に見た様子と時刻のまま残る。休んでいる間は 1 度も頼まない。戻って読めたら、いまの様子に戻る。司令塔を起動し直しても残る。"""
    world.far.rows = [_row(), _row("terminal:bbbbbbbb", ref="bbbbbbbb", status="running", kind="terminal", title="make（my-app）")]
    [first, second] = world.tick()
    assert (first["machine"], first["id"], first["status"], first["seen_at"]) == ("pc", "pc:terminal:aaaaaaaa", "idle", None)
    assert first["to"] == "/terminal?on=pc&session=aaaaaaaa" and second["status"] == "running"
    seen, asked = int(world.now), world.far.asked
    nodes.state("pc").healthy = False
    for _ in range(3):
        rows = world.tick(3600)
    assert [(row["status"], row["seen_at"]) for row in rows] == [("idle", seen), ("running", seen)] and world.far.asked == asked
    desk_seen.reset()                                                              # 起動し直した
    assert [(row["status"], row["seen_at"]) for row in desk_seen.rows()] == [("idle", seen), ("running", seen)]
    nodes.state("pc").healthy = True
    assert [row["seen_at"] for row in world.tick()] == [None, None]


def test_an_old_reading_is_told_even_when_the_machine_answers(world):
    """機械は起きているのに読めない時も、古い様子を「いま」と言わない。"""
    world.far.rows = [_row()]
    world.tick()
    world.far.error = remote.RemoteError("lender_unreachable", "x", transient=True)
    assert world.tick()[0]["seen_at"] is None
    assert world.tick(300)[0]["seen_at"] is not None


@pytest.mark.parametrize("rebooted", [False, True])
def test_rows_that_vanished_while_resting(world, rebooted):
    """休んでいる間に消えた行は「終わった」として 1 日残す（再起動なら、そう言う）。起きている間に消えた行は、終わるのを見ていたので、ただ消す。"""
    world.far.rows = [_row(), _row("terminal:bbbbbbbb", ref="bbbbbbbb")]
    world.tick()
    world.far.rows = [_row()]
    assert [row["id"] for row in world.tick()] == ["pc:terminal:aaaaaaaa"]
    nodes.state("pc").healthy = False
    world.tick(600)
    nodes.state("pc").healthy, world.far.rows = True, []
    world.far.boot += 5000 if rebooted else 1                                       # 起動の時刻は、時刻合わせで少しずれる
    [gone] = world.tick()
    assert gone["status"] == "gone" and gone["finished_at"] and ("再起動" in gone["progress"]["text"]) is rebooted
    assert len(world.tick(3600)) == 1 and world.tick(24 * 3600) == []


def test_it_writes_only_when_something_changed(world):
    """同じ様子なら、見た時刻を残すために 10 分に 1 回だけ書く。続けて変わっても 1 分に 1 回まで。休んだのを見た時は、時刻も 1 回書く。"""
    world.far.rows = [_row()]
    for _ in range(19):
        world.tick()
    assert world.writes == 1
    world.tick(), world.tick()
    assert world.writes == 2
    for state in ("running", "idle") * 4:
        world.far.rows = [_row(status=state)]
        world.tick(10)
    assert world.writes <= 4
    world.tick(60)
    before = world.writes
    nodes.state("pc").healthy = False
    world.tick(), world.tick(), world.tick()
    assert world.writes == before + 1
    assert world.file.stat().st_mode & 0o077 == 0 and world.file.stat().st_size < 1000


def test_sleeping_reads_once_more_first(world, monkeypatch):
    """眠らせる・電源を切る前に、1 回読んで覚える。読めなくても、眠らせるのは止めない。"""
    async def sent(*_args, **_kw):
        return 200, {"ok": True}

    monkeypatch.setattr(node_ops, "lent_power", lambda _node: False)
    monkeypatch.setattr(node_ops, "call", sent)
    monkeypatch.setattr(nodes, "remember", lambda *_a, **_k: None)
    world.far.rows = [_row()]
    asyncio.run(node_ops.power(PC, "suspend"))
    assert json.loads(world.file.read_text())["pc"]["rows"][0]["id"] == "terminal:aaaaaaaa"
    world.far.error = RuntimeError("切れた")
    asyncio.run(node_ops.power(PC, "suspend"))


@pytest.mark.parametrize("end", ["unregistered", "permit", "refused"])
def test_rows_go_with_the_permission(world, end):
    """登録を消した・許可が無くなった・相手が断ったら、控えも捨てる。"""
    world.far.rows = [_row()]
    world.tick()
    if end == "unregistered":
        world.nodes = []
    elif end == "permit":
        world.permit = {}
    else:
        world.far.error = remote.RemoteError("lend_not_allowed", "x", 403)
    assert world.tick() == [] and "aaaaaaaa" not in world.file.read_text()


@pytest.mark.parametrize("bad", [
    {"status": "壊れた"}, {"kind": "<script>"}, {"id": "terminal:../../x"}, {"id": 3}, {"title": 5}, {"ref": "a&b=c"}, {"ref": None}, {"started_at": "昨日"}, {"started_at": float("inf")},
])
def test_what_the_other_side_says_is_checked(world, bad):
    """形の違う行は捨てる（ほかの行は残す）。長い題は切り、多すぎる行は読まない。"""
    world.far.rows = [_row(**bad), _row("terminal:bbbbbbbb", ref="bbbbbbbb", title="長" * 5000), "行でない", *(_row(f"terminal:{n:08x}", ref=f"{n:08x}") for n in range(200))]
    rows = world.tick()
    assert 1 < len(rows) <= desk_seen.ROWS_MAX and all(row["id"] != "pc:terminal:aaaaaaaa" for row in rows) and max(len(row["title"]) for row in rows) <= 130


def test_home_shows_them_to_admins_only(world, monkeypatch):
    """ホームには管理者だけに出る。いまの様子は数え、古い様子は数えず後ろに置く。"""
    monkeypatch.setattr(work, "SOURCES", (work._far,))
    world.far.rows = [_row(), _row("project:7", ref="my app/7", kind="command", title="my app の実行", status="running"), _row("job:1", ref="", kind="tool", title="ファイルの作業", status="waiting")]
    world.tick()
    answer = work.collect(1, admin=True)
    assert (len(answer["items"]), answer["running"], answer["waiting"]) == (3, 1, 1) and work.collect(1, admin=False)["items"] == []
    assert {row["to"] for row in answer["items"]} == {"/terminal?on=pc&session=aaaaaaaa", "/project-lab?on=pc&project=my%20app&run=7", "/files?on=pc"}
    nodes.state("pc").healthy = False
    world.tick()
    answer = work.collect(1, admin=True)
    assert (len(answer["items"]), answer["running"], answer["waiting"]) == (3, 0, 0) and all(row["seen_at"] for row in answer["items"])


# ---------------------------------------------------------------- 2027-01-03 の点検で見つけた道
def test_a_secret_project_name_is_not_in_the_link_either(far, monkeypatch):
    """秘密らしい・守る資料のプロジェクト名は、題だけでなく、開く所（ref）にも入れない。受け取る側は、行を捨てずに Project Lab の先頭を開く。"""
    from app.board import guard

    def check(names):
        if any("守る資料" in name for name in names):
            raise guard.Refused("guarded", "x")

    monkeypatch.setattr(guard, "check_content_sync", check)
    monkeypatch.setattr(work, "_names", {})
    projects = [(work._item(f"project:{at}", "command", name, "running", f"/project-lab?project={name}&run={at}"), None) for at, name in enumerate((KEY, "守る資料", "my-app"))]
    monkeypatch.setattr(work, "_projects", lambda _look: projects)
    answer = far.work()
    assert KEY not in answer.text and "守る資料" not in answer.json().__repr__()
    rows = [desk_seen._row(row) for row in answer.json()["rows"] if row["id"].startswith("project:")]
    assert {(row["title"], desk_seen._place("pc", row["id"], row["ref"])) for row in rows} == {("実行", "/project-lab?on=pc"), ("my-app の実行", "/project-lab?on=pc&project=my-app&run=2")}


def test_rows_beyond_the_limit_are_told(far, monkeypatch):
    """全部は返せない時は、切った事を答えに入れる。"""
    assert far.work().json()["cut"] is False
    rows = [(work._item(f"project:{at}", "command", "a", "running", f"/project-lab?project=a&run={at}"), None) for at in range(40)]
    monkeypatch.setattr(work, "_projects", lambda _look: rows)
    body = far.work().json()
    assert body["cut"] is True and len(body["rows"]) == work.ITEMS_MAX - work.RECENT_MAX


TWO = [_row(), _row("project:7", ref="my-app/7", kind="command", title="my-app の実行", status="running")]


def _rest_and_return(world, rows: list[dict]) -> list[dict]:
    nodes.state("pc").healthy = False
    world.tick(600)
    nodes.state("pc").healthy, world.far.rows = True, rows
    return world.tick()


@pytest.mark.parametrize("told", ["resting", "answer", "gone"])
def test_terminal_rows_go_with_the_shell_permission(world, told):
    """端末の許可だけが外れたら、端末の行は「終わった」にもせず、画面からもファイルからも消える。ほかの行は残る。"""
    world.far.rows = TWO
    world.tick()
    if told == "gone":                                                             # もう「終わった」になっていた行も
        assert {row["status"] for row in _rest_and_return(world, TWO[1:])} == {"gone", "running"}
    nodes.state("pc").healthy = False
    world.tick()
    if told == "answer":                                                           # 司令塔はまだ知らず、相手の答えで分かる
        world.far.terminals = False
        rows = _rest_and_return(world, TWO[1:])
    else:
        world.permit = {"state": "approved", "allows": {"desk": True, "shell": False}}
        rows = world.tick()
    world.tick(60)
    assert [row["id"] for row in rows] == ["pc:project:7"] and "aaaaaaaa" not in world.file.read_text()


def test_an_old_machine_is_not_asked_every_time(world):
    """この口の無い版（404 は addons/remote が lend_unsupported に直す）には、10 分休んでから頼む。"""
    world.far.error = remote.RemoteError("lend_unsupported", "x", 409)
    for _ in range(10):
        world.tick()
    assert world.far.asked == 1
    world.tick(600)
    assert world.far.asked == 2


@pytest.mark.parametrize("text", ["", "{", "[]", "null", '{"pc": 3}', '{"pc": {"rows": [], "gone": [], "boot": 1e999, "seen_at": 1, "away": true, "created_at": "x"}}', "[" * 200000], ids=["empty", "half", "list", "null", "number", "endless", "deep"])
def test_a_broken_file_is_made_again(world, text):
    """控えが壊れていても、一覧は出て、次に読めた時に作り直す。"""
    world.file.write_text(text)
    assert desk_seen.rows() == []
    world.far.rows = [_row()]
    assert len(world.tick()) == 1 and json.loads(world.file.read_text())["pc"]["rows"]


def test_one_row_for_one_thing(world):
    """同じ id の行は 1 つ。答えに 2 つあっても、「終わった」とした物が戻っても。"""
    world.far.rows = [_row(), _row(title="claude（二つ目）")]
    assert len(world.tick()) == 1
    assert [row["status"] for row in _rest_and_return(world, [])] == ["gone"]
    world.far.rows = [_row()]
    assert [row["status"] for row in world.tick()] == ["idle"]


def test_rows_cut_by_the_limit_have_not_ended(world):
    """相手が全部を返していない時は、無い行を「終わった」と言わない。"""
    world.far.rows, world.far.cut = TWO, True
    world.tick()
    assert [row["status"] for row in _rest_and_return(world, TWO[:1])] == ["idle"]


def test_times_and_names_are_made_sane(world):
    """相手の時刻は「いま」より先にしない（先の時刻の行が、直前に終わった枠を取り続けない）。題が空なら、種類の言葉。"""
    world.far.rows = [_row(started_at=1e300), _row("job:1", ref="", kind="tool", title=" \n", status="done", finished_at=world.now + 9e6)]
    first, second = world.tick()
    assert first["started_at"] == second["finished_at"] == int(world.now) and second["title"] == "作業"


def test_rows_of_a_machine_that_never_returns_go(world):
    """休んだまま 1 週間たった機械の様子は捨てる。"""
    world.far.rows = TWO
    world.tick()
    nodes.state("pc").healthy = False
    assert len(world.tick(6 * 86400)) == 2 and world.tick(86400) == [] and "aaaaaaaa" not in world.file.read_text()


def test_the_time_of_seeing_survives_a_restart(world):
    """様子が変わらないまま長く起きていても、司令塔を起動し直した後に出る「最後に見た時刻」は 10 分より古くならない。"""
    world.far.rows = [_row()]
    for _ in range(600):
        world.tick()
    last = world.now
    desk_seen.reset()
    nodes.state("pc").healthy = False
    [row] = world.tick()
    assert last - row["seen_at"] <= 630


def test_a_machine_registered_again_is_another_machine(world):
    """同じ番号で登録し直した機械に、前の機械の様子を出さない。控えも捨てる。"""
    world.far.rows = [_row()]
    world.tick()
    nodes.state("pc").healthy = False
    world.nodes = [{**PC, "created_at": "2027-01-09"}]
    assert desk_seen.rows() == [], "次の見回りの前でも"
    world.nodes = [PC]
    assert len(desk_seen.rows()) == 1
    world.nodes = [{**PC, "created_at": "2027-01-09"}]
    world.tick()
    assert "aaaaaaaa" not in world.file.read_text()


def test_the_health_check_reads_them(world, monkeypatch):
    """健康確認の 1 回ごとに読む（これが無いと、一覧そのものが出ない）。"""
    world.far.rows = [_row()]

    async def nothing(*_args, **_kw):
        return None

    async def stop(_seconds):
        raise asyncio.CancelledError

    monkeypatch.setattr(nodes, "probe_all", nothing)
    monkeypatch.setattr(node_ops, "idle_tick", nothing)
    only_in(monkeypatch, nodes, "asyncio", sleep=stop)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(nodes.health_loop())
    assert len(desk_seen.rows()) == 1
