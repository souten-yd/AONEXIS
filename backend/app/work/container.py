"""箱を 1 回動かす部品（仕事 box.py と、支度 prepare.py が使う）。

- 書けるのは作業場所の写しと、箱の `/tmp` だけ。通信は無い。packages のときだけ、部品の配布元への関所（egress_proxy）を CLI の箱と同じ道でつなぐ。
- 作業場所は、どの箱の中でも同じ名前（ROOM）で見せる。支度で作った venv は中に自分の道を書くので、場所が変わると壊れるため。
  名前を変えて見せられない macOS では、箱の道具（mac_tool）が引数と環境変数の中の名前を、実際の場所へ直す。
- 使っている置き場は、持ち主が錠を持つ。AONEXIS が落ちて残った箱と置き場は、錠が外れているので見分けて消せる（sweep）。
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from app.commander import team_bundle
from app.config import data_dir
from app.maintenance import cli_box, sandbox
from app.platforms import host

logger = logging.getLogger("control_deck.work")

ROOM = Path("/aonexis-work")              # 箱の中での作業場所
TAIL = 8 * 1024
LOG_HEAD, LOG_REST = 32 * 1024 ** 2, 4 * 1024 ** 2         # 記録はここまで。超えたら途中を省き、最後の分を残す
PIDS = 4096
OVERTIME = 60                             # この機械の側が落ちても、箱が自分で終わるまでの余り（秒）
TOOLS_SECONDS, RETRY_SECONDS = 600, 30    # 道具の版の覚え。箱を起こせなかったときは早く調べ直す
TOOLS = {"python": "python3 --version", "node": "node --version", "npm": "npm --version", "uv": "uv --version", "git": "git --version",
         "gcc": "gcc --version", "clang": "clang --version", "make": "make --version", "cmake": "cmake --version", "cargo": "cargo --version",
         "go": "go version", "java": "java -version", "tmux": "tmux -V", "ffmpeg": "ffmpeg -version", "chrome": "google-chrome --version"}
_PROBE = """
import concurrent.futures, json, re, shutil, subprocess, sys
def ask(item):
    words = item[1].split()
    if not shutil.which(words[0]):
        return item[0], ""
    try:
        done = subprocess.run(words, capture_output=True, text=True, errors="replace", timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return item[0], ""
    found = re.search(r"\\d+(\\.\\d+)+", done.stdout + done.stderr)
    return item[0], found.group(0) if found and not done.returncode else ""
with concurrent.futures.ThreadPoolExecutor(8) as pool:
    print(json.dumps({name: version for name, version in pool.map(ask, json.loads(sys.argv[1]).items()) if version}))
"""
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_probing = threading.Lock()
_probed: tuple[float, dict[str, str], str] | None = None       # (いつまで, 道具の版, 使えない理由)
_swept = False
T = TypeVar("T")


class Refused(Exception):
    """動かせなかった（コマンドの失敗ではない）。code は約束の文書の error の code。tail は、そうなるまでの出力の終わり。"""

    def __init__(self, code: str, message: str, tail: str = "") -> None:
        super().__init__(message)
        self.code, self.tail = code, tail


async def surely(work: Awaitable[T], undo: Callable[[T], Any] | None = None) -> T:
    """途中で取り消されても最後まで済ませ、それから取り消す（thread は途中で止められず、置いていくと後片付けとぶつかる）。
    undo は、取り消しのために受け取れなかった結果（置き場・枠）を手放す関数。"""
    task, canceled = asyncio.ensure_future(work), None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as exc:
            canceled = exc
    if canceled is not None:
        if not task.cancelled() and task.exception() is not None:
            logger.warning("取り消しの途中の処理に失敗しました: %s", type(task.exception()).__name__)
        elif undo is not None and not task.cancelled():
            undo(task.result())
        raise canceled
    return task.result()


# ---------------------------------------------------------------- 置き場

_drive: ContextVar[Path | None] = ContextVar("work_drive", default=None)       # この仕事の箱の写しと支度を置く外付けのフォルダ。None なら内蔵


def drive(local_only: bool) -> Path | None:
    """箱の写しと支度は、書き換えが多く作り直せるので、選んである外付けへ。守る資料・リンクを置けない外付け（exFAT など）のときは内蔵（None）。"""
    from app import external_drive
    from app.addons import inbox

    # 同じ外付けを使う、別の data（検証用）の物と混ぜない
    folder = inbox.scratch(f"work-{hashlib.sha256(str(data_dir().resolve()).encode()).hexdigest()[:8]}", local_only=local_only)
    link = folder / f".link-{secrets.token_hex(5)}" if folder else None
    try:
        if link:
            external_drive.on_drive(str(folder), os.symlink, ".", link)
            external_drive.on_drive(str(folder), link.unlink)
    except OSError:
        return None
    return folder


@contextlib.contextmanager
def placed(on: Path | None) -> Iterator[None]:
    """この中の箱の写しと支度を、on（drive の答え）に置く。"""
    token = _drive.set(on)
    try:
        yield
    finally:
        _drive.reset(token)


def root(*parts: str) -> Path:
    on = _drive.get() if parts and parts[0] in ("box", "prepare") else None
    path = on.resolve().joinpath(*parts) if on else data_dir().resolve().joinpath("work", *parts)          # 実際の場所（箱の守りも、支度の中の道の書き換えも、これと見くらべる）
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def lock(path: Path, kind: int = fcntl.LOCK_EX) -> int | None:
    """錠を取る。ほかが持っていれば待たずに None。返す番号を閉じると外れる（プロセスが落ちても外れる）。"""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def remove(path: Path) -> None:
    from app.skills.scan.box import wipe

    shutil.rmtree(path, ignore_errors=True)
    wipe(path)                            # 書けない印の付いた物・箱の uid の持ち物が残ったとき


class Place:
    """箱 1 つぶんの置き場: tree（作業場所の写し）・side（箱から見えない物）・tmp（箱の /tmp）。"""

    def __init__(self) -> None:
        self.id = secrets.token_hex(5)
        self.dir = root("box") / self.id
        self.tree, self.side, self.tmp = self.dir / "tree", self.dir / "side", self.dir / "tmp"
        for folder in (self.dir, self.tree, self.side, self.tmp):
            folder.mkdir(mode=0o700)
        (self.tmp / "home").mkdir(mode=0o700)
        self._lock = lock(self.dir / "lock")
        self.port = 0                     # 関所の番号（この機械の 127.0.0.1 を箱と分け合う OS だけ。使い終わったら戻す）

    def close(self) -> None:
        remove(self.dir)
        if self._lock is not None:
            os.close(self._lock)
            self._lock = None


def _name(place_id: str) -> str:
    """箱の名前。別の data（検証用・試験）の箱と取り違えない印を入れる。"""
    return f"cd-work-{hashlib.sha256(str(root()).encode()).hexdigest()[:6]}-{place_id}"


def sweep_once() -> None:
    """このプロセスで初めて動かすときに 1 度だけ片付ける（貸していない機械には、定期の掃除が無い）。"""
    global _swept
    with _probing:
        if not _swept:
            _swept = True
            sweep()


def sweep() -> None:
    """落ちた AONEXIS が残した箱と置き場を、内蔵と外付けの両方で片付ける。"""
    for on in {None, drive(False)}:
        with placed(on):
            _sweep_boxes()


def _sweep_boxes() -> None:
    for folder in root("box").iterdir():
        with contextlib.suppress(OSError):
            if time.time() - folder.stat().st_mtime < 60:         # 作っている途中（錠を取る前）
                continue
            held = lock(folder / "lock")
            if held is not None:
                _drop(folder.name)
                remove(folder)
                os.close(held)


# ---------------------------------------------------------------- 作業場所の写し

def _bare(source: Path) -> bool:
    return (source / "HEAD").is_file() and (source / "objects").is_dir()


def objects_of(source: Path) -> list[Path]:
    """source の中身（objects）の場所。別のリポジトリから借りている分も。"""
    bare = _bare(source)
    found = [Path(team_bundle._line(source, "rev-parse", "--path-format=absolute", "--git-path", "objects", bare=bare)).resolve()]  # noqa: SLF001
    for place in found:                                           # 見つけながら増える
        with contextlib.suppress(OSError):
            for line in (place / "info" / "alternates").read_text(encoding="utf-8").splitlines():
                more = (place / line).resolve()
                if line and not line.startswith("#") and more not in found:
                    found.append(more)
    return [place for place in found if place.is_dir()]


def empty_repo(folder: Path, commit: str, objects: list[Path], *options: str) -> None:
    """folder に、中身を objects から借りる（写さない）空のリポジトリを作る。"""
    kind = ("--object-format=sha256",) if len(commit) == 64 else ()
    team_bundle._git(folder, "init", "--quiet", "--template=", *kind, *options, ".")  # noqa: SLF001
    info = folder / ("" if "--bare" in options else ".git") / "objects" / "info"
    info.mkdir(exist_ok=True)
    (info / "alternates").write_bytes(b"".join(os.fsencode(place) + b"\n" for place in objects))


def checkout(source: Path, commit: str, tree: Path, objects: list[Path]) -> None:
    """commit の使い捨ての clone を tree へ置く。中身は借りるだけなので、箱の中から元のリポジトリは変えられない。"""
    if not team_bundle.valid_commit(commit) or not team_bundle.has_commit(source, commit, bare=_bare(source)):
        raise team_bundle.GitError("頼まれたコミットが、この機械にありません")
    empty_repo(tree, commit, objects, "-b", "work")
    team_bundle._git(tree, "update-ref", "refs/heads/work", commit)  # noqa: SLF001
    team_bundle._git(tree, "reset", "--hard", "--quiet")  # noqa: SLF001


# ---------------------------------------------------------------- 記録

def readable(raw: bytes) -> str:
    """画面と JSON に出せる文（色の指定と制御文字を除く）。"""
    text = _ANSI.sub("", raw.decode("utf-8", "replace")).replace("\r\n", "\n").replace("\r", "\n")
    return _CONTROL.sub("", text)


def tail_of(path: Path) -> str:
    """書いている途中の記録の終わり。"""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, os.fstat(stream.fileno()).st_size - TAIL))
            return readable(stream.read(TAIL))
    except OSError:
        return ""


class Log:
    """出力の記録。頭と終わりを残し、大きすぎる途中は省く。"""

    def __init__(self, path: Path) -> None:
        self._file = open(path, "wb", buffering=0)  # noqa: SIM115 - close で閉じる
        self._size = self._dropped = self._kept = 0
        self._rest: deque[bytes] = deque()
        self._last = b""

    def add(self, chunk: bytes) -> None:
        self._last = (self._last + chunk)[-TAIL:]
        room = LOG_HEAD - self._size
        if room > 0:
            self._file.write(chunk[:room])
            self._size += len(chunk[:room])
            chunk = chunk[room:]
        if chunk:
            self._rest.append(chunk)
            self._kept += len(chunk)
            while self._kept - len(self._rest[0]) >= LOG_REST:
                gone = len(self._rest.popleft())
                self._kept, self._dropped = self._kept - gone, self._dropped + gone

    def tail(self) -> str:
        return readable(self._last)

    def close(self) -> None:
        if self._file.closed:
            return
        if self._dropped:
            self._file.write(f"\n…（記録が大きいため、途中の {self._dropped:,} バイトを省きました）…\n".encode())
        for chunk in self._rest:
            self._file.write(chunk)
        self._file.close()


# ---------------------------------------------------------------- 箱

def _own_tools() -> tuple[list[Path], list[str]]:
    """OS の決まった場所の外にある道具: (箱に見せる物, PATH に足す場所)。この AONEXIS が使う Python と、利用者が入れた Node.js・uv。"""
    def outside(path: Path) -> bool:
        return not any(path.is_relative_to(base) for base in sandbox.BASE_READONLY)

    show, path = [], []
    python = Path(sys.base_prefix).resolve()
    if outside(python):
        show, path = [python], [str(python / "bin")]
    node = Path(shutil.which("node") or "/usr/bin/node").resolve()
    if outside(node) and (node.parent.parent / "lib" / "node_modules" / "npm").is_dir():
        show.append(node.parent.parent)
        path.append(str(node.parent))
    uv = Path(shutil.which("uv") or "/usr/bin/uv")
    if outside(uv):                       # 同じフォルダのほかの道具は見せない
        show.append(uv)
        path.append(str(uv.parent))
    return show, path


@dataclass
class Job:
    """箱の中で動かす 1 つ。"""
    command: list[str]
    timeout: float
    cwd: str = "."
    env: dict[str, str] | None = None
    memory_gb: float = 4
    packages: bool = False
    objects: tuple[Path, ...] = ()                                # 借りている git の中身（読むだけ）
    overlays: tuple[tuple[Path, Path], ...] = ()                  # 支度: (覚えの場所, 箱の中の場所)。書いても覚えは変わらない
    path: tuple[str, ...] = ()                                    # PATH の頭に足す、箱の中の場所


def _compose(place: Place, job: Job) -> list[str]:
    tools, dirs = _own_tools()
    env = {"PATH": ":".join([*job.path, *dirs, sandbox.tool_path()]), "HOME": "/tmp/home", "LANG": os.environ.get("LANG", "C.UTF-8"),
           "GIT_TERMINAL_PROMPT": "0", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
           "npm_config_audit": "false", "npm_config_fund": "false", "npm_config_update_notifier": "false"}
    workdir, command = ROOM / job.cwd, list(job.command)
    if "/" in command[0]:                                         # .venv/bin/python など。探し方が箱の道具ごとに違うので、先に決める
        command[0] = os.path.normpath(workdir / command[0])
    readonly, ports = [*job.objects, *tools], []
    if job.packages:
        command, more, ports = _through_gate(place, command, env)
        readonly += more
    else:                                                         # つながらないのを待たずに、すぐ失敗させる
        env.update(npm_config_offline="true", PIP_NO_INDEX="1", UV_OFFLINE="1", CARGO_NET_OFFLINE="true")
    try:
        argv = sandbox.container_argv(command, workdir=workdir, writable=[], readonly=readonly, overlays=list(job.overlays), env={**env, **(job.env or {})},
                                      name=_name(place.id), network="none", binds=[(place.tree, ROOM), (place.tmp, Path("/tmp"))], ports=ports)
    except sandbox.SandboxError as exc:
        raise Refused("work_box", str(exc)) from exc
    at = argv.index("run") + 1
    memory = f"{max(256, int(job.memory_gb * 1024))}m"
    # --timeout は、この機械の側が落ちて、だれも止めなくなったときのため
    return ["nice", "-n", "10", *argv[:at], "--cap-drop=all", "--security-opt=no-new-privileges", f"--pids-limit={PIDS}", f"--memory={memory}",
            f"--memory-swap={memory}", f"--timeout={int(job.timeout) + OVERTIME}", *argv[at:]]


def _through_gate(place: Place, command: list[str], env: dict[str, str]) -> tuple[list[str], list[Path], list[int]]:
    """部品の配布元だけへ出られる関所を、この箱のために起こす（箱の通信は無いまま。道は cli_box の CLI の箱と同じ）。"""
    try:
        sock = cli_box.ensure_run_egress("packages", place.id, [])
        port = cli_box._free_port() if host.shared_loopback else cli_box.EGRESS_PORT  # noqa: SLF001
    except (cli_box.BoxError, OSError, subprocess.SubprocessError) as exc:
        raise Refused("work_box", f"部品の配布元への道を作れませんでした: {exc}") from exc
    place.port = port
    folder = place.dir / "gate"
    folder.mkdir(mode=0o700)
    shutil.copyfile(Path(cli_box.__file__).with_name("box_forward.py"), folder / "box_forward.py")
    proxy = f"http://127.0.0.1:{port}"
    env.update({name: proxy for name in ("HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy")},
               NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", NODE_USE_ENV_PROXY="1")
    command = [host.box_python, str(folder / "box_forward.py"), "--map", f"{port}={sock}", "--", *command]
    return command, [folder, sock.parent], [port] if host.shared_loopback else []


def _close_gate(place: Place) -> None:
    cli_box._stop_unit(cli_box.run_egress_unit(place.id))  # noqa: SLF001
    shutil.rmtree(cli_box.egress_dir() / f"run-{place.id}", ignore_errors=True)
    cli_box._reserved_ports.discard(place.port)  # noqa: SLF001


def _drop(place_id: str) -> None:
    """箱を止めて消す。無ければ何もしない。"""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run([host.tool("podman") or "podman", "rm", "-f", "-t", "2", _name(place_id)], capture_output=True, timeout=60, check=False)
    if (cli_box.egress_dir() / f"run-{place_id}").is_dir():
        cli_box._stop_unit(cli_box.run_egress_unit(place_id))  # noqa: SLF001
        shutil.rmtree(cli_box.egress_dir() / f"run-{place_id}", ignore_errors=True)


def _host_env() -> dict[str, str]:
    return {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "XDG_RUNTIME_DIR", "LANG", "DBUS_SESSION_BUS_ADDRESS") if os.environ.get(k)}


async def execute(place: Place, job: Job, log: Log) -> int | None:
    """箱の中で動かし、終了コードを返す。時間切れなら None。取り消し・時間切れでは、箱の中の全部が止まってから戻る。"""
    if not host.tool("podman"):
        raise Refused("work_box", "この機械では箱（podman）を使えないので、コマンドを動かしません")
    try:
        argv = await surely(asyncio.to_thread(_compose, place, job))
        starting = asyncio.ensure_future(asyncio.create_subprocess_exec(
            *argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=_host_env(), cwd="/", start_new_session=True))
        try:
            process = await asyncio.shield(starting)              # 起こしている途中の取り消しでも、起きた物を見失わない
            async with asyncio.timeout(job.timeout):
                while chunk := await process.stdout.read(65536):
                    await asyncio.to_thread(log.add, chunk)
                code = await process.wait()
        except TimeoutError:
            return None
        finally:
            await surely(_stop(place, starting))
    finally:
        if job.packages:
            await surely(asyncio.to_thread(_close_gate, place))
    if code == 125:                       # podman（macOS では同じ役の道具）が、箱を起こせなかった印
        raise Refused("work_box", f"箱を起こせませんでした: {log.tail().strip()[-300:]}")
    return code


async def _stop(place: Place, starting: asyncio.Future) -> None:
    """まだ動いていれば止める。"""
    process = await starting
    if process.returncode is not None:
        return
    with contextlib.suppress(ProcessLookupError):
        process.terminate()               # 箱を作っている途中でも伝わるように、道具の側へも合図を送る
    await asyncio.to_thread(_drop, place.id)
    try:
        await asyncio.wait_for(process.wait(), 10)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, 9)
        await asyncio.to_thread(_drop, place.id)
        try:
            await asyncio.wait_for(process.wait(), 10)
        except TimeoutError:              # 出力の口をつかんだままの物がある。待ち続けて、枠を返せなくなるよりよい
            logger.error("箱を止めきれませんでした: %s", _name(place.id))


# ---------------------------------------------------------------- この機械で使えるか

def examine() -> tuple[dict[str, str], str]:
    """箱の中から見える道具の版と、箱を使えない理由（使えれば空）。箱を 1 回起こして確かめ、しばらく覚える。"""
    global _probed
    with _probing:
        if _probed is None or time.monotonic() > _probed[0]:
            try:
                found, reason = _look(), ""
            except Refused as exc:
                found, reason = {}, str(exc)
            _probed = (time.monotonic() + (RETRY_SECONDS if reason else TOOLS_SECONDS), found, reason)
        return _probed[1], _probed[2]


def _look() -> dict[str, str]:
    if not host.tool("podman"):
        raise Refused("work_box", "この機械では箱（podman）を使えないので、コマンドを動かしません")
    place = Place()
    try:
        argv = _compose(place, Job([host.box_python, "-I", "-c", _PROBE, json.dumps(TOOLS)], timeout=60))
        done = subprocess.run(argv, capture_output=True, timeout=90, stdin=subprocess.DEVNULL, env=_host_env(), cwd="/", check=False)
        return json.loads(done.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        said = done.stderr.decode("utf-8", "replace").strip()[-200:] if "done" in locals() else type(exc).__name__
        raise Refused("work_box", f"この機械では箱を起こせません: {said}") from exc
    finally:
        _drop(place.id)
        place.close()
