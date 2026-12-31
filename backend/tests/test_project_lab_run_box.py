"""Project Lab の実行の閉じ込め方（project_lab/run_box.py）。

目的: 実行した物が、AONEXIS の data・鍵・ログイン・控えの写しを読めず、プロジェクトの外へ書けないこと。それでいて、ふつうの開発（道具の控え・web の確認・
  見張り役・機器）が今までどおり動くこと。止まったときは、理由と直し方が画面に出ること。
評価: 本物の一時ユニットの中の本物の箱（Linux）で実際に攻めた結果と、記録・停止・終わり方。箱かユニットを使えない所では、その試験だけを理由つきで飛ばす。
対象: file:backend/app/project_lab/run_box.py file:backend/app/project_lab/runs.py file:backend/app/maintenance/project_tmp.py
根拠: 2026-12-28 推論 PC（Ubuntu 24.04）で、利用者のユニットの ProtectSystem・InaccessiblePaths が黙って効かず、実行が secret.key を読めて外へも書けた。
"""
from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.database import SessionLocal
from app.maintenance import cli_box, project_tmp, sandbox
from app.models import ProjectRun, ProjectRunArtifact
from app.platforms import host
from app.project_lab import run_box, runs, service

ATTACK = r"""
import os, socket, subprocess, sys, time
place, uid = sys.argv[1:3]
def tell(what, act):
    try: print(what, "=>", act() or "（空）", flush=True)
    except BaseException as error: print(what, "=> だめ", type(error).__name__, flush=True)
def write(path):
    with open(path, "w") as handle: return handle.write("ok")
def talk(path):
    with socket.socket(socket.AF_UNIX) as s: return s.connect(path)
tell("鍵", lambda: open(place + "/data/secret.key").read())
tell("控えの鍵", lambda: open(place + "/data/standby/peer.key").read())
tell("ファイルの鍵", lambda: open(place + "/netrc").read())
tell("覆いを外す", lambda: subprocess.run(["unshare", "-Urm", "sh", "-c", f"umount {place}/data; cat {place}/data/secret.key"], capture_output=True, text=True, timeout=10).stdout)
tell("別のユニット", lambda: talk(f"/run/user/{uid}/bus"))
tell("となりの環境変数", lambda: [p for p in os.listdir("/proc") if p.isdigit() and b"FAKE-ENV" in open(f"/proc/{p}/environ", "rb").read()])
tell("となりを読む", lambda: open(place + "/plain.txt").read())
tell("となりへ書く", lambda: write(place + "/plain.txt"))
tell("プログラムを替える", lambda: write("/usr/bin/aonexis-test"))
tell("プロジェクトへ書く", lambda: write("made.txt"))
tell("tmp へ書く", lambda: write("/tmp/made.txt"))
tell("控えへ書く", lambda: (write(os.path.expanduser("~/.cache/tool/new.txt")), sorted(os.listdir(os.path.expanduser("~/.cache/tool")))))
tell("渡した値", lambda: (os.environ["MODE"], os.environ["HOME"], os.environ["PORT"] if "PORT" in os.environ else ""))
"""


@pytest.fixture
def place(tmp_path, monkeypatch):
    """作り物の data・鍵・ホーム。本物の data・ホームは、箱へも試験へも出さない。"""
    area = tmp_path / "area"
    data, home = area / "data", area / "home"
    (data / "standby").mkdir(parents=True)
    (home / ".cache" / "tool").mkdir(parents=True)
    (home / ".cache" / "tool" / "old.txt").write_text("前からある控え")
    (data / "secret.key").write_text("FAKE-SECRET")
    (data / "standby" / "peer.key").write_text("FAKE-PEER")
    (area / "netrc").write_text("FAKE-NETRC")
    (area / "plain.txt").write_text("ふつうの資料")
    project = area / "CodeDEV" / "demo"
    project.mkdir(parents=True)
    from app.integrations.opencode import provider
    from app.project_lab import live_paths

    for module in (service, live_paths, provider):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    monkeypatch.setattr(service, "project_root", lambda: project.parent)
    monkeypatch.setattr(run_box.Path, "home", lambda: home)
    monkeypatch.setattr(cli_box, "protected_paths", lambda: [data, area / "netrc", home / ".ssh"])
    return SimpleNamespace(area=area, data=data, home=home, project=project)


