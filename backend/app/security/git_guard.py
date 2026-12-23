"""利用者のリポジトリで git を動かすときの守り: リポジトリの中の設定・フックから、別のプログラムを起こさせない。

git は、作業フォルダの ``.git/config`` に書かれた命令（変換フィルタ・差分の表示・鍵の道具・ssh など）と ``.git/hooks`` を、status のような
読むだけの操作でも動かす。``.git`` の中は Files・箱の AI・取り込んだ書庫が書けるので、git を呼ぶ側で効かないようにする。

- いつも同じ値で上書きできる物（フック・fsmonitor・編集の道具・頁送り・通信の補助）は、``CONFIG`` と ``environment`` で止める。
- 名前が決まっていない物（``filter.<名前>.clean`` など）は上書きできないので、動かす前に設定を読み、あれば断る（``command_settings``）。
- 信用するのは、利用者と OS の設定（``~/.gitconfig`` など。Files では書けない）。リポジトリの中の設定だけを見る。サブモジュールの設定も同じ。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

# 使ってよい通信の方式。ほか（ext::・fd::・git-remote-<名前>）は、名前のプログラムを起こす。file の user は、サブモジュールの取得には使わせない
PROTOCOLS = {"http": "always", "https": "always", "ssh": "always", "git": "always", "file": "user", "ext": "never", "fd": "never"}
CONFIG = ("core.fsmonitor=false", "core.hooksPath=/dev/null", "safe.bareRepository=explicit", "protocol.allow=never",
          *(f"protocol.{name}.allow={value}" for name, value in PROTOCOLS.items()))
OPTIONS = ("--no-pager", *(word for item in CONFIG for word in ("-c", item)))
_REPOSITORY_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                   "GIT_NAMESPACE", "GIT_PREFIX", "GIT_EXTERNAL_DIFF", "GIT_ALLOW_PROTOCOL")
TIMEOUT = 30

# 名前がこれで終わる設定は、値を命令として動かすとみなす（新しい版の git が足す設定も、この名付けなら止まる）
_COMMAND_NAME = re.compile(
    r"(command|cmd|program|helper|editor|pager|hook|driver|external|textconv|askpass|exec|uploadpack|receivepack|vcs|clean|smudge|process|gitproxy"
    r"|savecookies|repackfilterto|standalonetransferagent)$")
_COMMAND_SECTION = re.compile(r"^lfs\.(customtransfer|extension)\.")
# 名前が似ているだけの物・いつも上書きしている物・ここで使う操作では読まれない物
_NOT_COMMANDS = {"color.pager", "column.clean", "rebase.reschedulefailedexec",
                 "core.editor", "sequence.editor", "core.pager", "core.askpass"}       # 後ろの 4 つは environment が上書きする
_UNUSED_SECTIONS = {"advice", "alias", "browser", "difftool", "gitcvs", "gitweb", "gui", "guitool", "help", "imap", "instaweb", "interactive",
                    "man", "mergetool", "pager", "sendemail", "web"}
# 広く使われ、別のプログラムを選べない書き方だけは通す
_KNOWN = (
    (re.compile(r"credential(\..*)?\.helper"), re.compile(r"|store|cache( --timeout[= ]\d+)?|osxkeychain|manager|manager-core|libsecret|wincred")),
    (re.compile(r"core\.sshcommand"), re.compile(r"ssh( -i [\w./~@+-]+| -o IdentitiesOnly=yes| -p \d+)*")),
    (re.compile(r"filter\.lfs\.clean"), re.compile(r"git-lfs clean -- %f")),
    (re.compile(r"filter\.lfs\.smudge"), re.compile(r"git-lfs smudge( --skip)? -- %f")),
    (re.compile(r"filter\.lfs\.process"), re.compile(r"git-lfs filter-process( --skip)?")),
    (re.compile(r"http(\..*)?\.savecookies"), re.compile(r"false|no|off|0", re.I)),
)


class UnsafeRepository(Exception):
    """このリポジトリでは git を動かさない（理由つき）。"""


@dataclass(frozen=True)
class Repository:
    git_dir: Path
    common_dir: Path
    top: Path | None            # 作業ツリーの一番上（bare なら None）


def environment(base: Mapping[str, str]) -> dict[str, str]:
    """git に渡す環境変数。編集の道具・頁送り・鍵の問い合わせの設定を効かなくする。"""
    env = {key: value for key, value in base.items() if key not in _REPOSITORY_ENV}
    env.setdefault("GIT_ASKPASS", "")               # 空にすると、設定の core.askPass を見ない
    return {**env, "GIT_EDITOR": ":", "GIT_SEQUENCE_EDITOR": ":", "GIT_PAGER": "cat", "GIT_TERMINAL_PROMPT": "0"}


def ask(cwd: Path | str | None, *args: str) -> tuple[int, str]:
    """リポジトリの様子を尋ねる（設定の命令が動かない読み取りだけに使う）。"""
    try:
        done = subprocess.run(["git", *OPTIONS, *args], cwd=cwd, env=environment(os.environ), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, encoding="utf-8", errors="surrogateescape", timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired as exc:
        raise UnsafeRepository("リポジトリの様子を時間内に確かめられませんでした") from exc
    except OSError as exc:
        raise UnsafeRepository(f"git を実行できません: {exc.strerror or 'OSError'}") from exc
    return done.returncode, done.stdout


def find(cwd: Path | str | None) -> Repository | None:
    """作業フォルダのリポジトリ。リポジトリの中でなければ None。"""
    code, out = ask(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
    lines = out.splitlines()
    if code or len(lines) != 2:
        return None
    code, top = ask(cwd, "rev-parse", "--path-format=absolute", "--show-toplevel")
    return Repository(Path(lines[0]).resolve(), Path(lines[1]).resolve(), Path(top.rstrip("\n")).resolve() if code == 0 and top.strip() else None)


def _github_cli() -> set[str]:
    """本物の gh とみなす場所: 本体が使う gh と、OS の決まった置き場。"""
    folders = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/home/linuxbrew/.linuxbrew/bin", "/snap/bin")
    return {"gh", shutil.which("gh") or "gh", *(f"{folder}/gh" for folder in folders)}


def runs_command(key: str, value: str) -> bool:
    """リポジトリの中の設定 1 つが、別のプログラムを起こす物か。"""
    from app.maintenance.git_merge import DRIVER_COMMAND, DRIVER_NAME

    section, _, rest = key.partition(".")
    name = f"{section.lower()}.{rest.rpartition('.')[0] + '.' if '.' in rest else ''}{rest.rpartition('.')[2].lower()}"
    if section.lower() in _UNUSED_SECTIONS or name in _NOT_COMMANDS:
        return False
    if section.lower() == "submodule" and name.endswith(".update"):
        return value.strip().startswith("!")
    if section.lower() == "protocol" and name.endswith(".allow"):
        return name.split(".")[1] not in PROTOCOLS and name != "protocol.allow" and value.strip().lower() != "never"
    if not _COMMAND_NAME.search(name.rpartition(".")[2]) and not _COMMAND_SECTION.match(name):
        return False
    if (name, value) == (f"merge.{DRIVER_NAME}.driver", DRIVER_COMMAND):       # ./deck.sh git-setup が入れる決まった命令
        return False
    login = re.fullmatch(r"!'?([\w./+-]*gh)'? auth git-credential", value)      # GitHub CLI（gh auth setup-git が書く）
    if login and re.fullmatch(r"credential(\..*)?\.helper", name) and login[1] in _github_cli():
        return False
    return not any(known.fullmatch(name) and allowed.fullmatch(value) for known, allowed in _KNOWN)


def own_settings(cwd: Path | str | None, *where: str) -> Iterable[tuple[str, str]]:
    """リポジトリの中に書かれた設定だけ（取り込んでいる別の設定ファイルの分も）。"""
    code, out = ask(cwd, *where, "config", "--list", "--includes", "--show-scope", "-z")
    if code:
        raise UnsafeRepository("リポジトリの設定（.git/config）を読めません")
    fields = out.split("\0")
    for scope, entry in zip(fields[::2], fields[1::2]):
        if scope in ("local", "worktree"):
            key, _, value = entry.partition("\n")
            yield key, value


def nested(repo: Repository) -> Iterable[tuple[Path, tuple[str, ...]]]:
    """中のサブモジュール（置いてある物と、控えの .git/modules）。"""
    for base in {repo.git_dir / "modules", repo.common_dir / "modules"}:
        for folder, names, files in os.walk(base):
            if "HEAD" in files and "config" in files:
                yield Path(folder), (f"--git-dir={folder}",)
                names[:] = [name for name in names if name == "modules"]
    if repo.top is not None:
        code, out = ask(repo.top, "ls-files", "--stage", "-z")
        if code:
            raise UnsafeRepository("リポジトリの索引を読めません")
        for entry in out.split("\0"):
            if entry.startswith("160000 "):
                place = repo.top / entry.partition("\t")[2]
                if os.path.lexists(place / ".git"):
                    yield place, ()


def family(cwd: Path | str | None, *start: str) -> Iterable[tuple[Repository, Path | str | None, tuple[str, ...]]]:
    """このリポジトリと、中のサブモジュールの全部（入れ子も）。start は場所を名指す引数（作業ツリーの無いリポジトリは、名指さないと開かない）。(リポジトリ, git を動かす場所, 場所を名指す引数)。"""
    seen: set[tuple[Path, Path | None]] = set()
    waiting: list[tuple[Path | str | None, tuple[str, ...]]] = [(cwd, start)]
    while waiting:
        place, where = waiting.pop()
        repo = Repository(Path(place).resolve(), Path(place).resolve(), None) if where else find(place)
        if repo is None or (repo.git_dir, repo.top) in seen:
            continue
        seen.add((repo.git_dir, repo.top))
        yield repo, place, where
        waiting.extend(nested(repo))


def command_settings(cwd: Path | str | None, *start: str) -> list[str]:
    """このリポジトリ（とサブモジュール）の設定のうち、別のプログラムを起こす物の名前。"""
    return sorted({key for _repo, place, where in family(cwd, *start) for key, value in own_settings(place, *where) if runs_command(key, value)})


def check(cwd: Path | str | None, *start: str) -> None:
    """リポジトリの中の設定が別のプログラムを起こすなら、UnsafeRepository。git を動かす直前に呼ぶ。"""
    found = command_settings(cwd, *start)
    if found:
        raise UnsafeRepository(f"リポジトリの設定（.git/config）が別のプログラムを起こすため、git を動かしません: {', '.join(found[:5])}")
