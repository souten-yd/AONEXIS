"""macOS。

常駐は 2 種類ある。
- login_service*: deploy/macos/service.sh が登録した ControlDeck の部品（com.controldeck.<名前>）。登録そのものは作らない・消さない。
- service: アプリや llama.cpp のために ControlDeck が書いた指示書。launchd への読み替えは launchd_units.py。
"""
from __future__ import annotations

import ctypes
import functools
import json
import logging
import mimetypes
import os
import platform
import plistlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.platforms import launchd_web, macos_smc as smc
from app.platforms.base import HostPlatform, Memory, processes
from app.platforms.launchd_units import registered


# macOS の Python が知らない種類（Linux は /etc/mime.types で知っている）。Project Lab の 3D の表示に要る
mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("model/gltf+json", ".gltf")

_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
WEB_SERVICE = "control-deck-web.service"         # 本体。登録の名前（com.controldeck.<名前>）は install.sh で変えられる
JETSAM = Path("/Library/Logs/DiagnosticReports")
MEMORY_REASONS = ("vm-", "zone-map-", "low-swap", "sustained-memory")      # XNU の memorystatus の理由のうち、機械全体のメモリ不足


def _run(*argv: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return done.returncode, (done.stdout or done.stderr).decode("utf-8", "replace")


def _disk_info(device: str) -> dict[str, Any]:
    """diskutil が知っているディスクの情報（device は /dev の名前か、つないだ場所）。読めなければ空。"""
    code, out = _run("/usr/sbin/diskutil", "info", "-plist", device, timeout=8)
    try:
        return plistlib.loads(out.encode()) if code == 0 else {}
    except (plistlib.InvalidFileException, ValueError):
        return {}


def _isolated() -> bool:
    """このプロセスが、launchd へ登録できない隔離（sandbox）の中か。登録できないと、止めたものを起動し直せない。

    隔離の決まりに (allow job-creation) があれば登録できる（2026-12-24 実測。通信を断つ決まりはそのまま効く）。書いてあるかは OS に聞く。"""
    try:
        check = ctypes.CDLL(None).sandbox_check
    except (OSError, AttributeError):
        return False
    check.restype = ctypes.c_int
    return check(os.getpid(), b"job-creation", 0) != 0


UNREADABLE = "動いているかを確かめられません。時間をおいて試してください"


class _Statfs(ctypes.Structure):
    """sys/mount.h の struct statfs。"""

    _fields_ = [("head", ctypes.c_uint32 * 2), ("counts", ctypes.c_uint64 * 5), ("fsid", ctypes.c_int32 * 2), ("numbers", ctypes.c_uint32 * 4),
                ("kind", ctypes.c_char * 16), ("mount", ctypes.c_char * 1024), ("source", ctypes.c_char * 1024), ("rest", ctypes.c_uint32 * 8)]


class _VMStatistics(ctypes.Structure):
    """mach/vm_statistics.h の struct vm_statistics64（rev1 まで）。"""

    _fields_ = [("free", ctypes.c_uint32), ("active", ctypes.c_uint32), ("inactive", ctypes.c_uint32), ("wired", ctypes.c_uint32),
                ("totals", ctypes.c_uint64 * 9), ("purgeable", ctypes.c_uint32), ("speculative", ctypes.c_uint32), ("more", ctypes.c_uint64 * 4),
                ("compressor", ctypes.c_uint32), ("throttled", ctypes.c_uint32), ("files", ctypes.c_uint32), ("programs", ctypes.c_uint32),
                ("compressed", ctypes.c_uint64)]


SQUEEZE_LIMIT = 2 * 1024 ** 3


@functools.cache
def _mach() -> tuple[Any, int]:
    """(libSystem, この機械を指す port)。port は呼ぶたびに参照が増えるので、1 度だけ取る。"""
    libc = ctypes.CDLL(None)
    libc.mach_host_self.restype = ctypes.c_uint32
    libc.host_statistics64.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    return libc, libc.mach_host_self()


def _free_and_programs() -> tuple[int, int] | None:
    """(すぐ空けられる量, プログラムが確保した分)。アクティビティモニタの「使用済み」の残りと同じ数え方。

    すぐ空けられるのは、空き・ファイルの控え・捨ててよいと印の付いた分。psutil の available（空き + inactive）は、よく読むファイルの
    控え（active）を「使用中」と数える。2027-01-01 の実測では、3 GiB 少なく出ていた。"""
    stat = _VMStatistics()
    count = ctypes.c_uint32(ctypes.sizeof(stat) // 4)
    try:
        libc, port = _mach()
        if libc.host_statistics64(port, 4, ctypes.byref(stat), ctypes.byref(count)) != 0:            # HOST_VM_INFO64
            return None
        page = os.sysconf("SC_PAGE_SIZE")
    except (OSError, AttributeError, ValueError):
        return None
    # free は speculative（先読みしたファイル）を含み、files にも入っているので、1 度だけ数える
    return (stat.free - stat.speculative + stat.files + stat.purgeable) * page, max(0, stat.programs - stat.purgeable) * page


def _agent(name: str) -> tuple[str, str, Path]:
    """(利用者の領域, 登録の名前, 設定ファイル)。"""
    if not _NAME.fullmatch(name):
        raise ValueError("部品の名前が正しくありません")
    import pwd

    home = Path(pwd.getpwuid(os.getuid()).pw_dir)        # HOME は隔離した環境で差し替わっている
    label = f"com.controldeck.{name}"
    return f"gui/{os.getuid()}", label, home / "Library" / "LaunchAgents" / f"{label}.plist"


# Homebrew に無い道具（2026-12-22 に formulae.brew.sh で確認）
NO_FORMULA = ("guacd", "podman")


@functools.lru_cache(maxsize=1)
def _can_box() -> bool:
    from app.platforms import seatbelt

    return seatbelt.usable()


_ports_lock = threading.Lock()
_ports_read: dict[Path, float] = {}
_ports_reader = threading.local()


def _list_own_ports(folder: Path) -> None:
    """箱に待ち受けさせない番号の一覧を置く（30 秒に 1 回まで読み直す）。読めないときは前の一覧のまま。一度も置けなければ、道具の側が箱を断る。"""
    from app.maintenance.own_ports import own_ports
    from app.platforms.mac_tool import OWN_PORTS

    listed = (folder / OWN_PORTS).is_file()
    if listed and time.monotonic() - _ports_read.get(folder, -60.0) < 30 or getattr(_ports_reader, "busy", False):
        return                                  # busy: 登録を読む途中で、同じ道具を尋ねられた
    if not _ports_lock.acquire(blocking=not listed):
        return                                  # ほかの thread が読み直している
    _ports_reader.busy = True
    try:
        ports = own_ports()
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = folder / f".{OWN_PORTS}.{os.getpid()}"
        temporary.write_text("\n".join(map(str, sorted(ports))), encoding="utf-8")
        os.replace(temporary, folder / OWN_PORTS)
    except Exception:  # noqa: BLE001 - 一覧の読み直しの失敗で、動いている機能を止めない
        logging.getLogger("control_deck.platforms").warning("箱に使わせない番号の一覧を読み直せませんでした", exc_info=True)
    finally:
        _ports_read[folder] = time.monotonic()      # 失敗が続いても、呼ばれるたびには読み直さない
        _ports_reader.busy = False
        _ports_lock.release()


APP_TOOLS = {"tailscale": "/Applications/Tailscale.app/Contents/MacOS/Tailscale"}


def _mac_tool(name: str) -> str | None:
    """mac_tool.py を呼ぶ小さな台本の場所。状態の置き場（データの中）と Python を台本に書いておく。"""
    from app.config import data_dir

    if name == "podman" and not _can_box():
        return None
    folder = data_dir().resolve() / "services" / "tools"
    script = folder / name
    if name in ("podman", "systemd-run"):
        _list_own_ports(folder.parent / "running")
    command = [sys.executable, "-I", str(Path(__file__).with_name("mac_tool.py")), str(folder.parent / "running"), name]
    text = f'#!/bin/sh\nexec {shlex.join(command)} "$@"\n'
    try:
        if script.read_text(encoding="utf-8") == text:
            return str(script)
    except OSError:
        pass
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = script.with_name(f".{name}.{os.getpid()}.{threading.get_ident()}")
    temporary.write_text(text, encoding="utf-8")
    temporary.chmod(0o700)
    os.replace(temporary, script)
    return str(script)


class _Usage(ctypes.Structure):          # <sys/resource.h> の rusage_info_v1
    _fields_ = [("uuid", ctypes.c_uint8 * 16), *((name, ctypes.c_uint64) for name in (
        "user", "system", "pkg_wakeups", "wakeups", "pageins", "wired", "resident", "footprint", "started", "ended",
        "child_user", "child_system", "child_pkg_wakeups", "child_wakeups", "child_pageins", "child_elapsed"))]


class _Timebase(ctypes.Structure):
    _fields_ = [("numer", ctypes.c_uint32), ("denom", ctypes.c_uint32)]


def _cpu_seconds(pid: int) -> float:
    """そのプロセスと、終わった子の CPU 時間。"""
    libc, usage, base = ctypes.CDLL(None), _Usage(), _Timebase()
    libc.mach_timebase_info(ctypes.byref(base))
    if libc.proc_pid_rusage(pid, 1, ctypes.byref(usage)) != 0:
        return 0.0
    return (usage.user + usage.system + usage.child_user + usage.child_system) * base.numer / base.denom / 1e9


class MacPlatform(HostPlatform):
    name = "macos"
    apple_silicon = platform.machine() == "arm64"
    irodori_target = "macos-arm64"

    def shell_idle(self, pid: int) -> bool:
        import psutil

        try:
            shell = psutil.Process(pid)
            return not shell.children() and shell.is_running() and shell.status() != psutil.STATUS_ZOMBIE
        except (psutil.Error, OSError):
            return False

    def supports_irodori(self) -> bool:
        return self.apple_silicon

    def supports_strata(self) -> bool:
        return self.apple_silicon and self.os_major() >= 15          # Metal のエンジンの条件（上流の mac_fit.py の MIN_MACOS）

    def os_major(self) -> int:
        return int(platform.mac_ver()[0].partition(".")[0] or 0)

    has_login_services = True
    gpu_api = "metal"
    data_disks = False
    box_browser = False              # Chrome は画面のサービス（windowserver）が要る。箱へ許すと利用者の画面に触れる
    binary_target = "この Mac と同じ種類の Mac"
    default_shell = "/bin/zsh"       # macOS の標準（bash 3.2 は起動のたびに切り替えの案内を出す）
    # Apple silicon と Intel の Homebrew。最後は同梱の PDF・OCR の道具（Homebrew に本物があればそちらが先）
    tool_dirs = ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", str(Path(__file__).with_name("macos_tools")))

    def extend_path(self, environ: dict[str, str] | None = None) -> list[str]:
        (os.environ if environ is None else environ).setdefault("AONEXIS_PYTHON", sys.executable)     # macos_tools が使う Python
        return super().extend_path(environ) + self._extend_node(os.environ if environ is None else environ)

    def _extend_node(self, env: dict[str, str]) -> list[str]:
        """Homebrew などの Node.js が無いとき、install.sh が導入先に置いた物を使う（OpenCode や AI の CLI の導入に要る）。

        npm で入れる物も導入先の tools/npm-global に置く（Node.js の版が変わっても残り、ホームを汚さない）。"""
        root = env.get("CONTROL_DECK_ROOT")
        if not root or shutil.which("npm", path=env.get("PATH", "")):
            return []
        nodes = [p for p in Path(root, "tools").glob("node-v*/bin") if (p / "npm").exists()]
        if not nodes:
            return []
        node = max(nodes, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parent.name)])
        shared = Path(root, "tools", "npm-global")
        added = [str(shared / "bin"), str(node)]
        env["PATH"] = os.pathsep.join([env.get("PATH", ""), *added])
        env.setdefault("npm_config_prefix", str(shared))
        env.setdefault("npm_config_cache", str(Path(root, "cache", "npm")))
        return added

    node_kind = "mac"
    unified_memory = True
    search_without_searxng = True    # 既定では SearXNG が入っていない

    def gpu_memory_limit(self) -> int | None:
        """Metal が 1 つのアプリに勧める上限（recommendedMaxWorkingSetSize）の目安。36GB 以下は RAM の 2/3、それより大きい機械は 3/4。"""
        memory = self.memory()
        if memory is None or not self.apple_silicon:
            return None
        return memory.total * 2 // 3 if memory.total <= 36 * 1024 ** 3 else memory.total * 3 // 4

    def mount_of(self, path: Path) -> tuple[str, str, str] | None:
        found = _Statfs()
        libc = ctypes.CDLL(None, use_errno=True)
        call = getattr(libc, "statfs$INODE64", None) or libc.statfs          # Intel では、今の形で答えるのは $INODE64 の方だけ
        if call(os.fsencode(path), ctypes.byref(found)) != 0:
            return None
        return os.fsdecode(found.mount), os.fsdecode(found.kind), os.fsdecode(found.source)

    def wav_argv(self, source: Path, target: Path, rate: int) -> list[str] | None:
        return ["/usr/bin/afconvert", "-f", "WAVE", "-d", f"LEI16@{rate}", "-c", "1", str(source), str(target)]       # WebM は読めない（画面が WAV にして送る）

    def install_command(self, package: str) -> str:
        return "" if package in NO_FORMULA else f"brew install {package}"

    def memory(self) -> Memory | None:
        import psutil

        try:
            ram, swap = psutil.virtual_memory(), psutil.swap_memory()
        except (OSError, RuntimeError):
            return None
        found, loadable = _free_and_programs(), ram.available
        if found:
            # 使っていないアプリの分は、OS が圧縮して空ける。確保した分の 1/4（上限 2 GiB）だけを見込む。2026-12-25 の実測では、RAM 58% の所へ
            # 15 GB のモデルを載せて 81%（7 GB ほどは OS が空けた）。段（resources/pressure）は今までどおり available で見る。
            loadable = max(loadable, found[0] + min(found[1] // 4, SQUEEZE_LIMIT))
        return Memory(ram.total, ram.available, swap.total, swap.free, loadable)

    def memory_breakdown(self) -> dict[str, Any] | None:
        """使っている量を「総量 − すぐ空けられる量」で数える（アクティビティモニタの「使用済みメモリ」と合う）。

        psutil の used は、Mac では圧縮した分などを含まない（active + wired だけ）。割合は使える残りから出すので、
        「74%」の横に「10 / 32 GB」と出ていた（2026-12-26）。キャッシュの内訳は出さない。
        """
        import psutil

        try:
            ram = psutil.virtual_memory()
        except (OSError, RuntimeError):
            return None
        found = _free_and_programs()
        used = max(0, ram.total - (found[0] if found else ram.available))
        return {"total": ram.total, "used": used, "percent": round(100 * used / ram.total, 1), "used_by_programs": used,
                "mapped_files": None, "idle_cache": None, "reserved": 0}

    def memory_pressure(self) -> int | None:
        """kern.memorystatus_vm_pressure_level（dispatch の定数と同じ 1 = 普通・2 = 注意・4 = 危険）。子プロセスは起こさない（2 秒ごとに読む）。"""
        value, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        try:
            failed = ctypes.CDLL(None, use_errno=True).sysctlbyname(b"kern.memorystatus_vm_pressure_level", ctypes.byref(value), ctypes.byref(size), None, 0)
        except (OSError, AttributeError):
            return None
        if failed:
            return None
        return 2 if value.value >= 4 else 1 if value.value >= 2 else 0

    def private_memory(self) -> int | None:
        import psutil

        try:
            return int(psutil.Process().memory_full_info().uss)
        except (psutil.Error, OSError, RuntimeError):
            return None

    def release_free_memory(self) -> bool:
        try:
            relief = ctypes.CDLL(None).malloc_zone_pressure_relief
        except (OSError, AttributeError):
            return False
        relief.argtypes, relief.restype = [ctypes.c_void_p, ctypes.c_size_t], ctypes.c_size_t
        relief(None, 0)          # 全ての zone から、返せるだけ返す
        return True

    def gpu(self) -> dict[str, Any] | None:
        """Apple シリコンの GPU。メモリは CPU と共用なので、使用量は GPU が使っている分、総量は RAM の総量。"""
        import psutil

        code, out = _run("/usr/sbin/ioreg", "-r", "-d", "1", "-a", "-c", "IOAccelerator")
        try:
            item = next(i for i in plistlib.loads(out.encode()) if isinstance(i.get("PerformanceStatistics"), dict)) if code == 0 else None
        except (plistlib.InvalidFileException, ValueError, StopIteration, AttributeError, TypeError):
            return None
        if item is None:
            return None
        stats = item["PerformanceStatistics"]

        def num(key: str) -> int | None:
            return stats[key] if isinstance(stats.get(key), int) else None

        model = item.get("model")
        return {"name": model if isinstance(model, str) else "Apple GPU", "utilization_percent": num("Device Utilization %"),
                "vram_used_bytes": num("In use system memory"), "vram_total_bytes": psutil.virtual_memory().total,
                "temperature_c": smc.sensors.hottest(smc.GPU),
                **dict.fromkeys(("hotspot_c", "power_watts", "power_cap_watts", "fan_percent", "fan_rpm", "clock_mhz"))}

    def cpu_sensors(self) -> tuple[float | None, int | None] | None:
        return smc.sensors.hottest(smc.CPU), smc.sensors.fan_rpm()

    def model_dir(self, data: Path) -> Path | None:
        return data.parent / "models"        # 導入先の中（データの隣）。モデルは大きいのでバックアップの対象（データ）には入れない

    def update_problem(self) -> str:
        from app.config import updates_itself

        if not updates_itself() or _isolated():
            return "隔離した環境で動いているため、ここからは更新できません"
        return launchd_web.problem()

    def git_problem(self) -> str:
        # 開発ツールが無いときに /usr/bin/git を呼ぶと、取得を勧める窓がサーバの画面に出る
        code, out = _run("/usr/bin/xcode-select", "-p")
        if code == 0 and Path(out.strip()).is_dir():
            return ""
        return "更新には Apple の開発ツールが要ります。ターミナルで xcode-select --install を実行してください"

    def web_active(self, run: Callable[..., str]) -> bool:
        return not self.update_problem()

    def restart_web(self, run: Callable[..., str], *, confirm: bool = True) -> str:
        return launchd_web.restart()

    def start_update_job(self, run: Callable[..., str], *, unit: str, argv: list[str], cwd: Path, description: str, options: list[str]) -> str:
        from app.config import data_dir

        return launchd_web.start_job(argv, cwd, data_dir().resolve() / "updates" / "selfupdate.plist")

    def update_job_lost(self) -> str:
        if not launchd_web.job_lost():
            return ""
        return "更新が途中で止まりました。直らないときは deploy/macos/install.sh をもう一度実行してください"

    def rollback_problem(self, read: Callable[[str], str]) -> str:
        return "" if "--prepare-only" in read("deploy/macos/install.sh") else "この版は古く、Mac では画面から戻せません"

    def update_python(self, repo: Path) -> str:
        return str(launchd_web.root() / "venv" / "bin" / "python")

    def prepare_command(self, repo: Path) -> list[str]:
        return ["/bin/bash", str(repo / "deploy" / "macos" / "install.sh"), "--prepare-only",
                "--root", str(launchd_web.root()), "--name", launchd_web.name()]

    def backup_command(self, repo: Path, out: Path) -> list[str]:
        return ["/bin/bash", str(repo / "scripts" / "backup.sh"), str(out)]       # 導入先は環境変数で伝わる

    def unit_dir(self) -> Path:
        from app.config import data_dir

        return data_dir() / "services"

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        argv = ["service", *args]
        if not user:
            return subprocess.CompletedProcess(argv, 1, "", "macOS では機械全体の常駐は扱いません")
        if args[0] in ("start", "restart", "stop", "kill") and (problem := self.service_problem()):
            return subprocess.CompletedProcess(argv, 1, "", problem)
        try:
            return subprocess.CompletedProcess(argv, *self._units().command(*args))
        except (OSError, ValueError) as exc:
            return subprocess.CompletedProcess(argv, 1, "", str(exc))

    def service_problem(self) -> str:
        return "AONEXIS が隔離した環境で動いているため、起動・停止できません" if _isolated() else ""

    def launch_service(self, name: str, argv: list[str], *, env: dict[str, str], log: Path, timeout: int, left: str) -> tuple[int, str]:
        if problem := self.service_problem():
            return 1, problem
        return self._units().hold(name, argv, env=env, log=log, timeout=timeout, left=left)

    def service_alive(self, name: str, left: str) -> bool:
        return self._units().held(name, left)

    def service_owns(self, name: str, left: str, pid: int) -> bool:
        return self._units().owns(left, pid)

    def end_service(self, name: str, left: str) -> None:
        if not _isolated():
            self._units().release(name, left)

    # ---- 常駐を見る。本体は launchd_web、アプリやモデルは launchd_units、1 回きりの処理（中継など）は mac_supervisor が持つ ----
    stop_steps = "メニューバーの AONEXIS で「止める」"

    @staticmethod
    def _transients():
        from app.config import data_dir
        from app.platforms.mac_supervisor import Store

        return Store(data_dir().resolve() / "services" / "running")

    def unit_names(self) -> list[str]:
        from app.platforms import mac_tool

        store = self._transients()
        running = [name for name in store.recent_units() if mac_tool._show(store, name)["ActiveState"] != "inactive"]
        return sorted({*self._units().names(), *(f"{name}.service" for name in running)})

    def unit_state(self, unit: str) -> dict[str, str]:
        from app.platforms import mac_tool

        if unit == WEB_SERVICE:
            return launchd_web.show()
        state, store = self._units().show(unit), self._transients()
        name = unit.removesuffix(".service")
        if state["LoadState"] == "loaded" or not store.known(name):
            return state
        return {**mac_tool._show(store, name), "NRestarts": "0", "ActiveEnterTimestamp": ""}

    def unit_log(self, unit: str, *, minutes: int, lines: int, priority: str = "") -> tuple[list[str], str]:
        from app.platforms import macos_logs

        if unit == WEB_SERVICE:
            paths = launchd_web.logs()
        else:
            store, name = self._transients(), unit.removesuffix(".service")
            paths = self._units().logs(unit) or ([store.path(name, ".log")] if store.known(name) else [])
        return macos_logs.read(paths, minutes=minutes, lines=lines, priority=priority)

    def unit_crashes(self, since: float) -> list[dict[str, Any]]:
        return self._units().crashes(since)

    def memory_kills(self, since: float) -> list[dict[str, Any]] | None:
        """OS が残す JetsamEvent の記録から読む（管理者の組の利用者だけが読める）。自分の上限を超えて止められた物は数えない。"""
        try:
            names = [name for name in os.listdir(JETSAM) if name.startswith("JetsamEvent-") and name.endswith(".ips")]
        except OSError:
            return None
        found = []
        for name in sorted(names):
            try:
                path = JETSAM / name
                if path.stat().st_mtime < since:
                    continue
                head, _, body = path.read_text(encoding="utf-8", errors="replace").partition("\n")
                at = datetime.strptime(json.loads(head)["timestamp"], "%Y-%m-%d %H:%M:%S.%f %z").timestamp()
                report = json.loads(body)
                page = report["memoryStatus"]["pageSize"]
                found += [{"ts": at, "pid": item["pid"], "process": item["name"], "anon_rss_gb": round(item["rpages"] * page / 2**30, 2),
                           "shmem_rss_gb": 0.0, "unit": ""}
                          for item in report["processes"] if str(item.get("reason", "")).startswith(MEMORY_REASONS) and at >= since]
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return found

    def listening(self) -> list[tuple[str, int]]:
        """ほかの利用者の待受は見えない（netstat も、AONEXIS の Python から起動すると空を返す。macOS 27.3 で確認。2026-12-28）。
        同じ番号が 2 つあれば、機械の外から届く方を後に並べる。"""
        import psutil

        return sorted(((c.laddr.ip, c.laddr.port) for _, c in self._own_links() if c.status == psutil.CONN_LISTEN),
                      key=lambda item: item[0] not in ("127.0.0.1", "::1"))

    def login_service(self, name: str) -> dict[str, Any]:
        domain, label, plist = _agent(name)
        if not plist.is_file():
            return super().login_service(name)
        code, out = _run("/bin/launchctl", "print", f"{domain}/{label}")
        pid = re.search(r"^\tpid = (\d+)", out, re.MULTILINE) if code == 0 else None
        _, disabled = _run("/bin/launchctl", "print-disabled", domain)
        return {"installed": True, "operable": not _isolated(), "running": pid is not None, "pid": int(pid.group(1)) if pid else None,
                "autostart": f'"{label}" => disabled' not in disabled, "unknown": code not in (0, launchd_web.NOT_FOUND)}

    def login_service_run(self, name: str, running: bool) -> tuple[bool, str]:
        domain, label, plist = _agent(name)
        before = self.login_service(name)
        if not before["installed"]:
            return False, "自動起動に登録されていません"
        if before["unknown"]:
            return False, UNREADABLE
        if before["running"] == running:
            return True, ""
        if not before["operable"]:
            return False, "AONEXIS が隔離した環境で動いているため、起動・停止できません"
        target = f"{domain}/{label}"
        if not running:
            _run("/bin/launchctl", "bootout", target, timeout=75)
        elif _run("/bin/launchctl", "print", target)[0] == 0:
            _run("/bin/launchctl", "kickstart", target)
        else:
            _run("/bin/launchctl", "enable", target)      # 切にしてある部品は、入にしないと今すぐの起動もできない
            _run("/bin/launchctl", "bootstrap", domain, str(plist))
            if not before["autostart"]:
                _run("/bin/launchctl", "disable", target)
        for _ in range(140):
            state = self.login_service(name)
            if state["unknown"]:
                return False, UNREADABLE
            if state["running"] == running:
                return True, ""
            time.sleep(0.5)
        return False, "起動しませんでした" if running else "止まりませんでした"

    def login_service_autostart(self, name: str, enabled: bool) -> tuple[bool, str]:
        domain, label, plist = _agent(name)
        if not plist.is_file():
            return False, "自動起動に登録されていません"
        code, out = _run("/bin/launchctl", "enable" if enabled else "disable", f"{domain}/{label}")
        return code == 0, "" if code == 0 else out.strip()

    # ---- 管理と情報（System・Files・電源・診断） ----
    has_systemd = False
    folds_case = True                # APFS の既定。区別するドライブでも、断る範囲が広がるだけ
    # 同じファイルへの別の入口（/System/Volumes/Data/Users/… など。realpath でも元の書き方に戻らない）と、zsh の履歴（打った鍵が残る）、
    # 鍵束・ログインの情報・ブラウザやメールの中身・ほかのアプリの保存領域
    private_paths = ("/System/Volumes/Data", "/.vol", "/.nofollow", "/.resolve", ".zsh_history", ".zsh_sessions") + tuple(f"Library/{name}" for name in (
        "Keychains", "Accounts", "Cookies", "Safari", "Mail", "Messages", "HTTPStorages", "WebKit", "IdentityServices", "Containers", "Group Containers",
        "Application Support/Google", "Application Support/Chromium", "Application Support/BraveSoftware", "Application Support/Microsoft Edge",
        "Application Support/Firefox", "Application Support/Arc", "Application Support/Vivaldi", "Application Support/com.operasoftware.Opera",
        "Application Support/com.apple.TCC", "Application Support/Claude", "Application Support/Codex",
        "Application Support/Code/User/globalStorage"))
    unshared_paths = ("Library", "/Library", "/System")      # 設定・自動起動・アプリの保存領域。モデルの置き場ではない
    browsers = ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium")
    needed_tools = ("tmux", "git", "pdftoppm")
    immediate_power = False          # 停止を待たない再起動は管理者権限が要る

    memory_needs_watch = True

    def limit_memory(self, size: int) -> None:
        """macOS は RLIMIT_AS を今の使用量（共有の領域だけで数百 GB）より下げられず、例外になる。"""

    def write_protected(self, data: Path) -> list[Path]:
        """ログインのときに動くもの・動いている AONEXIS 自身（install.sh の導入先は data の隣）。"""
        from app.config import REPO_ROOT

        home = Path.home()
        return [home / "Library" / "LaunchAgents", home / ".zlogin", home / ".zlogout", REPO_ROOT,
                *(data.parent / name for name in ("venv", "python", "tools", "bin", "run", "config"))]

    def os_name(self) -> str:
        return f"macOS {platform.mac_ver()[0]}"

    def disk_usage(self, path: str) -> tuple[int, int, float]:
        # 1 つのディスクを複数のボリュームで分け合うので、ボリュームの使用量ではなく、残りから逆算する（/ は OS の分しか数えない）
        usage = shutil.disk_usage(path)
        used = usage.total - usage.free
        return usage.total, used, round(used / usage.total * 100, 1) if usage.total else 0.0

    def disk_shown(self, mountpoint: str) -> bool:
        return mountpoint == "/" or (mountpoint.startswith("/Volumes/") and mountpoint != "/Volumes/Recovery")     # ほかは OS の内側のボリューム

    external_note = "初めて使うときは、この Mac の画面に macOS の許可の確認が出ます。「許可」を押すまでは内蔵に置きます。"

    def external_drives(self) -> list[dict[str, str]]:
        import psutil

        found = []
        for part in psutil.disk_partitions():                   # 通信の共有は入らない
            if not part.mountpoint.startswith("/Volumes/") or "ro" in part.opts.split(","):
                continue
            info = _disk_info(part.mountpoint)
            if info.get("Internal") is False and info.get("BusProtocol") != "Disk Image":       # .dmg を開いた物は、すぐ消える
                found.append({"path": part.mountpoint, "name": str(info.get("VolumeName") or Path(part.mountpoint).name)})
        return found

    def disk_health(self, device: str) -> tuple[str, str] | None:
        info = _disk_info(device)
        stores = [str(item.get("APFSPhysicalStore", "")) for item in info.get("APFSPhysicalStores", []) if isinstance(item, dict)]
        disk = re.match(r"disk\d+", (stores or [str(info.get("ParentWholeDisk", ""))])[0])
        if disk is None:
            return None
        return disk.group(0), {"Verified": "passed", "Failing": "failed"}.get(str(info.get("SMARTStatus")), "unknown")

    def network_shown(self, name: str, ips: list[str]) -> bool:
        return name != "lo0" and bool(ips)       # 使っていない口が 20 近くある

    def rename_noreplace(self, source: str, destination: str) -> None:
        libc = ctypes.CDLL(None, use_errno=True)
        exclusive = 0x4                          # RENAME_EXCL
        if libc.renamex_np(os.fsencode(source), os.fsencode(destination), ctypes.c_uint(exclusive)) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), destination)      # 同じ名前があれば FileExistsError になる

    def power(self, action: str, immediate: bool = False) -> tuple[bool, str]:
        """OS の「再起動」「システム終了」と同じ（開いているアプリに終了を頼む）。初回だけ、この Mac の画面で許可が要る。"""
        if immediate:
            return False, "Mac では、停止を待たない再起動・シャットダウンはできません"
        if action == "suspend":
            code, out = _run("/usr/bin/pmset", "sleepnow", timeout=15)
            return code == 0, "" if code == 0 else out.strip()
        code, out = _run("/usr/bin/osascript", "-e", f'tell application "System Events" to {"restart" if action == "reboot" else "shut down"}', timeout=15)
        if code == 0:
            return True, ""
        return False, ("この Mac の画面で許可が要ります（システム設定 › プライバシーとセキュリティ › オートメーション で、System Events を入にする）"
                       if code == -1 or "-1743" in out else out.strip())

    def power_abilities(self) -> dict[str, str]:
        return {"can_suspend": "yes", "can_poweroff": "yes"}         # 電源を切る方は、初回だけこの Mac の画面で許可が要る（power）

    def wired_ports(self) -> dict[str, str]:
        ports = re.findall(r"Hardware Port: (.+)\nDevice: (\S+)", _run("/usr/sbin/networksetup", "-listallhardwareports")[1])
        wakes = re.search(r"^\s*womp\s+1\b", _run("/usr/bin/pmset", "-g")[1], re.M)       # 「ネットワークアクセスによってスリープを解除」
        return {device: "" if wakes else "wakeup_disabled" for name, device in ports if re.search(r"Ethernet|LAN", name)}

    def reload_web(self, delay: int = 1) -> tuple[bool, str]:
        """自分に終了の合図を送る。登録（KeepAlive）が起動し直す。登録されていなければ、止まったままになるので断る。"""
        from app.maintenance import shutdown

        if not any(pid == os.getpid() for pid, _, _ in self._agents()):
            return False, "自動起動に登録されていないため、起動し直せません"

        def stop() -> None:
            shutdown.start_exit_guard(30 + shutdown.EXIT_GUARD_SECONDS, force=True)     # 終わりきらないと、起動し直されない
            os.kill(os.getpid(), signal.SIGTERM)

        timer = threading.Timer(float(delay), stop)
        timer.daemon = True
        timer.start()
        return True, ""

    @staticmethod
    def _core_graphics() -> ctypes.CDLL:
        lib = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        lib.CGMainDisplayID.restype = ctypes.c_uint32
        lib.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        return lib

    def screen_on(self) -> bool | None:
        try:
            lib = self._core_graphics()
            screen = lib.CGMainDisplayID()
            return None if not screen else not lib.CGDisplayIsAsleep(screen)
        except (OSError, AttributeError):
            return None

    def set_screen(self, on: bool) -> tuple[bool, str]:
        argv = ("/usr/bin/caffeinate", "-u", "-t", "2") if on else ("/usr/bin/pmset", "displaysleepnow")
        code, out = _run(*argv, timeout=15)
        return code == 0, "" if code == 0 else out.strip()

    @staticmethod
    def _units():
        from app.applications.systemd import user_unit_dir
        from app.platforms.launchd_units import Units

        directory = user_unit_dir()
        # 置き場を分けている試験では、自動起動の置き場も分ける（利用者の ~/Library/LaunchAgents に残さない）
        return Units(directory, directory / "agents" if os.environ.get("CONTROL_DECK_USER_UNIT_DIR") else _agent("web")[2].parent)

    def timer(self, name: str, argv: list[str], cwd: str, at: datetime) -> tuple[bool, str]:
        if _isolated():
            return False, "AONEXIS が隔離した環境で動いているため、予約できません"
        return self._units().timer(name, argv, cwd, at)

    def timer_cancel(self, name: str) -> None:
        self._units().timer_cancel(name)

    @staticmethod
    def _agents() -> list[tuple[int | None, str, str]] | None:
        """AONEXIS の登録の (pid, 前回の終了コード, 名前)。読めなければ None。"""
        rows = registered()
        return None if rows is None else [row for row in rows if row[2].startswith("com.controldeck.")]

    def service_pids(self) -> dict[int, str]:
        import psutil

        names = {pid: (re.sub(r"^com\.controldeck\.unit\.[0-9a-f]+\.", "", label) if label.startswith("com.controldeck.unit.")
                       else label.replace("com.controldeck.", "control-deck-", 1)) + ".service"
                 for pid, _, label in self._agents() or () if pid is not None}
        parents = psutil._ppid_map() if names else {}
        for start in parents:
            seen, pid = [], start
            while pid and pid not in names and pid not in seen:
                seen.append(pid)
                pid = parents.get(pid, 0)
            if pid in names:
                names.update(dict.fromkeys(seen, names[pid]))
        return names

    def process_table(self) -> dict[tuple[int, int], dict[str, Any]] | None:
        """ほかの利用者のプロセスは読めないので、自分のものだけ。プロセスごとの読み書きの量は出ない。"""
        import psutil

        units, clock, table = self.service_pids(), os.sysconf("SC_CLK_TCK"), {}
        for proc in processes():
            try:
                with proc.oneshot():
                    cpu = proc.cpu_times()
                    table[(proc.pid, int(proc.create_time()))] = {
                        "comm": proc.name(), "ticks": (cpu.user + cpu.system) * clock, "rss": proc.memory_info().rss, "rd": None, "wr": None,
                        "unit": units.get(proc.pid, "")}
            except (psutil.Error, OSError, SystemError):      # SystemError は processes() の説明のとおり
                continue
        return table

    def run_confined(self, argv: list[str], timeout: float) -> int | None:
        """書き込みと、管理者になる実行（setuid）は sandbox-exec が断る。使いすぎ（256MB・64 プロセス）は見張って止める。

        残した子は、0.1 秒ごとの見張りで見えたものを覚えておき、最後に止める。見張りの合間に生まれて親と離れた子（setsid して親が
        すぐ終わる）は見えないので残る。その子も書き込みと管理者になる実行はできない。
        """
        import psutil

        profile = '(version 1)(allow default)(deny file-write*)(allow file-write* (literal "/dev/null"))'
        proc = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profile, *argv], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, cwd="/", env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}, start_new_session=True)
        until = time.monotonic() + timeout
        family = {psutil.Process(proc.pid)}

        def look() -> None:
            for item in list(family):
                try:
                    if not item.is_running():
                        family.discard(item)
                    family.update(item.children(recursive=True))      # 親が終わって離れた子の、その先も
                except psutil.Error:
                    pass

        try:
            while True:
                try:
                    return proc.wait(0.1)
                except subprocess.TimeoutExpired:
                    pass
                if time.monotonic() > until:
                    raise subprocess.TimeoutExpired(argv, timeout)
                look()
                if len(family) > 64 or sum(self.rss(item.pid) for item in family) > 256 * 2**20:
                    return 137
        finally:
            look()
            try:
                os.killpg(proc.pid, signal.SIGKILL)      # 残した子も終わらせる
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()
            for item in family:
                try:
                    item.kill()          # psutil が開始時刻も比べる（番号を使い回した無関係のプロセスは止めない）
                except psutil.Error:
                    pass

    def failed_services(self) -> list[str] | None:
        units, agents = self._units(), self._agents()
        if agents is None:
            return None
        failed = [path.stem for path in sorted(units.directory.glob("cdapp-*.service")) if units.show(path.name)["ActiveState"] == "failed"]
        return failed + [label for pid, status, label in agents
                         if pid is None and not label.startswith("com.controldeck.unit.") and status.isdigit() and status != "0"]

    keychain_logins = True
    unit_closes = True
    shared_loopback = True
    unit_timers = False

    @property
    def box_python(self) -> str:
        return sys.executable            # /usr/bin/python3 は開発の道具（CLT）が無いと動かない

    def tool(self, name: str) -> str | None:
        from app.platforms import mac_tool

        if name in mac_tool.TOOLS:
            return _mac_tool(name)
        bundled = APP_TOOLS.get(name)            # アプリ版は、命令を PATH に置かない
        return shutil.which(name) or (bundled if bundled and os.access(bundled, os.X_OK) else None)

    def clone_tree(self, source: Path, target: Path) -> bool:
        from app.platforms import mac_tool

        return mac_tool.copy_tree(str(source), str(target))

    def unit_binds(self, port: int) -> list[str]:
        return [f"--property=SocketBindAllow=tcp:{port}"]

    def forget_env(self, *names: str) -> None:
        from app.platforms import seatbelt

        seatbelt.wipe(*names)

    def unit_hides(self, places: list[Path], *, keep: Path) -> list[str]:
        places = [*places, _agent("web")[2].parents[1] / "Keychains"]
        return [f"--property=InaccessiblePaths={shlex.join(str(p) for p in places)}", f"--property=ReadOnlyPaths={shlex.quote(str(keep))}"]

    def repo_python(self, repo: Path) -> Path:
        own = super().repo_python(repo)
        return own if own.is_file() else Path(sys.executable)        # Mac は 1 つの venv を、版ごとのフォルダの外に置く

    def tree_cpu_seconds(self, pid: int) -> float | None:
        import psutil

        try:
            root = psutil.Process(pid)
            tree = [root, *root.children(recursive=True)]
        except (psutil.Error, OSError):
            return None
        return sum(_cpu_seconds(p.pid) for p in tree)

    @staticmethod
    def _own_links() -> list[tuple[int, Any]]:
        """自分のプロセスの TCP の口の (pid, 口)。全部の一覧は管理者しか読めないので、1 つずつ見る（約 350 件で 0.01 秒）。"""
        import psutil

        found = []
        for proc in processes("uids"):
            if proc.info["uids"] is None or proc.info["uids"].real != os.getuid():
                continue
            try:
                found += [(proc.pid, link) for link in proc.net_connections(kind="tcp")]
            except (psutil.Error, OSError):
                continue                # 見ている間に終わった
        return found

    def client_pids(self, port: int) -> set[int | None]:
        """ほかの利用者の接続は見えない。"""
        import psutil

        return {pid for pid, c in self._own_links() if c.status == psutil.CONN_ESTABLISHED and c.raddr and c.raddr.port == port}

    def listeners(self, port: int) -> list[tuple[str, int | None]]:
        """ほかの利用者の待受は見えないので、持ち主を言い切れるのは 127.0.0.1 の口だけ（ほかは pid を None にする）。
        127.0.0.1 の口を持つ者がいれば、同じ口はほかの誰も開けず、* で開いても 127.0.0.1 への接続は届かない
        （macOS 27.3 で確認。2026-12-27）。逆に、* で待つ相手の 127.0.0.1 は、見えない誰かが持っていることがある。"""
        import psutil

        return [(c.laddr.ip, pid if c.laddr.ip == "127.0.0.1" else None) for pid, c in self._own_links()
                if c.status == psutil.CONN_LISTEN and c.laddr.port == port]

    def unit_pids(self, unit: str) -> list[int]:
        """launchd がこの置き場の unit として動かしているプロセスと、その子孫。親が先に終わって離れたものは数えない。"""
        import psutil

        root = int(self._units().show(unit)["MainPID"])
        if root <= 1:
            return []
        try:
            return sorted([root, *(child.pid for child in psutil.Process(root).children(recursive=True))])
        except psutil.Error:
            return []

    def process_name_and_cwd(self, pid: int) -> tuple[str, str]:
        import psutil

        try:
            proc = psutil.Process(pid)
            return proc.name(), proc.cwd()
        except (psutil.Error, OSError):
            return "", ""

    def terminal_groups(self, pid: int) -> tuple[int, int] | None:
        code, out = _run("/bin/ps", "-o", "pgid=,tpgid=", "-p", str(pid))
        fields = out.split()
        return (int(fields[0]), int(fields[1])) if code == 0 and len(fields) == 2 else None

    def command_lines(self) -> list[str]:
        return ["\0".join(p.info["cmdline"]) for p in processes("cmdline") if p.info["cmdline"]]
