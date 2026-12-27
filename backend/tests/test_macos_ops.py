"""Mac の「管理と情報」（System・Files・Apps・電源・診断）の、OS で違うところ。

目的: Mac で、画面の数値が本当の値になり、押せるボタンが動き、秘密の場所が別の書き方でも読めないこと。Linux の命令が変わらないこと。
根拠: 2026-12-22 利用者「一通り Mac で機能検証を行い、Linux で動くようにしたまま Mac でも動くようにして」。実機で、CPU がほぼ 0%・ディスクが 4%・
圧縮と展開が 403・~/.SSH/id が読める・許可コマンドと再読み込みと電源の予約が必ず失敗する、を確かめた。
対象: feature:system, file:backend/app/platforms, file:backend/app/files, file:backend/app/power
評価: OS の答えを偽物に替えて判断を確かめる。書き込みの禁止・排他の改名・launchd の予約は、macOS でだけ本物を一時フォルダで動かす。
この Mac の電源・画面は動かさない（conftest が命令を断る）。
"""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.platforms import macos
from app.platforms.launchd_units import Units
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform

mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS だけの仕組み")
MAC = MacPlatform()


# ---- 数値 ----
def test_disk_health_comes_from_the_physical_disk(monkeypatch):
    info = {"SMARTStatus": "Verified", "ParentWholeDisk": "disk3", "APFSPhysicalStores": [{"APFSPhysicalStore": "disk0s2"}]}
    monkeypatch.setattr(macos, "_run", lambda *argv, timeout=5: (0, plistlib.dumps(info).decode()))
    assert MAC.disk_health("/dev/disk3s1s1") == ("disk0", "passed")
    info.update(SMARTStatus="Failing", APFSPhysicalStores=[])
    assert MAC.disk_health("/dev/disk3s1s1") == ("disk3", "failed")
    monkeypatch.setattr(macos, "_run", lambda *argv, timeout=5: (1, "Could not find disk"))
    assert MAC.disk_health("/dev/nope") is None


def test_only_useful_disks_and_networks_are_listed():
    assert MAC.disk_shown("/") and MAC.disk_shown("/Volumes/Models") and not MAC.disk_shown("/System/Volumes/VM") and not MAC.disk_shown("/Volumes/Recovery")
    assert MAC.network_shown("en0", ["192.0.2.1"]) and not MAC.network_shown("utun3", []) and not MAC.network_shown("lo0", ["127.0.0.1"])
    linux = LinuxPlatform()
    assert linux.disk_shown("/boot/efi") and linux.network_shown("docker0", []) and not linux.network_shown("lo", ["127.0.0.1"])


def test_disk_usage_counts_the_whole_container(monkeypatch):
    monkeypatch.setattr(macos.shutil, "disk_usage", lambda path: SimpleNamespace(total=1000, used=40, free=300))
    assert MAC.disk_usage("/") == (1000, 700, 70.0)


def test_cpu_is_always_sampled_on_the_same_thread(monkeypatch):
    """psutil は thread ごとに前回の値を持つ。別の thread で取ると、差が無く 0.0 になる。"""
    import asyncio
    import threading

    from app.monitoring import collector as module

    collector, seen = module.MetricsCollector(), []

    def once():
        seen.append(threading.get_ident())
        if len(seen) == 4:
            raise asyncio.CancelledError
        return {"timestamp": "", "cpu": {"percent": 1.0}}

    monkeypatch.setattr(collector, "_collect_once", once)
    monkeypatch.setattr(module, "detect_provider", lambda: None)
    monkeypatch.setattr(module.psutil, "cpu_percent", lambda *args, **kwargs: seen.append(threading.get_ident()))
    collector.interval = 0

    async def drive():
        task = asyncio.create_task(collector.run())
        await asyncio.wait({task}, timeout=5)
        task.cancel()

    asyncio.run(drive())
    assert len(seen) >= 4 and len(set(seen)) == 1 and seen[0] != threading.get_ident()