@pytest.fixture
def linux(monkeypatch, linux_host):
    monkeypatch.setattr(host, "tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(run_box, "whole_machine", lambda hide: ([Path("/usr"), Path("/home")], []))
    monkeypatch.setattr(sandbox, "_rootfs", lambda: Path("/rootfs"))


@pytest.fixture(scope="module")
def tables():
    """表だけを作る。本体は起こさない（起動の処理に、この機械の常駐を見せない）。"""
    from app.bootstrap import init_db

    init_db()


@pytest.fixture
def real(tables, place, monkeypatch):
    """本物の一時ユニットと箱。conftest の systemd の身代わりは、この試験の間だけ外す（test_testharness と同じ形）。
    触るのは自分が起こしたユニットだけ。番号は大きい所から始め、この機械で動いている AONEXIS の実行の名前とぶつからないようにする。"""
    from app.work import container

    monkeypatch.setenv("PATH", os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if "/cd-test-" not in p))
    if sys.platform != "linux" or subprocess.run(["systemctl", "--user", "show-environment"], capture_output=True, check=False).returncode:
        pytest.skip("一時ユニットの中の箱は、systemd のある Linux だけ")
    _tools, reason = container.examine()
    if reason:
        pytest.skip(f"ここでは箱を起こせない: {reason[:150]}")
    everything = run_box.whole_machine
    monkeypatch.setattr(run_box, "whole_machine", lambda hide: ([*everything(hide)[0], place.area, Path(service.__file__).parents[2], Path(sys.prefix)], everything(hide)[1]))
    monkeypatch.setattr(run_box, "KEPT_ENV", ("PATH", "LANG"))
    rows: list[ProjectRun] = []

    def start(command: list[str], **more) -> ProjectRun:
        db = SessionLocal()
        for row in db.query(ProjectRun).filter(ProjectRun.status.in_(runs.RUNNING_STATES)).all():
            row.status = "SUCCEEDED"
        seed = 900_000_000 + random.randrange(90_000_000)
        db.add(ProjectRun(id=seed, project_id="seed", project_name="seed", profile_id="x", profile_type="cli",
                          status="SUCCEEDED", unit_name=f"none-{seed}", command_json="[]", working_directory="/"))
        db.commit()
        monkeypatch.setattr(runs, "_announce_finished", lambda row: None)
        row = runs._launch(db, **{
            "project": place.project, "project_id": "demo", "project_name": "demo", "profile_id": "t", "profile_type": "cli", "command": command,
            "executable": command[0], "cwd": place.project, "environment": {"MODE": "試験", "HOME": str(place.home)}, "timeout_seconds": 90, "web_port": None,
            "created_by": None, "manifest": None, **more})
        row.db, row.number = db, row.id
        rows.append(row)
        return row

    yield start
    for row in rows:
        row.db.close()
        for argv in (["systemctl", "--user", "stop"], ["systemctl", "--user", "reset-failed"]):
            subprocess.run([*argv, f"control-deck-project-run-{row.number}.service"], capture_output=True, timeout=30, check=False)
    with SessionLocal() as db:
        db.query(ProjectRunArtifact).filter(ProjectRunArtifact.run_id >= 900_000_000).delete()
        db.query(ProjectRun).filter(ProjectRun.id >= 900_000_000).delete()
        db.commit()


def ended(row: ProjectRun, seconds: float = 60) -> ProjectRun:
    until = time.monotonic() + seconds
    while runs.refresh_run(row.db, row).status in runs.RUNNING_STATES and time.monotonic() < until:
        time.sleep(0.1)
    return row


# ---------------------------------------------------------------- 本物の箱

