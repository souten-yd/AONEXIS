"""Mac で、本番の操作の道具（control_deck.ops_*）と診断が、launchd の常駐・ログ・メモリ不足の記録を読んで操作できること。

目的: systemctl・journalctl・ss の無い Mac でも、一覧・様子・ログ・起動・停止・再起動が Linux と同じ道具・同じ語で使えること。
根拠: 2026-12-28 利用者「MACで色々な機能が使えないが一通りつかえるようにして」。道具が systemctl などを直に呼んでいた。
対象: addons/ops_tools.py・diagnostics/journal.py と、その下の platforms（macos・launchd_units・launchd_web・macos_logs）・server.log_config。
評価: 読み替えはどの OS でも確かめる。実際の launchd は macOS でだけ、一時フォルダの印が付いた常駐を作って動かし、必ず片付ける。
Linux で打つ命令が変わらないことは test_ops_tools.py。
"""
from __future__ import annotations

import asyncio
import json
import logging.config
import os
import socket
import subprocess
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.addons import ops_tools
from app.applications import systemd
from app.diagnostics import journal
from app.integrations.opencode import recovery
from app.platforms import launchd_units, launchd_web, macos, macos_logs
from app.platforms.launchd_units import Units
from app.platforms.mac_supervisor import Store
from app.platforms.macos import MacPlatform
from tests.machine import mac_only

REASON = {"reason": "試験のため"}


@pytest.fixture
def mac(tmp_path, monkeypatch):
    """常駐の置き場と印が一時フォルダの Mac。本番の常駐には触れない。"""
    units, store = Units(tmp_path / "units", tmp_path / "agents"), Store(tmp_path / "running")
    units.directory.mkdir()
    platform = MacPlatform()
    monkeypatch.setattr(platform, "_units", lambda: units, raising=False)
    monkeypatch.setattr(platform, "_transients", lambda: store, raising=False)
    monkeypatch.setattr(platform, "service_problem", lambda: "", raising=False)
    monkeypatch.setattr(ops_tools, "host", platform)
    return SimpleNamespace(platform=platform, units=units, store=store)


def _wait(check, seconds: float = 15.0):
    until = time.monotonic() + seconds
    while not (found := check()) and time.monotonic() < until:
        time.sleep(0.2)
    return found


# ---------------------------------------------------------------- 本物の launchd
@mac_only("launchd の常駐を本当に動かす")
def test_a_real_service_is_listed_read_restarted_and_stopped(mac, tmp_path, monkeypatch):
    """目的: 道具の側から、常駐の一覧・様子・ログ・再起動・停止・起動が通しで効くこと。
    評価: 一覧に出る→様子に pid と始まりの時刻→ログを重さと語で絞る→再起動で pid が替わる→停止で消える→起動で戻る。
    対象: ops_tools の restart・unit_stop・unit_start・_managed_units・_unit_state・_log_rows。"""
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    name, log = "cdapp-opsdemo.service", tmp_path / "app.log"
    script = 'say() { echo "$(/bin/date "+%Y-%m-%d %H:%M:%S") $1"; }; say "INFO started $$"; say "ERROR disk is full"; exec /bin/sleep 300'
    (mac.units.directory / name).write_text(systemd.build_unit_content(
        name="t", exec_argv=["/bin/sh", "-c", script], working_directory=None, environment={}, restart_policy="on-failure",
        stop_timeout_seconds=5, stdout_path=log, stderr_path=log), encoding="utf-8")
    try:
        assert name not in ops_tools._managed_units(), "止まっている物は一覧に出ない（systemd の list-units と同じ）"
        assert ops_tools.unit_start({"unit": name, **REASON})["started"] is True
        first = _wait(lambda: (state := ops_tools._unit_state(name))["active"] == "active" and state)
        assert (first["load"], first["sub"], first["restarts"]) == ("loaded", "running", 0) and first["pid"] > 0
        assert abs(time.time() - time.mktime(time.strptime(first["since"].rsplit(" ", 1)[0], "%a %Y-%m-%d %H:%M:%S"))) < 60
        assert name in ops_tools._managed_units()

        assert _wait(lambda: log.is_file() and "disk is full" in log.read_text())
        rows, note = ops_tools._log_rows({"unit": name, "minutes": 5})[2:]
        assert [row.split(" ", 2)[2].split()[0] for row in rows] == ["INFO", "ERROR"] and note == ""
        assert len(ops_tools._log_rows({"unit": name, "priority": "err"})[2]) == 1
        assert len(ops_tools._log_rows({"unit": name, "contains": "STARTED"})[2]) == 1

        done = ops_tools.restart({"unit": name, **REASON})
        assert done["restarted"] is True
        second = _wait(lambda: (state := ops_tools._unit_state(name))["active"] == "active" and state["pid"] != first["pid"] and state)
        assert second, "再起動で別のプロセスになる"

        assert ops_tools.unit_stop({"unit": name, "dry_run": True, **REASON})["stopped"] is False and ops_tools._unit_state(name)["pid"] == second["pid"]
        assert ops_tools.unit_stop({"unit": name, "confirmed_by_user": True, **REASON})["state"]["active"] == "inactive"
        assert name not in ops_tools._managed_units() and not _alive(second["pid"])
    finally:
        mac.units.stop(name)
    assert mac.units._print(name) is None                # noqa: SLF001


