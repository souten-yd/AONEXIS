"""Mac の常駐（app/platforms/launchd_units）。

目的: Linux と同じ指示書・同じ語で、Mac でもアプリと llama.cpp を起動・停止できること。
根拠: 2026-12-21、Mac に llama.cpp を入れるため、systemd の指示書を launchd へ読み替える口を足した。
対象: 指示書の読み取り、launchd の設定、実際の起動・停止・入れ替え・失敗時の諦め、llama.cpp の引数と配布物の選び方。
評価: 読み替えはどの OS でも確かめる。実際の launchd は macOS でだけ、一時フォルダの名前で動かして片付ける。
"""
from __future__ import annotations

import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.applications import systemd
from app.platforms import launchd_units
from app.platforms.launchd_units import Units, parse, plist
from tests.conftest import only_in

def _cannot_register() -> str:
    """本物の launchd へ登録できない理由（登録できるなら空）。「Mac か」ではなく「登録できるか」で見分ける。"""
    if sys.platform != "darwin":
        return "launchd は macOS だけ"
    from app.platforms.macos import _isolated

    if _isolated():
        return "この隔離（sandbox）の中では launchd へ登録できない。出す前に隔離の外で流す（AGENTS.md）"
    return ""


real_launchd = pytest.mark.skipif(bool(_cannot_register()), reason=_cannot_register() or "登録できる")


def _unit(argv: list[str], log: Path, **over) -> str:
    return systemd.build_unit_content(**{"name": "t", "exec_argv": argv, "working_directory": None, "environment": {}, "restart_policy": "on-failure",
                                         "stop_timeout_seconds": 5, "stdout_path": log, "stderr_path": log, **over})


def test_values_survive_the_round_trip(tmp_path):
    argv = ["/bin/echo", 'a "b" \\c', "100% $HOME", "日本 語"]
    unit = parse(_unit(argv, tmp_path / "log", environment={"K": 'v "1" $x 5%'}, working_directory="/tmp/a b"))
    assert unit["argv"] == argv and unit["env"] == {"K": 'v "1" $x 5%'} and unit["cwd"] == "/tmp/a b"
    assert (unit["stop"], unit["burst"], unit["interval"], unit["stdout"]) == (5, 5, 60, str(tmp_path / "log"))


def test_unknown_specifiers_are_refused():
    with pytest.raises(ValueError):
        parse("[Service]\nExecStart=/bin/echo %h\n")


@pytest.mark.parametrize(("policy", "keep"), [("no", False), ("on-failure", {"SuccessfulExit": False}), ("always", True), ("on-success", {"SuccessfulExit": True})])
def test_restart_policies(tmp_path, policy, keep):
    data = plist("x", parse(_unit(["/bin/echo"], tmp_path / "l", restart_policy=policy)), tmp_path)
    assert data["KeepAlive"] == keep and data["ProgramArguments"][-1] == "/bin/echo"


