"""macOS で、裏で動かす 1 回きりの処理と箱を見守る。systemd の一時ユニット・podman の箱と同じ約束を守る。

- 本体（AONEXIS）から切り離して動かすので、本体を起動し直しても処理は続く。
- 終わったら（終わらせたら）、残った子プロセスも全部片付ける。時間・メモリ・プロセスの数の上限を超えたら止める。
- 状態は <置き場>/<名前>.json、出力は <置き場>/<名前>.log。名前の印は置き場所ごとに変え、別の写しの物に触れない。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from app.platforms import seatbelt

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9@_.-]{0,120}")
LOG_MAX = 8 * 1024 * 1024
LOG_KEEP_SECONDS = 30 * 24 * 3600
POLL = 0.5
FULL_EVERY = 10             # 全部のプロセスを調べ直すのは、見回り何回に 1 回か（あとは増えた分だけ）
AUTO_PORTS = 49152          # OS が自動で付ける番号の始まり（net.inet.ip.portrange.first）


class Store:
    def __init__(self, directory: Path):
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.mark = hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:8]

    def path(self, name: str, suffix: str = ".json") -> Path:
        if not NAME.fullmatch(name):
            raise ValueError(f"名前が正しくありません: {name}")
        return self.directory / f"{name}{suffix}"

    def box(self, name: str) -> str:
        """隔離の決まりに入れる印。"""
        return f"{self.mark}.{name}"

    def read(self, name: str) -> dict[str, Any] | None:
        try:
            data = json.loads(self.path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def write(self, name: str, data: dict[str, Any]) -> None:
        path = self.path(name)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}")
        temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        temporary.chmod(0o600)
        os.replace(temporary, path)

    def known(self, name: str) -> bool:
        """名前が正しく、状態か出力が残っているか。"""
        return bool(NAME.fullmatch(name)) and (self.path(name).is_file() or self.path(name, ".log").is_file())

    def recent_units(self) -> list[str]:
        """この Mac が起動してから動かした一時の処理。その前の物は、Mac の再起動で止まっただけなので数えない（systemd では消える）。"""
        import psutil

        found = []
        for name in self.names():
            try:
                if (self.read(name) or {}).get("kind") == "unit" and self.path(name).stat().st_mtime >= psutil.boot_time():
                    found.append(name)
            except OSError:
                continue                 # 見ている間に終わった
        return found

    def names(self) -> list[str]:
        return sorted(p.stem for p in self.directory.glob("[!.]*.json"))

    def forget(self, name: str) -> None:
        self.path(name).unlink(missing_ok=True)

    def running(self, name: str) -> bool:
        state = self.read(name)
        return bool(state) and state.get("active") and alive(state.get("supervisor"))

    def sweep(self) -> None:
        """古い出力と、終わった処理の状態を消す。"""
        for item in [*self.directory.glob("*.log"), *(self.path(n) for n in self.names() if (self.read(n) or {}).get("kind") == "unit" and not self.running(n))]:
            try:
                if time.time() - item.stat().st_mtime > LOG_KEEP_SECONDS:
                    item.unlink()
            except OSError:
                continue


def identity(pid: int) -> list[float] | None:
    """[pid, 起動した時刻]。番号が使い回されても取り違えないため。"""
    import psutil

    try:
        return [pid, psutil.Process(pid).create_time()]
    except (psutil.Error, OSError):
        return None


def alive(who: list[float] | None) -> bool:
    return bool(who) and identity(int(who[0])) == [int(who[0]), who[1]]


def detach(tool: list[str], store: Store, spec: dict[str, Any]) -> None:
    """spec を渡して、見守りを本体から切り離して起こす。

    箱へ渡す値は、見守りの引数にも環境変数にも出さず、ファイルで渡す（読んだら消える）。本体の環境変数も引き継がせない。"""
    path = store.path(spec["name"], ".spec")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(spec, handle)
    store.forget(spec["name"])
    process = subprocess.Popen([*tool, "supervise", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               start_new_session=True, cwd="/", env={k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ})
    until = time.monotonic() + 15
    while time.monotonic() < until:
        if store.read(spec["name"]) is not None:
            return
        if process.poll() is not None and store.read(spec["name"]) is None:
            break
        time.sleep(0.05)
    path.unlink(missing_ok=True)
    raise RuntimeError("見守りを起動できませんでした")


class Supervisor:
    def __init__(self, store: Store, spec: dict[str, Any], *, foreground: bool):
        self.store, self.spec, self.foreground = store, spec, foreground
        self.name: str = spec["name"]
        self.boxes = [store.box(n) for n in spec.get("boxes", [])]      # この処理が持つ箱
        self.known: dict[int, float] = {}
        self.seen: set[int] = set()
        self.looks = 0
        self.open_udp: set[tuple[int, int]] = set()
        self.wake: Any = None
        self.stopping = ""
        self.child: subprocess.Popen | None = None
        self.state: dict[str, Any] = {"name": self.name, "active": True, "supervisor": identity(os.getpid()), "pid": 0, "started": time.time(),
                                      "status": 0, "result": "success", "remain": bool(spec.get("remain")), "collect": bool(spec.get("collect")),
                                      "pod": spec.get("pod", ""), "kind": spec.get("kind", "unit")}

    # ---- 見つける・止める

    def _tracked(self, *, full: bool = True) -> list[int]:
        """自分が起こした処理と、そこから生まれたもの（親が替わったものも）。

        full=False は、前に見たときから増えたプロセスだけを調べる。箱の中から生まれたものは初めから箱の中にいるので、
        前に「違う」と分かったものは変わらない（番号の使い回しに備え、FULL_EVERY 回に 1 回と、片付けのときは全部を調べる）。"""
        import psutil

        assert self.child is not None
        for pid in [p for p, born in self.known.items() if identity(p) != [p, born]]:
            del self.known[pid]
        everyone = set(psutil.pids())
        fresh = everyone if full else everyone - self.seen
        self.seen = everyone
        found = {p for box in self.boxes for p in seatbelt.members(box, fresh)}
        if not self.boxes and full:
            for root in [self.child.pid, *self.known]:
                try:
                    found.update(p.pid for p in psutil.Process(root).children(recursive=True))
                except (psutil.Error, OSError):
                    continue
        elif not self.boxes:
            found |= self._born(fresh)
        if not self.boxes and not self.spec.get("tty"):
            for pid in fresh:                            # 同じ session（端末から切り離しただけの子）
                try:
                    if pid > 1 and os.getsid(pid) == self.child.pid:
                        found.add(pid)
                except OSError:
                    continue
        if self.child.poll() is None:
            found.add(self.child.pid)
        found.discard(os.getpid())
        for pid in found - set(self.known):
            who = identity(pid)
            if who:
                self.known[pid] = who[1]
        return [p for p in self.known]

    def _born(self, fresh: set[int]) -> set[int]:
        """増えたプロセスのうち、自分の処理から生まれたもの。"""
        import psutil

        parents = {}
        for pid in fresh:
            try:
                parents[pid] = psutil.Process(pid).ppid()
            except (psutil.Error, OSError):
                continue
        family = {self.child.pid, *self.known}
        while more := {pid for pid, parent in parents.items() if parent in family and pid not in family}:
            family |= more
        return family & set(parents)

    def _clear(self, grace: float) -> None:
        until = time.monotonic() + grace
        for pid in self._tracked():
            seatbelt._signal(pid, signal.SIGTERM)
        while time.monotonic() < until and self._tracked():
            self.child.poll()
            time.sleep(0.1)
        for _ in range(60):
            left = self._tracked()
            if not left:
                return
            for pid in left:
                seatbelt._signal(pid, signal.SIGKILL)
            self.child.poll()
            time.sleep(0.05)

    def _over(self, pids: list[int]) -> str:
        import psutil

        limits = self.spec.get("limits", {})
        if limits.get("seconds") and time.time() - self.state["started"] > limits["seconds"]:
            return "timeout"
        memory = tasks = 0
        udp: set[tuple[int, int]] = set()
        for pid in pids:
            try:
                process = psutil.Process(pid)
                memory += process.memory_info().rss
                tasks += process.num_threads()
                if self.spec.get("loopback_only"):
                    for link in process.net_connections(kind="inet"):
                        if not link.laddr or link.laddr.ip in ("127.0.0.1", "::1"):
                            continue
                        waits = link.status == psutil.CONN_LISTEN
                        # UDP に「待ち受け」の印は無い。DNS の問い合わせなどの送る側も全部の口に見えるが、番号は OS が付ける範囲に入る。
                        # その外の番号で 2 回続けて見えたものだけを待ち受けとみなす。範囲の中の番号を自分で選んで待つものは見分けられない。
                        if link.type == socket.SOCK_DGRAM and not link.raddr and link.laddr.port < AUTO_PORTS:
                            udp.add((pid, link.laddr.port))
                            waits = (pid, link.laddr.port) in self.open_udp
                        if waits:
                            self._say(f"家のネットワークへ開いた口（{link.laddr.port} 番）は使えないので、開いた処理を止めました。127.0.0.1 で待ってください")
                            seatbelt._signal(pid, signal.SIGKILL)
                            break
            except (psutil.Error, OSError):
                continue
        self.open_udp = udp
        if limits.get("memory") and memory > limits["memory"]:
            return "oom-kill"
        return "resources" if limits.get("tasks") and tasks > limits["tasks"] else ""

    # ---- 出力

    def _say(self, text: str) -> None:
        if self.foreground:
            print(text, file=sys.stderr, flush=True)
        else:
            self._append(text.encode() + b"\n")

    def _append(self, chunk: bytes) -> None:
        path = self.store.path(self.name, ".log")
        with self._log_lock, open(path, "ab") as handle:
            handle.write(chunk)
            if handle.tell() <= LOG_MAX:
                return
        with self._log_lock:
            keep = path.read_bytes()[-LOG_MAX // 2:]
            path.write_bytes(keep)

    _log_lock = threading.Lock()

    def _pump(self, stream) -> None:
        while chunk := os.read(stream.fileno(), 65536):
            self._append(chunk)

    # ---- 本体

    def _watch(self) -> None:
        """処理の終わりと合図で起きるようにする（それまでは眠る）。"""
        reader, writer = os.pipe()
        os.set_blocking(writer, False)
        signal.set_wakeup_fd(writer, warn_on_full_buffer=False)
        self.wake = select.kqueue()
        self.wake.control([select.kevent(reader, select.KQ_FILTER_READ, select.KQ_EV_ADD)], 0, 0)
        try:
            self.wake.control([select.kevent(self.child.pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0, 0)
        except ProcessLookupError:
            os.write(writer, b"x")                      # もう終わっている

    def run(self) -> int:
        spec = self.spec
        for sig in (signal.SIGTERM, signal.SIGHUP, *(() if spec.get("tty") else (signal.SIGINT,))):
            signal.signal(sig, lambda *_a: setattr(self, "stopping", "stop"))
        if spec.get("tty"):
            signal.signal(signal.SIGINT, signal.SIG_IGN)        # Ctrl-C は端末が箱の中へ直に届ける
        os.umask(spec.get("umask", 0o022))
        outputs = {}
        if self.foreground:
            pass
        elif spec.get("stdout") or spec.get("stderr"):
            for key in ("stdout", "stderr"):
                outputs[key] = open(spec.get(key) or os.devnull, "ab")  # noqa: SIM115 - 子が持つ
        else:
            log = self.store.path(self.name, ".log")
            log.write_bytes(b"")
            log.chmod(0o600)
            outputs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
        try:
            self.child = subprocess.Popen(spec["argv"], cwd=spec.get("cwd") or "/", env=spec["env"], stdin=None if self.foreground else subprocess.DEVNULL,
                                          start_new_session=not spec.get("tty"), restore_signals=True,
                                          preexec_fn=(lambda: signal.signal(signal.SIGINT, signal.SIG_DFL)), **outputs)
        except OSError as exc:
            self.state.update(active=False, status=203, result="exit-code", error=str(exc))
            self._finish()
            self._say(f"起動できません: {exc}")
            return 203
        self.state.update(pid=self.child.pid, child=identity(self.child.pid))
        self.store.write(self.name, self.state)
        pump = None
        if outputs.get("stdout") is subprocess.PIPE:
            pump = threading.Thread(target=self._pump, args=(self.child.stdout,), daemon=True)
            pump.start()
        self._watch()
        reason = ""
        while self.child.poll() is None and not self.stopping and not reason:
            reason = self._over(self._tracked(full=self.looks % FULL_EVERY == 0))
            self.looks += 1
            if not reason and not self.stopping:
                self.wake.control([], 1, POLL)
        self._clear(spec.get("grace", 10.0) if self.child.poll() is None else 2.0)
        code = self.child.wait()
        if pump is not None:
            pump.join(5)
        status = 128 - code if code < 0 else code
        ok = code == 0 or status in spec.get("success", [])
        result = reason or ("success" if ok or self.stopping else "signal" if code < 0 else "exit-code")
        self.state.update(active=False, status=0 if ok else status, result=result)
        self._finish()
        return status

    def _finish(self) -> None:
        if self.spec.get("scratch"):
            shutil.rmtree(self.spec["scratch"], ignore_errors=True)
        if self.state["kind"] == "box" or (self.state["collect"] and not self.state["remain"]) or self.stopping:
            self.store.forget(self.name)
        else:
            self.store.write(self.name, self.state)


def stop(store: Store, name: str, grace: float = 40.0) -> bool:
    """見守りに止めさせる。見守りが先に落ちていたら、残った箱を直に止める。"""
    state = store.read(name)
    if state and state.get("active") and alive(state.get("supervisor")):
        who = state["supervisor"]
        os.kill(int(who[0]), signal.SIGTERM)
        until = time.monotonic() + grace
        while alive(who):
            if time.monotonic() > until:
                return False
            time.sleep(0.1)
    elif state and alive(state.get("child")) and os.getsid(state["pid"]) == state["pid"]:
        os.killpg(state["pid"], signal.SIGKILL)
    clean = seatbelt.kill(store.box(name))
    store.forget(name)
    return clean