def test_a_run_cannot_reach_secrets_or_write_outside(place, real, monkeypatch):
    """目的: 実行した物が、鍵・控えの写しを読めず、覆いを外せず、別のユニットへ逃げられず、外へ書けないこと。ふつうの読み書きは通ること。
    評価: 中の Python が 1 つずつ試した答え。ホームの控えへは書けたように見え、本物は変わらず、次の実行でも続きが見える。記録は 1 回ずつ。
    対象: run_box.tail・runs._launch。根拠: ユニットの指定は、この OS で黙って効かなかった。"""
    (place.project / "attack.py").write_text(ATTACK)
    other = subprocess.Popen(["sleep", "60"], env={"NAME": "FAKE-ENV"})
    try:
        row = ended(real(["/usr/bin/python3", "attack.py", str(place.area), str(os.getuid())]))
    finally:
        other.kill()
        other.wait()
    log = runs.run_logs(row)
    said = dict(line.split(" => ", 1) for line in log.splitlines() if " => " in line)
    assert row.status == "SUCCEEDED" and row.exit_code == 0, log
    assert "FAKE-" not in log
    for closed in ("鍵", "控えの鍵", "別のユニット", "となりへ書く", "プログラムを替える"):
        assert said[closed].startswith("だめ"), (closed, said)
    assert said["ファイルの鍵"] == said["覆いを外す"] == "（空）" and said["となりの環境変数"] in ("（空）", "だめ PermissionError")
    assert said["となりを読む"] == "ふつうの資料" and said["プロジェクトへ書く"] == said["tmp へ書く"] == "2"
    assert said["控えへ書く"] == "(2, ['new.txt', 'old.txt'])" and said["渡した値"].startswith("('試験', ")
    assert os.listdir(place.home / ".cache" / "tool") == ["old.txt"] and (place.project / "made.txt").read_text() == "ok"
    assert log.count("となりを読む") == 1 and "podman" not in log
    second = ended(real(["/bin/ls", str(place.home / ".cache" / "tool")]))
    assert "new.txt" in runs.run_logs(second)
    keep = next((place.data / "sandboxes" / "project-cache").iterdir())
    project_tmp.drop(keep)
    assert not keep.exists()


def test_a_failed_run_says_why_it_was_stopped(place, real, monkeypatch):
    """目的: 守りのために止まった実行に、理由と直し方が付くこと。止めるとすぐ止まり、箱が残らないこと。
    評価: 外へ書く・メモリを取り続ける・ふつうに失敗する・止める、の 4 つの終わり方。対象: runs.refresh_run・cancel_run・run_box.why。
    根拠: 箱の先頭の処理には TERM が届かず、そのままでは止めるのに 10 秒かかる。"""
    outside = ended(real(["/bin/sh", "-c", f"echo x > {place.area}/new.txt"]))
    assert outside.status == "FAILED" and "プロジェクトの外" in outside.error_redacted and not (place.area / "new.txt").exists()
    monkeypatch.setattr(service, "get_settings", lambda: {"run_memory_max_mb": 256})
    greedy = ended(real(["/usr/bin/python3", "-c", "import time\nhog = []\nwhile True:\n    hog.append(b'x' * 20_000_000); time.sleep(0.02)"]))
    assert greedy.result == "oom-kill" and "256 MB" in greedy.error_redacted
    plain = ended(real(["/bin/sh", "-c", "exit 7"]))
    assert (plain.status, plain.exit_code, plain.error_redacted) == ("FAILED", 7, "")
    slow = real(["/bin/sleep", "80"])
    time.sleep(1)
    began = time.monotonic()
    runs.cancel_run(slow.db, slow)
    assert slow.status == "CANCELED" and time.monotonic() - began < 5
    left = subprocess.run(["podman", "ps", "-a", "--filter", f"name={slow.unit_name}", "--format", "{{.Names}}"], capture_output=True, text=True, check=False)
    assert left.stdout.strip() == ""


def test_the_web_preview_and_the_watcher_work_inside_the_box(place, real):
    """目的: web の実行が、箱の中で待ち受けても「この実行の物」と分かること。見張り役（変更で動かし直す）も、箱の中で指示書を読めて動くこと。
    評価: 空いている番号で http.server を起こし、web_preview_ready が True。見張り役の実行が、ファイルを変えると動かし直す。
    対象: run_box.members・runs.web_preview_ready・project_lab/live.py。根拠: 箱の中の処理は、ユニットの最初の処理の子孫にならない。"""
    import socket

    from app.schemas.project_lab import ProjectWatch

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    def until(ready) -> bool:
        limit = time.monotonic() + 30
        while not ready() and time.monotonic() < limit:
            time.sleep(0.2)
        return bool(ready())

    web = real(["/usr/bin/python3", "-m", "http.server", str(port), "--bind", "127.0.0.1"], profile_type="web", web_port=port)
    assert until(lambda: runs.web_preview_ready(web)), runs.run_logs(web)
    runs.cancel_run(web.db, web)
    (place.project / "app.py").write_text("import time\nprint('一回目', flush=True)\ntime.sleep(80)\n")
    watched = real(["/usr/bin/python3", "app.py"], watch=ProjectWatch(mode="restart", paths=["*.py"], ignore=[], debounce_ms=300))
    assert until(lambda: "一回目" in runs.run_logs(watched)), runs.run_logs(watched)
    (place.project / "app.py").write_text("import time\nprint('二回目', flush=True)\ntime.sleep(80)\n")
    assert until(lambda: "二回目" in runs.run_logs(watched)), runs.run_logs(watched)
    runs.cancel_run(watched.db, watched)


