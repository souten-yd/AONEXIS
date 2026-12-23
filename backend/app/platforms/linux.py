"""Linux（/proc・systemd）。"""
from __future__ import annotations

import ctypes
import os
import platform
import signal
import subprocess
from pathlib import Path
from typing import Any

from app.platforms.base import HostPlatform, Memory, SignalOrigin

MEMINFO = "/proc/meminfo"
M_ARENA_MAX = -8     # glibc の mallopt の番号


def _libc():
    try:
        return ctypes.CDLL("libc.so.6")
    except OSError:
        return None


class LinuxPlatform(HostPlatform):
    name = "linux"

    def shell_idle(self, pid: int) -> bool:
        try:
            return not (Path("/proc") / str(pid) / "task" / str(pid) / "children").read_text().strip()
        except OSError:
            return False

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

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["systemctl", *(["--user"] if user else []), *args], capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, check=False)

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
