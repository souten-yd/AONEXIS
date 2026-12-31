"""Project Lab の実行を閉じ込める（どこへ書けて、何が見えないか）。

どの OS でも同じ約束: 書けるのはプロジェクトと、この実行の /tmp だけ。AONEXIS の data・鍵・ログイン・控えの写し
（cli_box.protected_paths）は見えない。ほかの場所は、今までどおり読める。

- Mac: 一時ユニットの指定（ReadWritePaths・InaccessiblePaths）を、道具（mac_tool）が sandbox-exec の決まりに直す。
- Linux: 一時ユニットの中で podman の箱を動かす。利用者のユニットの ProtectSystem・InaccessiblePaths は、名前空間を作れない
  機械（Ubuntu 24.04 以降の AppArmor の既定）では黙って効かない（2026-12-28 推論 PC で、data の鍵を読め、外にも書けた）。
  箱はユニットの cgroup に入るので、メモリ・プロセスの数・時間・停止・記録は、ユニットのまま。

ホームの道具の控え（~/.cache など）へは「書けたように見えて、本物は変わらない」。書いた物はプロジェクトごとに取っておき、
次の実行でも使える（モデルや部品を毎回取り直さない）。使わなくなれば maintenance が /tmp と同じ決まりで消す。
"""
from __future__ import annotations

import glob
import os
import threading
import time
from pathlib import Path

import psutil

from app.integrations.opencode import provider, usb
from app.maintenance import cli_box, project_tmp, sandbox
from app.platforms import host

NOT_SHOWN = {"proc", "sys", "dev", "run", "tmp", "boot", "root", "snap", "lost+found"}
CACHES = (".cache", ".npm", ".nuget", ".dotnet")                        # 道具が黙って書く、ホームの控え
DEVICES = ("/dev/kfd", "/dev/dri", "/dev/nvidia*", "/dev/snd", "/dev/video*")
KEPT_ENV = ("HOME", "PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "SHELL", "TZ")       # 値は書かない（箱を起こすユニットの物を使う）
ANSWER_SECONDS = 2.0


def _answers(places: list[Path]) -> set[Path]:
    """今つながっている所。切れた共有フォルダ（相手の機械が寝ているなど）は、種類を調べるだけでも止まる。"""
    good: set[Path] = set()

    def ask(place: Path) -> None:
        try:
            os.statvfs(place)
            good.add(place)
        except OSError:
            pass

    threads = [threading.Thread(target=ask, args=(place,), daemon=True) for place in places]
    for thread in threads:
        thread.start()
    until = time.monotonic() + ANSWER_SECONDS
    for thread in threads:
        thread.join(max(0.0, until - time.monotonic()))
    return set(good)


def whole_machine(hide: list[Path]) -> tuple[list[Path], list[Path]]:
    """(読むだけで見せる場所, 空で覆う場所)。見せるのは / のすぐ下のフォルダと、その中につながった別のディスク（親を読むだけにしても、中のディスクには効かない）。
    答えない共有フォルダは、親ごと隠さず、そこだけを空で覆う（/home の下にあっても、ホームは見える）。"""
    names = [p for p in sorted(Path("/").iterdir()) if p.name not in NOT_SHOWN]
    disks = [p for p in sorted({Path(d.mountpoint) for d in psutil.disk_partitions(all=True)}) if len(p.parts) > 2 and Path(*p.parts[:2]) in names]
    alive = _answers([*names, *disks])                                   # 種類を見る（is_dir など）のは、答えた所だけ
    top = [p for p in names if p in alive and p.is_dir() and not p.is_symlink()]
    disks = [d for d in disks if Path(*d.parts[:2]) in top and not any(d.is_relative_to(h) for h in hide)]
    gone = [d for d in disks if d not in alive]
    shown = [d for d in disks if d in alive and d.is_dir() and not any(d.is_relative_to(g) for g in gone)]
    return top + shown, [g for g in gone if not any(g != other and g.is_relative_to(other) for other in gone)]


def _caches(project: Path) -> list[tuple[Path, Path]]:
    """(ホームの控え, このプロジェクトが書いた物を取っておく所)。"""
    keep = project_tmp.cache_of(provider.project_tmp_dir(project), project)
    out = []
    for name in CACHES:
        if (Path.home() / name).is_dir():
            for part in ("upper", "work"):
                (keep / name / part).mkdir(parents=True, exist_ok=True)
            out.append((Path.home() / name, keep / name))
    return out


def tail(unit: str, command: list[str], *, project: Path, cwd: Path, environment: dict[str, str], spec: Path) -> list[str]:
    """systemd-run の引数の続き（閉じ込める指定と、動かす命令）。spec は見張り役の指示書（隠した data の中で、これだけ読める）。"""
    if host.unit_closes:
        return ["--property=NoNewPrivileges=yes", "--property=PrivateTmp=yes", "--property=ProtectSystem=strict", "--property=ProtectHome=read-only",
                f"--property=ReadWritePaths={project}", "--property=UMask=0077", *host.unit_hides(cli_box.protected_paths(), keep=spec),
                *(f"--setenv={key}={value}" for key, value in sorted(environment.items())), *command]
    secret = [p for p in cli_box.protected_paths() if p.exists()]
    shown, gone = whole_machine(secret)
    plan = usb.launch_plan(project) or {"devices": [], "binds": [], "env": {}}
    tmp = provider.project_tmp_dir(project)
    # 環境変数は箱の中だけに渡す（LD_PRELOAD などを、箱の外の podman に効かせない）。sh を先頭に置くのは、箱の先頭の処理には TERM が届かないため
    box = sandbox.container_argv(
        ["/bin/sh", "-c", 'umask 077; "$@"; exit $?', "sh", *command], name=unit, workdir=cwd, in_unit=True,
        readonly=[*shown, Path("/run/systemd/resolve"), *([spec] if spec.exists() else [])], writable=[project],
        hide=secret, empty=gone, layers=_caches(project), binds=[(tmp, Path("/tmp")), (tmp, Path("/var/tmp")), *plan["binds"]],
        devices=[*(d for pattern in DEVICES for d in sorted(glob.glob(pattern))), *plan["devices"]],
        env={**dict.fromkeys(KEPT_ENV), **plan["env"], **environment})
    return [f"--description=Project Lab {unit}", f"--property=ExecStopPost={box[0]} rm -f -i {unit}", *box]


def members(unit: str, main: int) -> list[psutil.Process]:
    """実行の中で動いているプロセス（箱の中の物は、ユニットの最初の処理の子孫にはならない）。"""
    if not host.unit_closes:
        return [psutil.Process(pid) for pid in host.unit_pids(unit) if psutil.pid_exists(pid)]
    root = psutil.Process(main)
    return [root, *root.children(recursive=True)]


def why(result: str, code: int | None, log: str, memory_mb: int) -> str:
    """失敗した実行に添える、守りのために止まったときの理由と直し方。ほかの失敗では空（理由は記録に出ている）。"""
    if result == "oom-kill":
        return f"メモリの上限（{memory_mb} MB）を超えたので止まりました。上限は Project Lab の設定で変えられます。"
    if "Read-only file system" in log or "EROFS" in log:
        return ("プロジェクトの外へ書こうとして止まりました。実行が書けるのは、プロジェクトの中と /tmp だけです。"
                "保存先をプロジェクトの中にするか、ツールの保存先の環境変数（HF_HOME など）を、実行の設定でプロジェクトの中へ向けてください。")
    return "箱（podman）を起こせませんでした。理由は記録の最後にあります。" if code == 125 else ""
