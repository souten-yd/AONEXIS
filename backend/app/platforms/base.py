"""どの OS でも同じ形で答える口。既定は「この OS では取れない・使えない」。"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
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
    apple_silicon = False
    irodori_target = "linux-x64"

    def shell_idle(self, pid: int) -> bool:
        """シェルに子プロセスがいないと確認できた場合だけ True。"""
        return False

    def supports_irodori(self) -> bool:
        return False

    has_login_services = False       # ログインと一緒に起動する常駐（login_service*）を扱えるか
    gpu_api = ""                     # OS が決まれば決まる GPU の使い方（macOS の Metal）。Linux は機械ごとに調べる
    ram_dir: Path | None = None      # 中身が RAM に載る置き場所。無い OS では None（SSD へ代わりに書かない）
    box_browser = True               # 箱の中で Chrome を動かせるか
    data_disks = True                # データ用のディスク（/data1tb・/data2tb）を持つ前提の OS か
    binary_target = "Linux x86-64"   # この機械で書き出した単体のアプリが動く機械（画面に出す）
    default_shell = "/bin/bash"      # 設定 terminal.shell が無いときのターミナルのシェル
    tool_dirs: tuple[str, ...] = ()  # 利用者が自分で入れた道具の置き場（macOS の Homebrew）。常駐の PATH には入っていない

    def install_command(self, package: str) -> str:
        """足りない道具を入れる命令（画面の案内に出す）。Linux は apt。"""
        return f"sudo apt install {package}"

    def extend_path(self, environ: dict[str, str] | None = None) -> list[str]:
        """tool_dirs のうち、ある物を PATH の後ろへ足す（OS の道具を先に使う）。足した物を返す。

        launchd の常駐の PATH は /usr/bin:/bin:/usr/sbin:/sbin だけで、Homebrew で入れた tmux などが見えなかった。"""
        env = os.environ if environ is None else environ
        have = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        added = [d for d in self.tool_dirs if d not in have and Path(d).is_dir()]
        if added:
            env["PATH"] = os.pathsep.join(have + added)
        return added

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

    def gpu(self) -> dict[str, Any] | None:
        """OS から直に読める GPU の状態（monitoring/gpu.py の GpuSample と同じ項目）。読めない OS では None（専用の道具で読む）。"""
        return None

    def login_service(self, name: str) -> dict[str, Any]:
        """ログインと一緒に起動する ControlDeck の部品の状態。{installed, operable, running, pid, autostart}。

        operable は、今すぐの起動と停止の両方ができるか（片方だけできる環境で止めると、戻せなくなる）。"""
        return {"installed": False, "operable": False, "running": False, "pid": None, "autostart": False}

    def login_service_run(self, name: str, running: bool) -> tuple[bool, str]:
        """今すぐ起動・停止する（次のログインで起動するかは変えない）。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def login_service_autostart(self, name: str, enabled: bool) -> tuple[bool, str]:
        """次のログインから起動するかを変える（今の稼働は変えない）。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def wait_signal(self, signals: frozenset[int]) -> SignalOrigin:
        """block 済みの合図を 1 つ待つ。"""
        return SignalOrigin(signo=int(signal.sigwait(signals)))

    def model_dir(self, data: Path) -> Path | None:
        """モデルのファイルを置く決まった場所（data は ControlDeck のデータの場所）。専用のドライブを設定で選ぶ OS では None。"""
        return None

    def unit_dir(self) -> Path:
        """常駐の指示書（systemd の書き方）を置く場所。"""
        return Path.home() / ".config" / "systemd" / "user"

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        """常駐の操作（引数は systemctl と同じ。user=False は機械全体の常駐）。管理の仕組みが無ければ失敗の結果を返し、例外にしない。"""
        return subprocess.CompletedProcess(["service", *args], 1, "", f"{self.name} では常駐の操作に未対応です")

    needs_box = False                        # 箱が使えないとき、囲いなしで代わりに動かさず断る OS か
    shared_loopback = False          # 箱の 127.0.0.1 がこの機械と同じか（macOS の箱は通信の空間を分けられない）
    unit_timers = True               # 決まった時刻に動かす指示書（.timer）を扱えるか。扱えない OS では本体が時刻を見る
    box_python = "/usr/bin/python3"  # 箱の中で使える、標準ライブラリだけの Python

    def tool(self, name: str) -> str | None:
        """箱と一時ユニットの道具（systemd-run・systemctl・journalctl・podman）の場所。無ければ None。"""
        return shutil.which(name)

    def unit_hides(self, places: list[Path], *, keep: Path) -> list[str]:
        """一時ユニットから読ませない場所の指定（systemd-run の引数）。keep はその中でも読ませるファイル。"""
        return []

    def repo_python(self, repo: Path) -> Path:
        """そのリポジトリの依存が入った Python。"""
        return repo / ".venv" / "bin" / "python"

    def tree_cpu_seconds(self, pid: int) -> float | None:
        """pid とその子孫が使った CPU 時間（秒）。読めなければ None。"""
        return None

    def process_name_and_cwd(self, pid: int) -> tuple[str, str]:
        """プロセスの名前と作業フォルダ。読めなければ空。"""
        return "", ""

    def terminal_groups(self, pid: int) -> tuple[int, int] | None:
        """(プロセスのグループ, その端末で前面にいるグループ)。読めなければ None。"""
        return None

    def command_lines(self) -> list[str]:
        """動いているプロセスの引数（空白でつないだもの）。読めた分だけ。"""
        return []
