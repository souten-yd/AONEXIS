"""systemd-run・systemctl・journalctl・podman のうち、AONEXIS が使う分だけを macOS で行う道具。

機能の側は Linux と同じ引数を渡す（host.tool が、この道具の場所を返す）。知らない引数・守れない指定は、無視せず断る。
- systemd-run: 1 回きりの処理を本体から切り離して動かす。ProtectSystem などの守りは seatbelt（sandbox-exec）で行う。
- podman: イメージを使わない箱（--rootfs）だけ。書ける場所・見える場所・通信先を seatbelt で絞る。コンテナやイメージは扱わない。
"""
from __future__ import annotations

import ctypes
import fcntl
import fnmatch
import os
import random
import re
import shlex
import signal
import socket
import stat
import sys
import time
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.platforms import mac_supervisor, seatbelt  # noqa: E402

# systemd と同じく、頼んだ側の環境は渡さない。渡すのは利用者の環境の基本だけ
BASE_ENV = ("HOME", "USER", "LOGNAME", "PATH", "LANG", "SHELL", "TMPDIR", "TMUX_TMPDIR")
CLT_BIN = "/Library/Developer/CommandLineTools/usr/bin"      # /usr/bin の git・clang は本体を探す中継で、箱の中では毎回警告が出る
CLT_SDK = "/Library/Developer/CommandLineTools/SDKs/MacOSX.sdk"
HOMEBREW_PRIVATE = ("/opt/homebrew/var", "/usr/local/var")   # Homebrew で入れたサービスのデータ
DEV_PORTS = range(20000, 21000)                              # 箱へ割り当てる開発用の番号（10 個ずつ）
OWN_PORTS = "ports.txt"                                      # AONEXIS が使う番号の一覧（maintenance/own_ports.py が置く）
UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3}
GRACE = 10.0


class Refused(Exception):
    pass


def _split(value: str, sep: str = "=") -> tuple[str, str]:
    key, found, rest = value.partition(sep)
    if not found:
        raise Refused(f"引数が正しくありません: {value}")
    return key, rest


def _seconds(text: str) -> float:
    match = re.fullmatch(r"(\d+)(s|min|h)?", text)
    if not match:
        raise Refused(f"時間の書き方に未対応です: {text}")
    return int(match.group(1)) * {"min": 60, "h": 3600}.get(match.group(2) or "", 1)


def _size(text: str) -> int:
    match = re.fullmatch(r"(\d+)([KMG]?)", text)
    if not match:
        raise Refused(f"大きさの書き方に未対応です: {text}")
    return int(match.group(1)) * UNITS.get(match.group(2), 1)


def _env_file(path: str) -> dict[str, str]:
    out = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith(("#", ";")):
            key, value = _split(line)
            out[key.strip()] = value[1:-1] if len(value) > 1 and value[0] == value[-1] and value[0] in "'\"" else value
    return out


