"""端末の CLI が「動いている」か「入力待ち」か（app/terminals/activity.py）と、それを使う 3 か所。

目的: 返事を待っているだけの CLI が機械を起こし続けない。働いている CLI・確かめられない CLI の途中では、決して眠らせない。
評価: 作り物のプロセスの一覧・会話の記録・画面の文字で、3 つの印（CPU・記録・画面）の有無 8 通り、対話の形でない起こし方、道具の子、読めない時を 1 つずつ確かめる。時計は差し替えて進める。
対象: file:backend/app/terminals/activity.py, file:backend/app/models_mgmt/node_status.py, file:backend/app/home/work.py, file:backend/app/power/lent.py
根拠: 2027-01-02 利用者「Mac しか起動しなくとも、推論 PC を起こして従来通りに開発ができるように」（docs/design-remote-dev.md 3）。
2027-01-03 の点検: 印が無いだけで「入力待ち」にすると、画面なしの CLI・静かな道具・見張り・ssh の途中で眠った。言い切れる条件が全部そろう時だけにした。
それまで、眠らせない理由はシェル以外の端末を全部数え（入力待ちの CLI 1 つで一晩起きたまま）、ホームは画面が 60 秒動かないと消していた。
"""
from __future__ import annotations

import itertools
import os
import time
from types import SimpleNamespace

import pytest

from app.commander import status
from app.models_mgmt import node_ops, node_status, nodes
from app.power import lent
from app.terminals import activity
from app.terminals.manager import manager
from tests.conftest import only_in

RULE = "─" * 40
CLAUDE_REST = f"● 直しました。\n\n{RULE}\n❯ \n{RULE}\n  ? for shortcuts\n"
CLAUDE_BUSY = f"✻ Thinking… (12s · esc to interrupt)\n{CLAUDE_REST}"
CODEX_REST = "• 直しました。\n\n› Ask Codex to do anything\n\n  ? for shortcuts\n"
OPENCODE_REST = "  ┃  Ask anything…\n  ctrl+p commands\n"
LIMIT = f"● 続けます。\n  ⎿  You've hit your limit · resets 10:20pm (Asia/Tokyo)\n\n{RULE}\n❯ \n{RULE}\n"


class World:
    """作り物の機械。procs は 番号 → [親, 引数, CPU 秒（読めなければ None）]。"""

    def __init__(self, patch, tmp_path) -> None:
        self.at, self.mono, self.home = time.time(), 1000.0, tmp_path
        self.procs: dict[int, list] = {}
        self.sessions: list[dict] = []
        self.screens: dict[str, str] = {}
        self.idle_shells: set[int] = set()
        self.born: dict[int, float] = {}                        # 始まった時刻。無ければ、みな同時
        self.zombies: set[int] = set()
        self.ended: dict[int, float] = {}                       # 終わった子から受け取った CPU 秒（Linux）
        self.env: dict[int, dict | None] = {}                   # 無ければ、ふだんの環境
        self.no_tty: set[int] = set()
        patch.setenv("HOME", str(tmp_path))
        for name in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
            patch.delenv(name, raising=False)
        patch.setattr(activity, "_env", lambda pid: self.env.get(pid, {"HOME": str(tmp_path)}), raising=False)
        patch.setattr(activity, "_has_tty", lambda pid: pid not in self.no_tty, raising=False)
        patch.setattr(activity, "processes", self._processes)
        patch.setattr(activity.host, "process_name_and_cwd", lambda pid: ("", "/srv/repo"), raising=False)
        patch.setattr(activity.host, "shell_idle", lambda pid: pid in self.idle_shells, raising=False)
        patch.setattr(manager, "list_sessions", lambda: [dict(row) for row in self.sessions])
        patch.setattr(manager, "capture_text", lambda sid, *_a, **_k: self.screens.get(sid, ""))
        only_in(patch, activity, "time", monotonic=lambda: self.mono, time=lambda: self.at)
        activity.reset()

    def _processes(self, *_attrs):
        for pid, (parent, args, cpu) in self.procs.items():
            spent = None if cpu is None else SimpleNamespace(user=cpu, system=0.0, children_user=self.ended.get(pid, 0.0), children_system=0.0)
            yield SimpleNamespace(info={"pid": pid, "ppid": parent, "create_time": self.born.get(pid, 1.0), "cmdline": args, "cpu_times": spent,
                                        "status": "zombie" if pid in self.zombies else "sleeping"})

    def open(self, sid: str, cli: str, pid: int, screen: str = CLAUDE_REST, program: str = "", args: tuple = ()) -> None:
        """シェルの下で CLI を開いた端末。"""
        self.procs |= {pid: [1, ["-zsh"], 0.1], pid + 1: [pid, [f"/opt/bin/{cli}", *args], 1.0]}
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

    def child(self, pid: int, parent: int, *args: str, after: float = 100.0) -> None:
        """parent の後 after 秒で始まった子。"""
        self.procs[pid], self.born[pid] = [parent, list(args), 0.0], self.born.get(parent, 1.0) + after