def test_closing_waits_for_the_running_sample(monkeypatch):
    """目的: 本体を閉じた後に、計測が動き続けないこと。
    根拠: 専用の thread に分けた後、閉じても待たず、Linux の全試験で閉じた記録先へ書こうとする記録が 60 ファイル余りに出た。
    対象: file:backend/app/monitoring/collector.py
    評価: 収集の途中で止めても、止め終わった時点で収集が終わっている。"""
    import asyncio
    import threading
    import time

    from app.monitoring import collector as module

    collector, started, finished = module.MetricsCollector(), threading.Event(), threading.Event()

    def once():
        started.set()
        time.sleep(0.3)
        finished.set()
        return {}

    monkeypatch.setattr(collector, "_collect_once", once)
    monkeypatch.setattr(module, "detect_provider", lambda: None)

    async def drive():
        task = asyncio.create_task(collector.run())
        await asyncio.to_thread(started.wait, 5)
        task.cancel()
        await asyncio.wait({task})
        assert finished.is_set() and task.cancelled()

    asyncio.run(drive())


# ---- Files ----
@pytest.mark.parametrize("name", [".SSH/id", ".ssh/id", "Library/Keychains/login.keychain-db", "library/cookies/x", "Library/Application Support/Google/Chrome/Default/Cookies",
                                  ".zsh_history", ".zsh_sessions/a.history", "Library/Accounts/Accounts4.sqlite"])
def test_secret_places_are_refused_in_any_spelling(tmp_path, monkeypatch, name):
    from app.files import service as files

    home = tmp_path / "home"
    target = home / name
    target.parent.mkdir(parents=True)
    target.write_text("secret")
    monkeypatch.setattr(files, "host", MAC)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(files, "allowed_roots", lambda: [home])
    with pytest.raises(files.FileAccessError):
        files.resolve(str(target))
    (home / "Documents").mkdir()
    assert files.resolve(str(home / "Documents")) == (home / "Documents").resolve()


def test_startup_places_are_read_only(tmp_path, monkeypatch):
    from app.files import service as files

    home = tmp_path / "home"
    (home / "Library" / "LaunchAgents").mkdir(parents=True)
    monkeypatch.setattr(files, "host", MAC)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(files, "allowed_roots", lambda: [home])
    (home / "Library" / "LaunchAgents" / "a.plist").write_text("x")
    if not (home / "library").exists():       # 大文字小文字を区別するディスク（Linux の CI）
        (home / "library" / "launchagents").mkdir(parents=True)
        (home / "library" / "launchagents" / "a.plist").write_text("x")
    target = str(home / "library" / "launchagents" / "a.plist")
    files.resolve(target)
    with pytest.raises(files.FileAccessError):
        files.resolve(target, write=True)


@pytest.mark.skipif(not sys.platform.startswith(("linux", "darwin")), reason="排他の改名がある OS")
def test_rename_never_overwrites(tmp_path):
    from app.platforms import host

    source, target = tmp_path / "a", tmp_path / "b"
    source.write_text("new")
    target.write_text("old")
    with pytest.raises(FileExistsError):
        host.rename_noreplace(str(source), str(target))
    assert target.read_text() == "old"
    target.unlink()
    host.rename_noreplace(str(source), str(target))
    assert target.read_text() == "new" and not source.exists()


@mac_only
def test_changing_only_the_case_of_a_name(tmp_path, monkeypatch):
    from app.files import service as files

    monkeypatch.setattr(files, "allowed_roots", lambda: [tmp_path.resolve()])
    (tmp_path / "readme.md").write_text("x")
    (tmp_path / "other.md").write_text("y")
    files.rename(str(tmp_path / "readme.md"), "README.md")
    assert "README.md" in os.listdir(tmp_path)
    with pytest.raises(FileExistsError):
        files.rename(str(tmp_path / "README.md"), "OTHER.md")


@mac_only
def test_a_hard_link_is_another_file_when_renaming(tmp_path, monkeypatch):
    """同じ中身を指す別の名前へ変えると、OS は何もせず成功と答える（変わっていないのに、変えたと出る）。"""
    from app.files import service as files

    monkeypatch.setattr(files, "allowed_roots", lambda: [tmp_path.resolve()])
    (tmp_path / "a.md").write_text("x")
    os.link(tmp_path / "a.md", tmp_path / "b.md")
    with pytest.raises(FileExistsError):
        files.rename(str(tmp_path / "a.md"), "b.md")


