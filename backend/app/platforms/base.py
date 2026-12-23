"""どの OS でも同じ形で答える口。既定は「この OS では取れない・使えない」。"""
from __future__ import annotations

import os
import signal
import subprocess
from collections.abc import Callable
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

    # --- 本体の更新（maintenance/self_update）。run は命令を 1 つ流して標準出力を返し、失敗なら例外にする関数。
    def update_problem(self) -> str:
        """この動かし方では本体を更新できない理由（画面に出す短い文）。更新できれば空。"""
        return f"{self.name} では本体の更新に未対応です"

    def git_problem(self) -> str:
        """git を呼べない理由。呼べれば空。"""
        return ""

    def web_active(self, run: Callable[..., str]) -> bool:
        """本体が、更新のあとで再起動できる常駐として動いているか。"""
        return False

    def restart_web(self, run: Callable[..., str], *, confirm: bool = True) -> str:
        """本体を再起動する（confirm は、動いていることまで確かめるか）。できなければ理由を返す。"""
        return self.update_problem()

    def start_update_job(self, run: Callable[..., str], *, unit: str, argv: list[str], cwd: Path, description: str, options: list[str]) -> str:
        """更新の仕事を、本体が止まっても続く別の仕事として始める（options は systemd-run にだけ渡す）。始められなければ理由を返す。"""
        return self.update_problem()

    def update_job_lost(self) -> str:
        """更新の仕事が、結果を書かずに消えていれば、画面に出す文。動いている・確かめられないときは空。"""
        return ""

    def rollback_problem(self, read: Callable[[str], str]) -> str:
        """その版へ画面から戻せない理由。戻せれば空（read は戻し先の版のファイルを読む。無ければ空文字）。"""
        return ""

    def update_python(self, repo: Path) -> str:
        """更新の仕事を動かす python。"""
        return str(repo / ".venv" / "bin" / "python")

    def prepare_command(self, repo: Path) -> list[str]:
        """新しいソースに合わせて、Python の部品と画面を整える命令（本体の登録・起動には触れない）。"""
        return ["bash", str(repo / "deck.sh"), "update-prepare"]

    def backup_command(self, repo: Path, out: Path) -> list[str]:
        """データと設定のバックアップを out に作る命令。"""
        return ["bash", str(repo / "deck.sh"), "backup", str(out)]

    def unit_dir(self) -> Path:
        """常駐の指示書（systemd の書き方）を置く場所。"""
        return Path.home() / ".config" / "systemd" / "user"

    def service(self, *args: str, user: bool = True, timeout: float = 30) -> subprocess.CompletedProcess[str]:
        """常駐の操作（引数は systemctl と同じ。user=False は機械全体の常駐）。管理の仕組みが無ければ失敗の結果を返し、例外にしない。"""
        return subprocess.CompletedProcess(["service", *args], 1, "", f"{self.name} では常駐の操作に未対応です")