@pytest.fixture()
def world(monkeypatch, tmp_path):
    yield World(monkeypatch, tmp_path)
    activity.reset()


RECORD = ".claude/projects/-srv-repo/11111111-2222-3333-4444-555555555555.jsonl"


@pytest.mark.parametrize("cpu,record,screen", list(itertools.product((False, True), repeat=3)))
def test_any_one_sign_means_working(world, cpu, record, screen):
    """3 つの印の有無 8 通り。1 つでもあれば動いている。全部無い時だけ入力待ち。"""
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
    world.child(160, 150, "pytest")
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
    """アカウントごとの置き場の記録も、node で動く Codex・OpenCode の記録も見る。置き場は、その CLI に渡された環境変数で決まる（既定と違っても見落とさない）。"""
    world.open("a", "claude", 100)
    world.env[101] = {"HOME": str(world.home), "CLAUDE_CONFIG_DIR": str(world.home / "accounts/claude/second")}
    world.open("b", "codex", 200, CODEX_REST, program="node")
    world.open("c", "opencode", 300, OPENCODE_REST)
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
    """終わるまで動く物（make）は静かでも動いている。待っているだけのシェルは数えず、スクリプトの途中のシェルは数える。開いたままのエディターは、画面が動かなければ入力待ち。"""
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
    """上限で止まり、この機械が時刻に続ける CLI は LIMITED（眠ると続けられない）。自動の再開を切ってあれば、ただの入力待ち。"""
    world.open("a", "claude", 100, LIMIT)
    world.open("b", "claude", 200, LIMIT)
    world.sessions[1]["commander_autoresume"] = "off"
    world.record(RECORD)
    assert status.classify("claude", LIMIT)["state"] == status.LIMITED
    assert world.pass_time().terminals == {"a": activity.LIMITED, "b": activity.WAITING}
    assert node_status._terminal_work() == ["上限が戻るのを待っている CLI 1 件"]


