"""systemd のユニットの指示書を、そのまま macOS の常駐（launchd）として動かす。

機能の側（アプリ・llama.cpp）は Linux と同じ指示書を書き、同じ語で操作する。ここは読み替えだけをする。
扱うのは ControlDeck が書いた .service（利用者の常駐）と、決めた時刻に 1 回だけ動く予約（timer）。機械全体の常駐は扱わない。

- 指示書・plist・状態は ControlDeck のデータの中に置く。~/Library/LaunchAgents に置くのは、自動起動を入にしたものの plist だけ（切にすると消える）。
- 名前には置き場所の印を入れる。同じ Mac で 2 つの写しや試験が動いても、互いの常駐に触れない。
- 続けて落ちたら諦める決まり（StartLimit*）は launchd に無いので、起動の直前に sh が回数を見る。諦めると failed の印を残して正常終了し、
  「異常終了のときだけ起動し直す」設定の launchd はそこで止まる。sh は最後に exec で本体へ替わるので、pid は本体のもの。
- 諦めない指示書（StartLimitIntervalSec=0）は数えず、起動し直す間隔も指示書の RestartSec にする（ほかは launchd の既定の 10 秒のまま）。
- launchctl の代わりの命令（CONTROL_DECK_LAUNCHCTL）は、登録（bootstrap）に渡された plist を書き換えてよい（例: 隔離の中で動かす形にする）。
  書き換えられた物と、諦めない形（StartLimitIntervalSec=0）の物は、登録に成功した後のその plist の写し
  （state/<名前>/registered.plist）だけを自動起動に置く。指示書から作っただけの物は置かない
  （登録に失敗した・作った直後に電源が落ちたとき、書き換えを通っていない形でログイン時に起きてしまう）。
  諦めない形で、まだ登録に成功していない物の自動起動を入にすると、印だけを残し、最初に登録できたときに置く。
  ほかのふつうの常駐（アプリ・モデル）の自動起動は、指示書から作る（起動したことが無くても入にでき、設定を変えれば次のログインに効く）。
"""
from __future__ import annotations

import hashlib
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

import psutil

from app.platforms.base import processes

_NAME = re.compile(r"(cdapp-[A-Za-z0-9@_.-]+|control-deck-model-share)\.service")
NOT_FOUND = 113      # launchctl print の「登録が無い」。ほかの失敗は「読めない」で、止まっている印ではない
UNREADABLE = "常駐の状態を読めません。少し待ってやり直してください"
_LAUNCHCTL = os.environ.get("CONTROL_DECK_LAUNCHCTL") or "/bin/launchctl"       # 変えるのは試験と、登録する仕事も隔離する Mac だけ

# $1 状態の置き場  $2 数える秒数  $3 上限（0 なら数えない）  $4 作業フォルダ  $5 起動前の処理  $6… 本体
# 作業フォルダへは、数えた後にここで移る。launchd の WorkingDirectory に任せると、無いときに sh の前で失敗し、回数を数えられず 10 秒ごとに続く。
_GUARD = r"""
state="$1" window="$2" burst="$3" cwd="$4" before="$5"; shift 5
now=$(/bin/date +%s)
if [ "$burst" -gt 0 ]; then
  recent=$( { [ -f "$state/starts" ] && /usr/bin/awk -v t="$((now - window))" '$1 > t' "$state/starts"; } || true)
  count=$(printf '%s' "$recent" | /usr/bin/grep -c . || true)
  if [ "$count" -ge "$burst" ]; then : > "$state/failed"; echo "続けて起動に失敗したため、起動し直すのをやめました" >&2; exit 0; fi
  { [ -z "$recent" ] || printf '%s\n' "$recent"; echo "$now"; } > "$state/starts"
fi
if [ -n "$cwd" ]; then cd -- "$cwd" || { echo "作業フォルダがありません: $cwd" >&2; exit 1; }; fi
if [ -n "$before" ]; then /bin/sh -c "$before" || exit 1; fi
exec "$@"
"""