@mac_only("launchd の常駐を本当に動かす")
def test_a_real_service_that_gave_up_is_a_problem_and_a_crash(mac, tmp_path, monkeypatch):
    """目的: 起動に失敗し続けて諦めた常駐が、道具の一覧と診断の「常駐の異常終了」に出ること。
    評価: 上限 1 回の常駐が落ちる → 一覧に failed、unit_crashes に 1 件、それより後の期間なら 0 件。対象: Units.names・show・crashes。"""
    monkeypatch.setattr(launchd_units, "_LAUNCHCTL", "/bin/launchctl")
    name, log, since = "cdapp-opsgone.service", tmp_path / "app.log", time.time()
    unit = systemd.build_unit_content(name="t", exec_argv=["/bin/sleep", "300"], working_directory=str(tmp_path / "gone"), environment={},
                                      restart_policy="on-failure", stop_timeout_seconds=5, stdout_path=log, stderr_path=log)
    (mac.units.directory / name).write_text(unit.replace("StartLimitBurst=5", "StartLimitBurst=1"), encoding="utf-8")
    try:
        mac.units.command("start", name)
        assert _wait(lambda: ops_tools._unit_state(name)["active"] == "failed", 40), "launchd は起動の間隔を 10 秒以上あける"
        assert name in ops_tools._managed_units()
        crash, = mac.platform.unit_crashes(since)
        assert (crash["unit"], crash["kind"]) == (name, "failed") and "起動し直すのをやめました" in crash["message"]
        assert mac.platform.unit_crashes(time.time() + 1) == []
    finally:
        mac.units.stop(name)
    assert mac.units._print(name) is None                # noqa: SLF001


@mac_only("Mac の一時の処理を本当に動かす")
def test_a_surviving_agent_run_is_found_and_stopped():
    """目的: 本体が起動し直した後も残った OpenCode の実行を、Mac でも見つけて止められること。
    評価: 本物の一時の処理（cdfeature-opencode-*）が running と読め、止めると stopped、プロセスも消える。知らない名前は stopped。
    対象: integrations/opencode/recovery.py の _states・_command と mac_tool の systemctl。根拠: 2026-12-28 の洗い出しで、本物では確かめていなかった。"""
    unit, gone = "cdfeature-opencode-opsdemo.service", "cdfeature-opencode-none.service"
    # 始めた本体が先に終わった形（親のいない処理）にする
    subprocess.run(["/bin/sh", "-c", '"$@" </dev/null >/dev/null 2>&1 &', "sh", MacPlatform().tool("systemd-run"), "--user", "--quiet", "--wait", "--pipe",
                    "--collect", f"--unit={unit}", "/bin/sleep", "300"], check=True)
    state = lambda: asyncio.run(recovery._states([unit, gone]))                 # noqa: E731
    try:
        assert _wait(lambda: state()[unit] == "running"), state()
        pid = int(MacPlatform().unit_state(unit)["MainPID"])
        assert state()[gone] == "stopped" and _alive(pid)
        assert asyncio.run(recovery._command(["stop", "--", unit], timeout=15))[0] == 0
        assert state()[unit] == "stopped" and not _alive(pid)
    finally:
        asyncio.run(recovery._command(["stop", "--", unit], timeout=15))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@mac_only("待受の読み方は OS で違う")
