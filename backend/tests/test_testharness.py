"""テスト管理ハーネス（tools/testharness。段 T1）の囲い・掃除・台帳・結果の読み手・汎用の設定を守る。

目的: ① 試験の実行の後に子・孫（止める合図を無視するもの・setsid したもの）が 0 本になる ② 全体の上限で止まり記録が残る
③ 同時に取ったポートが重ならない ④ 掃除は孤児の試験だけを止め、本番・常駐の形のプロセスは止めない ⑤ JUnit・TAP・終了コードを読み、
同じ誤りを指紋でまとめる ⑥ 失敗の成果物は 30 日・2GB の上限で古い順に消える ⑦ ControlDeck 以外（pytest だけ・Node の TAP・シェル）が toml だけで流れる。
対象: file:tools/testharness/**, file:testharness.toml
根拠: 2026-12-01 pytest が 22.7 時間止まったまま・egress_proxy 12 本と MediaForge の試験の子 10 本が 2 日残り・E2E のポートが取り合いになった
（docs/design-test-harness.md 0 章）。利用者の方針「汎用的に使えるように。いろんなテストを再設計なしで」（2026-12-01）。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from tests.machine import linux_only

TOOL = Path(__file__).resolve().parents[2] / "tools" / "testharness"
sys.path.insert(0, str(TOOL))

from testharness import catalog, cli, config, cordon, ledger, procs, readers, sweep  # noqa: E402
from testharness.store import Store  # noqa: E402



def _real_path() -> str:
    """conftest は PATH の先頭に systemd-run・systemctl・tmux の身代わりを置く。囲いの試験は本物を使う（身代わりを外した PATH）。"""
    return os.pathsep.join(p for p in os.environ.get("PATH", "").split(os.pathsep) if "/cd-test-" not in p)


_saved = os.environ["PATH"]
os.environ["PATH"] = _real_path()
try:
    HAS_SCOPE = cordon.systemd_scope_available("thunit-")
finally:
    os.environ["PATH"] = _saved


@pytest.fixture(autouse=True)
def real_systemd(monkeypatch):
    monkeypatch.setenv("PATH", _real_path())

CORDONS = [pytest.param("pgroup", id="pgroup"),
           pytest.param("scope", id="scope", marks=pytest.mark.skipif(not HAS_SCOPE, reason="systemd --user の scope が使えない"))]


def alive(pid: int) -> bool:
    return procs.pid_alive(pid)


def wait_for(path: Path, seconds: float = 10) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists() and path.read_text().strip():
            return path.read_text()
        time.sleep(0.05)
    raise AssertionError(f"{path} が出来ない")


# ---------------------------------------------------------------- 囲い

LEAKY = textwrap.dedent('''
    import os, signal, subprocess, sys, time
    out = sys.argv[1]; escape = sys.argv[2] == "escape"; mark = sys.argv[3]
    # 止める合図を無視する子・その孫（同じグループ）・setsid で抜けた子
    code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)  # " + mark
    kids = [subprocess.Popen([sys.executable, "-c", code]).pid]
    grand = "import subprocess,sys; subprocess.Popen([sys.executable,'-c',%r]); import time; time.sleep(300)  # %s" % (code, mark)
    kids.append(subprocess.Popen([sys.executable, "-c", grand]).pid)
    if escape:
        kids.append(subprocess.Popen([sys.executable, "-c", code], start_new_session=True).pid)
    time.sleep(0.8)
    # 孫の pid も数える
    allp = []
    for entry in os.listdir("/proc"):
        if entry.isdigit() and int(entry) != os.getpid():
            try:
                if mark in open(f"/proc/{entry}/cmdline").read():
                    allp.append(int(entry))
            except OSError:
                pass
    open(out, "w").write(" ".join(map(str, allp)))
''')


@linux_only("試験の道具 tools/testharness は /proc を読む")
@pytest.mark.parametrize("mode", CORDONS)
def test_cordon_leaves_no_child_after_a_run(tmp_path, mode):
    """目的: 主が終わった後に残る子・孫・合図を無視する子を、囲いが全部止める（scope なら setsid した子も）。"""
    script, out = tmp_path / "leaky.py", tmp_path / "pids.txt"
    script.write_text(LEAKY)
    result = cordon.run_cordoned([sys.executable, str(script), str(out), "escape" if mode == "scope" else "same", procs.new_run_id()], run_id=procs.new_run_id(),
                                 scope_prefix="thunit-", cwd=tmp_path, env=dict(os.environ), timeout=60, grace=2, echo=lambda _l: None,
                                 force_pgroup=(mode == "pgroup"))
    pids = [int(x) for x in out.read_text().split()]
    assert len(pids) >= 3, pids
    assert not [(p, procs.cmdline_of(p)) for p in pids if alive(p)], f"囲いの後に残っている {result.leftovers} {pids}"
    assert result.cordon == mode and result.outcome == "passed"
    assert {"KILL", "TERM"} >= {s.signal for s in result.leftovers} >= {"KILL"}      # 合図を無視する子は SIGKILL まで要った


@linux_only("試験の道具 tools/testharness は /proc を読む")
@pytest.mark.parametrize("mode", CORDONS)
def test_cordon_timeout_stops_and_keeps_the_tail_and_faulthandler_dump(tmp_path, mode):
    """目的: 全体の上限で止まり、最後の出力と faulthandler のスタックが tail に残る。"""
    script = tmp_path / "hang.py"
    script.write_text("import faulthandler, sys, time\nfaulthandler.enable()\nprint('start', flush=True)\ntime.sleep(300)\n")
    started = time.monotonic()
    result = cordon.run_cordoned([sys.executable, str(script)], run_id=procs.new_run_id(), scope_prefix="thunit-", cwd=tmp_path, env=dict(os.environ),
                                 timeout=1.5, dump_on_timeout=True, grace=2, echo=lambda _l: None, force_pgroup=(mode == "pgroup"))
    assert result.outcome == "timeout" and time.monotonic() - started < 30
    text = "\n".join(result.tail)
    assert "start" in text and "Current thread" in text and "hang.py" in text, text


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_cordon_ctrl_c_signal_stops_everything(tmp_path):
    """目的: ハーネスが SIGTERM を受けても（Ctrl-C と同じ経路）、子を残さず interrupted で終わる。"""
    script, pidfile = tmp_path / "child.py", tmp_path / "pid.txt"
    script.write_text(f"import os,time\nopen({str(pidfile)!r},'w').write(str(os.getpid()))\ntime.sleep(300)\n")
    timer = threading.Timer(1.0, lambda: os.kill(os.getpid(), signal.SIGTERM))
    timer.start()
    try:
        result = cordon.run_cordoned([sys.executable, str(script)], run_id=procs.new_run_id(), scope_prefix="thunit-", cwd=tmp_path,
                                     env=dict(os.environ), timeout=60, grace=2, echo=lambda _l: None, force_pgroup=True)
    finally:
        timer.cancel()
    assert result.outcome == "interrupted"
    assert not alive(int(pidfile.read_text()))


def test_ports_allocated_at_the_same_time_never_collide(tmp_path):
    """目的: 2 つの実行が同時に取ったポートが重ならない（E2E の「使用中です」をなくす）。"""
    store = Store(tmp_path)
    got: list[int] = []

    def take(tag: str) -> None:
        for i in range(25):
            got.append(cordon.allocate_port(store, f"{tag}{i}"))

    threads = [threading.Thread(target=take, args=(t,)) for t in "ab"]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(got) == 50 and len(set(got)) == 50
    cordon.release_port(store, got[0])
    assert not (store.ports / f"{got[0]}.json").exists()


# ---------------------------------------------------------------- 掃除の判定（本番を止めない）

def make_proc(cmd: str, *, cwd="/home/u/wt/backend", ppid=1, comm="systemd", unit="session-1.scope", env=(), pid=4242) -> sweep.Proc:
    return sweep.Proc(pid, ppid, 1, tuple(cmd.split()), cwd, unit, f"/user.slice/{unit}", comm, tuple(env))


POLICY = config.Policy(scope_prefix="cdtest-", tmp_prefix="cd-test-", protect=("app-strata", "Noesis-linux", "control-deck"),
                       env_path_keys=("TMPDIR", "CONTROL_DECK_CONFIG"),
                       shapes=(*config.DEFAULT_SHAPES, {"name": "egress", "match": r"app\.maintenance\.egress_proxy", "tmp_arg": "--uds"},
                               {"name": "app", "match": r"-m\s+app\.server\b"}, {"name": "noesis", "match": r"noesis\.cli\s+run"}))


def verdict(proc, live=None, exists=os.path.exists):
    return sweep.classify(proc, live, POLICY, own_pids=frozenset({1}), exists=exists)


def test_sweep_stops_orphans_with_deleted_workdir_or_missing_tmp_root():
    """目的: 作業場所が消えた・一時の置き場が消えた孤児の試験は止めてよいと判定する。"""
    assert verdict(make_proc("/w/.venv/bin/python -m pytest -q", cwd="/w/backend (deleted)")).kill
    assert verdict(make_proc("/w/.venv/bin/python -m app.maintenance.egress_proxy --profile claude --uds /x/e.sock",
                             env=[("CONTROL_DECK_CONFIG", "/tmp/cd-test-gone/config.yaml")]), exists=lambda p: False).kill
    assert verdict(make_proc("python -m app.maintenance.egress_proxy --profile claude --uds /tmp/pytest-of-u/pytest-3/e.sock")).kill


def test_sweep_never_stops_production_or_resident_shapes():
    """目的: 本番・常駐の形（app-strata の ControlDeck・noesis.service・cdapp-*・cd-cli-egress-*）は、孤児の証拠があっても止めない。"""
    prod = "/data1tb/ControlDeck/app-strata/.venv/bin/python -m app.server"
    assert not verdict(make_proc(prod, cwd="/data1tb/ControlDeck/app-strata/backend")).kill
    assert not verdict(make_proc(prod, cwd="/data1tb/ControlDeck/app-strata/backend (deleted)")).kill       # 消えていても守る
    assert not verdict(make_proc("/data1tb/ControlDeck/Noesis-linux/.venv/bin/python -m noesis.cli run", cwd="/x (deleted)")).kill
    assert not verdict(make_proc("python -m noesis.cli run", cwd="/x (deleted)", unit="noesis.service")).kill
    assert not verdict(make_proc("python -m app.server", cwd="/x (deleted)", unit="control-deck-web.service")).kill
    assert not verdict(make_proc("python -m app.server", cwd="/x (deleted)", unit="cdapp-9.service")).kill
    assert not verdict(make_proc("python -m app.maintenance.egress_proxy --uds /tmp/x.sock", unit="cd-cli-egress-claude-ab12-cd34.service")).kill


def test_sweep_keeps_live_run_alive_parent_and_non_test_shapes():
    """目的: 動いている実行の囲い・親が生きているもの・試験の形でないものは、消えた作業場所でも止めない。"""
    gone = "/w/backend (deleted)"
    assert not verdict(make_proc("python -m pytest", cwd=gone, unit="cdtest-20261201T000000-ab12.scope"),
                       sweep.Live(scopes=frozenset({"cdtest-20261201T000000-ab12"}))).kill
    assert not verdict(make_proc("python -m pytest", cwd=gone, ppid=777, comm="bash")).kill
    assert not verdict(make_proc("vim notes.txt", cwd=gone)).kill
    assert not verdict(make_proc("python -m pytest", cwd="/w/backend")).kill                      # 証拠が無い
    assert not sweep.classify(make_proc("python -m pytest", cwd=gone, pid=4242), None, POLICY, own_pids=frozenset({4242})).kill


ORPHAN = f"orphan-probe-{os.getpid()}"     # `-m pytest` の形にすると、並んで流れる別の試験ファイルの掃除（cli の run）が先に止める


def _orphan(cwd: Path, tag: str) -> int:
    """親を失った（systemd へ引き取られた）、この試験だけが知る形のプロセスを作る。"""
    launcher = textwrap.dedent(f'''
        import subprocess, sys
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", "{ORPHAN}", "{tag}"], cwd={str(cwd)!r},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(p.pid)
    ''')
    done = subprocess.run([sys.executable, "-c", launcher], capture_output=True, text=True, timeout=20, check=True)
    pid = int(done.stdout.strip())
    time.sleep(0.3)
    return pid


def test_sweep_kills_real_orphan_whose_workdir_vanished_and_keeps_the_one_with_a_workdir(tmp_path):
    """目的: 実際の孤児（作業場所を消した）を止め、作業場所が残る同じ形は止めない。記録（台帳）に残る。"""
    gone, here = tmp_path / "gone", tmp_path / "here"
    gone.mkdir()
    here.mkdir()
    victim, bystander = _orphan(gone, "v"), _orphan(here, "b")
    try:
        parent = procs.comm_of(sweep.read_proc(victim).ppid) if sweep.read_proc(victim) else ""
        if parent != "systemd" and (sweep.read_proc(victim) or sweep.Proc(0, 9, 0, (), None, "", "", "")).ppid > 1:
            pytest.skip("孤児が systemd に引き取られない環境")
        shutil.rmtree(gone)
        store = Store(tmp_path / "store")
        isolated = config.Policy(scope_prefix="thunit-orph-", tmp_prefix=POLICY.tmp_prefix, env_path_keys=POLICY.env_path_keys, shapes=({"name": "probe", "match": ORPHAN},),
                                 protect=tuple(p for p in POLICY.protect if p not in Path(sys.executable).parts))      # 本番の venv を借りて流しても成り立つように
        result = sweep.sweep(store, isolated, grace=2, base_tmp=tmp_path / "none", only_pids=frozenset({victim, bystander}), log=lambda _l: None)
        assert [e.pid for e in result.entries] == [victim]
        assert not alive(victim) and alive(bystander)
        conn = ledger.connect(store)
        ledger.record_sweeps(conn, "r1", result.entries)
        assert conn.execute("SELECT COUNT(*) FROM sweeps WHERE run_id='r1'").fetchone()[0] == 1
    finally:
        for pid in (victim, bystander):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.mark.skipif(not HAS_SCOPE, reason="systemd --user の scope が使えない")
def test_sweep_stops_a_stale_scope_but_not_a_live_runs_scope(tmp_path):
    """目的: ハーネスが死んだ実行の scope は止め、動いている実行（印あり）の scope は止めない。"""
    store = Store(tmp_path / "store")
    policy = config.Policy(scope_prefix="thunit-sweep-")
    units = {}
    for name in ("stale", "live"):
        unit = f"thunit-sweep-{name}"
        subprocess.Popen(["systemd-run", "--user", "--scope", "--collect", "--quiet", f"--unit={unit}", "sleep", "120"], stdin=subprocess.DEVNULL)
        units[name] = unit
    deadline = time.monotonic() + 20      # 固定の 1.5 秒待ちだと、負荷で scope の作成が遅れて「止める対象がまだ無い」ことがあった（台帳 #50）
    while time.monotonic() < deadline and not all(cordon.scope_active(u) for u in units.values()):
        time.sleep(0.2)
    assert all(cordon.scope_active(u) for u in units.values()), "systemd-run の scope が立たない"
    cordon.register_live(store, "live", scope="thunit-sweep-live", tmp_root=None)
    try:
        result = sweep.sweep(store, policy, grace=2, base_tmp=tmp_path / "none", log=lambda _l: None, only_pids=frozenset())
        assert cordon.scope_active(units["live"]) and not cordon.scope_active(units["stale"])
        assert any(e.kind == "scope" for e in result.entries)
    finally:
        cordon.stop_scope(units["live"], grace=1)
        cordon.stop_scope(units["stale"], grace=1)


def test_stale_tmp_dirs_only_old_unreferenced_own_directories(tmp_path):
    """目的: 古く・参照するプロセスが無く・動いている実行のものでない一時の置き場だけを消す。"""
    old, young, live = (tmp_path / n for n in ("cd-test-old", "cd-test-young", "cd-test-live"))
    for d in (old, young, live):
        d.mkdir()
    now = time.time()
    for d, age in ((old, 99 * 3600), (live, 99 * 3600)):
        os.utime(d, (now - age, now - age))
    got = sweep.stale_tmp_dirs([], [{"tmp_root": str(live)}], "cd-test-", now=now, base=tmp_path)
    assert got == [old]
    ref = [make_proc("python x", cwd=str(old))]
    assert sweep.stale_tmp_dirs(ref, [], "cd-test-", now=now, base=tmp_path) == [live]


# ---------------------------------------------------------------- 結果の読み手・指紋・成果物

PYTEST_XML = '''<testsuites><testsuite name="pytest" tests="4"><testcase classname="tests.test_a" name="test_ok" time="0.01"/>
<testcase classname="tests.test_a" name="test_bad" time="2.5"><failure message="assert 5 == 6 at 0x7f12ab">trace</failure></testcase>
<testcase classname="tests.test_b" name="test_bad2" time="0.2"><failure message="assert 7 == 8 at 0x7fcd01">trace</failure></testcase>
<testcase classname="tests.test_b" name="test_skip" time="0"><skipped message="x"/></testcase></testsuite></testsuites>'''
PLAYWRIGHT_XML = '''<testsuites><testsuite name="login.spec.ts"><testcase name="login › works" classname="login.spec.ts" time="1.2">
<failure message="Timeout 5000ms exceeded."></failure><system-out>[[ATTACHMENT|test-results/login/trace.zip]]
[[ATTACHMENT|test-results/login/shot.png]]</system-out></testcase>
<testcase name="flaky one" classname="a.spec.ts" time="1"><flakyFailure message="retry"/></testcase></testsuite></testsuites>'''


def test_junit_reader_handles_pytest_and_playwright_shapes_and_fingerprints_group():
    """目的: JUnit（pytest・Playwright）を同じ形で読み、数字・番地だけ違う誤りは同じ指紋になる。"""
    cases = readers.parse_junit(PYTEST_XML)
    assert [c.outcome for c in cases] == ["passed", "failed", "failed", "skipped"]
    assert cases[1].case_id == "tests.test_a::test_bad" and cases[1].fingerprint == cases[2].fingerprint != ""
    assert readers.fingerprint("KeyError: 'a'") != readers.fingerprint("ValueError: x")
    pw = readers.parse_junit(PLAYWRIGHT_XML)
    assert pw[0].outcome == "failed" and pw[0].attachments == ["test-results/login/trace.zip", "test-results/login/shot.png"]
    assert pw[1].outcome == "flaky"


def test_tap_and_exit_code_readers(tmp_path):
    """目的: TAP（node --test）と終了コードだけの試験を読める。新しい読み手は register_reader で足せる。"""
    tap = "TAP version 13\nok 1 - fine\n  ---\n  duration_ms: 12.5\n  ...\nnot ok 2 - broken\n  ---\n  duration_ms: 3\n  error: 'boom 42'\n  ...\nok 3 - later # SKIP no\n1..3\n"
    cases = readers.parse_tap(tap)
    assert [(c.case_id, c.outcome) for c in cases] == [("fine", "passed"), ("broken", "failed"), ("later", "skipped")]
    assert cases[0].duration == pytest.approx(0.0125) and cases[1].message == "boom 42"
    log = tmp_path / "o.log"
    log.write_text("hello\nlast line\n")
    ctx = readers.ReadContext("shell", 3, 1.0, tmp_path, tmp_path, log)
    got = readers.read_results("exit-code", ctx)
    assert got[0].outcome == "failed" and got[0].message == "last line"
    readers.register_reader("custom", lambda arg, c: [readers.CaseResult(arg, "passed")])
    assert readers.read_results("custom:zz", ctx)[0].case_id == "zz"
    with pytest.raises(ValueError):
        readers.read_results("nope", ctx)


def test_artifacts_are_kept_for_failures_only_and_pruned_by_age_and_size(tmp_path):
    """目的: 成果物は失敗のときだけ残し、30 日・合計の上限で古い順に消す。"""
    store = Store(tmp_path)
    conn = ledger.connect(store)
    (tmp_path / "w" / "test-results").mkdir(parents=True)
    (tmp_path / "w" / "test-results" / "trace.zip").write_bytes(b"zip")
    ok = [readers.CaseResult("a", "passed")]
    bad = [readers.CaseResult("a::b", "failed", message="x", attachments=["test-results/trace.zip"])]
    assert ledger.keep_failure_artifacts(conn, store, "r-ok", tail=["x"], results=[], cases=ok, roots=[tmp_path / "w"]) is None
    dest = ledger.keep_failure_artifacts(conn, store, "r-bad", tail=["l1", "l2"], results=[], cases=bad, roots=[tmp_path / "w"])
    assert dest and (dest / "tail.txt").read_text() == "l1\nl2\n"
    assert {r["kind"] for r in conn.execute("SELECT kind FROM artifacts WHERE run_id='r-bad'")} == {"tail", "trace"}
    for name, age, size in (("old", 40 * 86400, 10), ("mid", 3 * 86400, 600), ("new", 100, 600)):
        d = store.artifacts / name
        d.mkdir()
        (d / "f").write_bytes(b"x" * size)
        os.utime(d, (time.time() - age, time.time() - age))
    removed = ledger.prune_artifacts(conn, store, max_bytes=1000)
    assert "old" in removed and "mid" in removed and (store.artifacts / "new").exists() and (store.artifacts / "r-bad").exists()


# ---------------------------------------------------------------- 汎用: ControlDeck 以外の見本（toml だけ）

def sample_repo(tmp_path: Path, kind: str) -> Path:
    repo = tmp_path / f"repo-{kind}"
    repo.mkdir()
    store = tmp_path / f"store-{kind}"
    head = f'[harness]\nrepo = "sample-{kind}"\nstore = "{store}"\nscope_prefix = "thunit-"\ntmp_prefix = "thunit-tmp-"\n\n'
    if kind == "pytest":
        (repo / "test_s.py").write_text("def test_ok():\n    assert True\n\ndef test_bad():\n    assert 1 == 2, 'nope 123'\n")
        body = ('[suite.unit]\ncommand = ["{python}", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir=.", "--junitxml={out}/j.xml"]\n'
                'result = "junit:{out}/j.xml"\n')
    elif kind == "node":
        (repo / "a.test.js").write_text("const t=require('node:test');const a=require('node:assert');\nt('adds',()=>a.strictEqual(1+1,2));\nt('subtracts',()=>a.strictEqual(2-1,1));\n")
        body = '[suite.js]\ncommand = ["node", "--test", "--test-reporter=tap"]\nresult = "tap"\n'
    else:
        (repo / "check.sh").write_text("#!/bin/sh\necho port=$MY_PORT\nexit 0\n")
        (repo / "check.sh").chmod(0o755)
        body = '[suite.shell]\ncommand = ["sh", "check.sh"]\nresult = "exit-code"\nports = ["MY_PORT"]\n'
    (repo / "testharness.toml").write_text(head + body)
    return repo


@linux_only("試験の道具 tools/testharness は /proc を読む")
@pytest.mark.parametrize("kind,total,failed", [("pytest", 2, 1), ("node", 2, 0), ("shell", 1, 0)])
def test_other_repos_run_with_only_a_toml(tmp_path, kind, total, failed, capsys):
    """目的: ControlDeck 以外（pytest だけ・Node の TAP・終了コードだけのシェル）が、コードを足さず toml だけで流れて台帳へ入る。"""
    if kind == "node" and not shutil.which("node"):
        pytest.skip("node が無い")
    repo = sample_repo(tmp_path, kind)
    code = cli.main(["--config", str(repo / "testharness.toml"), "run", "--suite", next(iter(config.load(repo / "testharness.toml").suites)), "--timeout", "2"])
    captured = capsys.readouterr()
    out = captured.out
    assert code == (1 if failed else 0), out + captured.err
    conn = ledger.connect(Store(tmp_path / f"store-{kind}"))
    run = ledger.latest_run(conn)
    assert (run["total"], run["failed"], run["repo"]) == (total, failed, f"sample-{kind}"), out
    assert out.strip().splitlines()[-1].startswith("判定: " + ("不合格" if failed else "合格"))
    if failed:
        assert (Store(tmp_path / f"store-{kind}").artifacts / run["run_id"] / "tail.txt").exists()
        assert "nope" in out and "同じ誤りでまとめる" in out
    if kind == "shell":
        assert "port=" in out and "port=\n" not in out          # 空いたポートが環境変数で渡った


def test_config_errors_and_rerun_builders(tmp_path):
    """目的: 設定の誤りは分かる文で止まり、失敗の流し直し（T2 の準備）の組み立てが mode ごとに働く。"""
    bad = tmp_path / "testharness.toml"
    bad.write_text("[harness]\n")
    with pytest.raises(config.ConfigError):
        config.load(bad)
    suite = config.Suite("s", ("pytest",), rerun={"mode": "grep", "arg": "--grep"})
    assert cli.rerun_command(suite, ["pw"], ["f.spec.ts::a b", "f.spec.ts::c"]) == ["pw", "--grep", "a\\ b|c"]
    assert cli.rerun_command(config.Suite("s", ("p",), rerun={"mode": "ids"}), ["p"], ["x::y"]) == ["p", "x::y"]
    assert cli.rerun_command(config.Suite("s", ("p",)), ["p"], ["x"]) == ["p"]
    toml = config.load(Path(__file__).resolve().parents[2] / "testharness.toml")
    assert set(toml.suites) == {"backend", "e2e"} and toml.suites["e2e"].ports == ("CONTROL_DECK_E2E_PORT",)


def test_catalog_readers_accept_docstring_comment_and_sidecar(tmp_path):
    """目的: 試験の目録（目的・評価・対象）を docstring・JS のコメント・横の *.test.toml のどれからも読める（T3 の準備）。"""
    (tmp_path / "t.py").write_text('"""目的: 何かを守る\n評価: 通ること\n対象: feature:a, route:b\n根拠: 2026-12-01\n"""\n')
    (tmp_path / "t.spec.ts").write_text("/**\n * 目的: 画面を守る\n * 対象: api:GET /x\n */\n")
    (tmp_path / "t.test.toml").write_text('purpose = "p"\ntargets = ["feature:z"]\n')
    py, ts, side = (catalog.read_catalog(tmp_path / n)[0] for n in ("t.py", "t.spec.ts", "t.test.toml"))
    assert (py.purpose, py.targets, py.basis) == ("何かを守る", ["feature:a", "route:b"], "2026-12-01")
    assert (ts.purpose, ts.targets) == ("画面を守る", ["api:GET /x"]) and side.targets == ["feature:z"]


@linux_only("試験の道具 tools/testharness は /proc を読む")
@pytest.mark.parametrize("own", [True, False])
def test_own_tmpdir_false_keeps_the_callers_tmpdir(tmp_path, own, capsys):
    """目的: suite の own_tmpdir=false で TMPDIR を実行ごとの長い置き場へ差し替えない（Unix ソケットの経路が 100 字を超える MediaForge の試験のため）。
    根拠: 2026-12-02 T4。MediaForge の blender session 16 件が、囲いの TMPDIR（/tmp/mftest-…）のせいで「RFB socket root is too long」で落ちた。"""
    repo = tmp_path / f"repo-{own}"
    repo.mkdir()
    (repo / "show.sh").write_text('#!/bin/sh\necho "TMP=$TMPDIR"\nexit 0\n')
    (repo / "testharness.toml").write_text(
        f'[harness]\nrepo = "t"\nstore = "{tmp_path / f"store-{own}"}"\nscope_prefix = "thunit-"\ntmp_prefix = "thunit-tmp-"\n\n'
        f'[suite.s]\ncommand = ["sh", "show.sh"]\nresult = "exit-code"\nown_tmpdir = {str(own).lower()}\n')
    code = cli.main(["--config", str(repo / "testharness.toml"), "run", "--suite", "s", "--timeout", "2"])
    out = capsys.readouterr().out
    assert code == 0, out
    assert ("TMP=/tmp/thunit-tmp-" in out) is own


@linux_only("試験の道具 tools/testharness は /proc を読む")
def test_run_without_results_never_ends_with_a_passing_verdict(tmp_path, capsys):
    """目的: 結果の無い実行（収集の失敗など）の最後の行が「判定: 合格」にならない。
    根拠: 2026-12-02 T4。pytest が無い python で流した実行が、終了コード 1 なのに最後の行だけ「判定: 合格」と出た。"""
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "testharness.toml").write_text(
        f'[harness]\nrepo = "t"\nstore = "{tmp_path / "store"}"\nscope_prefix = "thunit-"\ntmp_prefix = "thunit-tmp-"\n\n'
        '[suite.s]\ncommand = ["sh", "-c", "exit 3"]\nresult = "junit:{out}/none.xml"\n')
    code = cli.main(["--config", str(repo / "testharness.toml"), "run", "--suite", "s", "--timeout", "2"])
    out = capsys.readouterr().out
    assert code == 1 and out.strip().splitlines()[-1].startswith("判定: 不合格"), out


def test_new_loggers_during_a_test_step_do_not_break_pytest():
    """目的: 試験の準備・片付けに入る瞬間に、アプリの裏の thread が部品を読み込んで（新しい logger を作って）も落ちないこと。

    対象: file:backend/tests/conftest.py
    根拠: 2026-12-27 Linux の全試験で、合格した試験の片付けだけが `dictionary changed size during iteration` になった。
    pytest（_pytest/logging.py の catching_logs）が、全 logger の一覧を写さずに回していた。"""
    import logging

    from _pytest.logging import LogCaptureHandler, catching_logs

    table, stop, made = logging.Logger.manager.loggerDict, threading.Event(), []

    def importer():
        while not stop.is_set() and len(made) < 20_000:
            made.append(f"cd-new-logger-{len(made)}")
            logging.getLogger(made[-1])

    before, thread = sys.getswitchinterval(), threading.Thread(target=importer)
    sys.setswitchinterval(1e-6)
    thread.start()
    try:
        while thread.is_alive():
            with catching_logs(LogCaptureHandler()):
                pass
    finally:
        stop.set()
        thread.join()
        sys.setswitchinterval(before)
        for name in made:
            table.pop(name, None)