# 起動の命令を 1 回動かし、終了コードを残す。成功したら、命令が切り離したプロセスがいる間だけ居続ける（launchd からは 1 つの常駐に見える）。
# pgrep は自分の先祖を数えないので、引数に同じ語を持つこの sh は当たらない。
# $1 結果の置き場  $2 残るプロセスの引数の形（正規表現）  $3… 命令
_HOLD = r"""
result="$1" left="$2"; shift 2
"$@"
code=$?
echo "$code" > "$result.part" && /bin/mv "$result.part" "$result"
[ "$code" -eq 0 ] || exit 0
while /usr/bin/pgrep -U "$(/usr/bin/id -u)" -f -- "$left" > /dev/null; do /bin/sleep 3; done
"""


def _left_pids(left: str) -> list[int]:
    """切り離されて残ったプロセス（引数の 1 つが left とちょうど同じ、自分の利用者のもの）。"""
    return [proc.pid for proc in processes("cmdline", "uids")
            if left in (proc.info["cmdline"] or [])[1:] and proc.info["uids"] and proc.info["uids"].real == os.getuid()]


def _end_tree(pids: list[int], grace: float) -> None:
    """プロセスと、その子孫を止める。先に親へ頼み（子の後始末は親がする）、親が終わっても残ったものを順に強く止める。"""
    parents, rest = [], []
    for pid in pids:
        try:
            parent = psutil.Process(pid)
            rest.extend(parent.children(recursive=True))
            parent.terminate()
            parents.append(parent)
        except (psutil.Error, OSError):
            continue
    _, alive = psutil.wait_procs(parents, timeout=grace)
    rest = [*alive, *rest]
    for wait, stop in ((3, psutil.Process.terminate), (5, psutil.Process.kill)):
        for proc in rest:
            try:
                stop(proc)
            except (psutil.Error, OSError):
                continue
        _, rest = psutil.wait_procs(rest, timeout=wait)


