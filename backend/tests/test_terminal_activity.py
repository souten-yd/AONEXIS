"""端末の CLI が「動いている」か「返事待ち」か（app/terminals/activity.py）と、それを使う 3 か所。

目的: 返事を待っているだけの CLI が機械を起こし続けない。働いている CLI・確かめられない CLI の途中では、決して眠らせない。
評価: 作り物のプロセスの一覧・会話の記録・画面の文字で、3 つの印（CPU・記録・画面）の有無 8 通りと、読めない時を 1 つずつ確かめる。時計は差し替えて進める。
対象: file:backend/app/terminals/activity.py, file:backend/app/models_mgmt/node_status.py, file:backend/app/home/work.py, file:backend/app/power/lent.py
根拠: 2027-01-02 利用者「Mac しか起動しなくとも、推論 PC を起こして従来通りに開発ができるように」（docs/design-remote-dev.md 3）。
それまで、眠らせない理由はシェル以外の端末を全部数え（返事待ちの CLI 1 つで一晩起きたまま）、ホームは画面が 60 秒動かないと消していた。
"""
from __future__ import annotations

import itertools
import os
import time
from types import SimpleNamespace

import pytest

from app.commander import accounts, status
from app.models_mgmt import node_ops, node_status, nodes
from app.power import lent
from app.terminals import activity
from app.terminals.manager import manager
from tests.conftest import only_in

CLAUDE_BUSY, CLAUDE_REST = "✻ Thinking… (12s · esc to interrupt)", "> \n  ? for shortcuts"
LIMIT = "You've hit your limit · resets 10:20pm (Asia/Tokyo)"


