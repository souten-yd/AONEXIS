"""macOS。

常駐は 2 種類ある。
- login_service*: deploy/macos/service.sh が登録した ControlDeck の部品（com.controldeck.<名前>）。登録そのものは作らない・消さない。
- service: アプリや llama.cpp のために ControlDeck が書いた指示書。launchd への読み替えは launchd_units.py。
"""
from __future__ import annotations

import ctypes
import os
import platform
import plistlib
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.platforms import launchd_web
from app.platforms.base import HostPlatform, Memory


_NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")


def _run(*argv: str, timeout: float = 5.0) -> tuple[int, str]:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, str(exc)
    return done.returncode, (done.stdout or done.stderr).decode("utf-8", "replace")


def _isolated() -> bool:
    """このプロセスが隔離（sandbox）の中か。中からは launchd へ登録できず、止めたものを起動し直せない。"""
    try:
        check = ctypes.CDLL(None).sandbox_check
    except (OSError, AttributeError):
        return False
    check.restype = ctypes.c_int
    return check(os.getpid(), None, 0) != 0


def _agent(name: str) -> tuple[str, str, Path]:
    """(利用者の領域, 登録の名前, 設定ファイル)。"""
    if not _NAME.fullmatch(name):
        raise ValueError("部品の名前が正しくありません")
    import pwd

    home = Path(pwd.getpwuid(os.getuid()).pw_dir)        # HOME は隔離した環境で差し替わっている
    label = f"com.controldeck.{name}"
    return f"gui/{os.getuid()}", label, home / "Library" / "LaunchAgents" / f"{label}.plist"


# 道具の名前と Homebrew の formula が違う物
BREW_FORMULAS = {"guacd": "guacamole-server"}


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

    has_login_services = True
    gpu_api = "metal"
    default_shell = "/bin/zsh"       # macOS の標準（bash 3.2 は起動のたびに切り替えの案内を出す）
    tool_dirs = ("/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin")   # Apple silicon と Intel の Homebrew

    def install_command(self, package: str) -> str:
        return f"brew install {BREW_FORMULAS.get(package, package)}"

    def memory(self) -> Memory | None:
        import psutil

        try:
            ram, swap = psutil.virtual_memory(), psutil.swap_memory()
        except (OSError, RuntimeError):
            return None
        return Memory(ram.total, ram.available, swap.total, swap.free)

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
                **dict.fromkeys(("temperature_c", "hotspot_c", "power_watts", "power_cap_watts", "fan_percent", "fan_rpm", "clock_mhz"))}

    def model_dir(self, data: Path) -> Path | None:
        return data.parent / "models"        # 導入先の中（データの隣）。モデルは大きいのでバックアップの対象（データ）には入れない

    def update_problem(self) -> str:
        from app.config import isolated

        if isolated() or _isolated():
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
        from app.applications.systemd import user_unit_dir
        from app.platforms.launchd_units import Units

        argv = ["service", *args]
        if not user:
            return subprocess.CompletedProcess(argv, 1, "", "macOS では機械全体の常駐は扱いません")
        if args[0] in ("start", "restart", "stop", "kill") and _isolated():
            return subprocess.CompletedProcess(argv, 1, "", "AONEXIS が隔離した環境で動いているため、起動・停止できません")
        try:
            units = Units(user_unit_dir(), _agent("web")[2].parent)
            return subprocess.CompletedProcess(argv, *units.command(*args))
        except (OSError, ValueError) as exc:
            return subprocess.CompletedProcess(argv, 1, "", str(exc))

    def login_service(self, name: str) -> dict[str, Any]:
        domain, label, plist = _agent(name)
        if not plist.is_file():
            return super().login_service(name)
        code, out = _run("/bin/launchctl", "print", f"{domain}/{label}")
        pid = re.search(r"^\tpid = (\d+)", out, re.MULTILINE) if code == 0 else None
        _, disabled = _run("/bin/launchctl", "print-disabled", domain)
        return {"installed": True, "operable": not _isolated(), "running": pid is not None, "pid": int(pid.group(1)) if pid else None,
                "autostart": f'"{label}" => disabled' not in disabled}

    def login_service_run(self, name: str, running: bool) -> tuple[bool, str]:
        domain, label, plist = _agent(name)
        before = self.login_service(name)
        if not before["installed"]:
            return False, "自動起動に登録されていません"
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
            if self.login_service(name)["running"] == running:
                return True, ""
            time.sleep(0.5)
        return False, "起動しませんでした" if running else "止まりませんでした"

    def login_service_autostart(self, name: str, enabled: bool) -> tuple[bool, str]:
        domain, label, plist = _agent(name)
        if not plist.is_file():
            return False, "自動起動に登録されていません"
        code, out = _run("/bin/launchctl", "enable" if enabled else "disable", f"{domain}/{label}")
        return code == 0, "" if code == 0 else out.strip()
