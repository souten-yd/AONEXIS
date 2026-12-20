"""OS との窓口。機能の側は `host` だけを使い、OS の違い（Linux / macOS）はこの中に閉じる。

足し方: base.py に「使えないときの戻り値」を持つ口を 1 つ足し、linux.py・macos.py で必要な方だけ実装する。
機能の側に sys.platform の分岐や、/proc・/sys・systemctl の直の呼び出しを増やさない。
"""
from __future__ import annotations

import sys

from app.platforms.base import HostPlatform, Memory


def _select() -> HostPlatform:
    if sys.platform.startswith("linux"):
        from app.platforms.linux import LinuxPlatform

        return LinuxPlatform()
    if sys.platform == "darwin":
        from app.platforms.macos import MacPlatform

        return MacPlatform()
    return HostPlatform()


host: HostPlatform = _select()

__all__ = ["HostPlatform", "Memory", "host"]
