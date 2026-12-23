"""macOS の隔離（/usr/bin/sandbox-exec）の決まりを作り、その隔離の中にいるプロセスを見分ける。

- 決まりは「全部断る」から始め、見せる場所・書ける場所・通信先だけを開ける。場所は実体のパス（realpath）で書く
  （macOS は開いたファイルの実体で判定するので、リンクを置いても外は読めない）。
- つなぎ口（渡したフォルダ）そのものは消す・置き換えることを断る。置き換えられると、次の起動で別の場所を渡してしまう。
- 決まりの中に名前の印を入れる。隔離は子へ引き継がれて外せないので、印を尋ねれば、親が替わったプロセスも残らず見つかる。
"""
from __future__ import annotations

import ctypes
import fcntl
import os
import signal
import subprocess
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

SANDBOX_EXEC = "/usr/bin/sandbox-exec"
_F_GETPATH = 50
_GLOBAL_NAME, _NO_REPORT = 2, 0x40000000       # <sandbox.h> の SANDBOX_FILTER_GLOBAL_NAME・SANDBOX_CHECK_NO_REPORT

# どの箱でも読める、OS と開発の道具（利用者の物は入らない）
SYSTEM_READ = ("/bin", "/sbin", "/usr", "/System", "/Library/Apple", "/Library/Developer", "/Library/Frameworks", "/Library/Java",
               "/private/etc", "/private/var/select", "/private/var/db/xcode_select_link", "/private/var/db/timezone",
               "/Applications/Xcode.app")
# 名前の解決と、つなぐ先の証明書の確認（鍵束には触れさせない）
_NET_SERVICES = ("com.apple.SystemConfiguration.configd", "com.apple.SystemConfiguration.DNSConfiguration", "com.apple.dnssd.service",
                 "com.apple.networkd", "com.apple.trustd", "com.apple.trustd.agent")


@dataclass
class Rules:
    name: str                                                   # 印（プロセスを見分ける名前）
    mounts: list[tuple[str, str]] = field(default_factory=list)  # (場所, "ro" | "rw" | "hide")。深い場所の指定が勝つ
    read_all: bool = False                                      # 場所を隠さず読ませる（hide だけは読めない）
    internet: bool = False                                      # この Mac の外への通信
    local_ports: list[int] | None = field(default_factory=list)  # この Mac の中でつないでよい port。None は全部
    tty: str = ""                                               # 引き継いだ端末（対話の画面）。ほかの端末には触れさせない
    closed_ports: list[int] = field(default_factory=list)       # 待ち受けさせない port（AONEXIS と、ほかの箱が使う番号）
    metadata: list[str] = field(default_factory=list)           # 大きさなどだけを見せる場所（引き継いだ出力先のファイル）


def _q(path: str) -> str:
    if any(ord(c) < 32 for c in path):
        raise ValueError("場所の名前に使えない文字があります")
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _inside(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip("/") + "/")


def marker(name: str) -> str:
    return f"aonexis.box.{name}"


def _real(path: str) -> str:
    """OS が使う 1 つの書き方。規則はこれと比べられるので、別の書き方（/System/Volumes/Data・/.vol・大文字小文字）のままだと効かない。"""
    path, rest = os.path.realpath(path), ""
    while True:
        try:
            fd = os.open(path, os.O_EVTONLY)
        except OSError:                     # まだ無い場所・開けない場所は、上のフォルダでそろえる
            if path == "/":
                return "/" + rest
            path, rest = os.path.dirname(path), os.path.join(os.path.basename(path), rest) if rest else os.path.basename(path)
            continue
        try:
            found = fcntl.fcntl(fd, _F_GETPATH, b"\0" * 1024).rstrip(b"\0").decode()
        finally:
            os.close(fd)
        return os.path.join(found, rest) if rest else found