def test_outside_clis(world):
    """AONEXIS の外（SSH の tmux など）の CLI。働いていれば理由に出し、入力待ちは出さない。AONEXIS の端末の中・常駐の serve・CLI が呼んだ CLI・CLI でない物は数えない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.procs |= {500: [1, ["tmux"], 0.0], 501: [500, ["-bash"], 0.0], 502: [501, ["claude"], 0.0], 503: [502, ["codex", "exec"], 0.0], 510: [1, ["/opt/opencode", "serve"], 0.0],
                    520: [501, ["vim", "x"], 0.0], 530: [os.getpid(), ["claude", "-p"], 0.0], os.getpid(): [1, ["python"], 0.0]}
    assert dict(activity.look().outside) == {activity.WORKING: 1}
    [reason] = node_status._outside_clis()
    assert node_status.is_outside(reason) and "1 件" in reason
    assert dict(world.pass_time().outside) == {activity.WORKING: 1}, "CLI が呼んだ 1 回きりの CLI は、終わるまで道具"
    del world.procs[503]
    assert dict(world.pass_time().outside) == {activity.WAITING: 1} and node_status._outside_clis() == []
    assert world.pass_time(60, {502: 9.0}).outside[activity.WORKING] == 1


def test_waiting_lets_the_machine_sleep_but_not_power_off(world, monkeypatch):
    """入力待ちだけなら、眠らせない理由は空。電源を切ると消えるので、切る前にだけ理由にする（頼まれた側・頼む側のどちらでも）。"""
    import asyncio

    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    assert node_status._terminal_work() == [] and node_status.left_open() == ["入力待ちで開いたままの端末 1 件"]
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
    assert asyncio.run(node_ops.in_use({"id": "pc"}, "suspend")) == [] and asyncio.run(node_ops.in_use({"id": "pc"}, "poweroff")) == ["入力待ちで開いたままの端末 1 件"]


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


# ---------------------------------------------------------------- 2027-01-03 の点検で見つけた道
ONCE = [["claude", "-p", "x"], ["claude", "--print", "x"], ["claude", "-cp", "x"], ["claude", "--model", "opus", "-p"], ["claude", "--args-from-env"], ["claude", "--output-format", "stream-json"],
        ["claude", "update"], ["codex", "exec", "x"], ["codex", "-m", "gpt", "exec", "x"], ["node", "/opt/codex.js", "e", "x"], ["codex", "review"], ["opencode", "run", "x"], ["claude", "", ""]]
TALK = [["claude"], ["claude", "--resume", "1111"], ["claude", "試験を 直して"], ["/opt/claude", "-c", "--model", "opus"], ["codex", "-p", "work"], ["codex", "resume", "--last"],
        ["node", "--no-warnings", "/opt/codex.js"], ["opencode"]]
RECORDS = (RECORD, ".codex/sessions/2027/01/02/rollout-x.jsonl", ".local/share/opencode/opencode.db")


@pytest.mark.parametrize("args,state", [(args, activity.WORKING) for args in ONCE] + [(args, activity.WAITING) for args in TALK], ids=" ".join)
def test_only_a_talking_cli_can_wait(world, args, state):
    """1 回きりの形（-p・exec・run など）と、対話だと言い切れない起こし方は、終わるまで動いている。端末の中でも外でも同じ。"""
    cli = next(name for name in ("claude", "codex", "opencode") if name in " ".join(args))
    world.open("a", cli, 100, {"claude": CLAUDE_REST, "codex": CODEX_REST, "opencode": OPENCODE_REST}[cli])
    world.procs[101][1] = args
    world.procs |= {500: [1, ["-bash"], 0.0], 501: [500, args, 0.0]}
    for path in RECORDS:
        world.record(path)
    seen = world.pass_time()
    assert seen.terminals == {"a": state} and dict(seen.outside) == {state: 1}


@pytest.mark.parametrize("args", [["make", "claude"], ["./deploy.sh", "codex"], ["python", "train.py", "claude"], ["vim", "claude"]], ids=" ".join)
def test_a_name_in_the_arguments_is_not_the_cli(world, args):
    """引数に名前が出るだけの命令は、CLI ではない。外でも CLI に数えない。"""
    world.open("a", args[0], 100, program="make" if args[0] != "vim" else "vim")
    world.procs[101][1] = args
    world.procs[501] = [1, args, 0.0]
    seen = world.pass_time()
    assert seen.clis == {} and not seen.outside and seen.terminals == {"a": activity.WAITING if args[0] == "vim" else activity.WORKING}


def test_ssh_keeps_the_machine(world):
    """ssh の先で何が動いているかは分からない。眠ると線が切れるので、画面が静かでも動いている。"""
    world.open("a", "ssh", 100)
    world.procs[101][1] = ["ssh", "gpu", "./train.sh"]
    assert world.pass_time(900).terminals == {"a": activity.WORKING}


@pytest.mark.parametrize("outside", [False, True])
def test_a_tool_that_goes_on_quietly_is_work(world, outside):
    """静かな道具（CI の見張りなど）が CLI の下に続く間は、入力欄が空いていても動いている。終わって 5 分で入力待ち。"""
    if outside:
        world.procs |= {100: [1, ["-bash"], 0.0], 101: [100, ["claude"], 0.0]}
    else:
        world.open("a", "claude", 100)
    world.record(RECORD)

    def state():
        return [*world.pass_time(900).terminals.values(), *world.pass_time(30).outside]

    assert state() == [activity.WAITING]
    world.child(160, 101, "gh", "run", "watch")
    assert state() == [activity.WORKING]
    del world.procs[160]
    assert list(world.pass_time(120).terminals.values()) + list(activity.look().outside) == [activity.WORKING]
    assert state() == [activity.WAITING]


def test_servers_started_with_the_cli_are_not_tools(world):
    """CLI と同時に起きた道具のサーバー（npx が起こした孫も）と、CLI 自身の包み・同じ CLI のサーバーは数えない。そのサーバーが後から始めた仕事と、同時でもシェルは数える。"""
    world.open("a", "codex", 100, CODEX_REST)
    for path in RECORDS:
        world.record(path)
    world.procs[101][1] = ["node", "/opt/codex.js"]
    world.child(102, 101, "/opt/codex", after=1)
    world.child(103, 102, "npm exec some-server", after=2)
    world.child(104, 103, "sh", "-c", "some-server", after=3)
    world.child(105, 102, "/opt/codex", "mcp-server", after=500)
    assert world.pass_time().terminals == {"a": activity.WAITING}
    world.child(106, 104, "pytest", after=400)
    assert world.pass_time().terminals == {"a": activity.WORKING}
    del world.procs[106]
    world.child(107, 102, "zsh", "-lc", "make", after=5)
    assert world.pass_time().terminals == {"a": activity.WORKING}


def test_work_given_at_the_start_may_begin_at_once(world):
    """頼みを付けて起こした CLI は、起きてすぐ道具を始め得る。同時に起きた子も、道具かもしれない。"""
    world.open("a", "claude", 100, args=("CI を 見張って",))
    world.record(RECORD)
    world.child(160, 101, "gh", "run", "watch", after=5)
    assert world.pass_time().terminals == {"a": activity.WORKING}


def test_a_job_beside_the_cli_is_work(world):
    """同じシェルの裏で続く命令は、CLI が静かでも動いている。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.child(160, 100, "./train.sh")
    assert world.pass_time().terminals == {"a": activity.WORKING}