def test_a_unit_that_never_gives_up_and_the_usual_one(tmp_path):
    """目的: 諦めない指示書（StartLimitIntervalSec=0）だけを、どの終わり方でも指示書の間隔で起こし直し、回数を数えない形にすること。
    ふだんの指示書の plist は、前と同じ中身のままであること。
    根拠: 2027-01-01、止まっては困る常駐が「異常終了のときだけ・60 秒に 5 回まで・10 秒おき」でしか起き直らなかった。
    対象: systemd.build_unit_content・launchd_units.parse・plist。評価: plist の全部の項目を、変える前の値と比べる。"""
    usual = plist("x", parse(_unit(["/bin/echo", "a"], tmp_path / "l", environment={"K": "v"})), tmp_path)
    assert usual == {
        "Label": "x", "RunAtLoad": True, "ProcessType": "Interactive", "ExitTimeOut": 5,
        "ProgramArguments": ["/bin/sh", "-c", launchd_units._GUARD, "x", str(tmp_path), "60", "5", str(Path.home()), "", "/bin/echo", "a"],
        "EnvironmentVariables": {"K": "v"}, "KeepAlive": {"SuccessfulExit": False},
        "StandardOutPath": str(tmp_path / "l"), "StandardErrorPath": str(tmp_path / "l")}
    always = plist("x", parse(_unit(["/bin/echo"], tmp_path / "l", restart_policy="always")), tmp_path)
    assert "ThrottleInterval" not in always, "起動し直すだけの指示書（アプリ）の間隔は、launchd の既定のまま"
    kept = plist("x", parse(_unit(["/bin/echo", "a"], tmp_path / "l", environment={"K": "v"}, restart_policy="always", restart_seconds=1, start_limit=False)), tmp_path)
    assert kept == {**usual, "KeepAlive": True, "ThrottleInterval": 1,
                    "ProgramArguments": [*usual["ProgramArguments"][:5], "0", "0", *usual["ProgramArguments"][7:]]}
    counted = plist("x", parse(_unit(["/bin/echo"], tmp_path / "l", start_limit=False)), tmp_path)
    assert counted["ProgramArguments"][6] == "0" and counted["KeepAlive"] == {"SuccessfulExit": False}, "数えない指示書は、異常終了だけでも諦めない"
    with pytest.raises(ValueError):
        _unit(["/bin/echo"], tmp_path / "l", restart_seconds=0)


def test_the_login_copy_is_only_ever_what_was_registered(tmp_path, monkeypatch):
    """目的: 諦めない形の常駐の自動起動に置かれるのが、登録（bootstrap）に成功した後の plist の写しだけであること。
    launchctl の代わりの命令が登録のときに plist を書き換える Mac（例: 隔離の中で動かす形にする）で、書き換えを通っていない物が
    ログインのときに起きないこと。
    根拠: 2027-01-01 の調べと、別の組の評価。代わりの命令が失敗したとき・plist を作った直後に電源が落ちたとき、
    作っただけ（書き換え前）の plist が自動起動に置かれ、ログインのときだけ隔離なしで起きる道があった。
    対象: launchd_units.Units の start・enable・refresh。評価: 登録に渡されたファイルを書き換える代わりの命令を置き、
    成功・失敗・作った直後の中断・登録の前の「入」のそれぞれで、自動起動の写しを見る。"""
    loaded: set[str] = set()
    works = [True]

    def fake(*args, **_k):
        if args[0] == "bootstrap":
            if not works[0]:
                return 5, "Bootstrap failed: 5: Input/output error"      # 書き換える前に、代わりの命令が失敗した
            data = plistlib.loads(Path(args[2]).read_bytes())
            Path(args[2]).write_bytes(plistlib.dumps({**data, "ProgramArguments": ["/usr/bin/env", "BOXED=1", *data["ProgramArguments"]]}))
            loaded.add(data["Label"])
        elif args[0] == "bootout":
            loaded.discard(args[1].split("/")[-1])
        elif args[0] == "print":
            return (0, "\tstate = running\n\tpid = 4242\n") if args[1].split("/")[-1] in loaded else (launchd_units.NOT_FOUND, "")
        return 0, ""

    monkeypatch.setattr(launchd_units, "launchctl", fake)
    units, name, other = Units(tmp_path / "units", tmp_path / "agents"), "cdapp-feature-sample.service", "cdapp-other.service"
    units.directory.mkdir()

    def arguments(path: Path) -> list[str]:
        return plistlib.loads(path.read_bytes())["ProgramArguments"]

    def write(version: str) -> None:
        (units.directory / name).write_text(_unit(["/bin/sleep", version], tmp_path / "log", restart_policy="always", restart_seconds=1,
                                                  start_limit=False), encoding="utf-8")
        units.command("daemon-reload")

    agent = units._agent(name)
    write("300")
    assert units.command("enable", name)[0] == 0 and not agent.exists(), "諦めない形で、登録に成功したことが無い物は、自動起動に置かない"
    assert units.show(name)["UnitFileState"] == "disabled"
    works[0] = False
    assert units.command("start", name)[0] != 0 and not agent.exists(), "登録に失敗した物も置かない"
    units.command("daemon-reload")
    assert not agent.exists()
    works[0] = True
    assert units.command("start", name)[0] == 0
    assert arguments(agent)[0] == "/usr/bin/env" and arguments(agent)[-1] == "300", "入にしてあった物は、最初に登録できたときに置く"
    assert units.show(name)["UnitFileState"] == "enabled"
    good = agent.read_bytes()

    (units.directory / other).write_text(_unit(["/bin/sleep", "1"], tmp_path / "log"), encoding="utf-8")
    write("301")                                    # 指示書が変わった。起動し直すまで、自動起動は登録してある物のまま
    assert agent.read_bytes() == good
    works[0] = False                                # 起こし直しで、代わりの命令が失敗する
    assert units.command("restart", name)[0] != 0
    assert arguments(units._state(name) / "launchd.plist")[0] != "/usr/bin/env", "作っただけの（書き換え前の）plist が残っている"
    units.command("daemon-reload")
    assert agent.read_bytes() == good, "失敗した後の後始末が、書き換え前の物を自動起動へ置かない"
    assert units.command("disable", name)[0] == 0 and not agent.exists()
    assert units.command("enable", name)[0] == 0 and agent.read_bytes() == good, "止まっている間に入れても、最後に登録できた形"

    units._write(name)                              # 作った直後に電源が落ちた（登録はしていない）
    units.command("daemon-reload")
    assert agent.read_bytes() == good
    works[0] = True
    assert units.command("start", name)[0] == 0
    assert arguments(agent) == ["/usr/bin/env", "BOXED=1", *arguments(agent)[2:]] and arguments(agent)[-1] == "301"
    assert not [item.name for item in units.agents.iterdir() if item != agent], "置き換えの途中のファイルを残さない"
    assert units.command("disable", "--now", name)[0] == 0 and not agent.exists()