def profile(rules: Rules) -> str:
    out = ["(version 1)", "(deny default)", '(import "system.sb")',
           "(allow process-fork)", "(allow signal process-info* (target same-sandbox))", "(allow sysctl-read)",
           "(allow ipc-posix-sem ipc-posix-shm*)", "(allow pseudo-tty)",
           '(allow file-read* (literal "/dev"))', '(allow file-read* file-write* file-ioctl (literal "/dev/ptmx") (literal "/dev/tty"))',
           '(allow file-read* file-write* file-ioctl (require-all (regex #"^/dev/ttys[0-9]+") (extension "com.apple.sandbox.pty")))',
           '(allow mach-lookup (global-name "com.apple.FSEvents"))',       # ファイルの変更の見張り。読めない場所の変更は届かない（実測）
           f"(allow mach-lookup (global-name {_q(marker(rules.name))}))"]
    read = "file-read* file-map-executable process-exec*"
    if rules.read_all:
        out.append(f"(allow {read})")
    merged: dict[str, str] = {}
    for raw, mode in [*((p, "ro") for p in SYSTEM_READ), *rules.mounts]:
        merged[_real(raw)] = mode
        if mode != "hide" and _real(raw) != os.path.abspath(raw):     # 途中のリンクを辿るため
            out.append(f"(allow file-read-metadata (path-ancestors {_q(os.path.abspath(raw))}) (literal {_q(os.path.abspath(raw))}))")
    places = sorted(merged.items(), key=lambda item: (item[0].count("/"), item[0]))
    for path, mode in places:
        kind = "subpath" if not os.path.isfile(path) else "literal"
        where = f"({kind} {_q(path)})"
        if mode == "hide":
            out.append(f"(deny file-read* file-write* process-exec* file-map-executable {where})")
            continue
        out += [f"(allow file-read-metadata (path-ancestors {_q(path)}))", f"(allow {read} {where})"]
        out.append(f"(allow file-write* {where})" if mode == "rw" else f"(deny file-write* {where})")
        out.append(f"(allow network-outbound network-bind {where})" if mode == "rw" else f"(allow network-outbound {where})")   # Unix ソケット
    writable = [p for p, m in places if m == "rw"]
    for path, _mode in places:
        above = [w for w in writable if _inside(path, w)]
        if not above:
            continue
        # つなぎ口と、それを含むフォルダは動かせない（名前を変えると、深い場所の「読むだけ」が外れる）
        top = min(above, key=len)
        step = path
        while True:
            out.append(f"(deny file-write-unlink{' file-write-create' if step == path else ''} (literal {_q(step)}))")
            if step == top:
                break
            step = os.path.dirname(step)
    out += [f"(allow file-read-metadata (literal {_q(_real(p))}))" for p in rules.metadata]
    # launchctl は、利用者のほかの常駐の環境変数まで表示できる（操作は箱の中では断られる。実測）。
    # 自分で同じ問い合わせを書いたプログラムまでは止められない（macOS に、それだけを断る指定が無い）。
    # 同じ利用者のほかのプロセスの引数と環境変数も、sysctl の KERN_PROCARGS2 で読める（別の箱の中のものも。断る指定は無い。2026-12-23 実測）。
    # なので AONEXIS の側は、鍵を引数と環境変数に持ち続けない（wipe）。
    out.append('(deny file-read* process-exec* (literal "/bin/launchctl"))')
    if rules.tty:
        out.append(f"(allow file-read* file-write* file-ioctl (literal {_q(rules.tty)}))")
    if rules.internet:
        out += ["(system-network)", '(allow network-outbound (remote ip "*:*"))', '(allow network-outbound (literal "/private/var/run/mDNSResponder"))',
                "(allow mach-lookup " + " ".join(f"(global-name {_q(n)})" for n in _NET_SERVICES) + ")"]
    if rules.local_ports is None:
        out += ['(allow network-outbound (remote ip "localhost:*"))', '(allow network-bind network-inbound (local ip "*:*"))']
    else:
        # 外へ出ない箱は、UDP を受け取れない（127.0.0.1 どうしでも）。UDP は全部の口で待てて、「待ち受け」の印も無いので、見張りでは追い切れない。
        # 外へ出る箱でこれをすると DNS の返事も届かない（dig が固まる。2026-12-23 実測）ので、そちらは見張り（mac_supervisor）だけ
        out += ['(deny network-outbound (remote ip "localhost:*"))', '(allow network-bind (local ip "localhost:*"))',
                f'(allow network-inbound (local {"ip" if rules.internet else "tcp"} "localhost:*"))']
        out += [f'(allow network-outbound (remote ip "localhost:{int(p)}"))' for p in rules.local_ports]
    if rules.closed_ports:      # 127.0.0.1・::1・全部の口のどれでも取れない。空き番号（port 0）と、ほかの番号は使える
        out.append("(deny network-bind " + " ".join(f'(local ip "*:{int(p)}")' for p in sorted(set(rules.closed_ports))) + ")")
    return "\n".join(out) + "\n"