@mac_only
@pytest.mark.parametrize("action", ["move", "copy", "archive"])
def test_a_folder_is_not_put_inside_itself_by_another_spelling(tmp_path, monkeypatch, action):
    """「…/Foo」を「…/foo」へ移すと、自分の中へ写してから元を消すので、中身が全部消えていた。"""
    from app.files import archives
    from app.files import service as files

    monkeypatch.setattr(files, "allowed_roots", lambda: [tmp_path.resolve()])
    (tmp_path / "Foo").mkdir()
    (tmp_path / "Foo" / "note.txt").write_text("大事")
    source, target = str(tmp_path / "Foo"), str(tmp_path / "foo")
    with pytest.raises(files.FileAccessError):
        archives.create(source, target + "/a.zip") if action == "archive" else getattr(files, action)(source, target)
    assert os.listdir(tmp_path / "Foo") == ["note.txt"] and (tmp_path / "Foo" / "note.txt").read_text() == "大事"


def test_linux_still_tells_the_two_spellings_apart(monkeypatch):
    from app.files import service as files

    monkeypatch.setattr(files, "host", LinuxPlatform())
    assert files._same_or_within(Path("/a/Foo/x"), Path("/a/Foo")) and not files._same_or_within(Path("/a/foo/x"), Path("/a/Foo"))


@pytest.mark.parametrize("path", ["/System/Volumes/Data/Users/a/.ssh/id", "/system/volumes/data/Users/a", "/.vol/1/2", "/.nofollow/Users/a/.ssh/id", "/.resolve/0/Users/a"])
def test_other_entrances_to_the_same_files_are_refused_everywhere(monkeypatch, path):
    """realpath でも元の書き方に戻らない入口。通すと、~/.ssh などを断る決まりをすり抜ける。"""
    from app.commander import team_attachments, teams, workdir
    from app.files import service as files
    from app.models_mgmt import model_paths

    monkeypatch.setattr(files, "host", MAC)
    with pytest.raises(files.FileAccessError):
        files._check_denied([Path(path)], write=False)
    assert workdir._blocked(Path(path)) and model_paths._blocked(Path(path))
    with pytest.raises(teams.TeamError, match="資料に使えない場所"):
        team_attachments.classify([path])


def test_commander_refuses_secrets_in_any_spelling(tmp_path, monkeypatch):
    """Files だけでなく、作業フォルダ・資料・モデルの選択でも、別の書き方で秘密の場所と data に入れないこと。"""
    from app.commander import team_attachments, teams, workdir
    from app.config import data_dir
    from app.files import service as files
    from app.models_mgmt import model_paths

    home = (tmp_path / "home").resolve()
    monkeypatch.setattr(files, "host", MAC)
    monkeypatch.setattr(Path, "home", lambda: home)
    data = data_dir().resolve()
    for path in (home / ".SSH" / "id", home / "library" / "keychains" / "x", data.with_name(data.name.upper()) / "secret.key"):
        assert workdir._blocked(path) and model_paths._blocked(path)
        with pytest.raises(teams.TeamError, match="資料に使えない場所|data の中で"):
            team_attachments.classify([str(path)])
    assert not workdir._blocked(home / "Documents") and not model_paths._blocked(home / "Documents")


# ---- Apps の状態の確認 ----
@mac_only
def test_health_command_cannot_write_and_is_stopped_in_time(tmp_path):
    target = tmp_path / "written"
    assert MAC.run_confined(["/usr/bin/true"], 5) == 0 and MAC.run_confined(["/usr/bin/false"], 5) == 1
    assert MAC.run_confined(["/usr/bin/touch", str(target)], 5) != 0 and not target.exists()
    assert MAC.run_confined(["/usr/bin/sudo", "-n", "/usr/bin/true"], 5) != 0
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        MAC.run_confined(["/bin/sleep", "30"], 0.3)
    assert time.monotonic() - started < 5
    assert MAC.run_confined([sys.executable, "-c", "x = bytearray(400 * 2**20); import time; time.sleep(20)"], 15) == 137