def _python_home(place: str) -> list[str]:
    """venv を見せるときの、元の Python の場所（venv の python はそこへのリンク）。"""
    try:
        text = (Path(place) / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return []
    home = re.search(r"^home\s*=\s*(.+)$", text, re.MULTILINE)
    return [str(Path(home.group(1).strip()).parent)] if home else []


def _outputs() -> list[str]:
    """引き継いだ標準出力・標準エラーがファイルなら、その場所（cat などは出力先の大きさを見る）。"""
    out = []
    for fd in (1, 2):
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                out.append(fcntl.fcntl(fd, 50, b"\0" * 1024).rstrip(b"\0").decode())        # 50 = F_GETPATH
        except OSError:
            continue
    return out


def _tty() -> str:
    for fd in (0, 1, 2):
        try:
            return os.ttyname(fd)
        except OSError:
            continue
    return ""


def _listed_ports(store: mac_supervisor.Store) -> set[int]:
    try:
        return {int(p) for p in (store.directory / OWN_PORTS).read_text(encoding="utf-8").split()}
    except OSError:
        raise Refused("AONEXIS が使う番号の一覧が無いので、箱を動かせません") from None


def _closed_ports(store: mac_supervisor.Store, own: list[int]) -> list[int]:
    """待ち受けさせない番号: AONEXIS が使う番号と、ほかの箱へ割り当てる番号。own はこの処理が使ってよい分。"""
    return sorted({*_listed_ports(store), *DEV_PORTS} - set(own))


# ---------------------------------------------------------------- systemd-run

_LIMITS = {"RuntimeMaxSec": ("seconds", _seconds), "TimeoutStartSec": ("seconds", _seconds), "MemoryMax": ("memory", _size), "TasksMax": ("tasks", int)}


def systemd_run(tool: list[str], store: mac_supervisor.Store, args: list[str]) -> int:
    unit, cwd, env, props, flags = "", "", {}, [], set()
    rest = list(args)
    while rest and rest[0].startswith("-"):
        arg = rest.pop(0)
        if arg == "--":
            break
        name, joined, value = arg.partition("=")
        if arg in ("--user", "--quiet", "--collect", "--wait", "--pipe"):
            flags.add(arg)
            continue
        if name not in ("--unit", "--property", "-p", "--working-directory", "--setenv"):
            raise Refused(f"macOS では {name} に未対応です")
        value = value if joined else rest.pop(0)
        if name == "--unit":
            unit = value.removesuffix(".service")
        elif name == "--working-directory":
            cwd = value
        elif name == "--setenv":
            env.update([_split(value)])
        else:
            props.append(_split(value))
    if not rest or "--user" not in flags or not unit:
        raise Refused("macOS では利用者の一時ユニット（--user --unit）だけを扱います")
    spec: dict[str, Any] = {"name": unit, "limits": {}, "umask": 0o022, "grace": GRACE, "collect": "--collect" in flags}
    base = {k: os.environ[k] for k in BASE_ENV if os.environ.get(k)}
    strict = private_tmp = False
    protect = ""
    binds: list[int] = []
    mounts: list[tuple[str, str]] = []
    for key, value in props:
        if key in _LIMITS:
            field, convert = _LIMITS[key]
            spec["limits"][field] = convert(value)
        elif key == "WorkingDirectory":
            cwd = value
        elif key == "TimeoutStopSec":
            spec["grace"] = _seconds(value)
        elif key == "RemainAfterExit":
            spec["remain"] = value == "yes"
        elif key == "UMask":
            spec["umask"] = int(value, 8)
        elif key == "EnvironmentFile":
            base.update(_env_file(value))
        elif key == "PrivateTmp":
            private_tmp = value == "yes"
        elif key == "ProtectSystem" and value == "strict":
            strict = True
        elif key == "ProtectHome" and value == "read-only":
            protect = key                               # strict の中で、読むだけにする
        elif key == "SocketBindAllow" and re.fullmatch(r"tcp:\d+", value):
            binds.append(int(value.removeprefix("tcp:")))
        elif key == "ReadWritePaths":
            mounts += [(p, "rw") for p in shlex.split(value)]
        elif key in ("InaccessiblePaths", "ReadOnlyPaths"):
            mounts += [(p, "hide" if key == "InaccessiblePaths" else "ro") for p in shlex.split(value) if os.path.exists(p)]
        elif key in ("StandardOutput", "StandardError") and (value == "null" or value.startswith("append:")):
            spec["stdout" if key == "StandardOutput" else "stderr"] = "/dev/null" if value == "null" else value.removeprefix("append:")
        elif key == "SuccessExitStatus":
            spec["success"] = [int(v) for v in value.split()]
        elif (key == "Type" and value in ("exec", "oneshot")) or (key == "NoNewPrivileges" and value == "yes") or key == "CPUQuota":
            # NoNewPrivileges は、守りを付けた処理では seatbelt が同じことをする（setuid の実行を断る）。CPUQuota は macOS に仕組みが無い
            pass
        else:
            raise Refused(f"macOS では {key}={value} に未対応です")
    if store.running(unit):
        raise Refused(f"{unit} は既に動いています")
    argv = rest
    if private_tmp:
        tmp = store.path(unit, ".tmp")
        _fresh(tmp)
        base["TMPDIR"] = f"{tmp}/"
        spec["scratch"] = str(tmp)
        mounts.append((str(tmp), "rw"))
    if strict:
        box = store.box(unit)
        rules = seatbelt.Rules(box, mounts, read_all=True, internet=True, local_ports=None, closed_ports=_closed_ports(store, binds),
                               metadata=_outputs() if "--pipe" in flags else [])
        argv = [seatbelt.SANDBOX_EXEC, "-p", seatbelt.profile(rules), *rest]
        spec["boxes"] = [unit]
    elif protect or binds or any(mode == "hide" or path != spec.get("scratch") for path, mode in mounts):
        raise Refused("macOS では ProtectSystem=strict の無い保護の指定（ProtectHome・場所・待ち受け）に未対応です")
    spec.update(argv=argv, cwd=cwd, env={**base, **env})
    store.sweep()
    if "--wait" in flags or "--pipe" in flags:
        return mac_supervisor.Supervisor(store, spec, foreground=True).run()
    mac_supervisor.detach(tool, store, spec)
    state = store.read(unit) or {}
    if state.get("error"):
        store.forget(unit)
        raise Refused(state["error"])
    return 0


def _fresh(folder: Path) -> None:
    import shutil

    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(mode=0o700)


# ---------------------------------------------------------------- systemctl・journalctl

def _show(store: mac_supervisor.Store, unit: str) -> dict[str, str]:
    state = store.read(unit)
    if state is None:
        return {"LoadState": "not-found", "ActiveState": "inactive", "SubState": "dead", "Result": "success", "ExecMainStatus": "0", "MainPID": "0"}
    if state.get("active"):
        if store.running(unit):
            active, sub = "active", "running"
        else:                                            # 見守りごと落ちた（Mac の再起動など）
            return {**_show_values("failed", "failed", state), "Result": "signal"}
    elif state["result"] == "success":
        active, sub = ("active", "exited") if state.get("remain") else ("inactive", "dead")
    else:
        active, sub = "failed", "failed"
    return _show_values(active, sub, state)


def _show_values(active: str, sub: str, state: dict[str, Any]) -> dict[str, str]:
    return {"LoadState": "loaded", "ActiveState": active, "SubState": sub, "Result": state["result"], "ExecMainStatus": str(state["status"]),
            "MainPID": str(state["pid"] if sub == "running" else 0)}


def systemctl(tool: list[str], store: mac_supervisor.Store, args: list[str]) -> int:
    words = [a for a in args if not a.startswith("-")]
    if "--user" not in args or len(words) < 2:
        raise Refused("macOS では利用者の一時ユニットだけを扱います")
    verb, wanted = words[0], [w.removesuffix(".service") for w in words[1:]]
    known = [n for n in store.names() if (store.read(n) or {}).get("kind") == "unit"]
    names = [n for w in wanted for n in (fnmatch.filter(known, w) if "*" in w else [w])]
    if verb == "stop":
        left = [n for n in names if store.read(n) is not None and not mac_supervisor.stop(store, n)]
        if left:
            raise Refused(f"止まりませんでした: {' '.join(left)}")
        return 0
    if verb == "reset-failed":
        for name in names:
            if not store.running(name):
                store.forget(name)
        return 0
    if verb == "is-active":
        active = _show(store, names[0])["ActiveState"]
        if "--quiet" not in args:
            print(active)
        return 0 if active == "active" else 3
    if verb == "show":
        keys = [k for a in args if a.startswith("--property=") for k in a.partition("=")[2].split(",")]
        print("\n".join("".join(f"{k}={v}\n" for k, v in {"Id": f"{n}.service", **_show(store, n)}.items() if not keys or k in keys) for n in names), end="")
        return 0
    raise Refused(f"macOS では {verb} に未対応です")


def journalctl(tool: list[str], store: mac_supervisor.Store, args: list[str]) -> int:
    unit, lines, rest = "", 0, list(args)
    while rest:
        name, joined, value = rest.pop(0).partition("=")
        if name in ("--user", "--no-pager", "--quiet", "-q"):
            continue
        if name not in ("--unit", "-u", "--lines", "-n", "--output", "-o"):
            raise Refused(f"macOS では {name} に未対応です")
        value = value if joined else rest.pop(0)
        if name in ("--unit", "-u"):
            unit = value.removesuffix(".service")
        elif name in ("--lines", "-n"):
            lines = int(value)
    try:
        data = store.path(unit, ".log").read_bytes()
    except OSError:
        return 0
    if lines:
        data = b"".join(data.splitlines(keepends=True)[-lines:])
    sys.stdout.buffer.write(data)
    return 0


# ---------------------------------------------------------------- podman

def _pod_name(name: str) -> str:
    return f"pod.{name}"


def _network(text: str) -> tuple[bool, list[int]]:
    """pasta の指定から（外へ出られるか, この Mac でつないでよい port）。"""
    kind, _, options = text.partition(":")
    if kind != "pasta":
        raise Refused(f"macOS ではこの通信の指定に未対応です: {text}")
    parts = options.split(",") if options else []
    internet, ports = True, []
    while parts:
        flag = parts.pop(0)
        value = parts.pop(0) if parts else ""
        if flag == "-T":
            ports.append(int(value))
        elif flag == "-o" and value == "127.0.0.1":
            internet = False
        else:
            raise Refused(f"macOS ではこの通信の指定に未対応です: {text}")
    return internet, ports


def _published(text: str) -> int:
    match = re.fullmatch(r"127\.0\.0\.1:(\d+):(\d+)", text)
    if not match or match.group(1) != match.group(2):
        raise Refused(f"macOS ではこの公開の指定に未対応です: {text}")
    return int(match.group(1))


def _dev_ports(store: mac_supervisor.Store, owner: str) -> list[int]:
    """箱の中で起こした開発サーバーへ、箱の中からつなぐための port（続いた 10 個）。owner は使う箱・pod の状態の名前。

    箱の 127.0.0.1 はこの Mac と同じなので、どの port へもつなげると、ほかのアプリへ届いてしまう。空いている分だけを渡す。
    ほかの箱へ渡した分は、まだ誰も待っていなくても渡さない（持ち主が無くなって 1 分たった分は戻す）。AONEXIS の番号を含む組は、今は空いていても渡さない。"""
    listed = _listed_ports(store)
    blocks = [first for first in DEV_PORTS[::10] if listed.isdisjoint(range(first, first + 10))]
    random.shuffle(blocks)
    with open(store.directory / "dev.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for first in blocks:
            claim = store.directory / f"dev-{first}"
            try:
                if _holds(store, claim.read_text(encoding="utf-8")) or time.time() - claim.stat().st_mtime < 60:
                    continue
            except OSError:
                pass
            try:
                for port in range(first, first + 10):
                    for family, place in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
                        with socket.socket(family) as probe:
                            probe.bind((place, port))
            except OSError:
                continue
            claim.write_text(owner, encoding="utf-8")
            return list(range(first, first + 10))
    print("開発サーバー用の番号が空いていません。この箱の中で起こしたサーバーへは、箱の中からつなげません", file=sys.stderr)
    return []


def _holds(store: mac_supervisor.Store, owner: str) -> bool:
    """番号を渡した相手（箱か pod）がまだあるか。見守りごと落ちた箱は、状態のファイルが残っていても「無い」。"""
    state = store.read(owner)
    return state is not None and (state.get("kind") == "pod" or bool(store.running(owner)) or bool(seatbelt.members(store.box(owner))))


def _give_back(store: mac_supervisor.Store, dev: list[int]) -> None:
    with open(store.directory / "dev.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        (store.directory / f"dev-{dev[0]}").unlink(missing_ok=True)


def _boxes(store: mac_supervisor.Store, pod: str = "") -> list[str]:
    """動いている箱（見守りが落ちて中身だけ残った物も）。"""
    out = []
    for name in store.names():
        state = store.read(name) or {}
        if state.get("kind") == "box" and (not pod or state.get("pod") == pod) and (store.running(name) or seatbelt.members(store.box(name))):
            out.append(name)
    return out


def podman(tool: list[str], store: mac_supervisor.Store, args: list[str]) -> int:
    verb, rest = (args[0] if args else ""), list(args[1:])
    if verb == "run":
        return _podman_run(tool, store, rest)
    if verb == "rm":
        for name in [a for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1] != "-t")]:
            if not mac_supervisor.stop(store, name, grace=15.0):
                raise Refused(f"止まりませんでした: {name}")
        return 0
    if verb == "ps":
        filters = [_split(rest[i + 1]) for i, a in enumerate(rest) if a == "--filter"]
        names = _boxes(store)
        for key, value in filters:
            if key == "pod":
                names = [n for n in names if (store.read(n) or {}).get("pod") == value]
            elif key == "name":
                names = [n for n in names if re.search(value, n)]
            else:
                raise Refused(f"macOS では {key} での絞り込みに未対応です")
        print("".join(f"{n}\n" for n in names), end="")
        return 0
    if verb == "pod" and rest:
        return _podman_pod(store, rest[0], rest[1:])
    raise Refused(f"macOS では podman {verb} に未対応です（コンテナのイメージは扱いません）")


def _podman_pod(store: mac_supervisor.Store, verb: str, rest: list[str]) -> int:
    if verb == "create":
        name, ports, labels, network = "", [], {}, (True, [])
        while rest:
            flag, joined, value = rest.pop(0).partition("=")
            if flag not in ("--name", "--userns", "--network", "-p", "--label"):
                raise Refused(f"macOS では {flag} に未対応です")
            value = value if joined else rest.pop(0)
            if flag == "--name":
                name = value
            elif flag == "--network":
                network = _network(value)
            elif flag == "-p":
                ports.append(_published(value))
            elif flag == "--label":
                labels.update([_split(value)])
        if store.read(_pod_name(name)):
            raise Refused(f"{name} は既にあります")
        store.write(_pod_name(name), {"kind": "pod", "internet": network[0], "ports": [*network[1], *ports], "listen": ports,
                                      "dev": _dev_ports(store, _pod_name(name)), "labels": labels, "used": False})
        print(name)
        return 0
    if verb == "inspect":
        pod = store.read(_pod_name(rest[-1]))
        label = re.fullmatch(r'\{\{ index \.Labels "([^"]+)" \}\}', rest[rest.index("--format") + 1]) if "--format" in rest else None
        if pod is None or label is None:
            raise Refused(f"{rest[-1]} がありません")
        print(pod["labels"].get(label.group(1), ""))
        return 0
    if verb == "rm":
        for name in [a for i, a in enumerate(rest) if not a.startswith("-") and (i == 0 or rest[i - 1] != "-t")]:
            for box in _boxes(store, name):
                mac_supervisor.stop(store, box, grace=15.0)
            store.forget(_pod_name(name))
        return 0
    if verb == "top":
        import psutil

        for box in _boxes(store, rest[-1]):
            for pid in seatbelt.members(store.box(box)):
                try:
                    print(pid, " ".join(psutil.Process(pid).cmdline()))
                except (psutil.Error, OSError, SystemError):      # 終わりかけのものは、macOS では SystemError になることがある
                    print(pid, "?")
        return 0
    if verb == "ps":
        filters = dict(_split(rest[i + 1]) for i, a in enumerate(rest) if a == "--filter")
        for item in store.names():
            pod = store.read(item) or {}
            name = item.removeprefix("pod.")
            if pod.get("kind") != "pod" or filters.get("name", "") not in name:
                continue
            if filters.get("status") == "exited" and (not pod.get("used") or _boxes(store, name)):
                continue
            print(name)
        return 0
    raise Refused(f"macOS では podman pod {verb} に未対応です")


def copy_tree(source: str, target: str) -> bool:
    """依存のフォルダを、中身を共有した写し（APFS の clone）で置く。書いても元は変わらない。置けなければ False。"""
    if os.path.lexists(target):
        return os.path.isdir(target) and not os.path.islink(target)
    clone = ctypes.CDLL(None, use_errno=True).clonefile
    return clone(os.fsencode(os.path.realpath(source)), os.fsencode(target), 1) == 0         # 1 = CLONE_NOFOLLOW


def _podman_run(tool: list[str], store: mac_supervisor.Store, rest: list[str]) -> int:
    name, workdir, pod, network, env, mounts, moved, ports, flags = "", "/", "", "", {}, [], [], [], set()
    hidden: list[str] = []
    limits: dict[str, int] = {}
    while rest and rest[0].startswith("-"):
        arg = rest.pop(0)
        if arg in ("--rm", "-it", "-i", "-d"):
            flags.add(arg)
            continue
        flag, joined, value = arg.partition("=")
        if flag == "--device":
            raise Refused("macOS では USB 機器を箱へ渡せません")
        if flag not in ("--pod", "--userns", "--network", "--shm-size", "--security-opt", "--name", "--tmpfs", "-v", "-e", "--env-file", "-w",
                        "--rootfs", "-p", "--memory", "--memory-swap", "--pids-limit", "--timeout", "--cap-drop"):
            raise Refused(f"macOS では {flag} に未対応です")
        value = value if joined else rest.pop(0)
        if flag == "--name":
            name = value
        elif flag == "--pod":
            pod = value
        elif flag == "--network":
            network = value
        elif flag == "-e":
            env.update([_split(value)])
        elif flag == "--env-file":
            env.update(_env_file(value))
        elif flag == "-w":
            workdir = value
        elif flag == "--memory":
            limits["memory"] = _size(value.upper())
        elif flag == "--pids-limit":
            limits["tasks"] = int(value)
        elif flag == "--timeout":
            limits["seconds"] = int(value)
        elif flag == "-p":
            ports.append(_published(value))
        elif flag == "--tmpfs":
            hidden.append(value.split(":")[0])
        elif flag == "-v":
            source, target, mode = value.rsplit(":", 2)
            if source == "/dev/null":                   # 空の物を載せる = そのファイルを隠す
                hidden.append(target)
                continue
            (mounts if source == target else moved).append((source, target, mode))
        elif flag == "--rootfs":
            break                                       # この後ろは箱の中で動かすもの
    if not rest:
        raise Refused("箱の中で動かすものがありません")
    name = name or f"box-{os.getpid()}"
    if store.running(name) or seatbelt.members(store.box(name)):
        raise Refused(f"{name} は既に動いています")
    places: list[tuple[str, str]] = [(p, "hide") for p in (*hidden, *HOMEBREW_PRIVATE) if os.path.exists(p)]
    places += [(p, "ro") for p in (sys.prefix, sys.base_prefix)]          # 箱の中の Python（host.box_python）
    renamed: dict[str, str] = {}
    for source, target, mode in [*mounts, *moved]:
        kind = "rw" if mode == "rw" else "ro"
        if source != target and target == "/tmp":
            env["TMPDIR"] = env["TMP"] = env["TEMP"] = renamed[target] = source
        elif source != target and mode == "O":
            # 依存（node_modules）は箱の作業場の中の同じ位置に要る。箱の中から置き換えた場所へは作らない
            parent = os.path.realpath(os.path.dirname(target))
            inside = any(m == "rw" and seatbelt._inside(parent, os.path.realpath(s)) for s, _t, m in mounts)
            if parent != os.path.dirname(target) or not inside or not copy_tree(source, target):
                print(f"依存のフォルダを用意できませんでした: {target}", file=sys.stderr)
            continue
        elif source != target:
            renamed[target] = source                    # 名前を変えてつなぐ仕組みは無いので、実際の場所を伝える
            if os.path.basename(target) == os.path.basename(source) and not os.path.exists(os.path.dirname(target)):
                renamed.setdefault(os.path.dirname(target), os.path.dirname(source))
        places += [(source, kind), *((p, "ro") for p in _python_home(source))]
    command, workdir = [_rename(item, renamed) for item in rest], _rename(workdir, renamed)
    env = {key: _rename(value, renamed) for key, value in env.items()}
    if pod:
        about = store.read(_pod_name(pod))
        if about is None:
            raise Refused(f"{pod} がありません")
        internet, local, dev, ports = bool(about["internet"]), list(about["ports"]), list(about["dev"]), list(about.get("listen", []))
        if not about["used"]:
            store.write(_pod_name(pod), {**about, "used": True})
    elif network in ("host", "none"):
        internet, local, dev = network == "host", (None if network == "host" else ports), ([] if network == "host" else _dev_ports(store, name))
    else:
        raise Refused(f"macOS ではこの通信の指定に未対応です: {network}")
    if dev:
        local = [*(local or []), *dev]
        env.setdefault("PORT", str(dev[0]))
        env["AONEXIS_DEV_PORTS"] = f"{dev[0]}-{dev[-1]}"
    path = [p for p in env.get("PATH", "").split(":") if p]
    if os.path.isdir(CLT_SDK):
        env.setdefault("SDKROOT", CLT_SDK)        # xcrun を通さずに clang を呼ぶので、SDK の場所を渡す
    if env.get("TMPDIR"):
        env.setdefault("CLANG_MODULE_CACHE_PATH", env["TMPDIR"] + "/clang-modules")     # 既定の置き場は箱の外
    env["PATH"] = ":".join([*path[: path.index("/usr/local/sbin") if "/usr/local/sbin" in path else len(path)], "/opt/homebrew/bin", CLT_BIN,
                            "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
    env.setdefault("USER", os.environ.get("USER", ""))
    if not any(key.lower().endswith("_proxy") for key in env):       # 無いと Python は代理の設定を OS へ聞きに行き、箱の中では返事が来ないことがある
        env["NO_PROXY"] = env["no_proxy"] = "localhost,127.0.0.1"
    if "-it" in flags:
        env.setdefault("TERM", os.environ.get("TERM", "xterm-256color"))
    rules = seatbelt.Rules(store.box(name), places, internet=internet, local_ports=local, closed_ports=_closed_ports(store, [*ports, *dev]),
                           tty=_tty() if "-it" in flags else "", metadata=[] if "-d" in flags else _outputs())
    spec = {"name": name, "kind": "box", "pod": pod, "boxes": [name], "argv": [seatbelt.SANDBOX_EXEC, "-p", seatbelt.profile(rules), *command],
            "cwd": workdir, "env": env, "grace": 2.0, "limits": limits, "tty": "-it" in flags, "loopback_only": local is not None}
    if "-d" in flags:
        mac_supervisor.detach(tool, store, spec)
        print(name)
        return 0
    try:
        return mac_supervisor.Supervisor(store, spec, foreground=True).run()
    finally:
        if dev and not pod:
            _give_back(store, dev)


def _rename(text: str, places: dict[str, str]) -> str:
    for target, source in places.items():
        text = re.sub(rf"(?<![\w./-]){re.escape(target)}(?![\w-])", lambda _m, s=source: s, text)
    return text


TOOLS = {"systemd-run": systemd_run, "systemctl": systemctl, "journalctl": journalctl, "podman": podman}


def main(argv: list[str]) -> int:
    """argv: <状態の置き場> <道具の名前> <引数…>"""
    signal.pthread_sigmask(signal.SIG_SETMASK, [])      # 本体は合図を止めて待っている。引き継ぐと、止める合図が届かない
    store = mac_supervisor.Store(Path(argv[0]))
    tool = [sys.executable, "-I", str(Path(__file__).resolve()), argv[0]]
    if argv[1] == "supervise":
        import json

        path = Path(argv[2])
        spec = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        return mac_supervisor.Supervisor(store, spec, foreground=False).run()
    try:
        return TOOLS[argv[1]](tool, store, argv[2:])
    except (Refused, OSError, ValueError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 125 if argv[1:3] == ["podman", "run"] else 1        # podman と同じ。箱を起こせなかったのか、中のコマンドが失敗したのかを見分けられる


if __name__ == "__main__":
    seatbelt.wipe(keep=BASE_ENV)        # 箱へ渡す値と、頼んだ側から引き継いだ値を、見守っている間ずっと見せておかない
    raise SystemExit(main(sys.argv[1:]))