def _sandbox_check():
    check = ctypes.CDLL(None).sandbox_check
    check.restype, check.argtypes = ctypes.c_int, [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]      # 残りは可変長の引数
    return check


def wipe(*names: str, keep: tuple[str, ...] | None = None) -> None:
    """このプロセスの環境変数（names か、keep に無いもの全部）と、引数で渡された環境変数の値を、外から読める場所から消す。

    macOS では、同じ利用者のプロセスの引数と環境変数を、起動したときの場所から誰でも読める。Python の写し（os.environ・sys.argv）は残る。"""
    libc, texts = ctypes.CDLL(None), ctypes.POINTER(ctypes.c_void_p)
    libc._NSGetEnviron.restype = libc._NSGetArgv.restype = ctypes.POINTER(texts)
    items, index = libc._NSGetEnviron()[0], 0
    while items[index]:
        text = ctypes.string_at(items[index])
        name = os.fsdecode(text.partition(b"=")[0])
        if name in names or (keep is not None and name not in keep):
            ctypes.memset(items[index], 0, len(text))
        index += 1
    items, index, before = libc._NSGetArgv()[0], 0, b""
    while items[index]:
        text = ctypes.string_at(items[index])
        if text.startswith(b"--setenv=") or before == b"-e":
            ctypes.memset(items[index], 0, len(text))
        before, index = text, index + 1


def members(name: str, pids: Iterable[int] | None = None) -> list[int]:
    """この名前の箱の中で動いているプロセス（pids を渡すと、その中だけを調べる）。"""
    import psutil

    check, mine, other = _sandbox_check(), marker(name).encode(), marker(name + ".none").encode()

    def allowed(pid: int, service: bytes) -> bool:
        return check(pid, b"mach-lookup", _GLOBAL_NAME | _NO_REPORT, ctypes.c_char_p(service)) == 0

    return [pid for pid in (psutil.pids() if pids is None else pids) if pid > 1 and check(pid, None, 0) == 1 and allowed(pid, mine) and not allowed(pid, other)]


def kill(name: str, grace: float = 2.0) -> bool:
    """箱の中を全部止める。残らなければ True。"""
    until = time.monotonic() + grace
    for pid in members(name):
        _signal(pid, signal.SIGTERM)
    while time.monotonic() < until:
        if not members(name):
            return True
        time.sleep(0.1)
    for _ in range(50):         # 止める間に増えた分も
        left = members(name)
        if not left:
            return True
        for pid in left:
            _signal(pid, signal.SIGKILL)
        time.sleep(0.05)
    return not members(name)


def _signal(pid: int, sig: int) -> None:
    try:
        os.kill(pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def usable() -> bool:
    """この環境で隔離を作れるか（AONEXIS 自身が隔離の中で動いていると、重ねて作れない）。"""
    if not Path(SANDBOX_EXEC).is_file():
        return False
    try:
        return subprocess.run([SANDBOX_EXEC, "-p", "(version 1)(allow default)", "/usr/bin/true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False