@mac_only
@pytest.mark.parametrize("ending", ["exit", "timeout"])
def test_health_command_leaves_no_detached_child(ending):
    """start_new_session の子は、命令と別の組になるので、組をまとめて止めても残っていた。"""
    from app.platforms.base import processes

    mark = f"{40000 + os.getpid() % 10000}.5"         # 自分が起こした子だけを見分ける秒数
    code = (f"import subprocess, time; subprocess.Popen(['/bin/sleep', '{mark}'], start_new_session=True);"
            f"time.sleep({2 if ending == 'exit' else 60})")

    def left() -> list:
        return [p for p in processes("cmdline") if p.info["cmdline"] == ["/bin/sleep", mark]]

    try:
        if ending == "exit":
            assert MAC.run_confined([sys.executable, "-c", code], 60) == 0
        else:
            with pytest.raises(subprocess.TimeoutExpired):
                MAC.run_confined([sys.executable, "-c", code], 4)
        until = time.monotonic() + 5
        while left() and time.monotonic() < until:
            time.sleep(0.1)
        assert not left()
    finally:
        for process in left():
            process.kill()


@mac_only
def test_many_short_commands_are_not_counted_as_too_many():
    """終わった子を数え続けると、短い命令を順に呼ぶだけの確認が、使いすぎとして止まる。"""
    assert MAC.run_confined(["/bin/sh", "-c", "i=0; while [ $i -lt 90 ]; do /bin/sleep 0.12; i=$((i + 1)); done"], 90) == 0


def test_platforms_load_where_memory_limits_do_not_exist():
    """Windows には resource が無い。子の中（fork の後）で初めて読み込むのも避ける。"""
    code = "import sys; sys.modules['resource'] = None; from app.platforms import base; assert base.resource is None"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60, cwd=Path(__file__).parents[1])


# ---- 電源 ----
def test_power_uses_the_ordinary_menu_actions(monkeypatch):
    calls = []
    monkeypatch.setattr(macos, "_run", lambda *argv, timeout=5: calls.append(argv) or (0, ""))
    assert MAC.power("reboot") == (True, "") and MAC.power("shutdown") == (True, "")
    assert [argv[0] for argv in calls] == ["/usr/bin/osascript"] * 2
    assert calls[0][2].endswith("to restart") and calls[1][2].endswith("to shut down")
    ok, reason = MAC.power("reboot", immediate=True)
    assert not ok and "できません" in reason and len(calls) == 2
    monkeypatch.setattr(macos, "_run", lambda *argv, timeout=5: (1, "execution error: Not authorized to send Apple events (-1743)"))
    assert "オートメーション" in MAC.power("reboot")[1]


def test_reload_is_refused_when_nothing_would_restart_us(monkeypatch):
    monkeypatch.setattr(MacPlatform, "_agents", staticmethod(lambda: [(1, "0", "com.controldeck.web")]))
    ok, reason = MAC.reload_web()
    assert not ok and "自動起動" in reason

    timers = []
    monkeypatch.setattr(MacPlatform, "_agents", staticmethod(lambda: [(os.getpid(), "0", "com.controldeck.web")]))
    monkeypatch.setattr(macos.threading, "Timer", lambda delay, call: timers.append(delay) or SimpleNamespace(start=lambda: None))
    assert MAC.reload_web() == (True, "") and timers == [1.0]


def test_schedule_is_rounded_up_and_not_run_when_late(tmp_path, monkeypatch):
    from app.power import scheduler, worker

    calls = []
    fake = SimpleNamespace(has_systemd=False, timer=lambda *args: calls.append(args) or (True, ""), timer_cancel=lambda name: calls.append(name))
    monkeypatch.setattr(scheduler, "host", fake)
    monkeypatch.setattr(scheduler, "state_path", lambda: tmp_path / "state.json")
    state = scheduler.install("reboot", datetime(2026, 7, 16, 3, 30, 20, tzinfo=timezone.utc), "admin")
    assert state["at"] == "2026-07-16T03:31:00+00:00"       # 早めない
    name, argv, cwd, at = calls[-1]
    assert argv == [sys.executable, "-m", "app.power.worker"] and at.minute == 31 and Path(cwd).name == "backend"

    monkeypatch.setattr(worker, "_execute", lambda action: pytest.fail("過ぎた予約を実行した"))
    assert worker.main() == 0
    assert scheduler.read_state()["status"] == "failed" and calls[-1] == scheduler.NAME
    assert not scheduler.expired({"at": datetime.now(timezone.utc).isoformat()})

    fake.timer = lambda *args: (False, "予約できません")
    with pytest.raises(RuntimeError):
        scheduler.install("reboot", datetime.now(timezone.utc) + timedelta(hours=1), "admin")
    assert scheduler.read_state() is None


