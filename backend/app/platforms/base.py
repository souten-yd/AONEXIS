"""どの OS でも同じ形で答える口。既定は「この OS では取れない・使えない」。"""
from __future__ import annotations

import os
import platform
import shutil
import signal
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, NamedTuple

try:
    import resource
except ImportError:          # Windows には無い
    resource = None


class LanPort(NamedTuple):
    """本物のネットワークの口（lan_ports）。"""
    mac: str                # 空なら psutil の値を使う（本物が読める OS）
    issue: str              # 眠っている間に起こせない理由（node_pair.WAKE_REASONS の名前。空なら Wake-on-LAN で起こせる見込み。Wi-Fi は wifi_only）
    linked: bool            # ケーブルがつながっているか。住所の有無では決めない（起きた直後・ブリッジの下の口には、住所が無い）


@dataclass(frozen=True)
class Memory:
    """RAM（バイト）。"""

    total: int
    available: int
    swap_total: int = 0
    swap_free: int = 0
    loadable: int = 0          # 大きい物を新しく載せるときに空けられる量。available と違う OS だけが入れる（0 は同じ）


@dataclass(frozen=True)
class SignalOrigin:
    """受け取った合図。送り主が分からない OS では pid・uid が None。"""

    signo: int
    pid: int | None = None
    uid: int | None = None


def processes(*attrs: str) -> Iterator[Any]:
    """動いているプロセス（psutil.Process）を 1 つずつ。attrs は .info に入る。

    psutil.process_iter(attrs) と違い、読めないものは飛ばして続ける。macOS では、終わりかけのプロセスの引数や名前を読むと SystemError に
    なることがあり（2026-12-26 に再現。約 1 万回に 2 回）、そのままだと 1 つのために一覧の全部が読めなくなる。"""
    import psutil

    for proc in psutil.process_iter():
        try:
            proc.info = proc.as_dict(attrs)
        except (psutil.Error, OSError, SystemError):
            continue
        yield proc