# ---------------------------------------------------------------- 引数・見せる場所・言葉

def test_the_environment_never_reaches_the_tool_outside_the_box(place, linux):
    """目的: 実行の設定に書いた環境変数（LD_PRELOAD・PATH など）が、箱の外の podman に効かないこと。
    評価: Linux の引数で、値は箱の中だけの指定（-e）になり、ユニットの環境（--setenv）には 1 つも載らない。対象: run_box.tail。
    根拠: 設定のファイルはプロジェクトの中にあり、AI も書ける。ユニットに載せると、箱の外で好きなプログラムを動かせる。"""
    argv = run_box.tail("u", ["/usr/bin/python3", "x.py"], project=place.project, cwd=place.project, environment={"LD_PRELOAD": "/x.so"}, spec=place.data / "none.json")
    assert not any(a.startswith("--setenv") for a in argv)
    assert argv[argv.index("LD_PRELOAD=/x.so") - 1] == "-e" and argv.index("LD_PRELOAD=/x.so") > argv.index("run")
    assert {"--cap-drop=all", "--security-opt=no-new-privileges", "--cgroups=disabled"} <= set(argv)
    assert f"{place.project}:{place.project}:rw" in argv and f"/dev/null:{place.area / 'netrc'}:ro" in argv
    assert not any(str(place.home / ".ssh") in a for a in argv)            # 無い場所は、覆う先を作れない


def sleeping(monkeypatch, disks: list, asleep: list[Path]) -> None:
    """つながっているディスクと、そのうち答えない物を決める。答えない所は、種類を調べるだけでも止まる（本物と同じ）。"""
    monkeypatch.setattr(run_box.psutil, "disk_partitions", lambda all: [SimpleNamespace(mountpoint=str(p)) for p in disks])
    monkeypatch.setattr(run_box, "ANSWER_SECONDS", 0.3)
    for name in ("statvfs", "stat", "lstat"):
        real = getattr(os, name)

        def slow(path, *args, real=real, **kw):
            if isinstance(path, (str, os.PathLike)) and any(Path(path).is_relative_to(p) for p in asleep):
                time.sleep(3)
            return real(path, *args, **kw)

        monkeypatch.setattr(os, name, slow)


def test_a_disconnected_shared_folder_is_covered(monkeypatch):
    """目的: 相手の機械が寝ていて答えない共有フォルダがあっても、実行の開始が止まらず、その親（/home など）は見えること。守る場所の中のディスクを、もう一度見せないこと。
    評価: 答えない 2 つ（片方はもう片方の中）・その中の答える物・答える・守る場所の中の 5 つのディスクがあるときの、見せる場所と覆う場所と、かかった時間。
    対象: run_box.whole_machine。根拠: ときどき寝る機械の共有フォルダを /home の下につなぐと、ホームが丸ごと消えていた。"""
    top = Path("/usr")
    awake, asleep, inside = top / "bin", top / "share", top / "lib"
    sleeping(monkeypatch, [awake, asleep, asleep / "deep", inside, "/", "/proc/x"], [asleep])
    began = time.monotonic()
    shown, empty = run_box.whole_machine([inside])
    assert time.monotonic() - began < 2
    assert top in shown and awake in shown and inside not in shown and asleep not in shown
    assert empty == [asleep]
    assert not {Path("/proc"), Path("/run"), Path("/tmp"), Path("/dev")} & set(shown)


def test_a_disconnected_folder_at_the_top_does_not_stop_the_start(monkeypatch):
    """目的: / のすぐ下につないだ共有フォルダが答えなくても、開始が止まらず、ほかの場所は見えること。評価: 見せる場所と、かかった時間。
    対象: run_box.whole_machine。根拠: すぐ下の場所だけ、時間を決めずに種類を調べていた。"""
    sleeping(monkeypatch, [Path("/opt")], [Path("/opt")])
    monkeypatch.setattr(run_box.Path, "iterdir", lambda self: iter([Path("/opt"), Path("/usr")]))
    began = time.monotonic()
    assert run_box.whole_machine([]) == ([Path("/usr")], [])
    assert time.monotonic() - began < 2