class World:
    """作り物の機械。procs は 番号 → [親, 引数, CPU 秒（読めなければ None）]。"""

    def __init__(self, patch, tmp_path) -> None:
        self.at, self.mono, self.home = time.time(), 1000.0, tmp_path
        self.procs: dict[int, list] = {}
        self.sessions: list[dict] = []
        self.screens: dict[str, str] = {}
        self.idle_shells: set[int] = set()
        patch.setenv("HOME", str(tmp_path))
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            patch.delenv(name, raising=False)
        patch.setattr(accounts, "accounts_root", lambda: tmp_path / "accounts")
        patch.setattr(activity, "processes", self._processes)
        patch.setattr(activity.host, "process_name_and_cwd", lambda pid: ("", "/srv/repo"), raising=False)
        patch.setattr(activity.host, "shell_idle", lambda pid: pid in self.idle_shells, raising=False)
        patch.setattr(manager, "list_sessions", lambda: [dict(row) for row in self.sessions])
        patch.setattr(manager, "capture_text", lambda sid, *_a, **_k: self.screens.get(sid, ""))
        only_in(patch, activity, "time", monotonic=lambda: self.mono, time=lambda: self.at)
        activity.reset()

    def _processes(self, *_attrs):
        for pid, (parent, args, cpu) in self.procs.items():
            spent = None if cpu is None else SimpleNamespace(user=cpu, system=0.0, children_user=0.0, children_system=0.0)
            yield SimpleNamespace(info={"pid": pid, "ppid": parent, "create_time": 1.0, "cmdline": args, "cpu_times": spent})

    def open(self, sid: str, cli: str, pid: int, screen: str = CLAUDE_REST, program: str = "") -> None:
        """シェルの下で CLI を開いた端末。"""
        self.procs |= {pid: [1, ["-zsh"], 0.1], pid + 1: [pid, [f"/opt/bin/{cli}"], 1.0]}
        self.sessions.append({"id": sid, "program": program or cli, "pid": pid, "alive": True, "cwd": "/srv/repo", "created_at": self.at, "activity_at": self.at})
        self.screens[sid] = screen

    def record(self, path: str, age: float = 86400) -> None:
        """会話の記録。中は読めないようにしておく（更新時刻だけで決まる）。"""
        file = self.home / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
        os.utime(file, (self.at - age, self.at - age))
        file.chmod(0)

    def pass_time(self, seconds: float = 330, spend: dict[int, float] | None = None) -> activity.Look:
        """30 秒ごとに見ながら進める。spend は、その間に使う CPU 秒。"""
        steps = int(seconds // 30)
        for _ in range(steps):
            activity.look()
            self.mono, self.at = self.mono + 30, self.at + 30
            for pid, cpu in (spend or {}).items():
                self.procs[pid][2] += cpu / steps
        return activity.look()


@pytest.fixture()
def world(monkeypatch, tmp_path):
    yield World(monkeypatch, tmp_path)
    activity.reset()


RECORD = ".claude/projects/-srv-repo/11111111-2222-3333-4444-555555555555.jsonl"


@pytest.mark.parametrize("cpu,record,screen", list(itertools.product((False, True), repeat=3)))
def test_any_one_sign_means_working(world, cpu, record, screen):
    """3 つの印の有無 8 通り。1 つでもあれば動いている。全部無い時だけ返事待ち。"""
    world.open("a", "claude", 100, CLAUDE_BUSY if screen else CLAUDE_REST)
    world.record(RECORD)
    seen = world.pass_time(330, {101: 5.0} if cpu else {101: 0.2})
    if record:
        world.record(RECORD, age=60)
        world.mono += activity.REUSE_S
        seen = activity.look()
    assert seen.terminals == {"a": activity.WORKING if cpu or record or screen else activity.WAITING} and seen.clis == {"a": "claude"}


def test_work_of_a_child_counts_and_a_resting_tool_server_does_not(world):
    """CLI が始めた道具の仕事は数える。子として持ち続ける道具のサーバーが静かなら、子がいるだけでは数えない。終わって一覧から消えた子の分も、窓の間は残る。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.procs[150] = [101, ["node", "tool-server.js"], 3.0]
    assert world.pass_time().terminals == {"a": activity.WAITING}
    world.procs[160] = [150, ["pytest"], 0.0]
    assert world.pass_time(60, {160: 20.0}).terminals == {"a": activity.WORKING}
    del world.procs[160]
    assert world.pass_time(120).terminals == {"a": activity.WORKING}
    assert world.pass_time(330).terminals == {"a": activity.WAITING}


def test_just_opened_or_just_started_watching_is_working(world):
    """見始めたばかりでは、静かだと言えない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    assert activity.look().terminals == {"a": activity.WORKING}
    assert world.pass_time(240).terminals == {"a": activity.WORKING}


@pytest.mark.parametrize("broken", ["cpu", "tree", "no_record_folder", "record_closed", "screen", "unknown_record"])
def test_what_cannot_be_read_is_working(world, broken):
    """1 つでも読めなければ、動いているに倒す。"""
    world.open("a", "gemini" if broken == "unknown_record" else "claude", 100, screen="" if broken == "screen" else CLAUDE_REST)
    if broken != "no_record_folder":
        world.record(RECORD)
    if broken == "cpu":
        world.procs[101][2] = None
    if broken == "tree":
        world.procs.clear()
    closed = world.home / ".claude/projects/-srv-repo"
    if broken == "record_closed":
        if os.geteuid() == 0:
            pytest.skip("root はどこでも読める")
        closed.chmod(0)
    try:
        assert world.pass_time().terminals == {"a": activity.WORKING}
    finally:
        if closed.exists():
            closed.chmod(0o700)


def test_records_of_accounts_and_other_clis(world):
    """アカウントごとの置き場の記録も、node で動く Codex・OpenCode の記録も見る。"""
    world.open("a", "claude", 100)
    world.open("b", "codex", 200, "› ", program="node")
    world.open("c", "opencode", 300, "> ")
    for path in (RECORD, ".codex/sessions/2027/01/02/rollout-x.jsonl", ".local/share/opencode/opencode.db", "accounts/claude/second/projects/-srv-repo/x.jsonl"):
        world.record(path)
    assert world.pass_time().terminals == dict.fromkeys("abc", activity.WAITING)
    world.record("accounts/claude/second/projects/-srv-repo/x.jsonl", age=10)
    world.record(".codex/sessions/2027/01/02/rollout-x.jsonl", age=10)
    world.record(".local/share/opencode/opencode.db-wal", age=10)
    world.mono += activity.REUSE_S
    seen = activity.look()
    assert seen.terminals == dict.fromkeys("abc", activity.WORKING) and seen.clis == {"a": "claude", "b": "codex", "c": "opencode"}


def test_other_programs_and_shells(world):
    """終わるまで動く物（make）は静かでも動いている。待っているだけのシェルは数えず、スクリプトの途中のシェルは数える。開いたままのエディターは、画面が動かなければ返事待ち。"""
    for sid, program, pid in (("make", "make", 100), ("idle", "zsh", 200), ("script", "zsh", 300), ("vim", "vim", 400)):
        world.open(sid, program, pid)
    world.idle_shells = {200}
    assert world.pass_time().terminals == {"make": activity.WORKING, "script": activity.WORKING, "vim": activity.WAITING}


def test_a_cli_inside_another_job_is_that_job(world):
    """make の下で動く CLI は、対話の CLI ではない。make が終わるまで動いている。"""
    world.open("a", "make", 100)
    world.procs[102] = [101, ["claude", "-p", "x"], 0.0]
    world.record(RECORD)
    seen = world.pass_time()
    assert seen.terminals == {"a": activity.WORKING} and seen.clis == {}


def test_a_cli_waiting_for_its_limit_keeps_the_machine(world):
    """上限で止まり、この機械が時刻に続ける CLI は LIMITED（眠ると続けられない）。自動の再開を切ってあれば、ただの返事待ち。"""
    world.open("a", "claude", 100, LIMIT)
    world.open("b", "claude", 200, LIMIT)
    world.sessions[1]["commander_autoresume"] = "off"
    world.record(RECORD)
    assert status.classify("claude", LIMIT)["state"] == status.LIMITED
    assert world.pass_time().terminals == {"a": activity.LIMITED, "b": activity.WAITING}
    assert node_status._terminal_work() == ["上限が戻るのを待っている CLI 1 件"]


def test_outside_clis(world):
    """AONEXIS の外（SSH の tmux など）の CLI。働いていれば理由に出し、返事待ちは出さない。AONEXIS の端末の中・常駐の serve・CLI が呼んだ CLI・CLI でない物は数えない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.procs |= {500: [1, ["tmux"], 0.0], 501: [500, ["-bash"], 0.0], 502: [501, ["claude"], 0.0], 503: [502, ["codex", "exec"], 0.0], 510: [1, ["/opt/opencode", "serve"], 0.0],
                    520: [501, ["vim", "x"], 0.0], 530: [os.getpid(), ["claude", "-p"], 0.0], os.getpid(): [1, ["python"], 0.0]}
    assert dict(activity.look().outside) == {activity.WORKING: 1}
    [reason] = node_status._outside_clis()
    assert node_status.is_outside(reason) and "1 件" in reason
    assert dict(world.pass_time().outside) == {activity.WAITING: 1} and node_status._outside_clis() == []
    assert world.pass_time(60, {503: 9.0}).outside[activity.WORKING] == 1


def test_waiting_lets_the_machine_sleep_but_not_power_off(world, monkeypatch):
    """返事待ちだけなら、眠らせない理由は空。電源を切ると消えるので、切る前にだけ理由にする（頼まれた側・頼む側のどちらでも）。"""
    import asyncio

    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    assert node_status._terminal_work() == [] and node_status.left_open() == ["返事待ちで開いたままの端末 1 件"]
    monkeypatch.setattr(node_status, "in_use", lambda: [])
    monkeypatch.setattr(lent, "abilities", lambda: {"can_suspend": "yes", "can_poweroff": "yes"})
    session = SimpleNamespace(power=True)
    lent.accept(session, "suspend")
    with pytest.raises(lent.LendError) as refused:
        lent.accept(session, "poweroff")
    assert refused.value.code == "in_use"

    async def said(_node):
        return 200, {"in_use": [], "left_open": node_status.left_open()}

    monkeypatch.setattr(node_ops, "lent_power", lambda _node: True)
    monkeypatch.setattr(node_ops, "_own_words", said)
    monkeypatch.setattr(nodes, "_states", {})
    assert asyncio.run(node_ops.in_use({"id": "pc"}, "suspend")) == [] and asyncio.run(node_ops.in_use({"id": "pc"}, "poweroff")) == ["返事待ちで開いたままの端末 1 件"]


def test_unreadable_terminals_keep_the_machine(monkeypatch):
    """端末の一覧そのものを読めない時は、電源を切る前に理由を出す。"""
    monkeypatch.setattr(activity, "look", lambda: (_ for _ in ()).throw(RuntimeError("tmux")))
    assert node_status.left_open()


def test_looking_twice_reads_once(world, monkeypatch):
    """ホームと眠らせない理由が続けて聞いても、プロセスの一覧は 1 回だけ読む。"""
    calls = []
    monkeypatch.setattr(activity, "processes", lambda *a: calls.append(1) or [])
    activity.look(), activity.look()
    assert len(calls) == 1