def test_an_ordinary_service_starts_at_login_as_it_always_did(tmp_path, monkeypatch):
    """目的: 印の無いふつうの常駐（アプリ・モデル）の自動起動が、前（v0.481）と同じに効くこと。
    (1) 起動したことの無い物を「入」にすると、次のログインで起きる（plist が置かれる）。
    (2) 前の版の本体が起動して、動いたままの物（登録の写しが無い）を「入」にできる。
    (3)「入」の物を止めて設定を変えると、次のログインは新しい設定で起きる。
    根拠: 2027-01-01 別の組の評価。「登録に成功した写しだけを置く」を全部の常駐に広げたため、この 3 つが効かなくなっていた。
    写しだけを置くのは、諦めない形の指示書と、登録のときに実際に書き換えられた物に限る。
    対象: launchd_units.Units の enable・refresh・start。評価: 書き換えない launchctl の代わりで、置かれた plist の中身を見る。"""
    loaded: set[str] = set()

    def fake(*args, **_k):
        if args[0] == "bootstrap":
            loaded.add(plistlib.loads(Path(args[2]).read_bytes())["Label"])
        elif args[0] == "bootout":
            loaded.discard(args[1].split("/")[-1])
        elif args[0] == "print":
            return (0, "\tstate = running\n\tpid = 4242\n") if args[1].split("/")[-1] in loaded else (launchd_units.NOT_FOUND, "")
        return 0, ""

    monkeypatch.setattr(launchd_units, "launchctl", fake)
    units, name = Units(tmp_path / "units", tmp_path / "agents"), "cdapp-plain.service"
    units.directory.mkdir()
    agent = units._agent(name)

    def write(seconds: str) -> None:
        (units.directory / name).write_text(_unit(["/bin/sleep", seconds], tmp_path / "log"), encoding="utf-8")
        units.command("daemon-reload")

    def last(path: Path) -> str:
        return plistlib.loads(path.read_bytes())["ProgramArguments"][-1]

    write("300")
    assert units.command("enable", name)[0] == 0 and last(agent) == "300", "(1) 起動したことが無くても置く"
    assert units.show(name)["UnitFileState"] == "enabled"
    assert units.command("disable", name)[0] == 0 and not agent.exists()

    loaded.add(units.label(name))                   # (2) 前の版の本体が起動して、動いたまま（この版の写しは無い）
    assert not units._registered(name).exists()
    assert units.command("enable", name)[0] == 0 and last(agent) == "300"

    assert units.command("stop", name)[0] == 0      # (3) 止めて、設定を変える
    write("301")
    assert last(agent) == "301", "次のログインは、新しい設定で起きる"
    assert units.command("start", name)[0] == 0 and last(agent) == "301"
    assert not units._registered(name).exists(), "書き換えられていないふつうの常駐は、写しを持たない"
    assert units.command("disable", "--now", name)[0] == 0 and not agent.exists()


