"""Mac（launchd）での本体の更新・前の版へ戻す。

目的: 画面の「本体を更新」が Mac でも最後まで進み、どこで失敗しても元の版の本体が動いている状態で終わること。別の名前の本体には触れないこと。
根拠: 2026-12-22、Mac では更新の確認だけができて適用が始まらなかった（systemctl・systemd-run・.venv を直に呼んでいた）。
対象: feature:self-update, file:backend/app/platforms/launchd_web.py, file:deploy/macos/install.sh, file:deploy/macos/run-web.sh, file:scripts/backup.sh
評価: launchctl は偽物（登録と pid を覚えるだけ）で、残った登録・pid・git の位置・状態の記録を見る。本物の launchd での通しは実機で別に確かめる。
"""
from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

from types import SimpleNamespace

import pytest

from app.maintenance import self_update
from app.platforms import launchd_web, macos
from tests.conftest import only_in

REPO = Path(__file__).resolve().parents[2]
OLD, NEW = "a" * 40, "b" * 40
WEB, JOB = "com.controldeck.home", "com.controldeck.home-update"
mac_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS の道具（plutil・sysctl・launchctl）を使う")


class Launchd:
    """launchctl の偽物。本体は合図で止まり、少し間があいてから新しい pid で上がる。"""

    def __init__(self):
        self.jobs: dict[str, int | None] = {WEB: os.getpid(), "com.controldeck.web": 7}
        self.calls: list[tuple[str, str]] = []
        self.plist: dict = {}
        self.next_pid, self.gap, self.stubborn, self.broken = 1000, 0, False, False

    def __call__(self, verb, *args, timeout=10):
        label = args[-1].rpartition("/")[2]
        if verb == "print":
            if label not in self.jobs:
                return 113, "Could not find service"
            if self.jobs[label] is None and self.gap:
                self.gap -= 1
                if not self.gap and not self.broken:
                    self._spawn(label)
                return 0, "\tstate = spawn scheduled"
            pid = self.jobs[label]
            return 0, f"\tstate = running\n\tpid = {pid}\n" if pid else "\tstate = not running\n"
        self.calls.append((verb, label))
        if verb == "kill" and (args[0] == "SIGKILL" or not self.stubborn):
            self.jobs[label], self.gap = None, 3
        elif verb == "bootout":
            del self.jobs[label]
        elif verb == "bootstrap":
            self.plist = plistlib.loads(Path(args[1]).read_bytes())
            self.jobs[self.plist["Label"]] = 4242
        return 0, ""

    def _spawn(self, label):
        self.next_pid += 1
        self.jobs[label] = self.next_pid


@pytest.fixture
def launchd(monkeypatch, tmp_path):
    fake, clock = Launchd(), [0.0]
    monkeypatch.setattr(launchd_web, "launchctl", fake)
    monkeypatch.setattr(launchd_web, "time", SimpleNamespace(**{**vars(launchd_web.time), "monotonic": lambda: clock[0]}))
    only_in(monkeypatch, launchd_web, "time", sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    monkeypatch.setattr(macos, "_isolated", lambda: False)
    monkeypatch.delenv("CONTROL_DECK_ISOLATED", raising=False)
    monkeypatch.setenv("CONTROL_DECK_SERVICE", WEB)
    monkeypatch.setenv("CONTROL_DECK_ROOT", str(tmp_path / "root"))
    monkeypatch.setenv("SECRET_TOKEN", "x")
    monkeypatch.setattr(self_update, "host", macos.MacPlatform())
    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "updates" / "control-deck.json")
    monkeypatch.setattr(self_update, "_history_path", lambda: tmp_path / "updates" / "history.json")
    return fake


# ---------------------------------------------------------------- 再起動
def test_restart_waits_for_the_next_process_and_touches_only_its_own_service(launchd):
    assert launchd_web.restart() == ""
    assert launchd.jobs[WEB] not in (None, os.getpid()) and launchd.jobs["com.controldeck.web"] == 7
    assert {label for _, label in launchd.calls} == {WEB} and ("kill", WEB) in launchd.calls