@pytest.mark.parametrize("seconds,state", [(0.5, activity.WAITING), (1.4, activity.WAITING), (1.6, activity.WORKING), (3.0, activity.WORKING)])
def test_the_line_between_resting_and_working_cpu(world, seconds, state):
    """5 分に使う CPU の境目は 1.5 秒（放置の Codex は 0.5 秒まで、画面なしで働く Claude Code は 2 秒から。Mac で実測）。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    assert world.pass_time(300, {101: seconds}).terminals == {"a": state}


def test_cpu_of_ended_children_counts_on_linux(world):
    """見回りの間に始まって終わった子の CPU は、Linux では親の children_* に入る。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    world.ended[101] = 5.0
    assert world.pass_time(30).terminals == {"a": activity.WORKING}


def test_a_dead_child_does_not_keep_the_machine(world):
    """終わったのに片付けられていない子（ゾンビ）は、CPU を読めなくても、道具でも読めない物でもない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.child(160, 101)
    world.procs[160][2] = None
    world.zombies = {160}
    assert world.pass_time().terminals == {"a": activity.WAITING}


def test_records_are_watched_by_change_not_by_the_clock(world):
    """時計が戻ると、いま動いた記録も昔か未来に見える。前に見た時から変わったかで決める。"""
    world.open("a", "claude", 100)
    world.record(RECORD, age=-7200)
    assert world.pass_time().terminals == {"a": activity.WAITING}
    world.record(RECORD, age=7200)
    assert world.pass_time(30).terminals == {"a": activity.WORKING}


@pytest.mark.parametrize("env", [None, {}])
def test_unknown_record_place_is_working(world, env):
    """CLI の環境変数を読めなければ、どこに記録を書いているか分からない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.env[101] = env
    assert world.pass_time().terminals == {"a": activity.WORKING}


def test_records_are_read_once_for_all_clis(world, monkeypatch):
    """同じ置き場の記録は、CLI が何個でも 1 回の中では 1 度だけ読む（30 個で 0.41 秒かかっていた）。"""
    for at in range(5):
        world.open(f"a{at}", "claude", 100 + at * 10)
    world.record(RECORD)
    calls, real = [], activity._times
    monkeypatch.setattr(activity, "_times", lambda folder, parts: calls.append(1) or real(folder, parts))
    activity.look()
    five = len(calls)
    del world.sessions[1:]
    world.procs = {pid: row for pid, row in world.procs.items() if pid < 110}
    world.mono += activity.REUSE_S
    activity.look()
    assert five and len(calls) == five * 2