def test_an_ordinary_service_that_was_rewritten_keeps_the_rewritten_form(tmp_path, monkeypatch):
    """目的: ふつうの形の常駐でも、登録のときに実際に書き換えられた物（隔離の中で動かす形）は、その形の写しだけが自動起動に置かれること。
    指示書が変わっても・後始末が走っても・次の登録が失敗しても、書き換え前の形で置かれないこと。
    根拠: 同上。隔離の要る物を、隔離なしの形でログイン時に起こさない。対象・評価: 同上（登録に渡された plist を書き換える代わりの命令）。"""
    loaded: set[str] = set()
    works = [True]

    def fake(*args, **_k):
        if args[0] == "bootstrap":
            if not works[0]:
                return 5, "Bootstrap failed: 5: Input/output error"
            data = plistlib.loads(Path(args[2]).read_bytes())
            Path(args[2]).write_bytes(plistlib.dumps({**data, "ProgramArguments": ["/usr/bin/env", "BOXED=1", *data["ProgramArguments"]]}))
            loaded.add(data["Label"])
        elif args[0] == "bootout":
            loaded.discard(args[1].split("/")[-1])
        elif args[0] == "print":
            return (0, "\tstate = running\n\tpid = 4242\n") if args[1].split("/")[-1] in loaded else (launchd_units.NOT_FOUND, "")
        return 0, ""

    monkeypatch.setattr(launchd_units, "launchctl", fake)
    units, name = Units(tmp_path / "units", tmp_path / "agents"), "cdapp-boxed.service"
    units.directory.mkdir()
    agent = units._agent(name)
    (units.directory / name).write_text(_unit(["/bin/sleep", "300"], tmp_path / "log"), encoding="utf-8")
    assert units.command("enable", "--now", name)[0] == 0
    good = agent.read_bytes()
    assert plistlib.loads(good)["ProgramArguments"][0] == "/usr/bin/env" and good == units._registered(name).read_bytes()
    assert units.command("stop", name)[0] == 0
    (units.directory / name).write_text(_unit(["/bin/sleep", "301"], tmp_path / "log"), encoding="utf-8")
    units.command("daemon-reload")
    assert agent.read_bytes() == good, "作り直した（書き換え前の）物を置かない"
    works[0] = False
    assert units.command("start", name)[0] != 0
    units.command("daemon-reload")
    assert agent.read_bytes() == good
    works[0] = True
    assert units.command("start", name)[0] == 0
    assert plistlib.loads(agent.read_bytes())["ProgramArguments"][:2] == ["/usr/bin/env", "BOXED=1"]
    assert plistlib.loads(agent.read_bytes())["ProgramArguments"][-1] == "301"


def test_a_strong_login_entry_without_a_registered_copy_is_left_as_it_is(tmp_path, monkeypatch):
    """目的: 諦めない形なのに登録の写しが無い自動起動を、後始末が作り直さないこと（登録を通っていない物を置かない）。消しもしない。
    対象: Units.refresh・enable。評価: 写しの無い所に自動起動の plist だけを置いて後始末を流す。"""
    monkeypatch.setattr(launchd_units, "launchctl", lambda *a, **k: (launchd_units.NOT_FOUND, ""))
    units, name = Units(tmp_path / "units", tmp_path / "agents"), "cdapp-old.service"
    units.directory.mkdir()
    (units.directory / name).write_text(_unit(["/bin/sleep", "1"], tmp_path / "log", restart_policy="always", restart_seconds=1, start_limit=False),
                                        encoding="utf-8")
    units._state(name).mkdir(parents=True)
    units.agents.mkdir()
    units._agent(name).write_bytes(b"placed before")
    units.command("daemon-reload")
    assert units.command("enable", name)[0] == 0
    assert units._agent(name).read_bytes() == b"placed before" and units.show(name)["UnitFileState"] == "enabled"