def test_a_process_that_ignores_the_signal_is_forced_to_stop(launchd):
    launchd.stubborn = True
    assert launchd_web.restart() == "" and launchd.calls.count(("kill", WEB)) == 2


def test_restart_reports_why_it_failed(launchd, monkeypatch):
    launchd.broken = True
    assert "起動しません" in launchd_web.restart()
    monkeypatch.setenv("CONTROL_DECK_SERVICE", "")
    launchd.calls.clear()
    assert "登録されていません" in launchd_web.restart() and launchd.calls == []       # 名前が分からなければ何も止めない


# ---------------------------------------------------------------- 更新の仕事
@pytest.mark.parametrize("finished_job_is_still_registered", [False, True])
def test_the_update_runs_as_a_separate_one_shot_job(launchd, monkeypatch, tmp_path, finished_job_is_still_registered):
    if finished_job_is_still_registered:
        launchd.jobs[JOB] = None
    monkeypatch.setattr(self_update, "status", lambda: {"error": "", "can_update": True, "remote_sha": NEW, "update_available": True})
    assert self_update.start(NEW)["scheduled"]
    root, plist = tmp_path / "root", launchd.plist
    assert launchd.jobs[JOB] == 4242 and launchd.jobs[WEB] == os.getpid()
    assert plist["Label"] == JOB and plist["RunAtLoad"] is True and "KeepAlive" not in plist and "StartInterval" not in plist
    assert plist["ProgramArguments"] == [str(root / "venv/bin/python"), "-m", "app.maintenance.self_update", "--apply", NEW]
    assert plist["EnvironmentVariables"]["CONTROL_DECK_SERVICE"] == WEB and "SECRET_TOKEN" not in plist["EnvironmentVariables"]
    assert plist["StandardOutPath"] == str(root / "logs/home-update.log")
    assert (root / "logs/home-update.log").stat().st_mode & 0o777 == 0o600


def test_a_running_update_is_not_replaced(launchd, monkeypatch):
    launchd.jobs[JOB] = 99
    monkeypatch.setattr(self_update, "status", lambda: {"error": "", "can_update": True, "remote_sha": NEW, "update_available": True})
    with pytest.raises(self_update.SelfUpdateError, match="まだ動いています"):
        self_update.start(NEW)
    assert launchd.jobs[JOB] == 99 and self_update.history()[0]["phase"] == "failed"


def test_a_full_disk_is_reported_instead_of_staying_scheduled(launchd, monkeypatch, tmp_path):
    """仕事のファイルを書けないとき、「開始待ち」のまま固まらず、理由を出して失敗で終わること。"""
    (tmp_path / "root").write_text("フォルダを作れない")
    monkeypatch.setattr(self_update, "status", lambda: {"error": "", "can_update": True, "remote_sha": NEW, "update_available": True})
    with pytest.raises(self_update.SelfUpdateError, match="書けません"):
        self_update.start(NEW)
    assert self_update._read_state()["phase"] == "failed" and JOB not in launchd.jobs


# ---------------------------------------------------------------- 途中で消えた仕事
@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize("state", [{"phase": "running", "step": "build"}, {"phase": "scheduled", "started_at": 1}])
def test_an_update_that_vanished_becomes_a_failure_once(launchd, registered, state):
    """ログアウト・再起動・kill で仕事が消えたら、どこから読んでも失敗になり、履歴に 1 件だけ残り、次の操作を断らないこと。

    根拠: 2026-12-23 の評価。「更新中」のまま残り、自動更新・画面・前の版へ戻す が、ずっと断られた。"""
    if registered:
        launchd.jobs[JOB] = None
    self_update._write_state({**state, "automatic": True, "target_sha": NEW, "release_tag": "ControlDeck_v9.0"})
    for _ in range(2):
        found = self_update._saved_state()
        assert found["phase"] == "failed" and "install.sh" in found["error"] and "step" not in found
    assert [(item["phase"], item["automatic"], item["target_sha"]) for item in self_update.history()] == [("failed", True, NEW)]


