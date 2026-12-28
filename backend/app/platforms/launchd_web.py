"""launchd で動いている本体の、再起動と更新の仕事。

どの常駐（名前）・どの導入先かは deploy/macos/run-web.sh が環境変数で渡す。推測はしない（同じ Mac で別の名前の本体が動いていることがある）。
更新の仕事は、本体とは別の 1 回きりの常駐にする。本体が止まっても続き、~/Library/LaunchAgents に置かないので次のログインでは動かない。
"""
from __future__ import annotations

import os
import plistlib
import re
import time
from pathlib import Path

from app.platforms.launchd_units import describe, launchctl, outputs

_LABEL = re.compile(r"com\.controldeck\.([a-z][a-z0-9-]{0,30})")
# 更新の仕事へ渡す環境。ほかは渡さない（run-web.sh と同じ考え）
_KEEP = ("HOME", "USER", "LANG", "TMPDIR", "PATH", "PYTHONPYCACHEPREFIX", "CONTROL_DECK_CONFIG", "CONTROL_DECK_ROOT", "CONTROL_DECK_SERVICE")
JOB = "-update"       # 更新の仕事の名前（本体の名前に付ける）
NOT_FOUND = 113      # launchctl print の「登録が無い」
STOP_LIMIT = 75      # 会話・DB を閉じて終わるまで（service.sh の ExitTimeOut 60 秒より少し長く）
START_LIMIT = 40     # 次が上がるまで（launchd は起動の間隔を 10 秒以上あける）


def name() -> str:
    found = _LABEL.fullmatch(os.environ.get("CONTROL_DECK_SERVICE", ""))
    return found.group(1) if found else ""


def root() -> Path:
    return Path(os.environ.get("CONTROL_DECK_ROOT", ""))


def _target(suffix: str = "") -> str:
    return f"gui/{os.getuid()}/com.controldeck.{name()}{suffix}"


def _state(target: str) -> tuple[bool, int | None]:
    """(登録があるか, 動いていれば pid)。"""
    code, out = launchctl("print", target)
    pid = re.search(r"^\tpid = (\d+)", out, re.MULTILINE) if code == 0 else None
    return code == 0, int(pid.group(1)) if pid else None


def show() -> dict[str, str]:
    """本体の様子（launchd_units.describe と同じ語）。常駐として動いていなければ not-found。"""
    code, out = launchctl("print", _target()) if name() else (NOT_FOUND, "")
    return {**describe(out if code == 0 else ""), "LoadState": "loaded" if code == 0 else "not-found"}


def logs() -> list[Path]:
    code, out = launchctl("print", _target()) if name() else (NOT_FOUND, "")
    return outputs(out) if code == 0 else []


def problem() -> str:
    """本体が自動起動の常駐として動いていなければ、その理由。pid まで見るのは、環境変数だけが別の起動へ伝わることがあるため。"""
    if not name() or not root().is_absolute() or _state(_target())[1] != os.getpid():
        return "自動起動で動いていないため、ここからは更新できません。deploy/macos/install.sh をもう一度実行してください"
    return ""


def _wait(done, limit: float) -> bool:
    until = time.monotonic() + limit
    while not done():
        if time.monotonic() > until:
            return False
        time.sleep(0.5)
    return True


def restart() -> str:
    """終わりの処理を待って止め、新しい pid で上がるまで待つ。上げ直すのは launchd（KeepAlive）。"""
    target = _target()
    registered, before = _state(target) if name() else (False, None)
    if not registered:
        return "本体が自動起動に登録されていません"
    if before is not None:
        launchctl("kill", "SIGTERM", target)
        if not _wait(lambda: _state(target)[1] != before, STOP_LIMIT):
            launchctl("kill", "SIGKILL", target)
    # 間隔をあける決まりで待っているときは、すぐ起動させる（もう上がっていれば何も起きない）
    if _state(target)[1] is None:
        launchctl("kickstart", target)
    if not _wait(lambda: _state(target)[1] not in (None, before), START_LIMIT):
        return "本体が起動しません"
    return ""


def job_lost() -> bool:
    """更新の仕事が動いていないと言い切れるか。ログアウト・再起動・kill で消えたときに使う。launchctl が答えなければ False。"""
    if not name():
        return False
    code, out = launchctl("print", _target(JOB))
    return code == NOT_FOUND or (code == 0 and not re.search(r"^\tpid = \d+", out, re.MULTILINE))


def start_job(argv: list[str], cwd: Path, plist: Path) -> str:
    target = _target(JOB)
    registered, pid = _state(target)
    if pid is not None:
        return "前の更新がまだ動いています"
    if registered:       # 終わった仕事の登録は残る。消える前に登録し直すと断られるので待つ
        launchctl("bootout", target)
        if not _wait(lambda: not _state(target)[0], 15):
            return "前の更新の登録を外せません"
    log = root() / "logs" / f"{name()}-update.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.touch(mode=0o600)
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(plistlib.dumps({
            "Label": target.rpartition("/")[2], "ProgramArguments": argv, "WorkingDirectory": str(cwd), "RunAtLoad": True,
            "EnvironmentVariables": {key: os.environ[key] for key in _KEEP if os.environ.get(key)},
            "ProcessType": "Interactive", "Umask": 0o077, "StandardOutPath": str(log), "StandardErrorPath": str(log),
        }))
        plist.chmod(0o600)
    except OSError as exc:
        return f"更新の準備のファイルを書けません（{exc.strerror or '不明'}）。空き容量と権限を確かめてください"
    code, _ = launchctl("bootstrap", target.rpartition("/")[0], str(plist))
    return "" if code == 0 else "更新の仕事を始められません"