def test_open_ports_are_read_with_their_reach(mac):
    """目的: 開いているポートと、機械の外から届くかを読めること。評価: 自分で開いた 2 つの口が loopback と all で出る。対象: MacPlatform.listening。"""
    with socket.create_server(("127.0.0.1", 0)) as inner, socket.create_server(("0.0.0.0", 0)) as outer:
        found = {row["port"]: row["scope"] for row in ops_tools._listening_ports()}
        assert found[inner.getsockname()[1]] == "loopback" and found[outer.getsockname()[1]] == "all"


# ---------------------------------------------------------------- 読み替え
PRINT = """gui/501/com.controldeck.web = {
\tpath = /x.plist
\tstate = %s

\tstdout path = /logs/web.log
\tstderr path = /logs/web.log
\truns = %s
%s
\tspawn type = interactive (4)
\t\tstate = active
}
"""


@pytest.mark.parametrize(("state", "runs", "rest", "expected"), [
    ("running", 1, "\tpid = 1\n\tlast exit code = (never exited)", ("active", "running", "0", "0")),
    ("running", 4, "\tpid = 1\n\tlast terminating signal = Terminated: 15", ("active", "running", "3", "0")),
    ("running", 4, "\tpid = 1\n\tlast terminating signal = Killed: 9", ("active", "running", "3", "9")),
    ("spawn scheduled", 2, "\tlast exit code = 3", ("activating", "auto-restart", "1", "3")),
    ("not running", 1, "\tlast exit code = 78: EX_CONFIG", ("failed", "failed", "0", "78")),
    ("not running", 1, "\tlast exit code = 0", ("inactive", "dead", "0", "0")),
])
def test_launchd_states_become_the_same_words(state, runs, rest, expected):
    """目的: launchctl print の答えが systemd の語になること。評価: 動作中・起動し直し・異常終了・正常終了・合図での停止。対象: describe・outputs。"""
    out = PRINT % (state, runs, rest)
    values = launchd_units.describe(out)
    assert tuple(values[key] for key in ("ActiveState", "SubState", "NRestarts", "ExecMainStatus")) == expected
    assert [str(path) for path in launchd_units.outputs(out)] == ["/logs/web.log"]


def test_registrations_are_read_from_the_domain(monkeypatch):
    """目的: 登録の一覧から pid・終了コード・名前を読み、読めないときに「異常なし」と言わないこと。
    評価: 動いている・合図で止まった・動いていない行と、ほかの欄を読み飛ばすこと。失敗なら None。対象: launchd_units.registered・failed_services。
    根拠: 2026-12-28 実測。隔離（sandbox）の中の本体から launchctl list が失敗し、常駐の一覧と異常の検査が空のまま「なし」になっていた。"""
    out = ("gui/501 = {\n\tservices = {\n\t\t   47309      - \tcom.controldeck.web\n\t\t       0    -15 \tcom.controldeck.logs\n"
           "\t\t       0     78 \tcom.controldeck.other\n\t\t   18476   (pe) \tcom.apple.x\n\t}\n\tdisabled services = {\n\t\t\"com.controldeck.awake\" => enabled\n\t}\n}")
    monkeypatch.setattr(launchd_units, "launchctl", lambda *args: (0, out))
    assert launchd_units.registered() == [(47309, "-", "com.controldeck.web"), (None, "-15", "com.controldeck.logs"),
                                          (None, "78", "com.controldeck.other"), (18476, "(pe)", "com.apple.x")]
    platform = MacPlatform()
    monkeypatch.setattr(platform, "_units", lambda: SimpleNamespace(directory=SimpleNamespace(glob=lambda pattern: [])), raising=False)
    assert platform.failed_services() == ["com.controldeck.other"]
    monkeypatch.setattr(launchd_units, "launchctl", lambda *args: (1, ""))
    assert launchd_units.registered() is None and platform.failed_services() is None and platform.service_pids() == {}