def test_the_guard_gives_up_after_repeated_starts(tmp_path):
    """2 回まで動かし、3 回目は本体を動かさずに正常終了して印を残す（launchd はそこで起動し直さなくなる）。"""
    run = ["/bin/sh", "-c", launchd_units._GUARD, "t", str(tmp_path), "60", "2", "", "echo before", "/bin/sh", "-c", "echo body; exit 7"]
    first, second, third = (subprocess.run(run, capture_output=True, text=True, check=False) for _ in range(3))
    assert first.returncode == second.returncode == 7 and second.stdout == "before\nbody\n"
    assert third.returncode == 0 and third.stdout == "" and (tmp_path / "failed").is_file()


def test_a_missing_folder_is_counted_and_given_up(tmp_path):
    """目的: 作業フォルダが無い常駐も、決めた回数で諦める。根拠: 2026-12-26 PC から写した登録（作業フォルダが Mac に無い）が、
    launchd の中で sh より前に失敗し（78）、10 秒ごとに 6,784 回続いていた。対象: plist・_GUARD。
    評価: launchd の設定に作業フォルダを渡さず、sh が数えてから移る。無ければ理由を残して失敗し、上限の次は正常終了して印を残す。"""
    gone, there = tmp_path / "gone", tmp_path / "a b"
    there.mkdir()
    state = tmp_path / "state"
    state.mkdir()

    def run(folder: Path):
        data = plist("t", {**parse(_unit(["/bin/pwd"], tmp_path / "l", working_directory=str(folder))), "burst": 2}, state)
        assert "WorkingDirectory" not in data
        return subprocess.run(data["ProgramArguments"], capture_output=True, text=True, check=False)

    first, second, third = (run(gone) for _ in range(3))
    assert first.returncode == second.returncode == 1 and str(gone) in first.stderr and first.stdout == ""
    assert third.returncode == 0 and (state / "failed").is_file()
    (state / "starts").unlink()
    assert run(there).stdout.strip().endswith("/a b")


def test_an_unreadable_state_is_not_taken_for_stopped(tmp_path, monkeypatch):
    """目的: launchctl が答えないとき、止まったとみなさないこと（もう 1 つ起動しない・「止めました」と言わない）。登録が無い・1 度も起動していない物は止まっている。
    根拠: 2027-01-01 の評価。状態を読めない 16 GB の Splash を止まったと数え、並べて MLX を起動できた。
    対象: launchd_units.Units・systemd.query_status・container_runtime.process_running。評価: launchctl の答えだけを差し替える。"""
    from app.models_mgmt import container_runtime

    answer, calls, now = [(launchd_units.NOT_FOUND, "")], [], [0.0]
    monkeypatch.setattr(launchd_units, "launchctl", lambda *args, **_k: (calls.append(args[0]), answer[0])[1])
    only_in(monkeypatch, launchd_units, "time", monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + 30))
    units, name = Units(tmp_path / "units", tmp_path / "agents"), "cdapp-splash-x.service"
    units.directory.mkdir()
    (units.directory / name).write_text(_unit(["/bin/sleep", "1"], tmp_path / "log"), encoding="utf-8")
    monkeypatch.setattr(systemd.host, "service", lambda *args, **_k: subprocess.CompletedProcess(args, *units.command(*args)), raising=False)
    assert container_runtime.process_running(name) is False and units.stop(name) == (True, "")
    answer[0] = (-1, "timed out")
    assert container_runtime.process_running(name) is False                    # 1 度も起動していない
    units._write(name)
    assert container_runtime.process_running(name) is True
    assert units.start(name) == (False, launchd_units.UNREADABLE) and "bootstrap" not in calls
    assert units.stop(name) == (False, launchd_units.UNREADABLE)
    assert systemd.query_status(name)["status"] == "UNKNOWN"
    answer[0] = (launchd_units.NOT_FOUND, "")
    assert container_runtime.process_running(name) is False and units.stop(name) == (True, "")