@pytest.mark.parametrize("why", ["動いている", "始めた直後", "launchctl が答えない", "名前が分からない", "確かめている間に終わった"])
def test_an_update_is_not_failed_by_mistake(launchd, monkeypatch, why):
    """仕事自身や画面が、生きている更新・終わった更新を失敗に書き換えないこと。"""
    state = {"phase": "running", "target_sha": NEW}
    if why == "動いている":
        launchd.jobs[JOB] = os.getpid()
    elif why == "始めた直後":
        state = {"phase": "scheduled", "target_sha": NEW, "started_at": int(time.time())}
    elif why == "launchctl が答えない":
        monkeypatch.setattr(launchd_web, "launchctl", lambda *a, **k: (-1, "timed out"))
    elif why == "名前が分からない":
        monkeypatch.setenv("CONTROL_DECK_SERVICE", "")
    else:
        def finished(*_, **__):
            self_update._write_state({"phase": "succeeded", "target_sha": NEW})
            return 0, "\tstate = not running"
        monkeypatch.setattr(launchd_web, "launchctl", finished)
    self_update._write_state(state)
    assert self_update._saved_state()["phase"] != "failed" and self_update._read_state()["phase"] != "failed"


# ---------------------------------------------------------------- 通しの流れ（成功と、それぞれの段の失敗）
@pytest.mark.parametrize("action", ["apply", "rollback"])
@pytest.mark.parametrize("failing", ["", "prepare", "restart", "health"])
def test_every_failure_ends_on_the_old_version_with_the_app_running(launchd, monkeypatch, tmp_path, action, failing):
    head, at_start = [OLD], []

    def git(*args, **_):
        if args[0] in ("merge", "reset"):
            head[0] = args[-1]
        return {"rev-parse": NEW if "FETCH_HEAD^{commit}" in args else head[0], "cat-file": "commit"}.get(args[0], "")

    def cmd(argv, **_):
        if failing == "prepare" and "--prepare-only" in argv and head[0] == NEW:
            raise self_update.SelfUpdateError("準備に失敗")
        return ""

    def health():
        at_start.append(head[0])
        assert launchd.jobs[WEB] is not None
        if failing == "health" and head[0] == NEW:
            raise self_update.SelfUpdateError("応答なし")

    real = launchd_web.restart

    def restart():
        launchd.broken = failing == "restart" and head[0] == NEW
        reason = real()
        if launchd.broken:
            launchd.broken, launchd.gap = False, 2          # 前の版へ戻せば上がる
        return reason

    monkeypatch.setattr(launchd_web, "restart", restart)
    monkeypatch.setattr(self_update, "_git", git)
    monkeypatch.setattr(self_update, "_cmd", cmd)
    monkeypatch.setattr(self_update, "_health_check", health)
    monkeypatch.setattr(self_update, "_preflight", lambda: head[0])
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v9.0", NEW))
    run = getattr(self_update, action)
    if failing:
        with pytest.raises(self_update.SelfUpdateError):
            run(NEW)
    else:
        run(NEW)
    expected = OLD if failing else NEW
    state = self_update._saved_state()
    assert head == [expected] and at_start[-1] == expected, "最後に確かめた版で終わっていない"
    assert launchd.jobs[WEB] not in (None, os.getpid()) and launchd.jobs["com.controldeck.web"] == 7
    assert state["phase"] == ("failed" if failing else "succeeded") and "できませんでした" not in state.get("error", "")


# ---------------------------------------------------------------- 更新できない理由
def _isolated_by_setting(monkeypatch, launchd):
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")


def _in_a_sandbox(monkeypatch, launchd):
    monkeypatch.setattr(macos, "_isolated", lambda: True)


def _started_by_hand(monkeypatch, launchd):
    monkeypatch.setenv("CONTROL_DECK_SERVICE", "")


def _started_from_a_terminal_app(monkeypatch, launchd):
    monkeypatch.setenv("CONTROL_DECK_SERVICE", "application.com.apple.Terminal.1")


def _name_of_another_process(monkeypatch, launchd):
    launchd.jobs[WEB] = 7