@mac_only("本物の launchd に聞く")
def test_registrations_can_be_read_even_inside_a_sandbox():
    """目的・根拠: 上の試験と同じ。評価: この試験は隔離の中（one.sh・本番の写し）でも外でも流れ、どちらでも登録が読める。"""
    assert any(pid for pid, _, _ in launchd_units.registered())


def test_the_web_service_is_shown_under_its_registered_name(mac, tmp_path, monkeypatch):
    """目的: 本体は、登録の名前を変えた導入でも同じ unit 名で見え、再起動は 3 秒後に自分から行うこと。
    評価: 常駐でなければ not-found で再起動は 404。常駐なら様子とログが読め、窓口の reload_web に 3 秒が渡る。
    対象: launchd_web.show・logs、ops_tools.restart。根拠: 名前は install.sh の --name で変えられる。"""
    log = tmp_path / "web.log"
    log.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S},123 WARNING app: slow\n")
    asked = []

    def launchctl(*args, **options):
        asked.append(args)
        return 0, (PRINT % ("running", 2, f"\tpid = {os.getpid()}")).replace("/logs/web.log", str(log))

    monkeypatch.setattr(launchd_web, "launchctl", launchctl)
    monkeypatch.setattr(launchd_web, "name", lambda: "")
    web = {"unit": ops_tools.WEB_UNIT, **REASON}
    with pytest.raises(ops_tools.OpsError) as refused:
        ops_tools.restart(web)
    assert refused.value.status == 404 and asked == []
    monkeypatch.setattr(launchd_web, "name", lambda: "second")
    state = ops_tools._unit_state(ops_tools.WEB_UNIT)
    assert (state["active"], state["pid"], state["restarts"]) == ("active", os.getpid(), 1) and asked[0][1].endswith("/com.controldeck.second")
    assert ops_tools._log_rows({"unit": ops_tools.WEB_UNIT})[2] == log.read_text().splitlines()
    delays = []
    monkeypatch.setattr(mac.platform, "reload_web", lambda delay: delays.append(delay) or (True, ""), raising=False)
    monkeypatch.setattr("app.maintenance.self_update._saved_state", lambda: {})
    assert ops_tools.restart(web)["scheduled"] is True and delays == [3]


def test_operations_that_cannot_work_here_say_why(mac, monkeypatch):
    """目的: 隔離した環境や開発ツールの無い Mac で、操作が「失敗しました」だけで終わらず理由を返すこと。評価: 409 と理由。
    対象: ops_tools._loaded_unit・git_state。根拠: git は開発ツールが無いと取得を勧める窓をサーバの画面に出す。"""
    (mac.units.directory / "cdapp-a.service").write_text("[Service]\nExecStart=/bin/true\n")
    monkeypatch.setattr(mac.platform, "service_problem", lambda: "隔離した環境です", raising=False)
    monkeypatch.setattr(mac.platform, "git_problem", lambda: "開発ツールが要ります", raising=False)
    monkeypatch.setattr(mac.units, "_print", lambda name: None)
    for call, arguments, reason in ((ops_tools.unit_start, {"unit": "cdapp-a.service", **REASON}, "隔離"), (ops_tools.git_state, {}, "開発ツール")):
        with pytest.raises(ops_tools.OpsError) as refused:
            call(arguments)
        assert refused.value.status == 409 and reason in refused.value.detail