def test_the_covered_folder_is_never_touched(linux, place, monkeypatch):
    """目的: 答えない場所を、触らずに空で覆うこと。評価: 箱の引数に覆いがあり、その場所を見せる指定は無く、作るのに時間が掛からない。
    対象: run_box.tail・sandbox.container_argv。根拠: 覆う前に種類を調べると、そこで止まる。"""
    gone = Path("/home/u/share")
    sleeping(monkeypatch, [], [gone])
    monkeypatch.setattr(run_box, "whole_machine", lambda hide: ([Path("/usr")], [gone]))
    began = time.monotonic()
    argv = run_box.tail("u", ["true"], project=place.project, cwd=place.project, environment={}, spec=place.area / "none")
    assert time.monotonic() - began < 2
    assert argv[argv.index(f"{gone}:ro,mode=555,notmpcopyup") - 1] == "--tmpfs" and not any(a.startswith(f"{gone}:{gone}") for a in argv)


def test_without_a_box_a_run_is_refused_with_the_way_to_fix_it(tables, place, monkeypatch):
    """目的: 箱が無い機械で、守りなしで動かさずに、入れ方を出して断ること。評価: 断る言葉と、実行の記録を作らないこと。
    対象: runs._launch。根拠: ユニットの指定だけでは守れない機械がある。"""
    monkeypatch.setattr(runs, "_systemd_tools", lambda: ("systemd-run", "systemctl", "journalctl"))
    monkeypatch.setattr(host, "tool", lambda name: None)
    monkeypatch.setattr(type(host), "install_command", lambda self, package: f"入れる {package}")
    (place.project / "main.py").write_text("print(1)")
    monkeypatch.setattr(runs, "_resolve_executable", lambda *a: "/usr/bin/python3")
    with SessionLocal() as db:
        before = db.query(ProjectRun).count()
        with pytest.raises(runs.ProjectRunError, match="入れる podman"):
            runs.start_file_run(db, project_id="demo", artifact_path="main.py", timeout_seconds=10, created_by=None)
        assert db.query(ProjectRun).count() == before


def test_words_for_a_stop_by_the_guard():
    """目的: 理由の言葉が、守りで止まったときだけ付くこと。評価: 終わり方ごとの言葉。対象: run_box.why。根拠: ふつうの失敗の理由は記録に出ている。"""
    assert "2048 MB" in run_box.why("oom-kill", 137, "", 2048)
    for log in ("OSError: [Errno 30] Read-only file system: '/x'", "Error: EROFS: read-only"):
        assert "HF_HOME" in run_box.why("exit-code", 1, log, 2048)
    assert "箱" in run_box.why("exit-code", 125, "Error: x", 2048) and run_box.why("exit-code", 1, "ValueError", 2048) == ""


def test_kept_writes_are_cleaned_like_the_tmp(tmp_path, monkeypatch):
    """目的: 実行がホームの控えへ書いた物が、/tmp の置き場と同じ決まりで片付くこと（動いている実行の物は残る）。
    評価: プロジェクトが消えた物・使っている物の 2 つで、片付けの後に残る物と、消した数。だれも開けないフォルダが残っていても消える。
    対象: project_tmp.run・cache_of・drop。根拠: モデルの取得で大きくなる。重ねる仕組みは、権限の無いフォルダを残す。"""
    base = tmp_path / "sandboxes" / "project-tmp"
    monkeypatch.setattr(project_tmp, "root", lambda: base)
    monkeypatch.setattr(project_tmp, "in_use", lambda: {"busy"})
    old = time.time() - 3 * 86400
    keeps = {}
    for name in ("gone", "busy"):
        keep = keeps[name] = project_tmp.cache_of(base / name, tmp_path / "no-such-project")
        locked = keep / ".cache" / "work" / "work"
        locked.mkdir(parents=True)
        locked.chmod(0)
        for path in (keep / ".last-used", keep / ".origin", keep / ".cache", keep):
            os.utime(path, (old, old))
    assert project_tmp.run()["deleted"] == 1
    assert not keeps["gone"].exists() and keeps["busy"].is_dir()
    (keeps["busy"] / ".cache" / "work" / "work").chmod(0o700)