@pytest.mark.parametrize(("change", "word"), [
    (_isolated_by_setting, "隔離"), (_in_a_sandbox, "隔離"), (_started_by_hand, "install.sh"),
    (_started_from_a_terminal_app, "install.sh"), (_name_of_another_process, "install.sh"),
])
def test_the_screen_says_why_it_cannot_update(launchd, monkeypatch, change, word):
    """版の表示は残し、更新の釦は押せず、始める口も断る。"""
    monkeypatch.setattr(self_update, "_preflight", lambda: OLD)
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v9.0", NEW))
    monkeypatch.setattr(self_update, "_release_names", lambda: {})
    ready = self_update.status()
    assert ready["can_update"] and ready["error"] == ""
    change(monkeypatch, launchd)
    blocked = self_update.status()
    assert word in blocked["error"] and not blocked["can_update"] and blocked["remote_sha"] == NEW
    for call in (lambda: self_update.start(NEW), lambda: self_update.start_rollback(NEW), lambda: self_update.rollback_target()):
        with pytest.raises(self_update.SelfUpdateError):
            call()
    assert launchd.calls == []


def test_an_isolated_copy_can_opt_in_to_updates_only(launchd, monkeypatch):
    """目的: 通信を断った写しでも、起動の設定で選んだときだけ画面から更新できる。launchd に登録できなければ、選んでも断る。
    根拠: 2026-12-24 利用者「直してよい」（Mac の AONEXIS を画面から更新する）。対象: MacPlatform.update_problem。
    評価: 既定は断り、"1" のときだけ通し、OS が登録を禁じていれば断る。"""
    host = macos.MacPlatform()
    monkeypatch.setenv("CONTROL_DECK_ISOLATED", "1")
    assert "隔離" in host.update_problem()
    monkeypatch.setenv("CONTROL_DECK_ISOLATED_UPDATE", "0")
    assert "隔離" in host.update_problem()
    monkeypatch.setenv("CONTROL_DECK_ISOLATED_UPDATE", "1")
    assert host.update_problem() == ""
    monkeypatch.setattr(macos, "_isolated", lambda: True)
    assert "隔離" in host.update_problem()


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS の sandbox を使う")
@pytest.mark.parametrize(("rule", "blocked"), [("", True), ("(allow job-creation)", False)])
def test_the_sandbox_is_asked_whether_launchd_can_be_used(rule, blocked):
    """目的: 隔離の中かどうかではなく、launchd へ登録できるかで判断する。根拠: 2026-12-24 の実測（許しがあれば登録でき、通信は断たれたまま）。
    対象: macos._isolated。評価: 許しの有無だけが違う 2 つの隔離の中で実際に動かし、答えが分かれる。"""
    rules = "(version 1)(allow default)(deny network-outbound)" + rule
    done = subprocess.run(["/usr/bin/sandbox-exec", "-p", rules, sys.executable, "-c", "from app.platforms import macos; print(macos._isolated())"],
                          capture_output=True, text=True, timeout=60, cwd=Path(__file__).resolve().parents[1])
    assert done.stdout.strip() == str(blocked), done.stderr[-300:]


def test_a_version_without_the_mac_updater_is_refused_before_anything_starts(launchd, monkeypatch):
    names, script = {OLD: "ControlDeck_v0.1", NEW: "ControlDeck_v9.0"}, {"text": "--no-service"}
    monkeypatch.setattr(self_update, "_preflight", lambda: NEW)
    monkeypatch.setattr(self_update, "_release_names", lambda: names)
    monkeypatch.setattr(self_update, "_git", lambda *args, **_: script["text"] if args[0] == "show" else "")
    monkeypatch.setattr(self_update.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0))
    with pytest.raises(self_update.SelfUpdateError, match="古く"):
        self_update.rollback_target("ControlDeck_v0.1")
    script["text"] = "--prepare-only"
    assert self_update.rollback_target("ControlDeck_v0.1")["target_sha"] == OLD


