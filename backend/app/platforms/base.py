"""どの OS でも同じ形で答える口。既定は「この OS では取れない・使えない」。"""
from __future__ import annotations

import signal
import subprocess
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Memory:
    """RAM（バイト）。"""

    total: int
    available: int
    swap_total: int = 0
    swap_free: int = 0


@dataclass(frozen=True)
class SignalOrigin:
    """受け取った合図。送り主が分からない OS では pid・uid が None。"""

    signo: int
    pid: int | None = None
    uid: int | None = None


class HostPlatform:
    name = "unknown"
    default_shell = "/bin/bash"      # 設定 terminal.shell が無いときのターミナルのシェル

    def memory(self) -> Memory | None:
        """RAM の総量と空き。読めなければ None。"""
        return None

    def memory_breakdown(self) -> dict[str, Any] | None:
        """キャッシュの内訳まで含む利用量（監視の画面用）。内訳を持たない OS では None。"""
        return None

    def cpu_mhz(self) -> float | None:
        """今の CPU の周波数。取れなければ None（監視の全体を止めない）。"""
        import psutil

        try:
            freq = psutil.cpu_freq()
        except Exception:  # noqa: BLE001 - psutil は OS によって SystemError も投げる
            return None
        return freq.current if freq else None

    def private_memory(self) -> int | None:
        """このプロセスだけが使っているメモリ（バイト）。取れなければ None。"""
        return None

    def limit_malloc_arenas(self, count: int) -> bool:
        """thread ごとの確保領域の数を絞る（thread を作る前に呼ぶ）。仕組みが無い OS では False。"""
        return False

    def release_free_memory(self) -> bool:
        """解放済みなのに手元に残っている空きを OS へ返す。仕組みが無い OS では False。"""
        return False

    def wait_signal(self, signals: frozenset[int]) -> SignalOrigin:
        """block 済みの合図を 1 つ待つ。"""
        return SignalOrigin(signo=int(signal.sigwait(signals)))

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        """常駐の操作（引数は systemctl と同じ。user=False は機械全体の常駐）。管理の仕組みが無ければ失敗の結果を返し、例外にしない。"""
        return subprocess.CompletedProcess(["service", *args], 1, "", f"{self.name} では常駐の操作に未対応です")
