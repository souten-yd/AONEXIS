"""macOS の導入・自動起動の登録・ログの上限（deploy/macos/）。

目的: 登録の設定（plist）が、引数を変えずに渡し、落ちたら戻り、終わりの処理を待つ形で作られること。危ない指定を断ること。
評価: print が出す plist の中身と、断るときの終了コード。登録そのものは実機の状態を変えるので試験では行わない。
対象: feature:self-update, file:deploy/macos/service.sh, file:deploy/macos/install.sh, file:deploy/macos/rotate-logs.sh, file:deploy/macos/build-app.sh
根拠: 2026-12-20 Mac mini への移行。手で起動したサーバーは再起動のあと戻らない。
"""
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "deploy" / "macos" / "service.sh"
pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="launchd の設定は macOS の plutil で作る")


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([str(SCRIPT), *args], capture_output=True, timeout=30)


def test_the_plist_keeps_arguments_and_comes_back_after_a_crash():
    result = _run("print", "web", "--log-dir", "/tmp/ログ", "--", "/bin/echo", "a b", '<&"', "")
    assert result.returncode == 0, result.stderr
    plist = plistlib.loads(result.stdout)
    assert plist["Label"] == "com.controldeck.web"
    assert plist["ProgramArguments"] == ["/bin/echo", "a b", '<&"', ""]
    assert plist["RunAtLoad"] is True and plist["KeepAlive"] is True
    assert plist["ExitTimeOut"] >= 60 and plist["Umask"] == 0o077
    assert plist["StandardOutPath"] == "/tmp/ログ/web.log"


@pytest.mark.parametrize("args", [
    ("print", "../web", "--", "/bin/echo"),
    ("print", "web", "--", "echo"),
    ("print", "web", "--", "/nonexistent/app"),
    ("print", "web", "--log-dir", "logs", "--", "/bin/echo"),
    ("print", "web"),
    ("unknown", "web"),
])
def test_unsafe_or_incomplete_requests_are_refused(args):
    result = _run(*args)
    assert result.returncode != 0 and not result.stdout


def test_a_periodic_job_is_not_kept_alive():
    plist = plistlib.loads(_run("print", "logs", "--every", "3600", "--", "/bin/echo").stdout)
    assert plist["StartInterval"] == 3600 and "KeepAlive" not in plist
    assert _run("print", "logs", "--every", "1", "--", "/bin/echo").returncode != 0


def test_large_logs_are_compressed_and_only_the_newest_generations_stay(tmp_path):
    import gzip

    log, small, other = tmp_path / "web.log", tmp_path / "llm.log", tmp_path / "data.db"
    small.write_text("x")
    other.write_bytes(b"x" * 2_000_000)
    for mark in (b"1", b"2", b"3"):
        log.write_bytes(mark * 2_000_000)
        subprocess.run([str(SCRIPT.with_name("rotate-logs.sh")), str(tmp_path), "1", "2"], check=True, timeout=30)
        assert log.stat().st_size == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == ["data.db", "llm.log", "web.log", "web.log.1.gz", "web.log.2.gz"]
    assert [gzip.decompress((tmp_path / f"web.log.{n}.gz").read_bytes())[:1] for n in (1, 2)] == [b"3", b"2"]
    assert small.read_text() == "x" and other.stat().st_size == 2_000_000


@pytest.mark.parametrize("args", [
    ("--root", "ControlDeck"), ("--root", '/tmp/a"b'), ("--port", "80"), ("--name", "../web"), ("--unknown",), ("--root",),
])
def test_the_installer_refuses_bad_options_before_touching_anything(tmp_path, args):
    """取得・作成の前に止まる（HOME を空のフォルダへ向け、何も作られないことで確かめる）。"""
    result = subprocess.run([str(SCRIPT.with_name("install.sh")), *args], capture_output=True, timeout=30,
                            env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin"})
    assert result.returncode != 0 and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("args", [
    (), ("app",), ("{out}", "--port", "0"), ("{out}", "--port", "99999"), ("{out}", "--name", "../web"), ("{out}", "--port"), ("{out}", "--unknown", "1"),
])
def test_the_app_builder_refuses_bad_options_before_writing(tmp_path, args):
    out = tmp_path / "out"
    result = subprocess.run([str(SCRIPT.with_name("build-app.sh")), *(a.format(out=out) for a in args)],
                            capture_output=True, timeout=30, cwd=tmp_path)
    assert result.returncode != 0 and list(tmp_path.iterdir()) == []


@pytest.mark.skipif(subprocess.run(["which", "xcode-select"], capture_output=True).returncode != 0
                    or subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0, reason="swiftc が無い")
def test_the_app_is_built_for_the_given_server_and_leaves_nothing_else(tmp_path):
    """改名（2026-12-21 ControlDeck → AONEXIS）の前に作ったアプリは片付ける。同じ名前でも別の識別子の物には触れない。"""
    old = tmp_path / "ControlDeck.app" / "Contents"
    old.mkdir(parents=True)
    (old / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "com.controldeck.mac"}))
    result = subprocess.run([str(SCRIPT.with_name("build-app.sh")), str(tmp_path), "--port", "18999", "--name", "demo"],
                            capture_output=True, timeout=180)
    assert result.returncode == 0, result.stderr.decode()
    app = tmp_path / "AONEXIS.app"
    assert [p.name for p in tmp_path.iterdir()] == ["AONEXIS.app"]
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    assert (info["CDServerURL"], info["CDServiceName"]) == ("http://127.0.0.1:18999", "demo")
    assert subprocess.run(["codesign", "--verify", "--strict", str(app)], capture_output=True).returncode == 0
    assert str(SCRIPT.parent).encode() not in (app / "Contents/MacOS/AONEXIS").read_bytes()
    assert info["CFBundleIdentifier"] == "com.controldeck.mac" and info["CFBundleDisplayName"] == "AONEXIS"


@pytest.mark.skipif(subprocess.run(["which", "xcode-select"], capture_output=True).returncode != 0
                    or subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0, reason="swiftc が無い")
def test_someone_elses_controldeck_app_is_left_alone(tmp_path):
    other = tmp_path / "ControlDeck.app" / "Contents"
    other.mkdir(parents=True)
    (other / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "org.example.other"}))
    result = subprocess.run([str(SCRIPT.with_name("build-app.sh")), str(tmp_path)], capture_output=True, timeout=180)
    assert result.returncode == 0, result.stderr.decode()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["AONEXIS.app", "ControlDeck.app"]
