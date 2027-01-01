"""番人（guard/）: ゲーム中は AONEXIS とモデルを落とし、終わったら・落ちたら戻す（docs/design-one-code.md 3 節）。

目的: ゲームが始まって 2 秒以内に AONEXIS（貸す専用の形）が消え、その間も頼んだ側に「ゲーム中」と答え、終わると自分で戻ること。落ちたとき・固まったときも戻ること。
評価: 本物の番人と本物の AONEXIS を起こし、作り物の /proc の木でゲームを始める・終える。機械全体に効く道具（systemctl・podman）は、呼ばれた引数を書くだけの作り物に替える。
対象: feature:platform-core, file:guard/aonexis_guard.py, file:guard/detect.py, file:backend/app/guarded.py, file:backend/app/server.py
根拠: 2026-12-28 利用者「ゲーム起動時は落として復旧するなどの対処を追加する」。司令塔が読む形は docs/design-power-and-handover.md 4.1。
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "guard"))
import aonexis_guard  # noqa: E402
import detect  # noqa: E402
from tests.conftest import only_in

REAPER = ("/home/deck/.steam/ubuntu12_32/reaper", "SteamLaunch", "AppId=620", "--", "/games/portal2")


def process(proc: Path, pid: int, *argv: str, state: str = "S", comm: str = "", cgroup: str = "") -> Path:
    at = proc / str(pid)
    at.mkdir(parents=True, exist_ok=True)
    (at / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
    (at / "stat").write_text(f"{pid} (x y) {state} 1")
    (at / "comm").write_text(comm or "x")
    (at / "cgroup").write_text(cgroup)
    return at


def end(proc: Path, pid: int) -> None:
    for one in (proc / str(pid)).iterdir():
        one.unlink()
    (proc / str(pid)).rmdir()


# ---------------------------------------------------------------- 見分け
def test_only_a_running_game_counts(tmp_path, monkeypatch):
    """目的: Steam の画面・Proton の道具・終わったプロセスでは明け渡さず、本物のゲームと、設定で足した物だけで明け渡すこと。前からいるプロセスが後でゲームに化けても見つけること。
    評価: 作り物の /proc に 1 つずつ置いて聞く。対象: file:guard/detect.py。"""
    watch = detect.Watch({"extra_game_patterns": [r"/games/emu\b"], "ignore_app_ids": ["999"]}, str(tmp_path))
    process(tmp_path, 10, "/usr/bin/steam")
    process(tmp_path, 11, REAPER[0], "SteamLaunch", "AppId=1493710", "--", "proton")
    process(tmp_path, 12, REAPER[0], "SteamLaunch", "AppId=999", "--", "x")
    process(tmp_path, 13, *REAPER, state="Z")
    process(tmp_path, 14, "/bin/sh", "-c", "echo SteamLaunch AppId=620")
    assert watch.look(0) == ""
    process(tmp_path, 14, *REAPER)                       # 起きてすぐの sh が reaper に替わる（exec）
    assert watch.look(0.5) == "gaming"
    end(tmp_path, 14)
    assert watch.look(1) == ""
    process(tmp_path, 10, "/games/emu", "--fullscreen")  # 長くいるプロセスは、全部を読み直す回で見つかる
    assert watch.look(6) == "" and watch.look(10) == "gaming"


def test_streaming_follows_the_state_and_not_the_process(tmp_path, monkeypatch):
    """目的: SteamShine が動いているだけでは配信中にせず、状態の口の答えで決めること。口が読めないときは serverinfo を見ること。
    根拠: 2026-12-19 の実機で、だれもつないでいないのに配信中になり続けた。対象: file:guard/detect.py。"""
    process(tmp_path, 20, "/usr/bin/steamshine")
    said = {"state": "idle", "busy": False}
    monkeypatch.setattr(detect, "activity", lambda port: said["state"])
    monkeypatch.setattr(detect, "serverinfo_busy", lambda port: said["busy"])
    watch = detect.Watch({}, str(tmp_path))
    assert watch.look(0) == ""
    said["state"] = "starting"
    assert watch.look(0.5) == "" and watch.look(1.1) == "streaming"
    said.update(state="", busy=True)
    assert watch.look(2.2) == "streaming"
    assert detect.Watch({"steamshine": False}, str(tmp_path)).look(0) == ""


# ---------------------------------------------------------------- 機械の中の物
@pytest.fixture
def machine(tmp_path, monkeypatch):
    """作り物の systemctl・podman だけがある機械。呼ばれた引数を返す。kill した常駐は一覧から消える（stuck があれば残る）。slow の秒だけ、どの道具も遅い。"""
    tools, calls = tmp_path / "tools", tmp_path / "calls"
    tools.mkdir()
    (tmp_path / "units").write_text("cdapp-llama-big-1.service loaded active running x\ncontrol-deck-web.service loaded active running x\n"
                                    "control-deck-update-abc.service loaded active running x\ncdapp-media.service loaded active running x\n")
    slow = f'[ ! -e {tmp_path}/slow ] || /bin/sleep "$(/bin/cat {tmp_path}/slow)"'
    gone = f"[ -e {tmp_path}/stuck ] || /usr/bin/grep -v ^cdapp- {tmp_path}/units > {tmp_path}/left; [ ! -e {tmp_path}/left ] || /bin/mv {tmp_path}/left {tmp_path}/units"
    for name, body in (("systemctl", f'case "$2" in list-units) /bin/cat {tmp_path}/units;; kill) {gone};; esac'), ("podman", 'case "$1" in ps) echo cd-strata-a; echo postgres;; esac')):
        (tools / name).write_text(f'#!/bin/sh\necho {name} >> {tmp_path}/begun\n{slow}\necho "{name} $*" >> {calls}\n{body}\n')
        (tools / name).chmod(0o755)
    # PATH そのものは替えない。同じプロセスで動いているアプリの常駐（数値の収集など）まで、この道具を呼んでしまう（2027-01-01 の CI）
    real = subprocess.Popen
    only_in(monkeypatch, aonexis_guard, "shutil", which=lambda name: shutil.which(name, path=str(tools)))
    only_in(monkeypatch, aonexis_guard, "subprocess", Popen=lambda argv, **how: real(argv, **{**how, "env": {**(how.get("env") or os.environ), "PATH": str(tools)}}))
    monkeypatch.delenv("CONTROL_DECK_ISOLATED", raising=False)
    monkeypatch.setattr(aonexis_guard, "PROC", str(tmp_path / "proc"))
    (tmp_path / "proc").mkdir()
    return lambda: calls.read_text().splitlines() if calls.exists() else []


def test_models_and_addons_stop_but_not_the_guard_or_an_update(tmp_path, machine, monkeypatch):
    """目的: モデル・Add-on・箱は止め、番人自身・更新・利用者の箱と端末には触らないこと。止まらない物は強く止めること。AONEXIS の端末は消さずに凍らせること。
    評価: 作り物の道具に渡った引数。止まらない機械として、止めた後も一覧に残す。対象: file:guard/aonexis_guard.py。"""
    process(tmp_path / "proc", 30, "tmux", comm="tmux: server", cgroup="0::/user.slice/app.slice/run-r12.scope")
    process(tmp_path / "proc", 31, "tmux", comm="tmux: server", cgroup="0::/user.slice/app.slice/app-konsole-1.scope")
    assert aonexis_guard.free_the_machine() == (["cdapp-llama-big-1.service", "cdapp-media.service"], [])
    did = [c for c in machine() if "list-units" not in c and " ps " not in c]
    assert sorted(did) == sorted(["systemctl --user stop --no-block cdapp-llama-big-1.service cdapp-media.service", "podman kill cd-strata-a",
                                  "systemctl --user kill --signal=KILL cdapp-llama-big-1.service cdapp-media.service", "systemctl --user freeze run-r12.scope"])
    assert did[-1].endswith("freeze run-r12.scope")
    before = len(machine())
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")     # 検証用は、隣の本番の物に触らない
    assert aonexis_guard.free_the_machine() == ([], []) and len(machine()) == before


class Eyes:
    """ゲームが見えるかを、試験が決める。"""
    seen = ""

    def look(self, now: float) -> str:
        return self.seen


@pytest.fixture
def guard(tmp_path, monkeypatch):
    """作り物の AONEXIS（寝ているだけ）を持つ、本物の Guard を作る。"""
    monkeypatch.setattr(aonexis_guard, "STATE", str(tmp_path / "state"))
    made = []

    def make(code: str = "import time; time.sleep(60)", **settings) -> aonexis_guard.Guard:
        made.append(aonexis_guard.Guard({"host": "127.0.0.1", "port": 0, "cwd": str(tmp_path), "resume_delay_seconds": 0, "command": [sys.executable, "-c", code], **settings}, Eyes()))
        return made[-1]

    yield make
    for one in made:
        if one.door.fileno() != -1:
            one.close()


def test_slow_tools_are_not_killed_by_the_guard_itself(tmp_path, machine, guard, monkeypatch, capfd):
    """目的: モデルや箱を止める道具が遅くても、番人が自分でその道具を殺さず、モデルと箱が本当に止まること。AONEXIS とその残りは、道具を待たずに 1 秒未満で消えること。
    評価: 道具を 0.6 秒遅くし、番人の子孫が全部同じ常駐（cgroup）にいる形を作り物の一覧で与える。AONEXIS は、別の組（session）で残り物を起こす。
    根拠: 2027-01-01 の評価。sweep が systemctl・podman を殺し、止まっていないのに「落としました」と記録した。対象: file:guard/aonexis_guard.py。"""
    import io

    import psutil

    (tmp_path / "slow").write_text("0.6")
    left = tmp_path / "left-over"
    one = guard("import signal, sys; signal.signal(signal.SIGTERM, lambda *_: (time.sleep(0.3), sys.exit(0)));"          # 片付けに 0.3 秒。その時、道具はまだ動いている
                f"import subprocess, time; p = subprocess.Popen(['/bin/sleep', '60'], start_new_session=True); open({str(left)!r}, 'w').write(str(p.pid)); time.sleep(60)")

    def reading(name, *args, **kwargs):
        if name == "/proc/self/cgroup":
            return io.StringIO("0::/user.slice/control-deck-web.service\n")
        if str(name).endswith("/control-deck-web.service/cgroup.procs"):
            me = psutil.Process()
            return io.StringIO("\n".join(str(p.pid) for p in [me, *me.children(recursive=True), psutil.Process(int(left.read_text()))]))
        return open(name, *args, **kwargs)

    monkeypatch.setattr(aonexis_guard, "open", reading, raising=False)
    one.start()
    while not (left.exists() and left.read_text()):
        time.sleep(0.02)
    child, rest = one.child.pid, psutil.Process(int(left.read_text()))
    one.give_way("gaming")
    said = capfd.readouterr().err
    assert not alive(child) and (not rest.is_running() or rest.status() == psutil.STATUS_ZOMBIE)
    did = machine()
    assert "podman kill cd-strata-a" in did and any(c.startswith("systemctl --user stop") for c in did) and any("--signal=KILL" in c for c in did)
    assert len((tmp_path / "begun").read_text().split()) == len(did)          # 途中で殺された道具が 1 つも無い（やり直しで隠れない）
    assert one.stopped == ["cdapp-llama-big-1.service", "cdapp-media.service"] and "failed" not in one.last_yield and "止められない" not in said
    assert float(said.split("AONEXIS を ")[1].split(" ")[0]) < 1.0


def test_what_could_not_be_stopped_is_said(tmp_path, machine, guard, capfd):
    """目的: 止められなかった物・失敗した道具を「落としました」で隠さず、記録と様子（last_yield）に出し、もう 1 度は試すこと。
    評価: SIGKILL しても一覧に残る常駐と、失敗する podman。対象: file:guard/aonexis_guard.py。"""
    (tmp_path / "stuck").touch()
    (tmp_path / "tools/podman").write_text("#!/bin/sh\necho 'cannot reach podman' >&2\nexit 125\n")
    one = guard()
    one.give_way("gaming")
    failed, said = " ".join(one.last_yield["failed"]), capfd.readouterr().err
    assert "cdapp-media.service" in failed and "cannot reach podman" in failed and "止められない物があります" in said and "cannot reach podman" in said
    assert sum("--signal=KILL" in c for c in machine()) == 2


def test_terminals_thaw_even_if_only_the_guard_died(guard, monkeypatch):
    """目的: ゲーム中に番人だけが落ち、起き直すまでにゲームが終わっても、凍らせた端末が戻ること。止めた常駐が 1 つも無い機械でも。
    評価: close を通らない番人の後に、新しい番人を起こす。ゲームがまだ続いていれば戻さない。対象: file:guard/aonexis_guard.py。"""
    did = []
    monkeypatch.setattr(aonexis_guard, "terminals", lambda action, bad=None: did.append(action))
    monkeypatch.setattr(aonexis_guard, "tool", lambda *a, **k: None)
    first = guard()
    first.watch.seen = "gaming"
    first.step()
    assert did == ["freeze"]
    did.clear()
    still = guard()
    still.watch.seen = "gaming"
    still.step()
    assert did == ["freeze"]
    did.clear()
    guard().step()
    assert did == ["thaw"]


def test_a_game_is_seen_while_preparing_to_start(tmp_path, guard, monkeypatch):
    """目的: 起動の前の検査が長くても、その間に systemd へ「生きている」と知らせ続け、始まったゲームへすぐ明け渡すこと。
    評価: 30 秒かかる作り物の検査の途中でゲームを始める。対象: file:guard/aonexis_guard.py。"""
    told = []
    monkeypatch.setattr(aonexis_guard, "notify", told.append)
    monkeypatch.setattr(aonexis_guard, "free_the_machine", lambda: ([], []))
    one = guard(check=["/bin/sleep", "30"])
    threading.Timer(0.8, lambda: setattr(one.watch, "seen", "gaming")).start()
    began = time.monotonic()
    one.step()
    assert one.reason == "gaming" and one.child is None and not one.crashes and time.monotonic() - began < 3
    assert told.count("WATCHDOG=1") > 5
    one.work.join(3)
    assert not one.work.is_alive()                       # 検査そのものも止まっている


@pytest.mark.parametrize(("change", "back"), [("", True), ("dirty", False), ("schema", False)])
def test_a_version_that_keeps_crashing_goes_back_once(tmp_path, monkeypatch, change, back):
    """目的: 続けて落ちる版は最後に正常だった版へ戻し、手で変えた所がある・DB の形が違うときは触らないこと。
    評価: 小さな git の置き場に 2 つの版を作って戻させる。対象: file:guard/aonexis_guard.py。"""
    repo = tmp_path / "repo"
    (repo / "backend/alembic/versions").mkdir(parents=True)
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (repo / "deck.sh").write_text(f"#!/bin/sh\necho $1 >> {tmp_path}/prepared\n")
    (repo / "deck.sh").chmod(0o755)
    (repo / "code").write_text("good")
    git("add", "-A"), git("commit", "-qm", "1")
    good = git("rev-parse", "HEAD")
    (repo / "code").write_text("bad")
    if change == "schema":
        (repo / "backend/alembic/versions/x.py").write_text("")
    git("add", "-A"), git("commit", "-qm", "2")
    bad = git("rev-parse", "HEAD")
    if change == "dirty":
        (repo / "code").write_text("mine")
    monkeypatch.setattr(aonexis_guard, "REPO", str(repo))
    monkeypatch.setattr(aonexis_guard, "STATE", str(tmp_path / "state"))
    aonexis_guard.YIELDING.clear()
    assert aonexis_guard.go_back() is False              # 正常だった版を、まだ知らない
    aonexis_guard.write_json("good.json", {"commit": good})
    assert aonexis_guard.go_back() is back
    assert git("rev-parse", "HEAD") == (good if back else bad)
    assert (tmp_path / "prepared").exists() is back and aonexis_guard.go_back() is False


def test_an_update_in_progress_is_left_alone(tmp_path, machine, monkeypatch):
    """目的: 更新の途中で落ちても、番人は版を戻さないこと（更新の側が自分で戻す。2 つが同時に戻すと、更新が「成功」と取り違える）。対象: file:guard/aonexis_guard.py。"""
    monkeypatch.setattr(aonexis_guard, "STATE", str(tmp_path / "state"))
    aonexis_guard.write_json("good.json", {"commit": "0" * 40})
    real, asked = aonexis_guard.tool, []
    monkeypatch.setattr(aonexis_guard, "tool", lambda *a, **k: (asked.append(a), "1" * 40 if a[0] == "git" else real(*a, **k))[1])
    assert aonexis_guard.go_back() is False and not any("reset" in a for a in asked)


def _deck(tmp_path, body: str, config: str) -> str:
    """deck.sh の関数だけを取り出し、作り物の systemctl・npm・sudo と、この作業ツリーの設定で動かす。"""
    text = (ROOT / "deck.sh").read_text(encoding="utf-8")
    names = ("info", "warn", "die", "production_root", "require_production_root", "lends", "guarded", "install_web_unit", "cmd_update_prepare", "deck_data_dir", "data_mount")
    found = []
    for name in names:
        start = next(i for i, line in enumerate(text.splitlines()) if line.startswith(name + "()"))
        lines = text.splitlines()[start:]
        found += lines[:1] if lines[0].rstrip().endswith("}") else lines[:lines.index("}") + 1]
    (tmp_path / "config.yaml").write_text(config)
    venv = tmp_path / "venv/bin"
    venv.mkdir(parents=True, exist_ok=True)
    (venv / "python").exists() or (venv / "python").symlink_to(sys.executable)
    script = (f'set -euo pipefail\nREPO_ROOT="{ROOT}"; SERVICE=control-deck-web; VENV="{tmp_path}/venv"\n' + "\n".join(found)
              + '\nsystemctl() { :; }; check_root() { :; }; check_python() { :; }; ensure_venv() { :; }; ensure_config() { :; }; ensure_node() { echo NODE; exit 0; }\n' + body)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "CONTROL_DECK_CONFIG": str(tmp_path / "config.yaml"), "PYTHONPATH": ":".join(sys.path)}
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=env, timeout=60, check=True).stdout


@pytest.mark.skipif(sys.platform == "darwin", reason="deck.sh の導入は Linux だけ（GNU の sed）")
def test_the_unit_runs_the_guard_only_when_asked(tmp_path):
    """目的: guard.enabled のときだけ番人から起こし、切なら今までの unit と 1 字も変わらないこと。対象: file:deck.sh。"""
    unit = tmp_path / ".config/systemd/user/control-deck-web.service"
    _deck(tmp_path, "install_web_unit", f"data_dir: {tmp_path}\n")
    before = unit.read_text()
    assert "-m app.server" in before and "validate-env-file" in before and "aonexis_guard" not in before
    _deck(tmp_path, "install_web_unit", f"data_dir: {tmp_path}\nguard: {{enabled: true}}\n")
    after = unit.read_text()
    assert f"ExecStart={tmp_path}/venv/bin/python -I {ROOT}/guard/aonexis_guard.py run\n" in after and "validate-env-file" not in after and "app.server" not in after
    assert "findmnt" in after and "WatchdogSec=30" in after


def test_a_lending_machine_updates_without_node(tmp_path):
    """目的: 貸す専用の形の更新は Node.js も画面の組み立ても要らないこと。全部の形は今までどおり。対象: file:deck.sh。"""
    assert "NODE" not in _deck(tmp_path, "cmd_update_prepare; echo DONE", "server: {form: lend}\n")
    assert "NODE" in _deck(tmp_path, "cmd_update_prepare", "server: {}\n")


def test_an_update_waits_for_the_game_and_knows_a_machine_without_a_screen(monkeypatch):
    """目的: 更新の後の健康確認が、ゲーム中を「壊れた」と取り違えて前の版へ戻さないこと。貸す専用の形では画面の代わりに自己紹介を見ること。
    評価: 作り物の時計で、120 秒の間ゲーム中と答えてから戻る AONEXIS。画面の無い全部の形は、今までどおり失敗。対象: file:backend/app/maintenance/self_update.py。"""
    import httpx

    from app import parts
    from app.maintenance import self_update
    from app.models_mgmt import gateway

    clock = {"now": 0.0}

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/health" and clock["now"] < 120:
            return httpx.Response(503, headers={"X-Node-Busy": "gaming"}, json={})
        return httpx.Response(200, json={"form": "lend"} if request.url.path == "/" else {"ok": True})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: client(transport=httpx.MockTransport(answer)))
    only_in(monkeypatch, self_update, "time", monotonic=lambda: clock["now"])
    only_in(monkeypatch, self_update, "time", sleep=lambda seconds: clock.update(now=clock["now"] + seconds))
    monkeypatch.setattr(gateway, "get_api_key", lambda create=False: "")
    monkeypatch.setattr(parts, "lends", lambda: True)
    self_update._health_check()
    assert clock["now"] >= 120
    monkeypatch.setattr(parts, "lends", lambda: False)
    with pytest.raises(self_update.SelfUpdateError, match="画面"):
        self_update._health_check()


@pytest.fixture
def versions(tmp_path, monkeypatch):
    """v1 → v2 の 2 つの版を持つ小さな git の置き場。組み立て（deck.sh）は、tmp_path/build に書いた命令をする。"""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    (repo / "deck.sh").write_text(f"#!/bin/sh\necho began >> {tmp_path}/built\n. {tmp_path}/build\necho done >> {tmp_path}/built\n")
    (repo / "deck.sh").chmod(0o755)
    (tmp_path / "build").write_text("")
    git("add", "-A"), git("commit", "-qm", "1")
    one = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "2")
    monkeypatch.setattr(aonexis_guard, "REPO", str(repo))
    monkeypatch.setattr(aonexis_guard, "free_the_machine", lambda: ([], []))
    aonexis_guard.YIELDING.clear()
    return git, one, git("rev-parse", "HEAD")


def test_the_good_version_is_the_one_that_ran(guard, versions):
    """目的: 10 分動いた版として覚えるのは、起こした時の版であること。更新がソースだけを先に進めた時に、まだ動いていない版を覚えないこと。人が古い版へ戻した後に、新しい版へ「戻さない」こと。
    根拠: 2027-01-01 の評価。壊れた新しい版を正常と覚え、前の版が落ちたときにそこへ進んだ。対象: file:guard/aonexis_guard.py。"""
    git, old, new = versions
    git("reset", "-q", "--hard", old)
    one = guard()
    one.start()
    one.ready, one.heard, one.born = True, time.monotonic(), time.monotonic() - aonexis_guard.GOOD_S - 1
    git("reset", "-q", "--hard", new)                    # 更新の側が進めた。部品を組み立てている途中
    one.step()
    assert aonexis_guard.read_json("good.json") == {"commit": old}
    aonexis_guard.write_json("good.json", {"commit": new})
    git("reset", "-q", "--hard", old)
    assert aonexis_guard.go_back() is False and git("rev-parse", "HEAD") == old


def test_a_game_stops_the_rebuild_which_continues_later(tmp_path, guard, versions):
    """目的: 版を戻した後の組み立て（最大 30 分）の途中でゲームが始まったら、すぐ明け渡して組み立ても止め、終わってから続きをすること。番人が起き直しても忘れないこと。
    評価: 30 秒かかる組み立ての途中でゲームを始め、終えてから、新しい番人で起こす。対象: file:guard/aonexis_guard.py。"""
    git, old, _ = versions
    aonexis_guard.write_json("good.json", {"commit": old})
    (tmp_path / "build").write_text("/bin/sleep 30\n")
    one = guard()
    one.start()
    one.crashes = [time.monotonic()] * (aonexis_guard.LOOP_N - 1)
    one.signal_child(signal.SIGKILL)
    one.child.wait()

    def play():
        while not (tmp_path / "built").exists():
            time.sleep(0.02)
        one.watch.seen = "gaming"

    threading.Thread(target=play, daemon=True).start()
    began = time.monotonic()
    one.step()
    assert one.reason == "gaming" and one.child is None and time.monotonic() - began < 5
    one.work.join(3)
    assert not one.work.is_alive() and (tmp_path / "built").read_text().split() == ["began"] and git("rev-parse", "HEAD") == old
    one.close()
    (tmp_path / "build").write_text("")
    later = guard()
    later.step()
    assert (tmp_path / "built").read_text().split() == ["began", "began", "done"] and later.child is not None and not aonexis_guard.read_json("prepare.json")


def test_a_failed_rebuild_is_not_called_done(tmp_path, guard, versions, capfd):
    """目的: 組み立ての失敗を「戻した」ことにせず、理由を記録し、続けて落ちたらもう 1 度組み立てること。その間も、今ある部品で起こすこと。対象: file:guard/aonexis_guard.py。"""
    git, old, _ = versions
    aonexis_guard.write_json("good.json", {"commit": old})
    (tmp_path / "build").write_text("echo 'pip: no network' >&2\nexit 1\n")
    assert aonexis_guard.go_back() is False and git("rev-parse", "HEAD") == old and "pip: no network" in capfd.readouterr().err
    one = guard()
    one.step()
    assert one.child is not None and (tmp_path / "built").read_text().split() == ["began"]
    (tmp_path / "build").write_text("")
    assert aonexis_guard.go_back() is True and aonexis_guard.go_back() is False


# ---------------------------------------------------------------- AONEXIS の側
def test_open_answers_end_with_the_reason():
    """目的: 明け渡すとき、流れている返事・まだ始まっていない返事・後から来た要求が「ゲーム中」で終わり、途中までのファイルは全部届いたように見えないこと。
    評価: 小さな ASGI の部品を Cut で包み、走っている途中で合図する。対象: file:backend/app/guarded.py。"""
    from app.guarded import Cut

    async def app(scope, receive, send):
        if scope["path"] != "/wait":
            kind = b"text/event-stream" if scope["path"] == "/events" else b"application/octet-stream"
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", kind)]})
            await send({"type": "http.response.body", "body": b"data: 1", "more_body": True})
        await asyncio.sleep(60)

    async def scenario():
        cut, sent = Cut(app), {}

        async def ask(path):
            sent[path] = []

            async def send(message):
                sent[path].append(message)

            await cut({"type": "http", "path": path}, None, send)

        tasks = [asyncio.create_task(ask(path)) for path in ("/events", "/file", "/wait")]
        await asyncio.sleep(0.05)
        cut.now("gaming")
        ended = await asyncio.gather(*tasks, return_exceptions=True)
        await ask("/later")
        return sent, ended

    sent, ended = asyncio.run(scenario())
    last = sent["/events"][-1]
    assert b'"code": "gaming"' in last["body"] and last["body"].startswith(b"\n\ndata: ") and not last.get("more_body") and ended[0] is None
    assert isinstance(ended[1], ConnectionAbortedError) and sent["/file"][-1]["more_body"]
    for path in ("/wait", "/later"):
        assert sent[path][0]["status"] == 503 and (b"x-node-busy", b"gaming") in sent[path][0]["headers"]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class Running:
    """本物の番人と、本物の AONEXIS（貸す専用の形）。"""

    def __init__(self, base: Path, delay: int = 1) -> None:
        self.base, self.proc, self.state = base, base / "proc", base / "state"
        self.proc.mkdir()
        (base / "tools").mkdir()                         # 番人の PATH の先頭。万一呼ばれても、本物の systemctl・podman に届かない
        for name in ("systemctl", "podman"):
            (base / "tools" / name).write_text(f"#!/bin/sh\necho called >> {base}/called\n")
            (base / "tools" / name).chmod(0o755)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        (base / "config.yaml").write_text(f"server: {{host: 127.0.0.1, port: {self.port}, form: lend}}\nguard: {{enabled: true, resume_delay_seconds: {delay}}}\n"
                                          f"data_dir: {base}/data\nfiles: {{allowed_roots: [{base}], mount_roots: []}}\n", encoding="utf-8")
        self.env = {**{k: v for k, v in os.environ.items() if k not in ("CONTROL_DECK_DB_URL", "CONTROL_DECK_FORM", "NOTIFY_SOCKET", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")},
                    "PATH": f"{base}/tools:/usr/bin:/bin", "HOME": str(base), "CONTROL_DECK_CONFIG": str(base / "config.yaml"), "CONTROL_DECK_ISOLATED": "1", "CONTROL_DECK_NO_DEVDATA": "1",
                    "AONEXIS_GUARD_STATE": str(self.state), "AONEXIS_GUARD_PROC": str(self.proc)}
        self.log = open(base / "log", "w+")
        self.guard = subprocess.Popen([sys.executable, str(ROOT / "guard/aonexis_guard.py"), "run"], env=self.env, stdout=self.log, stderr=self.log)

    def ask(self, path: str, data: bytes | None = None) -> tuple[int, str, dict]:
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}/api/v1{path}", data=data), timeout=10) as answer:
                return answer.status, answer.headers.get("X-Node-Busy", ""), json.loads(answer.read())
        except urllib.error.HTTPError as error:
            return error.code, error.headers.get("X-Node-Busy", ""), json.loads(error.read())
        except (OSError, http.client.HTTPException):       # 明け渡しは、答えの途中の接続も切る
            return 0, "", {}

    def until(self, code: int, busy: str = "", limit: float = 60) -> float:
        began = time.monotonic()
        while time.monotonic() - began < limit:
            if self.ask("/health")[:2] == (code, busy):
                return time.monotonic() - began
            time.sleep(0.02)
        raise AssertionError(f"{limit} 秒で {code} {busy} になりません\n" + self.said()[-3000:])

    def child(self) -> int:
        return json.loads((self.state / "state.json").read_text())["child"]

    def said(self) -> str:
        return (self.base / "log").read_text()

    def tell(self, word: str) -> str:
        return subprocess.run([sys.executable, str(ROOT / "guard/aonexis_guard.py"), word], env=self.env, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def running(tmp_path):
    one = Running(tmp_path)
    try:
        yield one
    finally:
        one.guard.terminate()
        try:
            one.guard.wait(30)
        except subprocess.TimeoutExpired:
            one.guard.kill()
        one.log.close()


def test_a_game_takes_the_machine_and_gives_it_back(running):
    """目的: 利用者がゲームを始めて終えるまでの通し。
    評価: 起動 → ゲーム（2 秒以内に AONEXIS のプロセスが無い・同じ住所が「ゲーム中」と理由つきで答える・本文のある頼みも断る）→ 終わり（待ちの後に自分で戻る）。止めると何も残らない。対象: file:guard/aonexis_guard.py。"""
    running.until(200)
    child = running.child()
    assert child
    began = time.monotonic()
    process(running.proc, 40, *REAPER)
    running.until(503, "gaming", 5)
    while alive(child):
        time.sleep(0.02)
        assert time.monotonic() - began < 2.0
    code, _, body = running.ask("/llm/status")
    assert code == 200 and body["busy"] is True and body["reason"] == "gaming" and body["since"].endswith("Z") and body["in_use"]
    code, busy, body = running.ask("/llm/v1/chat/completions", b"x" * 300_000)
    assert (code, busy, body["error"]["type"], body["error"]["code"]) == (503, "gaming", "node_busy", "gaming")
    time.sleep(1.5)
    assert running.ask("/health")[0] == 503              # ゲームが続く間は、待ちの長さが過ぎても戻さない
    last = json.loads(running.tell("status"))["last_yield"]
    assert 0 < last["seconds"] < 2 and last["at"]
    end(running.proc, 40)
    assert running.until(200) >= 0.4 and running.child() not in (0, child)
    child = running.child()
    running.guard.terminate()
    assert running.guard.wait(30) == 0
    assert not alive(child)
    assert not (running.base / "called").exists()        # 検証用の起動では、機械全体に効く道具を呼ばない


def test_it_comes_back_after_a_crash_and_obeys_off(running):
    """目的: 落ちた AONEXIS が自分で戻ること。手で「使わない」にすると、戻すまで落としたままにすること。
    評価: 子を kill -9 で落とす。off・on の命令を打つ。対象: file:guard/aonexis_guard.py。"""
    running.until(200)
    (running.state / "bad.json").write_text(json.dumps({"commit": "b" * 40}))
    os.kill(running.child(), signal.SIGKILL)
    running.until(503, "server_down", 5)
    running.until(200)
    assert json.loads((running.base / "data/updates/hold.json").read_text())["sha"] == "b" * 40       # 番人が戻した版を、自動の更新が入れ直さない
    running.tell("off")
    running.until(503, "manual", 5)
    process(running.proc, 41, *REAPER)
    running.until(503, "gaming", 5)
    end(running.proc, 41)
    running.until(503, "manual", 10)
    running.tell("on")
    running.until(200)


def test_waiting_for_the_data_disk_is_not_taken_for_a_crash(tmp_path, monkeypatch):
    """目的: 外付けの data が見えずに待っている AONEXIS を、固まったとみなして起こし直さないこと（続けば、正常な版まで前の版へ戻してしまう）。
    評価: 起動の知らせを待つ上限を 1.5 秒に縮め、data を待つ本物の wait を 4 秒続けさせる。対象: file:guard/aonexis_guard.py, file:backend/app/datahome.py。"""
    monkeypatch.setattr(aonexis_guard, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(aonexis_guard, "START_S", 1.5)
    code = "from app import datahome; datahome.POLL_SECONDS = 0.1; print(datahome.wait(lambda: '見えません', limit=20))"
    monkeypatch.setattr(aonexis_guard, "tool", lambda *a, **k: None)
    guard = aonexis_guard.Guard({"host": "127.0.0.1", "port": 0, "command": [sys.executable, "-c", code], "cwd": str(ROOT / "backend")}, detect.Watch({}, str(tmp_path / "none")))
    try:
        guard.step()
        first, began = guard.child, time.monotonic()
        while time.monotonic() - began < 4:
            guard.answer(0.05)
            guard.step()
        assert guard.child is first and not guard.crashes and guard.heard > began + 2
    finally:
        guard.close()


def test_a_frozen_aonexis_is_restarted(tmp_path, monkeypatch):
    """目的: 落ちずに固まった AONEXIS も起こし直すこと。AONEXIS が壊れて設定を読めなくても、前の設定で番人が動くこと。
    評価: 「動いた」と 1 度だけ知らせて黙る作り物の子を使い、黙ってよい長さを縮める。対象: file:guard/aonexis_guard.py。"""
    monkeypatch.setattr(aonexis_guard, "STATE", str(tmp_path / "state"))
    monkeypatch.setattr(aonexis_guard, "SILENT_S", 0.5)
    code = "import os,socket,time; socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM).sendto(b'READY=1', os.environ['NOTIFY_SOCKET']); time.sleep(60)"
    aonexis_guard.write_json("settings.json", {"host": "127.0.0.1", "port": 0, "command": [sys.executable, "-c", code], "cwd": str(tmp_path)})
    monkeypatch.setattr(aonexis_guard, "tool", lambda *a, **k: None)
    guard = aonexis_guard.Guard(aonexis_guard.settings(), detect.Watch({}, str(tmp_path / "none")))
    try:
        guard.step()
        first = guard.child
        for _ in range(100):
            guard.answer(0.05)
            guard.step()
            if guard.child is not first:
                break
        assert first.poll() is not None and guard.child is None and len(guard.crashes) == 1 and guard.ready
        guard.retry_at = 0
        guard.step()
        assert guard.child is not None
    finally:
        guard.close()