@real_launchd
def test_launchd_stops_retrying_a_missing_folder(tmp_path, monkeypatch):
    """目的・根拠: 上の試験と同じ。対象: 本物の launchd。評価: 回数の上限に達した後、もう起動を予約していない（上限を 1 にして待ちを短くする）。"""
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name = "cdapp-gone.service"
    unit = _unit(["/bin/sleep", "300"], tmp_path / "log", working_directory=str(tmp_path / "gone")).replace("StartLimitBurst=5", "StartLimitBurst=1")
    assert "StartLimitBurst=1\n" in unit
    (units.directory / name).write_text(unit, encoding="utf-8")
    try:
        units.command("start", name)
        until = time.monotonic() + 40       # launchd は起動の間隔を 10 秒以上あける
        while units.show(name)["ActiveState"] != "failed" and time.monotonic() < until:
            time.sleep(0.5)
        assert units.show(name)["ActiveState"] == "failed" and "作業フォルダがありません" in (tmp_path / "log").read_text(encoding="utf-8")
    finally:
        units.stop(name)


def test_only_our_services_are_accepted(tmp_path):
    units = Units(tmp_path / "u", tmp_path / "a")
    for name in ("com.apple.Finder", "other.service", "cdapp-x.timer", "../cdapp-1.service"):
        assert units.command("start", name)[0] != 0
        assert "not-found" in units.command("show", name)[1]