class HostPlatform:
    name = "unknown"
    apple_silicon = False
    irodori_target = "linux-x64"

    def shell_idle(self, pid: int) -> bool:
        """シェルに子プロセスがいないと確認できた場合だけ True。"""
        return False

    def desktop_in_use(self) -> bool:
        """この機械の画面の前で人が使っているか（ログイン中で、ロックも、しばらく触っていない印も無い）。分からない OS では False。"""
        return False

    def sleep_blockers(self) -> list[str] | None:
        """OS に「眠らせないで」と頼んでいる物の名前（更新・バックアップ・動画の再生など。その OS の標準の印）。その印を持たない OS では空。
        印はあるのに、いま確かめられないときは None（呼んだ側は眠らせない）。"""
        return []

    def supports_irodori(self) -> bool:
        return False

    def supports_strata(self) -> bool:
        """Strata（LLM のランタイム）の配布物がこの機械で動くか。動く条件はここだけに書く。"""
        return False

    def os_major(self) -> int:
        """OS の大きい方の版（macOS 27.3 なら 27）。版で機能が分かれない OS では 0。"""
        return 0

    has_login_services = False       # ログインと一緒に起動する常駐（login_service*）を扱えるか
    gpu_api = ""                     # OS が決まれば決まる GPU の使い方（macOS の Metal）。Linux は機械ごとに調べる
    ram_dir: Path | None = None      # 中身が RAM に載る置き場所。無い OS では None（SSD へ代わりに書かない）
    box_browser = True               # 箱の中で Chrome を動かせるか
    data_disks = True                # データ用のディスク（/data1tb・/data2tb）を持つ前提の OS か
    binary_target = "Linux x86-64"   # この機械で書き出した単体のアプリが動く機械（画面に出す）
    default_shell = "/bin/bash"      # 設定 terminal.shell が無いときのターミナルのシェル
    tool_dirs: tuple[str, ...] = ()  # 利用者が自分で入れた道具の置き場（macOS の Homebrew）。常駐の PATH には入っていない

    # ---- AI（モデルの載る量・ナレッジの保存先） ----
    node_kind = "linux"              # 機械の一覧に出すこの機械の種類（linux か mac）
    unified_memory = False           # GPU が RAM を分け合って使うか
    search_without_searxng = False   # SearXNG を導入していないとき、検索の語を DuckDuckGo へ送ってよいか

    def product_name(self) -> str:
        """この機械の製品名（利用者が名前を付けていないときに見せる）。分からない OS では空。"""
        return ""

    def gpu_memory_limit(self) -> int | None:
        """GPU が使える量（バイト）を OS から決められるとき、その値。GPU ごとに調べる OS では None。"""
        return None

    def mount_of(self, path: Path) -> tuple[str, str, str] | None:
        """path が実際に載っているディスクの (場所, ファイルシステムの種別, 元)。/proc/self/mountinfo で読む OS では None。"""
        return None

    def wav_argv(self, source: Path, target: Path, rate: int) -> list[str] | None:
        """ffmpeg が無いとき、音声を rate Hz・16 bit・1 ch の WAV に変える命令。OS に付いていなければ None。"""
        return None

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

    def memory_pressure(self) -> int | None:
        """OS が知らせるメモリの圧迫: 0 = 普通・1 = 注意・2 = 危険。知らせを持たない・読めないときは None（空きの量だけで決める）。"""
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

    def cpu_sensors(self) -> tuple[float | None, int | None] | None:
        """OS から直に読める CPU の温度（°C）とファンの回転数。None の OS では、今までどおり hwmon を読む（monitoring/collector.py）。"""
        return None

    def login_service(self, name: str) -> dict[str, Any]:
        """ログインと一緒に起動する ControlDeck の部品の状態。{installed, operable, running, pid, autostart, unknown}。

        operable は、今すぐの起動と停止の両方ができるか（片方だけできる環境で止めると、戻せなくなる）。
        unknown は、登録はあるのに、動いているかを読めなかったとき True（running は False のまま）。"""
        return {"installed": False, "operable": False, "running": False, "pid": None, "autostart": False, "unknown": False}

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
        """この本体が、再起動できる常駐として動いているか。同じ機械で別に起こした本体（検証用）では False（本番の常駐に触らない）。"""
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

    def service_problem(self) -> str:
        """常駐を起こす・止めることが、この起動ではできない理由。できれば空。"""
        return ""

    def launch_service(self, name: str, argv: list[str], *, env: dict[str, str], log: Path, timeout: int, left: str) -> tuple[int, str]:
        """argv を 1 回動かして終わりを待ち、argv が切り離して残したプロセスを name の常駐として本体から独立に生かす。
        left は残るプロセスの引数にだけある語。出力は log に足す。(終了コード, 起動の仕組みからの理由)。"""
        return 1, f"{self.name} では常駐の操作に未対応です"

    def cpu_flags(self) -> set[str]:
        return set()

    def launch_foreground_service(self, name: str, argv: list[str], *, env: dict[str, str], log: Path) -> tuple[int, str]:
        """argv 自身が常駐する仕事を起動し、実行開始まで待つ。すでに動いているものを止めない。"""
        return 1, f"{self.name} では常駐の操作に未対応です"

    def service_alive(self, name: str, left: str) -> bool:
        """launch_service で始めたものが残っているか（起動中・停止中を含む）。"""
        return False

    def service_owns(self, name: str, left: str, pid: int) -> bool:
        """pid が launch_service で始めた name の中のプロセスか。"""
        return False

    def end_service(self, name: str, left: str) -> None:
        """launch_service で始めたものを、起動の途中でも残ったプロセスごと止める。"""

    # ---- 常駐を見る（本番の操作の道具・診断）。起こす・止めるは service()。名前と値の語は、どの OS でも systemd と同じ ----
    stop_steps = "./deck.sh stop"    # 本体の止め方（端末で使う道具の案内）

    def unit_names(self) -> list[str]:
        """管理の仕組みが今持っている常駐（.service）。止めてあるだけの物は出ないことがある。"""
        return []

    def unit_state(self, unit: str) -> dict[str, str]:
        """常駐の様子。LoadState（無ければ not-found）・ActiveState・SubState・NRestarts・ActiveEnterTimestamp・MainPID。"""
        return {"LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead"}

    def unit_log(self, unit: str, *, minutes: int, lines: int, priority: str = "") -> tuple[list[str], str]:
        """常駐の記録の、新しい方から lines 行（古い順）と、読む人への断り書き。priority は err・warning・info（それより重い物を含む）。"""
        return [], f"{self.name} では常駐の記録を読めません"

    def unit_crashes(self, since: float) -> list[dict[str, Any]]:
        """異常に終わった常駐（ts・unit・kind・message）。journal から読む OS では使わない（空）。"""
        return []

    def memory_kills(self, since: float) -> list[dict[str, Any]] | None:
        """メモリ不足で OS が止めたプロセス（ts・pid・process・anon_rss_gb・shmem_rss_gb・unit）。記録を読めなければ None。
        journal から読む OS では使わない。"""
        return None

    def listening(self) -> list[tuple[str, int]]:
        """この機械で TCP を待ち受けている (アドレス, 番号)。Mac は AONEXIS と同じ利用者の物だけ。"""
        return []

    # ---- 管理と情報（System・Files・電源・診断） ----
    has_systemd = True                       # 常駐・そのログ（journal）・時刻の予約・デスクトップの入切を systemd が受け持つ OS か
    folds_case = False                       # 大文字と小文字を同じ名前とみなすファイルシステムか
    private_paths: tuple[str, ...] = ()      # Files で読み書きとも断る場所（ホームからの相対か絶対。共通の一覧に足す分）
    unshared_paths: tuple[str, ...] = ()     # モデルの共有の根にできない場所（private_paths に足す分。Files では開ける）
    browsers: tuple[str, ...] = ()           # PATH に無いブラウザの実行ファイル
    needed_tools: tuple[str, ...] = ("tmux", "podman", "journalctl", "git", "pdftoppm")   # 自己診断で有無を見る道具
    immediate_power = True                   # サービスの停止を待たない再起動・シャットダウンができるか

    def os_name(self) -> str:
        """画面に出す OS の名前。"""
        return platform.platform()

    def write_protected(self, data: Path) -> list[Path]:
        """Files で書き込みだけ断る場所（共通の一覧に足す分。data は ControlDeck のデータの場所）。"""
        return []

    def disk_usage(self, path: str) -> tuple[int, int, float]:
        """(総量, 使用量, 使用率 %)。"""
        import psutil

        usage = psutil.disk_usage(path)
        return usage.total, usage.used, usage.percent

    def disk_shown(self, mountpoint: str) -> bool:
        """画面のディスクの一覧に出すか。"""
        return True

    def disk_health(self, device: str) -> tuple[str, str] | None:
        """(物理ディスクの名前, SMART の状態 passed / failed / unknown)。OS の専用の口が無ければ None。"""
        return None

    external_note = ""                       # 外付けのディスクを初めて使うとき、この機械の画面で利用者がする事（画面に出す文）

    def external_drives(self) -> list[dict[str, str]]:
        """書き換えの多い物を置く場所に選んでよい、別に足したディスク。[{path: ディスクの根, name: 名前}]。
        今つながっていて、読むだけでない物。書けるかは、使う側が毎回確かめる。"""
        return []

    def network_shown(self, name: str, ips: list[str]) -> bool:
        """画面のネットワークの一覧に出すか。"""
        return name != "lo"

    def rename_noreplace(self, source: str, destination: str) -> None:
        """上書きせずに名前を変える（同じ名前があれば FileExistsError）。仕組みが無ければ NotImplementedError。"""
        raise NotImplementedError

    def fd_path(self, fd: int) -> str:
        """子プロセスへ渡した fd を、ファイルの名前として指すパス。"""
        return f"/dev/fd/{fd}"

    def pinned_path(self, fd: int) -> str | None:
        """開いている fd と同じ実体を、名前を差し替えられても何度でも先頭から開けるパス。持たない OS では None。"""
        return None

    def pids_with_argument(self, text: str) -> list[int]:
        """起動の引数に text を含むプロセス。"""
        return [proc.pid for proc in processes("cmdline") if any(text in item for item in proc.info["cmdline"] or ())]

    def client_pids(self, port: int) -> set[int | None]:
        """この機械の中から port へ TCP でつないでいるプロセス。読めない相手は None。"""
        import psutil

        return {c.pid for c in psutil.net_connections(kind="tcp")
                if c.status == psutil.CONN_ESTABLISHED and c.raddr and c.raddr.port == port}

    def listeners(self, port: int) -> list[tuple[str, int | None]]:
        """port を TCP で待ち受けているもの全部の (アドレス, pid)。pid が読めない相手は None。"""
        import psutil

        return [(c.laddr.ip, c.pid) for c in psutil.net_connections(kind="tcp")
                if c.status == psutil.CONN_LISTEN and c.laddr.port == port]

    def unit_pids(self, unit: str) -> list[int]:
        """動いている常駐 unit の中の全プロセス。動いていない・確かめられないなら空。"""
        return []

    def in_unit(self, pid: int, unit: str) -> bool:
        """pid が、動いている常駐 unit の中のプロセスか。"""
        return pid in self.unit_pids(unit)

    def rss(self, pid: int) -> int:
        """プロセスが使っている RAM（バイト）。読めなければ 0。"""
        import psutil

        try:
            return psutil.Process(pid).memory_info().rss
        except (psutil.Error, OSError):
            return 0

    memory_needs_watch = False               # limit_memory が効かず、親が rss を見張って止める OS か

    def limit_memory(self, size: int) -> None:
        """子プロセスの中で呼び、使えるメモリの上限を付ける。"""
        resource.setrlimit(resource.RLIMIT_AS, (size, size))

    def power(self, action: str, immediate: bool = False) -> tuple[bool, str]:
        """機械の再起動（reboot）・シャットダウン（shutdown）・眠らせる（suspend）。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def power_abilities(self) -> dict[str, str]:
        """AONEXIS がいまの権限のまま、この機械を眠らせられるか・電源を切れるか（yes・no・challenge＝人の認証が要る・unknown）。"""
        return {"can_suspend": "no", "can_poweroff": "no"}

    def lan_ports(self) -> dict[str, LanPort]:
        """本物のネットワークの口。仮想の口は入れない。"""
        return {}

    def reload_web(self, delay: int = 1) -> tuple[bool, str]:
        """応答を返したあと（delay 秒後）に AONEXIS 自身を起動し直す。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def screen_on(self) -> bool | None:
        """この機械の画面が点いているか。分からなければ None。"""
        return None

    def set_screen(self, on: bool) -> tuple[bool, str]:
        """画面だけを点ける・消す（アプリは止めない）。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def timer(self, name: str, argv: list[str], cwd: str, at: datetime) -> tuple[bool, str]:
        """決めた時刻に 1 回だけ動かす予約。(成否, 理由)。"""
        return False, f"{self.name} では未対応です"

    def timer_cancel(self, name: str) -> None:
        """timer の予約を消す（無ければ何もしない）。"""

    def failed_services(self) -> list[str] | None:
        """異常終了したままの常駐。調べられなければ None。"""
        return None

    def service_pids(self) -> dict[int, str]:
        """AONEXIS の常駐と、その子孫の {pid: 名前}（Linux の unit の名前に揃える）。cgroup で引ける OS では使わない（空）。"""
        return {}

    def process_table(self) -> dict[tuple[int, int], dict[str, Any]] | None:
        """負荷の記録に使うプロセスの一覧（procstats.ProcessSampler._scan と同じ形に、unit を足したもの）。/proc で読む OS では None。"""
        return None

    def run_confined(self, argv: list[str], timeout: float) -> int | None:
        """状態の確認の命令を、書き込めない囲いの中で 1 回動かし、終了コードを返す（時間切れは TimeoutExpired）。
        None は、呼び出し側が systemd で囲う OS。"""
        return None

    keychain_logins = False                  # Claude Code がログインを OS のキーチェーンに置き、ファイルでは分からない OS か
    shared_loopback = False          # 箱の 127.0.0.1 がこの機械と同じか（macOS の箱は通信の空間を分けられない）
    unit_timers = True               # 決まった時刻に動かす指示書（.timer）を扱えるか。扱えない OS では本体が時刻を見る
    box_python = "/usr/bin/python3"  # 箱の中で使える、標準ライブラリだけの Python

    def tool(self, name: str) -> str | None:
        """OS で置き場や形の違う道具（systemd-run・systemctl・journalctl・podman・tailscale）の場所。無ければ None。"""
        return shutil.which(name)

    def clone_tree(self, source: Path, target: Path) -> bool:
        """フォルダかファイルを、中身を共有した写し（書いても元は変わらない）で置く。置き場にもう物があるときは写さない。できない OS・ディスクでは False。"""
        return False

    def unit_binds(self, port: int) -> list[str]:
        """AONEXIS の番号で待つ一時の実行（中継・関所）に足す systemd-run の引数。箱の 127.0.0.1 がこの機械と同じ OS だけ。"""
        return []

    def forget_env(self, *names: str) -> None:
        """読み終えた鍵の環境変数を、ほかのプロセスから読める場所から消す。読めない OS では何もしない。"""

    unit_closes = False              # 一時ユニットの指定（ProtectSystem・InaccessiblePaths など）が必ず効く OS か。効かない OS では、中で箱を動かす

    def unit_hides(self, places: list[Path], *, keep: Path) -> list[str]:
        """一時ユニットから読ませない場所の指定（systemd-run の引数）。keep はその中でも読ませるファイル。unit_closes の OS だけ。"""
        raise NotImplementedError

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

    def descendant_args(self, pid: int, depth: int) -> Iterator[list[str]]:
        """pid の子孫の起動の引数。近い子から depth 段まで。読めないものは飛ばす。"""
        import psutil

        level = [pid]
        for _ in range(depth):
            below = []
            for parent in level:
                try:
                    below += psutil.Process(parent).children()
                except (psutil.Error, OSError, SystemError):
                    continue
            for child in below:
                try:
                    yield child.cmdline()
                except (psutil.Error, OSError, SystemError):
                    continue
            level = [child.pid for child in below]