@mac_only
def test_timer_fires_once_at_the_chosen_minute_and_can_be_cancelled(tmp_path, monkeypatch):
    """本物の launchd に、ファイルを作るだけの予約を置く。先の予約は消せば残らない。"""
    monkeypatch.setattr("app.platforms.launchd_units._LAUNCHCTL", "/bin/launchctl")
    units = Units(tmp_path / "units", tmp_path / "agents")
    label = f"{units.domain}/{units.label('t')}"
    try:
        assert units.timer("t", ["/usr/bin/touch", str(tmp_path / "later")], str(tmp_path), datetime.now(timezone.utc) + timedelta(hours=2)) == (True, "")
        assert subprocess.run(["/bin/launchctl", "print", label], capture_output=True, check=False).returncode == 0
        plist = plistlib.loads(next((tmp_path / "agents").glob("*.plist")).read_bytes())
        assert "RunAtLoad" not in plist and "KeepAlive" not in plist and set(plist["StartCalendarInterval"]) == {"Month", "Day", "Hour", "Minute"}
    finally:
        units.timer_cancel("t")
    assert subprocess.run(["/bin/launchctl", "print", label], capture_output=True, check=False).returncode != 0
    assert not list((tmp_path / "agents").glob("*.plist")) and not (tmp_path / "later").exists()


# ---- 画面・サーバーモード・リモートデスクトップ ----
def test_screen_can_be_switched_without_a_desktop_manager(monkeypatch):
    from app.display_power import service as display

    state = {"on": True}
    fake = SimpleNamespace(has_systemd=False, memory=lambda: None, screen_on=lambda: state["on"], set_screen=lambda on: (state.update(on=on) or True, ""))
    monkeypatch.setattr(display, "host", fake)
    monkeypatch.setattr(display, "manager_unit", lambda: None)
    monkeypatch.setattr(display, "isolated", lambda: False)
    assert display.status()["screen_only"] and display.status()["can_turn_off"]
    off = display.set_display(False)
    assert off["state"] == "ok" and off["status"]["can_turn_on"] and not off["status"]["on"]
    fake.set_screen = lambda on: (False, "x")
    assert display.set_display(True)["state"] == "error"


def test_server_mode_is_not_offered(monkeypatch):
    from app.server_mode import service

    monkeypatch.setattr(service, "host", SimpleNamespace(has_systemd=False))
    monkeypatch.setattr(service.display, "manager_unit", lambda: None)
    status = service.status()
    assert not status["supported"] and not status["can_enable"] and status["units"] == []


def test_remote_desktop_switch_only_saves(monkeypatch):
    from app.remote_desktop import toggle

    monkeypatch.setattr(toggle, "host", SimpleNamespace(has_systemd=False))
    monkeypatch.setattr(toggle, "_run_service", lambda *args: pytest.fail("無い常駐を操作した"))
    try:
        assert toggle.set_enabled(False)["apply"]["state"] == "ok" and not toggle.is_enabled()
    finally:
        toggle._write({})


# ---- 診断 ----
def test_processes_are_grouped_by_the_agent_that_started_them(monkeypatch):
    import psutil

    monkeypatch.setattr(MacPlatform, "_agents", staticmethod(lambda: [
        (100, "0", "com.controldeck.web"), (200, "0", "com.controldeck.unit.0a1b2c3d.cdapp-7"), (None, "1", "com.controldeck.logs")]))
    monkeypatch.setattr(psutil, "_ppid_map", lambda: {1: 0, 100: 1, 101: 100, 102: 101, 200: 1, 300: 1})
    assert MAC.service_pids() == {100: "control-deck-web.service", 101: "control-deck-web.service", 102: "control-deck-web.service", 200: "cdapp-7.service"}


@mac_only
def test_load_history_reads_processes_without_proc():
    from app.diagnostics.procstats import ProcessSampler

    sampler = ProcessSampler()
    assert sampler.sample(1.0) is None
    groups = sampler.sample(11.0)["groups"]
    assert sum(row["rss"] for row in groups.values()) > 10 * 2**20