@real_launchd
def test_start_replace_and_stop_for_real(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name, log = "cdapp-test.service", tmp_path / "log"
    path = units.directory / name
    path.write_text(_unit(["/bin/sleep", "300"], log), encoding="utf-8")
    try:
        assert units.command("start", name)[0] == 0
        first = _until(units, name, "active")
        for _ in range(50):
            command = subprocess.run(["/bin/ps", "-o", "command=", "-p", first["MainPID"]], capture_output=True, text=True, check=True).stdout
            if command.strip() == "/bin/sleep 300":   # 起動の途中は xpcproxy や間に入る sh が見える
                break
            time.sleep(0.1)
        assert command.strip() == "/bin/sleep 300"       # 間に入る sh は残らず、同じ pid が本体になる
        path.write_text(_unit(["/bin/sleep", "301"], log), encoding="utf-8")
        assert units.command("restart", name)[0] == 0
        assert _until(units, name, "active")["MainPID"] != first["MainPID"]
        assert units.command("enable", name)[0] == 0 and units.show(name)["UnitFileState"] == "enabled"
        assert units.command("disable", name)[0] == 0 and not list(units.agents.iterdir())
        assert units.command("stop", name)[0] == 0 and units.show(name)["ActiveState"] == "inactive"
        path.unlink()
        units.command("daemon-reload")
        assert not list((units.directory / "state").iterdir()) and units.show(name)["LoadState"] == "not-found"
    finally:
        units.stop(name)


@real_launchd
def test_a_crash_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name = "cdapp-crash.service"
    (units.directory / name).write_text(_unit(["/bin/sh", "-c", "exit 3"], tmp_path / "log"), encoding="utf-8")
    try:
        units.command("start", name)
        state = _until(units, name, "activating", sub="auto-restart")
        assert state["ExecMainStatus"] == "3"
    finally:
        units.stop(name)


@real_launchd
def test_a_kept_service_comes_back_for_real(tmp_path, monkeypatch):
    """目的・根拠: test_a_unit_that_never_gives_up_and_the_usual_one と同じ。対象: 本物の launchd。
    評価: 強く止める（kill -9）を 6 回続けても、正常終了でも、毎回 1 秒ほどで別の pid で戻る。自動起動の写しを launchd へ直に登録しても同じに動く。
    止めると戻らず、自動起動の写しも消える。"""
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    units.directory.mkdir()
    name, log = "cdapp-kept.service", tmp_path / "log"
    body = 'trap "exit 0" USR1; echo up; while :; do /bin/sleep 0.1; done'
    (units.directory / name).write_text(_unit(["/bin/sh", "-c", body], log, restart_policy="always", restart_seconds=1, start_limit=False), encoding="utf-8")

    ups = 0

    def again(after: str = "0", within: float = 8) -> str:
        # 本体が「up」と書くまで待つ。pid が出た直後はまだ launchd の準備役（持ち主が違う）で、そこへ送る kill は EPERM になる
        nonlocal ups
        until = time.monotonic() + within
        while time.monotonic() < until:
            state = units.show(name)
            seen = log.read_text(encoding="utf-8").count("up") if log.is_file() else 0
            if state["ActiveState"] == "active" and state["MainPID"] != after and seen > ups:
                ups = seen
                return state["MainPID"]
            time.sleep(0.1)
        raise AssertionError(units.show(name))

    try:
        assert units.command("enable", "--now", name)[0] == 0
        pid = again()
        for _ in range(6):
            os.kill(int(pid), signal.SIGKILL)
            pid = again(pid)
        os.kill(int(pid), signal.SIGUSR1)                       # 正常終了（0）
        pid = again(pid)
        assert not (units._state(name) / "failed").exists() and units.show(name)["UnitFileState"] == "enabled"
        assert units.stop(name) == (True, "")                   # ログアウトの代わり。自動起動の写しは残る
        assert launchd_units.launchctl("bootstrap", units.domain, str(units._agent(name)))[0] == 0      # ログインのときに launchd がすること
        pid = again(pid)
        assert units.command("disable", "--now", name)[0] == 0 and not list(units.agents.iterdir())
        time.sleep(3)
        assert units.show(name)["ActiveState"] == "inactive" and units._print(name) is None
    finally:
        units.stop(name)


def _until(units: Units, name: str, active: str, sub: str = "") -> dict[str, str]:
    for _ in range(50):
        state = units.show(name)
        if state["ActiveState"] == active and sub in state["SubState"]:
            return state
        time.sleep(0.1)
    raise AssertionError(state)


def test_the_mac_package_is_chosen_only_for_metal():
    from app.models_mgmt import llama

    names = ["llama-linux-rocm-r9700-b1.tar.gz", "llama-linux-amd-vulkan-b1.tar.gz", "llama-macos-metal-arm64-b1.tar.gz", "llama-windows-vulkan-x64.zip"]
    found = {item["backend"]: item["name"] for item in llama._classify_assets([{"name": n} for n in names])}
    assert found == {"rocm": names[0], "vulkan": names[1], "metal": names[2]}


def test_without_a_ram_folder_nothing_is_parked_on_disk(monkeypatch):
    from app.models_mgmt import llama

    monkeypatch.setattr(llama, "KV_SNAPSHOT_ROOT", None)
    monkeypatch.setattr(llama, "KV_SNAPSHOT_ENABLED", True)
    assert llama._kv_dir("x", create=True) is None and llama.save_prompt_state("x") == 0
    llama.discard_prompt_state("x")


def test_models_have_a_place_to_be_chosen_from(tmp_path, monkeypatch):
    """Mac には /data1tb が無く、どのモデルを選んでも「新しく選べるのは  の中だけ」と断られていた（2026-12-21）。"""
    from app.files import service as files
    from app.models_mgmt import libraries, model_paths
    from app.platforms import host

    folder = tmp_path / "models"
    monkeypatch.setattr(host, "model_dir", lambda data: folder, raising=False)
    monkeypatch.setattr(model_paths, "SELECTION_ROOTS", ())
    with pytest.raises(PermissionError, match="置き場所がありません"):
        model_paths.resolve_selection(str(tmp_path))
    folder.mkdir()
    model = folder / "a.gguf"
    model.write_bytes(b"GGUF")
    assert model_paths.resolve_selection(str(model)) == model.resolve() == files.resolve(str(model))
    assert libraries._builtin_library()["path"] == str(folder)
    with pytest.raises(PermissionError):
        model_paths.resolve_selection(str(tmp_path))