def launchctl(*args: str, timeout: float = 10) -> tuple[int, str]:
    try:
        done = subprocess.run([_LAUNCHCTL, *args], capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return done.returncode, (done.stdout or done.stderr).strip()


def registered() -> list[tuple[int | None, str, str]] | None:
    """利用者の登録の (動いていれば pid, 前回の終了コード, 名前)。読めなければ None。
    launchctl list は、隔離（sandbox）の中で動く本体からは失敗する（2026-12-28 実測）ので使わない。"""
    code, out = launchctl("print", f"gui/{os.getuid()}")
    rows = re.findall(r"^\t\t\s*(\d+)\s+(\S+)\s+(\S+)$", out, re.MULTILINE)
    return [(int(pid) or None, status, label) for pid, status, label in rows] if code == 0 else None


_CLEAN_SIGNALS = ("1", "2", "13", "15")      # systemd が正常な終わりとみなす合図（HUP・INT・PIPE・TERM）


def describe(out: str) -> dict[str, str]:
    """launchctl print の答えを systemd の語にする。空なら、動いていない。"""
    values = {"ActiveState": "inactive", "SubState": "dead", "MainPID": "0", "ExecMainStatus": "0", "NRestarts": "0", "ActiveEnterTimestamp": ""}
    found = dict(re.findall(r"^\t(pid|runs|state|last exit code|last terminating signal) = (.+)$", out, re.MULTILINE))
    pid, runs = found.get("pid", ""), found.get("runs", "")
    values["NRestarts"] = str(max(0, int(runs) - 1)) if runs.isdigit() else "0"
    ended = re.match(r"\d+", found.get("last exit code", ""))
    killed = re.search(r": (\d+)$", found.get("last terminating signal", ""))
    if ended:
        values["ExecMainStatus"] = ended.group(0)
    elif killed and killed.group(1) not in _CLEAN_SIGNALS:
        values["ExecMainStatus"] = killed.group(1)
    if pid.isdigit():
        values.update(ActiveState="active", SubState="running", MainPID=pid)
        try:
            values["ActiveEnterTimestamp"] = time.strftime("%a %Y-%m-%d %H:%M:%S %Z", time.localtime(psutil.Process(int(pid)).create_time()))
        except (psutil.Error, OSError):
            pass
    elif found.get("state") in ("spawn scheduled", "waiting"):
        values.update(ActiveState="activating", SubState="auto-restart" if values["NRestarts"] != "0" or values["ExecMainStatus"] != "0" else "start")
    elif values["ExecMainStatus"] != "0":
        values.update(ActiveState="failed", SubState="failed")
    return values


def outputs(out: str) -> list[Path]:
    """launchctl print の答えにある、標準出力と標準エラーの行き先。"""
    return [Path(item) for item in dict.fromkeys(re.findall(r"^\tstd(?:out|err) path = (.+)$", out, re.MULTILINE)) if item != "/dev/null"]


def _value(text: str) -> str:
    """systemd の %% と $$ を元に戻す。ほかの % の置き換えは使っていないので、あれば断る。"""
    plain = text.replace("%%", "\0")
    if "%" in plain:
        raise ValueError("この指示書の % の置き換えには未対応です")
    return plain.replace("\0", "%").replace("$$", "$")


def _argv(text: str) -> list[str]:
    return [_value(item) for item in shlex.split(text)]


def parse(content: str) -> dict:
    """指示書から、launchd に要るものだけを取り出す。"""
    out: dict = {"before": [], "argv": [], "env": {}, "cwd": None, "restart": "no", "stop": 20, "burst": 5, "interval": 10, "pause": 10,
                 "stdout": None, "stderr": None}
    for raw in content.splitlines():
        key, sep, value = raw.strip().partition("=")
        if not sep or key.startswith(("#", ";", "[")):
            continue
        if key == "ExecStart":
            out["argv"] = _argv(value)
        elif key == "ExecStartPre":
            out["before"].append(_argv(value))
        elif key == "Environment":
            for item in _argv(value):
                name, _, setting = item.partition("=")
                out["env"][name] = setting
        elif key == "WorkingDirectory":
            out["cwd"] = _value(value.replace('\\"', '"').replace("\\\\", "\\"))
        elif key == "Restart":
            out["restart"] = value
        elif key in ("TimeoutStopSec", "StartLimitBurst", "StartLimitIntervalSec", "RestartSec"):
            out[{"TimeoutStopSec": "stop", "StartLimitBurst": "burst", "StartLimitIntervalSec": "interval", "RestartSec": "pause"}[key]] = int(value)
        elif key in ("StandardOutput", "StandardError") and value.startswith("append:"):
            out["stdout" if key == "StandardOutput" else "stderr"] = value.removeprefix("append:")
    if not out["argv"]:
        raise ValueError("起動するものが書かれていません")
    return out


def plist(label: str, unit: dict, state: Path) -> dict:
    counted = unit["restart"] == "on-failure" and unit["interval"] > 0      # 0 は「数えない＝諦めない」
    before = " && ".join(shlex.join(item) for item in unit["before"])
    guard = [str(state), str(unit["interval"]), str(unit["burst"] if counted else 0), unit["cwd"] or "", before]
    data: dict = {
        "Label": label, "RunAtLoad": True, "ProcessType": "Interactive", "ExitTimeOut": unit["stop"],
        "ProgramArguments": ["/bin/sh", "-c", _GUARD, label, *guard, *unit["argv"]],
        "EnvironmentVariables": unit["env"],
        # always / on-success は launchd の形に合わせる。no は起動し直さない
        "KeepAlive": {"on-failure": {"SuccessfulExit": False}, "always": True, "on-success": {"SuccessfulExit": True}}.get(unit["restart"], False),
    }
    if unit["interval"] == 0:
        data["ThrottleInterval"] = unit["pause"]
    for key, value in (("StandardOutPath", unit["stdout"]), ("StandardErrorPath", unit["stderr"])):
        if value:
            data[key] = value
    return data


class Units:
    def __init__(self, directory: Path, agents: Path):
        self.directory, self.agents = directory, agents
        self.domain = f"gui/{os.getuid()}"
        self.mark = hashlib.sha256(str(directory).encode()).hexdigest()[:8]

    def label(self, name: str) -> str:
        return f"com.controldeck.unit.{self.mark}.{name.removesuffix('.service')}"

    def _agent(self, name: str) -> Path:
        return self.agents / f"{self.label(name)}.plist"

    def _state(self, name: str) -> Path:
        return self.directory / "state" / name.removesuffix(".service")

    def _look(self, name: str) -> tuple[bool, str | None]:
        """(読めたか, 登録の様子)。読めて None なら、登録が無い（＝止まっている）。1 度も起動していない物は、読めなくても止まっている。"""
        code, out = launchctl("print", f"{self.domain}/{self.label(name)}")
        return code in (0, NOT_FOUND) or not (self._state(name) / "launchd.plist").is_file(), out if code == 0 else None

    def _print(self, name: str) -> str | None:
        return self._look(name)[1]

    def _write(self, name: str) -> Path:
        state = self._state(name)
        state.mkdir(parents=True, exist_ok=True)
        unit = parse((self.directory / name).read_text(encoding="utf-8"))
        path = state / "launchd.plist"
        path.write_bytes(plistlib.dumps(plist(self.label(name), unit, state)))
        path.chmod(0o600)               # 環境変数に鍵が入ることがある
        return path

    def start(self, name: str) -> tuple[bool, str]:
        readable, out = self._look(name)
        if not readable:                # 動いているかもしれない。もう 1 つ起こさない
            return False, UNREADABLE
        if out is not None and re.search(r"^\tpid = \d+", out, re.MULTILINE):
            return True, ""
        if out is not None:             # 登録は残っているが動いていない。新しい中身で登録し直す
            ok, reason = self.stop(name)
            if not ok:
                return ok, reason
        source = self._write(name)
        asked = source.read_bytes()
        code, out = launchctl("bootstrap", self.domain, str(source))
        if code != 0:                   # 登録できなかった物は、自動起動へ置かない（前に登録できた写しは、そのまま残す）
            return False, f"起動できません: {out}"
        try:
            # 代わりの命令（CONTROL_DECK_LAUNCHCTL）は、登録のときに plist を書き換えることがある。書き換えられた物と、
            # 諦めない形の物は、登録できた後の中身を残す。ほかは指示書から作れば同じ物なので、写しは持たない。
            loaded = source.read_bytes()
            if loaded != asked or self._guarded(name):
                self._put(loaded, self._registered(name))
            else:
                self._registered(name).unlink(missing_ok=True)
            if self._agent(name).is_file() or self._wish(name).is_file():
                self.enable(name, True)
        except OSError as exc:
            return False, f"起動しましたが、ログイン時の起動の写しを置けません: {exc}"
        return True, ""

    def _guarded(self, name: str) -> bool:
        """諦めない形（StartLimitIntervalSec=0）の指示書か。この形の物は、登録に成功した写しだけを自動起動に置く。"""
        try:
            return parse((self.directory / name).read_text(encoding="utf-8"))["interval"] == 0
        except (OSError, ValueError):
            return False

    def _registered(self, name: str) -> Path:
        """登録に成功した plist の写し。自動起動に置くのは、これだけ。"""
        return self._state(name) / "registered.plist"

    def _wish(self, name: str) -> Path:
        """まだ登録に成功していないうちに、自動起動を入にした印。最初に登録できたときに置く。"""
        return self._state(name) / "autostart-wanted"

    @staticmethod
    def _put(content: bytes, target: Path) -> None:
        """途中で止まっても、半端な物や別の中身が残らないように置き換える。"""
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f".{target.name}.part")
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, target)

    def stop(self, name: str) -> tuple[bool, str]:
        if self._look(name) == (True, None):
            return True, ""
        limit = 25
        try:
            limit += parse((self.directory / name).read_text(encoding="utf-8"))["stop"]
        except (OSError, ValueError):
            pass
        launchctl("bootout", f"{self.domain}/{self.label(name)}", timeout=limit)
        until = time.monotonic() + limit
        while (seen := self._look(name)) != (True, None):        # 消える前に登録し直すと断られる。読めない間は、止まったとみなさない
            if time.monotonic() > until:
                return False, "止まりませんでした" if seen[0] else UNREADABLE
            time.sleep(0.2)
        return True, ""

    def enable(self, name: str, enabled: bool) -> tuple[bool, str]:
        agent = self._agent(name)
        if not enabled:
            agent.unlink(missing_ok=True)
            self._wish(name).unlink(missing_ok=True)
            return True, ""
        registered = self._registered(name)
        if registered.is_file():
            # 登録のときに書き換えられた物・諦めない形の物: 登録に成功した写しだけを置く（作り直すと、書き換えを通っていない形で起きる）
            self._put(registered.read_bytes(), agent)
        elif self._guarded(name):
            # 諦めない形なのに、登録に成功した写しがまだ無い: 書き換えられる物かが分からない。印だけ残し、最初に登録できたときに置く
            self._state(name).mkdir(parents=True, exist_ok=True)
            self._wish(name).touch()
            return True, ""
        else:
            # ふつうの常駐: 指示書から作る（起動したことが無くても、止めて設定を変えた後でも、次のログインはこの形）
            self._put(self._write(name).read_bytes(), agent)
        self._wish(name).unlink(missing_ok=True)
        return True, ""

    def refresh(self) -> None:
        """指示書が変わった・消えたあとの後始末（daemon-reload）。動いているものには触れない。

        自動起動が入の物は、置いてある plist をそろえ直す: 登録に成功した写しがあればそれ、ふつうの常駐は指示書から作り直す。
        諦めない形で写しの無い物は、作り直さない（登録を通っていない物を置かない）。"""
        for state in (self.directory / "state").glob("*"):
            name = f"{state.name}.service"
            if not (self.directory / name).is_file():
                if self._look(name) == (True, None):
                    self._agent(name).unlink(missing_ok=True)
                    shutil.rmtree(state, ignore_errors=True)
            elif self._agent(name).is_file() and (self._registered(name).is_file() or not self._guarded(name)):
                self.enable(name, True)

    def forget_failure(self, name: str) -> None:
        for item in ("starts", "failed"):
            (self._state(name) / item).unlink(missing_ok=True)

    def timer(self, name: str, argv: list[str], cwd: str, at: datetime) -> tuple[bool, str]:
        """決めた時刻に 1 回動く予約。ログインし直しても残るよう、自動起動の置き場にも置く（年は指定できないので、動いた側が消す）。"""
        self.timer_cancel(name)
        local = at.astimezone()
        env = {key: os.environ[key] for key in ("HOME", "PATH", "LANG", "TMPDIR", "CONTROL_DECK_CONFIG") if key in os.environ}
        self.agents.mkdir(parents=True, exist_ok=True)
        agent = self._agent(name)
        agent.write_bytes(plistlib.dumps({
            "Label": self.label(name), "ProgramArguments": argv, "WorkingDirectory": cwd, "EnvironmentVariables": env,
            "StartCalendarInterval": {"Month": local.month, "Day": local.day, "Hour": local.hour, "Minute": local.minute}}))
        agent.chmod(0o600)
        code, out = launchctl("bootstrap", self.domain, str(agent))
        if code != 0:
            agent.unlink(missing_ok=True)
        return code == 0, "" if code == 0 else f"予約できません: {out}"

    def timer_cancel(self, name: str) -> None:
        self._agent(name).unlink(missing_ok=True)
        if self._print(name) is not None:
            launchctl("bootout", f"{self.domain}/{self.label(name)}")       # 動いている予約から呼ぶと、ここで自分も終わる

    # ---- 1 回の命令が切り離して残すプロセスを、常駐として持つ（systemd の oneshot + RemainAfterExit に当たる） ----
    def hold(self, name: str, argv: list[str], *, env: dict[str, str], log: Path, timeout: int, left: str) -> tuple[int, str]:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", left):          # 下で pgrep の正規表現に入る
            raise ValueError("残るプロセスの目印が不正です")
        self.release(name, left)
        state = self._state(name)
        state.mkdir(parents=True, exist_ok=True)
        result = state / "result"
        result.unlink(missing_ok=True)
        path = state / "launchd.plist"
        path.write_bytes(plistlib.dumps({
            "Label": self.label(name), "RunAtLoad": True, "ProcessType": "Interactive", "ExitTimeOut": 30, "Umask": 0o077,
            "ProgramArguments": ["/bin/sh", "-c", _HOLD, name, str(result), f" {left}( |$)", *argv],
            "EnvironmentVariables": env, "StandardOutPath": str(log), "StandardErrorPath": str(log)}))
        path.chmod(0o600)
        code, out = launchctl("bootstrap", self.domain, str(path))
        if code != 0:
            return 1, f"起動できません: {out}"
        until = time.monotonic() + timeout
        while not result.is_file():
            if time.monotonic() > until:
                self.release(name, left)
                return 1, "時間内に起動しませんでした"
            if self._print(name) is None and not result.is_file():       # 起動の途中で止められた
                return 1, "起動を止めました"
            time.sleep(0.3)
        return int(result.read_text(encoding="ascii").strip() or 1), ""

    def held(self, name: str, left: str) -> bool:
        return bool(_left_pids(left)) or bool(re.search(r"^\tpid = \d+", self._print(name) or "", re.MULTILINE))

    def owns(self, left: str, pid: int) -> bool:
        """pid が、left を引数に持つ自分のプロセスか、その子孫か。"""
        roots = set(_left_pids(left))
        return pid in roots or any(parent.pid in roots for parent in psutil.Process(pid).parents())

    def release(self, name: str, left: str) -> None:
        out = self._print(name)
        if out is not None:
            pid = re.search(r"^\tpid = (\d+)", out, re.MULTILINE)
            tree = []
            if pid:
                try:
                    tree = [child.pid for child in psutil.Process(int(pid.group(1))).children(recursive=True)]
                except (psutil.Error, OSError):
                    pass
            launchctl("bootout", f"{self.domain}/{self.label(name)}", timeout=40)
            _end_tree(tree, 20)
            until = time.monotonic() + 10
            while self._print(name) is not None and time.monotonic() < until:
                time.sleep(0.2)
        _end_tree(_left_pids(left), 30)

    def show(self, name: str) -> dict[str, str]:
        readable, out = self._look(name)
        values = describe(out or "")
        if not readable:
            values.update(ActiveState="unknown", SubState="unknown")
        elif values["ActiveState"] != "active" and (self._state(name) / "failed").is_file():
            values.update(ActiveState="failed", SubState="failed")
        return {**values, "WorkingDirectory": self._loaded_folder(out or ""),
                "LoadState": "loaded" if out is not None or (self.directory / name).is_file() else "not-found",
                "UnitFileState": "enabled" if self._agent(name).is_file() else "disabled"}

    @staticmethod
    def _loaded_folder(out: str) -> str:
        """いま登録されている物の作業フォルダ（分からなければ空）。launchd の答えから読む。"""
        found = re.search(r"^\tworking directory = (.+)$", out, re.MULTILINE)
        return found.group(1).strip() if found else ""

    def names(self) -> list[str]:
        """動いている・自動起動が入・諦めたままの常駐（systemctl list-units に当たる。止めてあるだけの物は出ない）。"""
        prefix = self.label("")
        labels = [label for _, _, label in registered() or ()] + [item.stem for item in self.agents.glob(f"{prefix}*.plist")]
        gave_up = [item.parent.name for item in (self.directory / "state").glob("*/failed")]
        return sorted({f"{name}.service" for name in [label.removeprefix(prefix) for label in labels if label.startswith(prefix)] + gave_up})

    def logs(self, name: str) -> list[Path]:
        """最後に起動したときの、標準出力と標準エラーの行き先。"""
        try:
            data = plistlib.loads((self._state(name) / "launchd.plist").read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException):
            return []
        return [Path(data[key]) for key in ("StandardOutPath", "StandardErrorPath") if data.get(key)]

    def crashes(self, since: float) -> list[dict]:
        """異常に終わった常駐。launchd は終わった時刻を残さないので、諦めた印の時刻か、起動し直された今のプロセスの始まりで言う。"""
        found = []
        for name in self.names():
            values, gave_up = self.show(name), self._state(name) / "failed"
            try:
                if values["ActiveState"] == "failed" and gave_up.is_file():
                    at, message = gave_up.stat().st_mtime, "続けて起動に失敗したため、起動し直すのをやめました"
                elif values["ActiveState"] == "failed":
                    at = (self._state(name) / "launchd.plist").stat().st_mtime
                    message = f"異常に終わりました（{values['ExecMainStatus']}。時刻は最後に起動した時）"
                elif values["MainPID"] != "0" and values["NRestarts"] != "0" and values["ExecMainStatus"] != "0":
                    at = psutil.Process(int(values["MainPID"])).create_time()
                    message = f"異常に終わり（{values['ExecMainStatus']}）、起動し直しました（計 {values['NRestarts']} 回）"
                else:
                    continue
            except (psutil.Error, OSError):
                continue
            if at >= since:
                found.append({"ts": at, "unit": name, "kind": "failed", "message": message})
        return found

    def command(self, *args: str) -> tuple[int, str, str]:
        """systemctl と同じ引数を受ける。(終了コード, 標準出力, 標準エラー)。"""
        verb, rest = args[0], [item for item in args[1:] if not item.startswith("-")]
        if verb == "is-system-running":
            return 0, "running\n", ""
        if verb == "daemon-reload":
            self.refresh()
            return 0, "", ""
        name = rest[-1] if rest else ""
        if verb == "show" and not _NAME.fullmatch(name):
            return 0, "LoadState=not-found\nActiveState=inactive\n", ""
        if not _NAME.fullmatch(name):
            return 1, "", "macOS では AONEXIS が作った常駐（.service）だけを操作できます"
        if verb == "show":
            wanted = next((item.partition("=")[2].split(",") for item in args if item.startswith("--property=")), None)
            return 0, "".join(f"{key}={value}\n" for key, value in self.show(name).items() if wanted is None or key in wanted), ""
        if verb == "is-active":
            state = self.show(name)["ActiveState"]
            return (0 if state == "active" else 3), f"{state}\n", ""
        if verb == "reset-failed":
            self.forget_failure(name)
            return 0, "", ""
        if verb == "kill":
            code, out = launchctl("kill", "SIGKILL", f"{self.domain}/{self.label(name)}")
            return (0, "", "") if code == 0 else (1, "", out)
        if verb in ("start", "restart", "enable") and not (self.directory / name).is_file():
            return 5, "", f"{name} がありません"
        if verb in ("enable", "disable"):
            ok, reason = self.enable(name, verb == "enable")
            if ok and "--now" in args:
                ok, reason = self.start(name) if verb == "enable" else self.stop(name)
        elif verb in ("start", "stop", "restart"):
            ok, reason = (True, "") if verb == "start" else self.stop(name)
            if ok and verb != "stop":
                ok, reason = self.start(name)
        else:
            return 1, "", f"macOS では {verb} に未対応です"
        return (0 if ok else 1), "", reason