def test_git_is_not_called_without_the_developer_tools(launchd, monkeypatch, tmp_path):
    """道具が無いときに /usr/bin/git を呼ぶと、サーバの画面に取得の窓が出る。"""
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(self_update, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(self_update, "_cmd", lambda *a, **k: pytest.fail("git を呼んだ"))
    monkeypatch.setattr(macos, "_run", lambda *a, **k: (2, "error: unable to get active developer directory"))
    assert "xcode-select --install" in self_update.status()["error"]
    (tmp_path / ".git").rmdir()
    assert "Git clone" in self_update.status()["error"]


# ---------------------------------------------------------------- 導入の道具
@pytest.fixture
def installed(tmp_path):
    """導入済みの形だけを作る（取得・ビルド・launchctl は、呼ばれたことを記録する偽物）。"""
    root, repo, log = tmp_path / "root", tmp_path / "repo", tmp_path / "log"

    def script(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/bash\n{body}\n")
        path.chmod(0o755)

    shutil.copytree(REPO / "deploy/macos", repo / "deploy/macos")
    install = (repo / "deploy/macos/install.sh").read_text()
    version = {key: install.split(f"{key}=")[1].split("\n")[0] for key in ("UV_VERSION", "NODE_VERSION")}
    script(root / f"tools/uv-{version['UV_VERSION']}/uv", f'echo "uv $*" >> "{log}"; [ ! -f "{tmp_path}/offline" ] || [[ "$*" = *--offline* ]]')
    node = root / f"tools/node-{version['NODE_VERSION']}/bin"
    script(node / "node", "")
    script(node / "npm", f'echo "npm $1" >> "{log}"; [ ! -f "{tmp_path}/offline" ] || exit 1; [ "$1" = ci ] || {{ [ ! -f broken ] || exit 1; rm -rf dist; mkdir -p dist; cp src/a.ts dist/index.html; }}')
    script(root / "venv/bin/python", "echo 18765")
    script(repo / "deploy/macos/build-app.sh", f'echo "app $*" >> "{log}"; exit 1')
    script(tmp_path / "bin/launchctl", f'echo "launchctl $*" >> "{log}"')
    for path, text in {"root/config/config.yaml": "x", "repo/backend/requirements.txt": "a==1", "repo/frontend/src/a.ts": "v1",
                       "repo/frontend/public/icon-512.png": "png"}.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)

    def prepare(*args: str) -> tuple[int, list[str]]:
        log.write_text("")
        done = subprocess.run([str(repo / "deploy/macos/install.sh"), "--prepare-only", "--root", str(root), "--name", "home", *args],
                              capture_output=True, text=True, timeout=60,
                              env={"HOME": str(tmp_path / "home"), "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin"})
        return done.returncode, [line.split(" --")[0] for line in log.read_text().splitlines()]

    return root, repo, prepare


@mac_only
def test_preparing_updates_only_what_changed_and_never_touches_launchd(installed):
    root, repo, prepare = installed
    assert prepare() == (0, ["uv pip install", "npm ci", "npm run"])
    assert prepare() == (0, [])
    (repo / "frontend/src/a.ts").write_text("v2")
    assert prepare() == (0, ["npm ci", "npm run"]) and (repo / "frontend/dist/index.html").read_text() == "v2"
    (repo / "backend/requirements.txt").write_text("a==2")
    assert prepare() == (0, ["uv pip install"])


@mac_only
def test_going_back_after_a_failed_build_needs_no_rebuild(installed):
    """新しい版のビルドが失敗したあと、前の版のソースへ戻せば、前の画面がそのまま使える（回線が切れていても戻れる）。"""
    _, repo, prepare = installed
    prepare()
    (repo / "frontend/src/a.ts").write_text("v2")
    (repo / "frontend/broken").touch()
    assert prepare()[0] != 0
    (repo / "frontend/broken").unlink()
    (repo / "frontend/src/a.ts").write_text("v1")
    assert prepare() == (0, []) and (repo / "frontend/dist/index.html").read_text() == "v1"


@mac_only
def test_going_back_offline_after_the_new_screen_was_built(installed, tmp_path):
    """新しい版の画面まで作ったあとで失敗し、通信も切れているとき、控えた画面と取得済みの部品で前の版へ戻れること。控えは 1 つより増えない。"""
    root, repo, prepare = installed
    source, needs, screen = repo / "frontend/src/a.ts", repo / "backend/requirements.txt", repo / "frontend/dist/index.html"
    prepare()
    for version in ("v2", "v3"):
        source.write_text(version)
        needs.write_text(version)
        assert prepare()[0] == 0 and screen.read_text() == version
    (tmp_path / "offline").touch()
    source.write_text("v2")
    needs.write_text("v2")
    assert prepare() == (0, ["uv pip install", "uv pip install"]) and screen.read_text() == "v2"
    assert prepare() == (0, [])
    assert sorted(path.name for path in (root / "cache").iterdir()) == [], "控えや作業の残りが溜まっている"
    source.write_text("v4")
    assert prepare()[0] != 0 and screen.read_text() == "v2"
    assert [path.name for path in (root / "cache").iterdir()] == ["dist-previous"]


@mac_only
def test_a_broken_app_build_does_not_stop_the_update(installed):
    root, _, prepare = installed
    prepare()
    (root / "AONEXIS.app").mkdir()
    code, calls = prepare()
    assert code == 0 and calls == [f"app {root}"]
    assert prepare() == (0, []), "同じ物を更新のたびに試している"


@mac_only
def test_preparing_refuses_a_place_that_is_not_installed(installed, tmp_path):
    _, _, prepare = installed
    assert prepare("--root", str(tmp_path / "nowhere")) == (1, []) and not (tmp_path / "nowhere").exists()


@mac_only
def test_the_launcher_hands_over_the_service_name_and_the_place(tmp_path):
    python = tmp_path / "root/venv/bin/python"
    python.parent.mkdir(parents=True)
    python.write_text("#!/bin/bash\n/usr/bin/env\n")
    python.chmod(0o755)
    out = subprocess.run([str(REPO / "deploy/macos/run-web.sh"), str(tmp_path / "root")], capture_output=True, text=True, timeout=30, check=True,
                         env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "XPC_SERVICE_NAME": WEB, "SECRET_TOKEN": "x"}).stdout.splitlines()
    assert f"CONTROL_DECK_SERVICE={WEB}" in out and f"CONTROL_DECK_ROOT={tmp_path / 'root'}" in out
    assert "MallocLargeCache=0" in out                       # 使い終わった大きな領域をすぐ OS へ返す
    assert not [line for line in out if line.startswith(("SECRET_TOKEN", "XPC_"))]