def test_restart_history_without_a_journal(monkeypatch):
    from app.diagnostics import journal

    monkeypatch.setattr(journal, "host", MAC)
    monkeypatch.setattr(journal, "_journal", lambda *args, **kwargs: pytest.fail("journalctl を呼んだ"))
    monkeypatch.setattr(journal.store, "read", lambda **kwargs: [{"ts": 20.0}, {"ts": 10.0}])
    assert [(row["ts"], row["cause"]) for row in journal.unit_events(0)["restarts"]] == [(10.0, journal.NO_CAUSE), (20.0, journal.NO_CAUSE)]


# ---- ブラウザ ----
def test_browser_is_found_outside_the_path(tmp_path, monkeypatch):
    from app.web_collector import browser

    chrome = tmp_path / "Google Chrome"
    chrome.write_text("#!/bin/sh\n")
    chrome.chmod(0o755)
    monkeypatch.setattr(browser.shutil, "which", lambda name: None)
    monkeypatch.setattr(browser, "host", SimpleNamespace(browsers=(str(tmp_path / "none"), str(chrome))))
    assert browser.system_chrome() == str(chrome)
    monkeypatch.setattr(browser, "host", LinuxPlatform())
    assert browser.system_chrome() == ""


def test_processes_are_found_by_their_arguments():
    from app.platforms import host

    mark = f"cd-find-{os.getpid()}"
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", mark])
    try:
        until = time.monotonic() + 5
        while child.pid not in host.pids_with_argument(mark) and time.monotonic() < until:
            time.sleep(0.1)
        assert child.pid in host.pids_with_argument(mark) and host.rss(child.pid) > 0
    finally:
        child.kill()
        child.wait()


# ---- 外の文章を読む子プロセスのメモリの上限 ----
def test_extract_worker_starts_and_is_stopped_when_it_uses_too_much(tmp_path, monkeypatch):
    """macOS は RLIMIT_AS を下げられず、子が 1 つも起動しなかった。上限を付けられない OS では親が見張る。"""
    import asyncio

    from app.web_collector import extract

    worker = tmp_path / "worker.py"
    worker.write_text("import json, sys, time\n"
                      "for line in sys.stdin:\n"
                      "    d = json.loads(line)\n"
                      "    if d.get('big'):\n"
                      "        x = bytearray(600 * 2**20); time.sleep(20)\n"
                      "    print(json.dumps({'id': d['id']}), flush=True)\n")
    monkeypatch.setattr(extract, "WORKER", worker)
    monkeypatch.setattr(extract, "MEMORY_BYTES", 400 * 2**20)

    async def drive():
        w = extract._Worker()
        try:
            assert (await w.run(Path(sys.executable), {}))["id"] == 1
            with pytest.raises(RuntimeError):
                await w.run(Path(sys.executable), {"big": True})
        finally:
            await w.stop()

    started = time.monotonic()
    asyncio.run(drive())
    assert time.monotonic() - started < 15


@mac_only
@pytest.mark.parametrize("command", [["reset-totp", "--all"], ["knowledge", "search", "確認"]])
def test_deck_commands_use_the_installed_python(tmp_path, command):
    """目的: `./deck.sh admin`・`passwd`・`knowledge` などが、macOS 付属の古い Python を見て止まらず、入れてある Python と設定で動くこと。
    評価: 使い捨ての導入先（CONTROL_DECK_ROOT）で本物の deck.sh を動かし、そこの DB にだけ触って終わる。
    根拠: 2026-12-28 の見直しで、Mac では管理者の作成とパスワードの変更ができなかった。対象: file:deck.sh"""
    repo = Path(__file__).resolve().parents[2]
    (tmp_path / "config").mkdir()
    (tmp_path / "config/config.yaml").write_text(f"data_dir: {tmp_path / 'data'}\n", encoding="utf-8")
    (tmp_path / "config/config.yaml").chmod(0o600)
    (tmp_path / "venv/bin").mkdir(parents=True)
    (tmp_path / "venv/bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    (tmp_path / "venv/bin/python").chmod(0o755)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "LANG": "ja_JP.UTF-8", "TMPDIR": str(tmp_path), "CONTROL_DECK_ROOT": str(tmp_path)}
    done = subprocess.run([str(repo / "deck.sh"), *command], env=env, capture_output=True, text=True, timeout=90, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    assert any((tmp_path / "data").iterdir())