def test_resident_servers_are_not_open_terminals(world):
    """エディターやブラウザーとつなぐ常駐は、静かなら「開いたままの端末」に数えず（電源を切る邪魔をしない）、働いていれば動いている。画面につながっていない、ほかの CLI は、対話だと言い切れないので動いている。"""
    world.procs |= {500: [1, ["codex", "app-server"], 0.0], 510: [1, ["/opt/codex", "-c", "a=b", "mcp-server"], 0.0], 520: [1, ["claude", "--chrome-native-host"], 0.0]}
    for path in RECORDS:
        world.record(path)
    assert dict(world.pass_time().outside) == {} and node_status.left_open() == []
    world.child(501, 500, "zsh", "-lc", "make")
    assert dict(world.pass_time(60).outside) == {activity.WORKING: 1}
    world.procs = {530: [1, ["claude"], 0.0]}
    world.no_tty = {530}
    assert dict(world.pass_time().outside) == {activity.WORKING: 1} and node_status.left_open() == []


def test_a_quiet_opencode_lets_the_machine_sleep_but_not_update(world, monkeypatch):
    """OpenCode の端末は、更新の再起動では待つ（終わると消える）が、眠る邪魔はしない。働いていれば、端末の作業として理由になる。"""
    from app.maintenance import auto_update

    world.open("a", "opencode", 100, OPENCODE_REST)
    world.record(RECORDS[2])
    world.pass_time()
    assert "OpenCode のセッションが開いている" in auto_update.busy_reasons()
    assert not [one for one in node_status.in_use() + node_status.taken() if "OpenCode" in one or "端末" in one]
    world.screens["a"] = "  esc interrupt   ctrl+p commands"
    world.mono += activity.REUSE_S
    assert "端末で動いている作業 1 件" in node_status.in_use()


def test_outside_clis_reach_the_reasons(world):
    """外の CLI の仕事が、眠らせない理由の全体（in_use）に入る。"""
    world.procs |= {500: [1, ["-bash"], 0.0], 501: [500, ["claude", "-p", "x"], 0.0]}
    activity.look()
    assert [one for one in node_status.in_use() if "CLI" in one and node_status.is_outside(one)]


def test_last_check_before_sleep_looks_again(world, monkeypatch):
    """受けた 1 秒後の確かめ直しは、受けた時の答えを使い回さない。その間に動き始めた CLI で止める。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    assert node_status._terminal_work() == []
    only_in(monkeypatch, lent, "time", sleep=lambda _s: world.screens.update(a=CLAUDE_BUSY))
    done = []
    monkeypatch.setattr(lent, "host", SimpleNamespace(power=lambda action: done.append(action) or (True, "")))
    monkeypatch.setattr(lent, "_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(node_status, "in_use", node_status._terminal_work)
    lent.run(SimpleNamespace(id="1", name="司令塔"), "suspend", "ask-1")
    assert done == [] and lent.stayed() == "ask-1"


@pytest.mark.parametrize("action,done", [("suspend", ["suspend"]), ("poweroff", [])])
def test_last_check_before_power_off_sees_what_is_left_open(world, monkeypatch, action, done):
    """電源を切る直前にも、入力待ちで開いたままの端末を見る。眠らせる時は見ない。"""
    world.open("a", "claude", 100)
    world.record(RECORD)
    world.pass_time()
    asked = []
    only_in(monkeypatch, lent, "time", sleep=lambda _s: None)
    monkeypatch.setattr(lent, "host", SimpleNamespace(power=lambda name: asked.append(name) or (True, "")))
    monkeypatch.setattr(lent, "_audit", lambda *_a, **_k: None)
    monkeypatch.setattr(node_status, "in_use", lambda: [])
    monkeypatch.setattr(node_status, "taken", lambda: [])
    lent.run(SimpleNamespace(id="1", name="司令塔"), action, "ask-2")
    assert asked == done
