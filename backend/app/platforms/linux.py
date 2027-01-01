"""Linux（/proc・systemd）。"""
from __future__ import annotations

import ctypes
import errno
import json
import logging
import os
import platform
import signal
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from app.platforms.base import HostPlatform, LanPort, Memory, SignalOrigin

logger = logging.getLogger("control_deck.platforms")
MEMINFO = "/proc/meminfo"
WEB_SERVICE = "control-deck-web.service"
UPDATE_UNITS = ("control-deck-update-*", "control-deck-rollback-*")     # maintenance/self_update.py が付ける名前
PSI_PERCENT = 10.0        # メモリ待ちで止まった時間の割合（直近 10 秒）。これ以上を圧迫と読む
M_ARENA_MAX = -8     # glibc の mallopt の番号
NO_LOGIND = ("not provided by any .service files", "not activatable", "System has not been booted with systemd", "No such file or directory")      # busctl の断りの文


def _libc():
    try:
        return ctypes.CDLL("libc.so.6")
    except OSError:
        return None


CGROUPS = Path("/sys/fs/cgroup")
NET_CLASS = Path("/sys/class/net")


def cgroup(pid: int) -> str:
    """プロセスの cgroup（v2）のパス。"""
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return line[3:]
    return ""


class LinuxPlatform(HostPlatform):
    name = "linux"

    def shell_idle(self, pid: int) -> bool:
        try:
            return not (Path("/proc") / str(pid) / "task" / str(pid) / "children").read_text().strip()
        except OSError:
            return False

    def desktop_in_use(self) -> bool:
        def ask(*args: str) -> str:
            return subprocess.run(["loginctl", *args], capture_output=True, text=True, timeout=3, env={**os.environ, "LC_ALL": "C"}).stdout

        try:
            ids = [line.split()[0] for line in ask("list-sessions", "--no-legend").splitlines() if line.strip()]
        except FileNotFoundError:            # systemd の無い環境（コンテナなど）。画面も無い
            return False
        if not ids:
            return False
        blocks = ask("show-session", *ids, "-p", "Type", "-p", "Class", "-p", "State", "-p", "Remote", "-p", "IdleHint", "-p", "LockedHint").split("\n\n")
        rows = [dict(line.split("=", 1) for line in block.splitlines() if "=" in line) for block in blocks]
        return any(r.get("Type") in ("x11", "wayland") and r.get("Class") == "user" and r.get("State") == "active" and r.get("Remote") == "no"
                   and r.get("IdleHint") != "yes" and r.get("LockedHint") != "yes" for r in rows)

    _told: set[str] = set()            # 無い物を知らせるのは、起動ごとに 1 回

    def sleep_blockers(self) -> list[str] | None:
        """logind の抑止（systemd-inhibit）のうち、眠り・何もしていない時の眠りを「止める」物。待たせるだけ（delay）の物は数えない。
        busctl や logind の無い機械には、この印を置く所が無いので空（待っても分かるようにはならず、いつまでも眠れなくなる）。
        あるのに答えが読めないとき（時間切れ・一時の失敗）は None。"""
        try:
            done = subprocess.run(["busctl", "--system", "--json=short", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                                   "org.freedesktop.login1.Manager", "ListInhibitors"], capture_output=True, text=True, timeout=3, env={**os.environ, "LC_ALL": "C"})
        except FileNotFoundError:
            return self._no_blockers("busctl")
        except (OSError, subprocess.SubprocessError):
            return None
        if done.returncode and any(word in done.stderr for word in NO_LOGIND):
            return self._no_blockers("logind")
        return blockers_of(done.stdout)

    def _no_blockers(self, missing: str) -> list[str]:
        if missing not in self._told:
            self._told.add(missing)
            logger.warning("%s が無いので、OS の「眠らせないで」の印（systemd-inhibit）は見ません", missing)
        return []

    def supports_strata(self) -> bool:
        return platform.machine().lower() in ("x86_64", "amd64")

    def supports_irodori(self) -> bool:
        try:
            return (platform.machine() == "x86_64"
                    and tuple(map(int, os.confstr("CS_GNU_LIBC_VERSION").split()[1].split("."))) >= (2, 34))
        except (AttributeError, OSError, ValueError):
            return False

    ram_dir = Path("/dev/shm")

    @staticmethod
    def _meminfo() -> dict[str, int]:
        """/proc/meminfo をバイトで返す。読めなければ空。"""
        values: dict[str, int] = {}
        try:
            with open(MEMINFO, encoding="ascii") as stream:
                for line in stream:
                    key, _, rest = line.partition(":")
                    values[key] = int(rest.split()[0]) * 1024
        except (OSError, ValueError, IndexError):
            return {}
        return values

    def memory(self) -> Memory | None:
        info = self._meminfo()
        if "MemTotal" not in info or "MemAvailable" not in info:
            return None
        return Memory(info["MemTotal"], info["MemAvailable"], info.get("SwapTotal", 0), info.get("SwapFree", 0))

    def memory_breakdown(self) -> dict[str, Any] | None:
        info = self._meminfo()
        usable = info.get("MemTotal")
        if not usable:
            return None
        # 搭載量: Linux が使える量（91.8GiB）を 8GiB 単位へ切り上げる（96GiB）。差（内蔵 GPU の映像用・BIOS・
        # カーネルが起動前に取る約 4GiB）は常に使っている分として数える（利用者の依頼 2026-11-17）
        step = 8 * 2**30 if usable > 24 * 2**30 else 2 * 2**30
        installed = -(-usable // step) * step
        reserved = installed - usable
        idle_cache = max(0, info.get("Cached", 0) - info.get("Mapped", 0) - info.get("Shmem", 0))
        used = max(0, usable - info.get("MemFree", 0) - info.get("Buffers", 0)
                   - info.get("SReclaimable", 0) - idle_cache) + reserved
        return {"total": installed, "used": used, "percent": round(used / installed * 100, 1),
                "mapped_files": info.get("Mapped", 0), "idle_cache": idle_cache, "reserved": reserved}

    def memory_pressure(self) -> int | None:
        """PSI（/proc/pressure/memory）の直近 10 秒。全部の仕事が待たされた割合（full）が 10% 以上で危険、どれかが待たされた割合（some）が 10% 以上で注意。"""
        try:
            with open("/proc/pressure/memory", encoding="ascii") as handle:
                rows = {line.split()[0]: float(line.split("avg10=")[1].split()[0]) for line in handle if "avg10=" in line}
        except (OSError, ValueError, IndexError):
            return None
        return 2 if rows.get("full", 0.0) >= PSI_PERCENT else 1 if rows.get("some", 0.0) >= PSI_PERCENT else 0

    def private_memory(self) -> int | None:
        """匿名メモリ（RssAnon。Python の確保と malloc の arena）。"""
        try:
            with open("/proc/self/status", encoding="ascii") as handle:
                for line in handle:
                    if line.startswith("RssAnon:"):
                        return int(line.split()[1]) * 1024
        except (OSError, ValueError, IndexError):
            pass
        return None

    def limit_malloc_arenas(self, count: int) -> bool:
        libc = _libc()
        return libc is not None and hasattr(libc, "mallopt") and libc.mallopt(M_ARENA_MAX, int(count)) == 1

    def release_free_memory(self) -> bool:
        libc = _libc()
        if libc is None or not hasattr(libc, "malloc_trim"):
            return False
        libc.malloc_trim(0)
        return True

    def wait_signal(self, signals: frozenset[int]) -> SignalOrigin:
        while True:
            try:
                received = signal.sigwaitinfo(signals)
            except InterruptedError:
                continue
            return SignalOrigin(received.si_signo, received.si_pid, received.si_uid)

    def update_problem(self) -> str:
        return ""

    def web_active(self, run: Callable[..., str]) -> bool:
        return run(["systemctl", "--user", "show", "-p", "MainPID", "--value", WEB_SERVICE], check=False).strip() in (str(os.getpid()), str(os.getppid()))      # 親は番人（guard/）

    def restart_web(self, run: Callable[..., str], *, confirm: bool = True) -> str:
        run(["systemctl", "--user", "restart", WEB_SERVICE], timeout=120)
        if confirm:
            run(["systemctl", "--user", "is-active", WEB_SERVICE], timeout=15)
        return ""

    def update_job_lost(self) -> str:
        # 更新の仕事は、本体と別の一時 unit。電源断・再起動・kill で消えると、状態は「更新中」のまま残る（2026-12-28）。
        # 動いている unit が 1 つも無いと言い切れるときだけ、消えたと答える。systemctl が答えなければ空（分からない）。
        try:
            done = self.service("list-units", "--all", "--no-legend", "--plain", *UPDATE_UNITS, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if done.returncode != 0:
            return ""
        alive = {"active", "activating", "deactivating", "reloading"}
        if any(len(parts := line.split()) >= 3 and parts[2] in alive for line in done.stdout.splitlines()):
            return ""
        return "更新が途中で止まりました（電源が切れた・再起動した）。もう一度更新してください。起動しないときは ./deck.sh start をもう一度実行してください"

    def start_update_job(self, run: Callable[..., str], *, unit: str, argv: list[str], cwd: Path, description: str, options: list[str]) -> str:
        run(["systemd-run", "--user", "--collect", "--unit", unit, "--working-directory", str(cwd), *options,
             "--description", description, *argv], timeout=15, cwd=cwd)
        return ""

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["systemctl", *(["--user"] if user else []), *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, check=False)

    def launch_service(self, name: str, argv: list[str], *, env: dict[str, str], log: Path, timeout: int, left: str) -> tuple[int, str]:
        # 残ったプロセスは unit の cgroup に入ったまま（RemainAfterExit）なので、left で探さなくてよい
        self.end_service(name, left)
        runner = ["systemd-run", "--user", "--quiet", "--collect", "--unit=" + name,
                  "--property=Type=oneshot", "--property=RemainAfterExit=yes",
                  f"--property=TimeoutStartSec={timeout}", "--property=TimeoutStopSec=30",
                  "--property=UMask=0077", f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}",
                  *(f"--setenv={key}={value}" for key, value in env.items())]
        done = subprocess.run([*runner, *argv], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout + 35, check=False)
        return done.returncode, done.stderr

    def cpu_flags(self) -> set[str]:
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                key, _, values = line.partition(":")
                if key.strip() == "flags":
                    return set(values.split())
        except OSError:
            pass
        return set()

    def launch_foreground_service(self, name: str, argv: list[str], *, env: dict[str, str], log: Path) -> tuple[int, str]:
        runner = ["systemd-run", "--user", "--quiet", "--collect", "--unit=" + name, "--property=Type=exec",
                  "--property=UMask=0077", f"--property=StandardOutput=truncate:{log}",
                  "--property=StandardError=inherit", *(f"--setenv={key}={value}" for key, value in env.items())]
        done = subprocess.run([*runner, *argv], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False)
        return done.returncode, done.stderr

    def service_alive(self, name: str, left: str) -> bool:
        return self.service("is-active", name, timeout=20).stdout.strip() in ("active", "activating", "deactivating", "reloading")

    def service_owns(self, name: str, left: str, pid: int) -> bool:
        return any(line.endswith(f"/{name}.service") for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines())

    def end_service(self, name: str, left: str) -> None:
        self.service("stop", name, timeout=40)

    def unit_names(self) -> list[str]:
        out = self.service("list-units", "--all", "--no-legend", "--plain", "--type=service", timeout=10).stdout
        return [line.split(None, 1)[0] for line in out.splitlines() if line.strip()]

    def unit_state(self, unit: str) -> dict[str, str]:
        out = self.service("show", unit, "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
                           "-p", "NRestarts", "-p", "ActiveEnterTimestamp", "-p", "MainPID", timeout=10).stdout
        return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)

    def unit_log(self, unit: str, *, minutes: int, lines: int, priority: str = "") -> tuple[list[str], str]:
        argv = ["journalctl", "--user", "-u", unit, "--since", f"-{minutes}min", "-n", str(lines), "--no-pager", "-o", "short-iso"]
        if priority:
            argv += ["-p", priority]
        done = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL)
        return done.stdout.splitlines(), ""

    def listening(self) -> list[tuple[str, int]]:
        done = subprocess.run(["ss", "-ltnH"], capture_output=True, text=True, timeout=10, check=False, stdin=subprocess.DEVNULL)
        rows = [line.split()[3].rpartition(":") for line in done.stdout.splitlines() if len(line.split()) >= 4]
        return [(address.strip("[]"), int(port)) for address, _, port in rows if port.isdigit()]

    def os_name(self) -> str:
        try:
            with open("/etc/os-release") as f:
                for line in f:
                    if line.startswith("PRETTY_NAME="):
                        return line.split("=", 1)[1].strip().strip('"')
        except OSError:
            pass
        return super().os_name()

    def external_drives(self) -> list[dict[str, str]]:
        """デスクトップが自動でつなぐ場所（/media・/run/media）、手でつなぐ場所（/mnt）、設定のデータディスク（files.mount_roots）。"""
        import psutil

        from app.config import get_config

        roots = set(get_config().files.mount_roots)
        return [{"path": part.mountpoint, "name": Path(part.mountpoint).name} for part in psutil.disk_partitions()        # 通信の共有は入らない
                if "ro" not in part.opts.split(",") and (part.mountpoint in roots or part.mountpoint.startswith(("/media/", "/run/media/", "/mnt/")))]

    def rename_noreplace(self, source: str, destination: str) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        renameat2 = getattr(libc, "renameat2", None)
        if renameat2 is None:
            raise NotImplementedError
        renameat2.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        renameat2.restype = ctypes.c_int
        at_fdcwd, noreplace = -100, 1
        if renameat2(at_fdcwd, os.fsencode(source), at_fdcwd, os.fsencode(destination), noreplace) != 0:
            code = ctypes.get_errno()
            raise FileExistsError(code, os.strerror(code), destination) if code == errno.EEXIST else OSError(code, os.strerror(code), destination)

    def fd_path(self, fd: int) -> str:
        return f"/proc/self/fd/{fd}"

    def pinned_path(self, fd: int) -> str | None:
        return f"/proc/{os.getpid()}/fd/{fd}"

    def pids_with_argument(self, text: str) -> list[int]:
        pids = []
        needle = text.encode()
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as fh:
                    if needle in fh.read():
                        pids.append(int(entry))
            except OSError:
                continue
        return pids

    def unit_pids(self, unit: str) -> list[int]:
        done = subprocess.run(["systemctl", "--user", "show", unit, "-p", "ActiveState", "-p", "ControlGroup"],
                              capture_output=True, text=True, timeout=15, check=False)
        values = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
        group, top = values.get("ControlGroup", ""), CGROUPS.resolve()
        if values.get("ActiveState") != "active" or not group.startswith("/"):
            return []
        root = (top / group.lstrip("/")).resolve()
        if not root.is_relative_to(top):
            return []
        return sorted({int(line) for procs in [root / "cgroup.procs", *root.rglob("cgroup.procs")] for line in procs.read_text().split()})

    def in_unit(self, pid: int, unit: str) -> bool:
        return unit in cgroup(pid).split("/")

    def rss(self, pid: int) -> int:
        try:
            with open(f"/proc/{pid}/statm") as fh:
                return int(fh.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            return 0

    def power(self, action: str, immediate: bool = False) -> tuple[bool, str]:
        command = action if action in ("reboot", "suspend") else "poweroff"
        argv = ["systemctl", "--force", command] if immediate else ["systemctl", command]
        return self._ran(argv, 15)

    def power_abilities(self) -> dict[str, str]:
        def ask(method: str) -> str:             # 答えの形は s "yes"
            said = self._read(["busctl", "--system", "call", "org.freedesktop.login1", "/org/freedesktop/login1",
                               "org.freedesktop.login1.Manager", method]).split('"')
            return said[1] if len(said) >= 3 else "unknown"

        return {"can_suspend": ask("CanSuspend"), "can_poweroff": ask("CanPowerOff")}

    def lan_ports(self) -> dict[str, LanPort]:
        found = {}
        for port in sorted(NET_CLASS.glob("*")):
            if not (port / "device").exists():       # 仮想の口
                continue
            try:
                linked = (port / "carrier").read_text().strip() == "1"
            except OSError:                          # 止めてある口は読めない
                linked = False
            if (port / "wireless").exists() or (port / "phy80211").exists():
                found[port.name] = LanPort("", "wifi_only", linked)
                continue
            try:
                wakeup = (port / "device/power/wakeup").read_text().strip()
            except OSError:
                wakeup = ""
            found[port.name] = LanPort("", {"enabled": "", "disabled": "wakeup_disabled"}.get(wakeup, "unknown"), linked)
        return found

    def reload_web(self, delay: int = 1) -> tuple[bool, str]:
        if not self.web_active(lambda argv, **_: self._read(argv)):
            return False, "この AONEXIS は常駐として動いていないので、ここからは再起動できません"
        unit = f"control-deck-web-reload-{time.time_ns()}"
        return self._ran(["systemd-run", "--user", f"--unit={unit}", f"--on-active={delay}s", "--collect",
                          "/usr/bin/systemctl", "--user", "restart", "control-deck-web.service"], 10)

    @staticmethod
    def _read(argv: list[str]) -> str:
        try:
            return subprocess.run(argv, capture_output=True, text=True, timeout=10, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""

    @staticmethod
    def _ran(argv: list[str], timeout: float) -> tuple[bool, str]:
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, str(exc)
        return done.returncode == 0, done.stderr.strip()

    def failed_services(self) -> list[str] | None:
        try:
            out = subprocess.run(["systemctl", "--user", "--failed", "--no-legend", "--plain"],
                                 capture_output=True, text=True, timeout=10, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            return None
        return [line.split()[0] for line in out.splitlines() if line.strip()]

    def process_name_and_cwd(self, pid: int) -> tuple[str, str]:
        name = cwd = ""
        try:
            name = Path(f"/proc/{pid}/comm").read_text(encoding="utf-8").strip()
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            pass
        return name, cwd

    def terminal_groups(self, pid: int) -> tuple[int, int] | None:
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            fields = stat[stat.rindex(")") + 2:].split()
            return int(fields[2]), int(fields[5])
        except (OSError, ValueError, IndexError):
            return None

    def command_lines(self) -> list[str]:
        out = []
        try:
            pids = [p for p in os.listdir("/proc") if p.isdigit()]
        except OSError:
            return out
        for pid in pids:
            try:
                out.append(Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace"))
            except OSError:
                continue
        return out

    def descendant_args(self, pid: int, depth: int) -> Iterator[list[str]]:
        level = [pid]
        for _ in range(depth):
            level = [child for parent in level for child in self._children(parent)]
            for child in level:
                try:
                    yield Path(f"/proc/{child}/cmdline").read_bytes().decode("utf-8", "replace").split("\0")
                except OSError:
                    continue

    @staticmethod
    def _children(pid: int) -> list[int]:
        out: list[int] = []
        try:
            for task in Path(f"/proc/{pid}/task").iterdir():
                out += [int(item) for item in (task / "children").read_text().split()]
        except (OSError, ValueError):
            pass
        return out


def blockers_of(said: str) -> list[str] | None:
    """`busctl --json=short … ListInhibitors` の答え（a(ssssuu) = 何を・だれが・なぜ・どう・uid・pid）から、眠りを止めている物の名前。読めない答えは None。"""
    try:
        rows = json.loads(said)["data"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    if not isinstance(rows, list):
        return None
    names = [str(row[1])[:40] for row in rows if isinstance(row, list) and len(row) >= 4 and row[3] == "block" and {"sleep", "idle"} & set(str(row[0]).split(":"))]
    return sorted(set(names))
