"""macOS の自動起動の登録（deploy/macos/service.sh）。

目的: 登録の設定（plist）が、引数を変えずに渡し、落ちたら戻り、終わりの処理を待つ形で作られること。危ない指定を断ること。
評価: print が出す plist の中身と、断るときの終了コード。登録そのものは実機の状態を変えるので試験では行わない。
対象: feature:self-update, file:deploy/macos/service.sh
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