def test_the_backup_reads_the_installed_place_and_can_be_restored(tmp_path):
    """venv と設定がソースの外にある導入でも作れ、復元の検査に通ること（macOS の tar は ._ の付いた余分なファイルを入れ、検査で断られていた）。"""
    import sqlite3

    from app.database.backup_archive import extract_backup

    root = tmp_path / "root 1"
    for path, text in {"config/config.yaml": f'data_dir: "{root}/data"\n', "data/secret.key": "k", "data/services/cdapp-1.service": "u"}.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    (root / "venv/bin").mkdir(parents=True)
    (root / "venv/bin/python").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    (root / "venv/bin/python").chmod(0o755)
    with sqlite3.connect(root / "data/control-deck.db") as db:
        db.execute("create table t(a)")
    if sys.platform == "darwin":
        subprocess.run(["/usr/bin/xattr", "-w", "com.example.mark", "1", str(root / "data/secret.key")], check=True)
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(tmp_path), "PYTHONDONTWRITEBYTECODE": "1",
           "CONTROL_DECK_ROOT": str(root), "CONTROL_DECK_CONFIG": str(root / "config/config.yaml")}
    subprocess.run(["bash", str(REPO / "scripts/backup.sh"), str(tmp_path / "out")], capture_output=True, timeout=60, check=True, env=env)
    archive = next((tmp_path / "out").glob("*.tar.gz"))
    with tarfile.open(archive) as tar:
        names = [name for name in tar.getnames() if Path(name).suffix]
    assert sorted(names) == [f"control-deck-backup/{name}" for name in (
        "MANIFEST.txt", "config/config.yaml", "data/control-deck.db", "data/secret.key", "systemd/cdapp-1.service")]
    (tmp_path / "back").mkdir()
    extract_backup(archive, tmp_path / "back")