def test_one_time_jobs_are_shown_with_their_output(mac, monkeypatch):
    """目的: 箱の中継などの 1 回きりの処理（cd-*）も、動いている間と失敗した後に一覧へ出て、出力を読めること。
    評価: 失敗した処理は failed と出力、終わっただけの処理と Mac の再起動の前の処理は出ない、知らない名前は not-found。対象: unit_names・unit_state・unit_log。"""
    monkeypatch.setattr(mac.units, "names", lambda: [])
    monkeypatch.setattr(mac.units, "_print", lambda name: None)
    base = {"kind": "unit", "active": False, "pid": 0, "remain": False}
    mac.store.write("cd-box-gateway", {**base, "result": "exit-code", "status": 1})
    mac.store.write("cd-done", {**base, "result": "success", "status": 0})
    mac.store.path("cd-box-gateway", ".log").write_text("Traceback (most recent call last):\n  boom\n")
    mac.store.write("cd-before-reboot", {**base, "active": True, "supervisor": [0, 0.0], "result": "success", "status": 0})
    os.utime(mac.store.path("cd-before-reboot"), (1, 1))
    listed = ops_tools._managed_units()
    assert "cd-box-gateway.service" in listed and not {"cd-done.service", "cd-before-reboot.service"} & set(listed)
    assert ops_tools._unit_state("cd-box-gateway.service")["active"] == "failed"
    assert ops_tools._unit_state("cd-none.service")["load"] == "not-found"
    rows, note = ops_tools._log_rows({"unit": "cd-box-gateway.service", "priority": "err"})[2:]
    assert rows[-1] == "  boom" and note == macos_logs.UNTIMED


# ---------------------------------------------------------------- ログのファイル
def test_log_files_are_read_by_time_and_weight(tmp_path):
    """目的: 時刻と重さを行の中から読み、期間の外の行を出さず、確かでない行には断り書きが付くこと。
    評価: 期間・重さ・続きの行・2 つのファイルの順・行数の上限・ファイルが無いとき。対象: macos_logs.read。
    根拠: Mac の常駐の出力はファイルで、journal のように時刻と重さが付かない。"""
    now = datetime.now()
    at = lambda minutes: f"{now - timedelta(minutes=minutes):%Y-%m-%d %H:%M:%S}"          # noqa: E731
    one, two = tmp_path / "out.log", tmp_path / "err.log"
    one.write_text(f"{at(90)},000 ERROR old\n{at(20)},000 INFO begin\n{at(9)},000 ERROR broke\n  the reason\n{at(3)},000 WARNING slow\n")
    two.write_text(f"[{at(5)}] INFO between\n")
    rows, note = macos_logs.read([one, two, one], minutes=30, lines=500)
    assert [row.split()[-1] for row in rows] == ["begin", "broke", "reason", "between", "slow"] and note == ""
    assert [row.split()[-1] for row in macos_logs.read([one, two], minutes=30, lines=500, priority="err")[0]] == ["broke", "reason"]
    assert [row.split()[-1] for row in macos_logs.read([one, two], minutes=30, lines=2, priority="warning")[0]] == ["reason", "slow"]
    assert macos_logs.read([one], minutes=1, lines=500) == ([], "")

    two.write_text(f"no time\n{at(50)},000 INFO far\nunsure\n{at(1)},000 INFO near\nafter\n")
    rows, note = macos_logs.read([two], minutes=30, lines=500)
    assert rows == ["unsure", two.read_text().splitlines()[3], "after"] and note == macos_logs.UNTIMED
    os.utime(two, (0, 0))
    assert macos_logs.read([tmp_path / "none"], minutes=30, lines=5)[1].startswith("この常駐の記録のファイルは")


def test_times_with_a_zone_are_understood():
    """目的: 時刻の書き方が違う道具のログも期間で絞れること。評価: Z・+09:00・ミリ秒・括弧つきが同じ時刻、時刻でない行は None。対象: macos_logs._at。"""
    moment = datetime(2026, 12, 28, 1, 2, 3, tzinfo=timezone.utc).timestamp()
    for text in ("2026-12-28T01:02:03Z x", "2026-12-28T10:02:03.123+09:00 x", "2026-12-28 10:02:03 +0900 x", "[2026-12-27T20:02:03-0500] x"):
        assert macos_logs._at(text) == moment, text
    assert macos_logs._at("2026-13-41 01:02:03 x") is None and macos_logs._at("INFO: 127.0.0.1") is None


