"""macOS。常駐の操作（launchd）はまだ持たず、base の「未対応」を返す。"""
from __future__ import annotations

import ctypes

from app.platforms.base import HostPlatform, Memory


class MacPlatform(HostPlatform):
    name = "macos"
    default_shell = "/bin/zsh"       # macOS の標準（bash 3.2 は起動のたびに切り替えの案内を出す）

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