def test_every_line_of_the_web_log_has_a_time_where_there_is_no_journal(monkeypatch):
    """目的: 本体のログのアクセスの行にも時刻が付くこと（Linux は journal が付けるので変えない）。
    評価: uvicorn の設定で実際に 1 行書いた形。対象: server.log_config。"""
    from uvicorn.config import LOGGING_CONFIG

    from app import server

    monkeypatch.setattr(server, "platform_host", SimpleNamespace(has_systemd=True))
    assert server.log_config()["formatters"] == LOGGING_CONFIG["formatters"]          # 鍵を消す filter は両方の OS に付く（test_log_keys）
    monkeypatch.setattr(server, "platform_host", SimpleNamespace(has_systemd=False))
    formatter = logging.config.DictConfigurator(server.log_config()).configure_formatter(server.log_config()["formatters"]["access"])
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:1", "GET", "/x", "1.1", 200), None)
    line = formatter.format(record)
    assert abs(macos_logs._at(line) - time.time()) < 5 and '"GET /x HTTP/1.1" 200' in line and macos_logs._LEVEL.search(line[:100]).lastindex == 2


# ---------------------------------------------------------------- 診断
def _jetsam(folder, name: str, at: datetime, *processes) -> None:
    rows = [{"pid": 1, "name": "idle", "rpages": 1}, *({"pid": 7, "name": process, "rpages": 131072, "reason": reason} for process, reason in processes)]
    (folder / name).write_text(json.dumps({"timestamp": f"{at:%Y-%m-%d %H:%M:%S}.00 +0900", "bug_type": "298"}) + "\n"
                               + json.dumps({"memoryStatus": {"pageSize": 16384}, "processes": rows}))


def test_processes_stopped_for_memory_are_read_from_the_system_reports(tmp_path, monkeypatch):
    """目的: Mac で、メモリ不足で止められたプロセスが診断に出ること。読めないときに「なし」と言わないこと。
    評価: 機械全体のメモリ不足だけを数え、自分の上限（per-process-limit）・期間の外・壊れた記録は数えない。置き場を読めなければ None と画面の印。
    対象: MacPlatform.memory_kills・journal.oom_kills・summary・report。根拠: Mac でも journalctl -k を起動しようとし、黙って「なし」になっていた。"""
    now = datetime.now(timezone(timedelta(hours=9)))
    _jetsam(tmp_path, "JetsamEvent-1.ips", now, ("llama-server", "vm-pageshortage"), ("game", "per-process-limit"))
    _jetsam(tmp_path, "JetsamEvent-2.ips", now - timedelta(days=9), ("old", "vm-pageshortage"))
    (tmp_path / "JetsamEvent-3.ips").write_text("{broken")
    monkeypatch.setattr(macos, "JETSAM", tmp_path)
    monkeypatch.setattr(journal, "host", MacPlatform())
    monkeypatch.setattr(journal, "_journal", lambda *args, **kwargs: pytest.fail("journalctl を呼んだ"))
    kill, = journal.oom_kills(time.time() - 3600)
    assert (kill["process"], kill["pid"], kill["anon_rss_gb"], kill["unit"]) == ("llama-server", 7, 2.0, "") and abs(kill["ts"] - time.time()) < 5

    monkeypatch.setattr(macos, "JETSAM", tmp_path / "none")
    monkeypatch.setattr(journal, "unit_events", lambda since: {"restarts": [], "failures": []})
    for found in (journal.summary(1), journal._parallel_summary(1)):          # noqa: SLF001
        assert found["oom_kills"] == [] and found["oom_readable"] is False


@pytest.mark.parametrize(("extra", "text"), [({"oom_readable": False}, "- この機械では記録を読めません"), ({}, "- なし")])
def test_the_report_says_when_memory_records_cannot_be_read(admin_client, monkeypatch, extra, text):
    """目的・根拠: 上の試験と同じ。評価: 読めないときだけ「記録を読めません」、読めて 0 件なら「なし」。対象: 診断レポートの OOM の節。"""
    monkeypatch.setattr(journal, "cached_summary", lambda hours: {"hours": hours, "restarts": [], "unit_failures": [], "oom_kills": [], **extra})
    assert f"## OOM で強制終了されたプロセス\n\n{text}\n" in admin_client.get("/api/v1/diagnostics/report?format=md").text
