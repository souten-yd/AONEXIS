"""利用者のリポジトリで git を動かすときの守り: リポジトリの中の設定・フックから、別のプログラムを起こさせない。

git は、作業フォルダの ``.git/config`` に書かれた命令（変換フィルタ・差分の表示・鍵の道具・ssh など）と ``.git/hooks`` を、status のような
読むだけの操作でも動かす。``.git`` の中は Files・箱の AI・取り込んだ書庫が書けるので、git を呼ぶ側で効かないようにする。

- いつも同じ値で上書きできる物（フック・fsmonitor・編集の道具・頁送り・通信の補助）は、``CONFIG`` と ``environment`` で止める。
- 差分の表示の道具は、引数で切る。署名の道具は、利用者と OS の設定の値で上書きする（どちらもリポジトリの側の値だけを効かなくする）。
- 名前が決まっていない物（``filter.<名前>.clean`` など）は上書きできないので、動かす前に設定を読み、あれば断る。
- 設定が指すファイルは Files と同じ決まりで見る。git は、読めない書き方のファイルの中身をエラー文に出す。
- 信用するのは、利用者と OS の設定（``~/.gitconfig`` など。Files では書けない）。リポジトリの中の設定だけを見る。サブモジュールの設定も同じ。
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from app.config import REPO_ROOT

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
    # Git Credential Manager が自分を書き込むときの、決まった置き場（どれも管理者だけが書ける）
    (re.compile(r"credential(\..*)?\.helper"), re.compile(r"(/usr/local/share/gcm-core|/usr/local/bin|/usr/bin|/opt/homebrew/bin)/git-credential-manager(-core)?"
                                                          r"|/mnt/c/Program\\ Files/Git/mingw64/bin/git-credential-manager\.exe")),
    (re.compile(r"merge\..*\.driver"), re.compile(r"true")),                      # 「自分の側を残す」の決まり文句（.gitattributes の merge=ours）
    (re.compile(r"filter\.lfs\.clean"), re.compile(r"git-lfs clean -- %f")),
    (re.compile(r"filter\.lfs\.smudge"), re.compile(r"git-lfs smudge( --skip)? -- %f")),
    (re.compile(r"filter\.lfs\.process"), re.compile(r"git-lfs filter-process( --skip)?")),
    (re.compile(r"http(\..*)?\.savecookies"), re.compile(r"false|no|off|0", re.I)),
)
# 差分を見せる道具。--no-ext-diff と --no-textconv で切れる
_DIFF_PROGRAM = re.compile(r"diff\.(external|(.*\.)?(command|textconv))")
_NO_DIFF_PROGRAMS = ("--no-ext-diff", "--no-textconv")
# 署名の道具: 設定の名前 → (同じ意味の名前, 既定)
_SIGNERS = {"gpg.program": (r"gpg\.(openpgp\.)?program", "gpg"), "gpg.openpgp.program": (r"gpg\.(openpgp\.)?program", "gpg"),
            "gpg.x509.program": (r"gpg\.x509\.program", "gpgsm"), "gpg.ssh.program": (r"gpg\.ssh\.program", "ssh-keygen")}
_NAMES_A_FILE = re.compile(r"(file|skiplist|template|templatedir|bundleuri|storage)$")     # 名前がこれで終わる設定は、値がファイルかフォルダ
# ssh の引数のうち、別のプログラムも、ほかの設定ファイルも呼ばない物。値はこの文字だけ
_SSH_VALUE = re.compile(r"[\w.,:/@~%+ -]+")
_SSH_OPTIONS = {"stricthostkeychecking", "identitiesonly", "connecttimeout", "connectionattempts", "batchmode", "serveraliveinterval", "serveralivecountmax",
                "tcpkeepalive", "port", "user", "identityfile", "loglevel", "preferredauthentications", "passwordauthentication", "pubkeyauthentication",
                "kbdinteractiveauthentication", "addressfamily", "compression", "hostkeyalias", "hostkeyalgorithms", "pubkeyacceptedalgorithms",
                "pubkeyacceptedkeytypes", "checkhostip", "clearallforwardings"}
_SSH_FIXED = {"userknownhostsfile": "/dev/null", "globalknownhostsfile": "/dev/null", "updatehostkeys": "no", "controlmaster": "no", "controlpath": "none",
              "forwardagent": "no", "permitlocalcommand": "no"}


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
    """本物の gh とみなす場所: 本体が使う gh と、決まった置き場。どれも、Files と担い手の箱からは書き換えられない。"""
    folders = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/opt/local/bin", "/home/linuxbrew/.linuxbrew/bin", "/snap/bin", "~/.local/bin",
               "~/ControlDeck/bin", str(REPO_ROOT.parent / "bin"))
    return {"gh", shutil.which("gh") or "gh", *(os.path.expanduser(f"{folder}/gh") for folder in folders)}


def _is_github_cli(value: str) -> bool:
    """``gh auth setup-git`` が書く形か。"""
    login = re.fullmatch(r"!(?:'([\w./+-]*gh)'|([\w./~+-]*gh)) auth git-credential", value)
    return bool(login) and (login[1] or os.path.expanduser(login[2])) in _github_cli()


def _plain_ssh(value: str) -> bool:
    """core.sshCommand が、ssh と安全な引数だけか。git はシェルに渡すので、シェルが展開する文字は 1 つも許さない。"""
    if re.search(r"[^\w ./~@%+=:,'\"-]", value):
        return False
    try:
        words = shlex.split(value)
    except ValueError:
        return False
    if not words or words.pop(0) not in ("ssh", "/usr/bin/ssh"):
        return False
    while words:
        word = words.pop(0)
        if re.fullmatch(r"-[46CTqvx]+", word):
            continue
        flag, attached = word[:2], word[2:]
        if flag not in ("-i", "-p", "-l", "-F", "-o") or not (attached or words):
            return False
        given = attached or words.pop(0)
        if flag == "-F":
            fine = given in ("/dev/null", "none")
        elif flag == "-o":
            name, _, wanted = re.sub(r"\s*[=\s]\s*", "=", given.strip(), count=1).partition("=")
            fixed = _SSH_FIXED.get(name.lower())
            fine = wanted.lower() == fixed if fixed else name.lower() in _SSH_OPTIONS and bool(_SSH_VALUE.fullmatch(wanted))
        else:
            fine = bool(_SSH_VALUE.fullmatch(given)) and not given.startswith("-")
        if not fine:
            return False
    return True


def denied_file(base: Path | str, value: str, *, write: bool = False) -> bool:
    """設定が指すファイルが、Files で開けない場所か。無いファイルは読まれないので、読むだけなら構わない。"""
    from app.files import service as files

    if value.startswith("%(prefix)"):
        return True
    for text in {value, value.removeprefix(":(optional)")} - {""}:          # 前置きを、新しい git は外してから開く
        path = os.path.join(base, os.path.expanduser(text))
        if path == os.devnull or not write and not os.path.lexists(path):
            continue
        try:
            files.resolve(path, must_exist=not write, write=write)
        except FileNotFoundError:                                           # 切れたリンク
            continue
        except (files.FileAccessError, OSError):
            return True
    return False


def _credential_store(value: str) -> bool:
    """``store --file=<場所>`` が、Files で書ける場所（か、git の既定の場所）か。"""
    named = re.fullmatch(r"store --file[= ]([\w./~+-]+)", value)
    place = os.path.expanduser(named[1]) if named else ""
    return place.startswith("/") and (place == os.path.expanduser("~/.git-credentials") or not denied_file("/", place, write=True))


def runs_command(key: str, value: str) -> bool:
    """リポジトリの中の設定 1 つが、別のプログラムを起こす物か。"""
    from app.maintenance.git_merge import DRIVER_COMMAND, DRIVER_NAME

    if not value.strip():                       # 空の命令は「使わない」の意味
        return False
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
    if re.fullmatch(r"credential(\..*)?\.helper", name) and (_is_github_cli(value) or _credential_store(value)):
        return False
    if name == "core.sshcommand" and _plain_ssh(value):
        return False
    return not any(known.fullmatch(name) and allowed.fullmatch(value) for known, allowed in _KNOWN)


def own_settings(repo: Repository) -> Iterable[tuple[str, str]]:
    """リポジトリの中に書かれた設定だけ。取り込んでいる別の設定ファイルは、条件つきの物も条件に依らず読む（枝を替えると効き始めるため）。"""
    waiting = [repo.common_dir / "config", repo.git_dir / "config.worktree"]
    seen: set[Path] = set()
    while waiting:
        path = waiting.pop(0)
        if path in seen or not os.path.lexists(path):
            continue
        if len(seen) > 50:
            raise UnsafeRepository("リポジトリの設定が取り込むファイルが多すぎます")
        seen.add(path)
        inside = path.parent in (repo.common_dir, repo.git_dir) and not path.is_symlink()
        if not inside and denied_file("/", str(path)):
            raise UnsafeRepository("リポジトリの設定（include.path）が、Files で開けない場所のファイルを取り込んでいるため、git を動かしません")
        code, out = ask("/", "config", "--file", str(path), "--list", "-z")
        if code:
            raise UnsafeRepository("リポジトリの設定（.git/config）を読めません")
        for entry in out.split("\0")[:-1]:
            key, _, value = entry.partition("\n")
            yield key, value
            if key == "include.path" or key.startswith("includeif.") and key.endswith(".path"):
                if value.startswith("%(prefix)"):
                    raise UnsafeRepository(f"リポジトリの設定 {key} の書き方は使えません")
                waiting += [path.parent / os.path.expanduser(text) for text in {value, value.removeprefix(":(optional)")} - {""}]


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


@dataclass
class Findings:
    """設定を調べた結果。options は、リポジトリの側の値を効かなくする -c の並び。"""
    options: list[str] = field(default_factory=list)
    shows_with_programs: bool = False           # 差分の表示の道具がある


_NEXT_STEP = "。自分で入れた道具なら、.git/config から消して `git config --global` へ移すと動きます"


def _signer(key: str) -> str:
    """署名の道具の、利用者と OS の設定での値（無ければ git の既定）。"""
    names, usual = _SIGNERS[key]
    code, out = ask("/", "config", "-z", "--get-regexp", f"^{names}$")
    return out.split("\0")[-2].partition("\n")[2] if not code and out.strip("\0") else usual


def inspect(cwd: Path | str | None, *start: str, commits: bool = False) -> Findings:
    """このリポジトリ（とサブモジュール）の設定を調べる。別のプログラムを起こす物・Files で開けないファイルを指す物があれば UnsafeRepository。"""
    found, blocked = Findings(), set()
    signers: set[str] = set()
    for repo, place, _where in family(cwd, *start):
        base = repo.top or place or os.getcwd()
        for key, value in own_settings(repo):
            name = key.lower()
            if _DIFF_PROGRAM.fullmatch(name):
                found.shows_with_programs = True
            elif name in _SIGNERS:
                signers.add(name)
            elif runs_command(key, value):
                blocked.add(key)
            elif _NAMES_A_FILE.search(name.rpartition(".")[2]) and name.partition(".")[0] not in _UNUSED_SECTIONS:
                if name == "commit.template" and not commits or name.endswith(".bundleuri") and re.match(r"https?://", value):
                    continue
                if not denied_file(base, value.removeprefix("file://")):
                    continue
                if name.startswith("gpg.ssh."):         # 確かめる相手の一覧。無い物として扱えば、署名は「確かめられない」になる
                    found.options += ["-c", f"{name}={os.devnull}"]
                    continue
                raise UnsafeRepository(f"リポジトリの設定 {key} が、Files で開けない場所のファイルを指しているため、git を動かしません")
    if blocked:
        raise UnsafeRepository(f"リポジトリの設定（.git/config）が別のプログラムを起こすため、git を動かしません: {', '.join(sorted(blocked)[:5])}{_NEXT_STEP}")
    for name in sorted(signers):
        found.options += ["-c", f"{name}={_signer(name)}"]
    return found


def check(cwd: Path | str | None, *start: str) -> list[str]:
    """設定を調べ、いつもの OPTIONS に足す -c の並びを返す。動かしてはいけなければ UnsafeRepository。"""
    return inspect(cwd, *start).options


def command(cwd: Path | str | None, *args: str, before: Iterable[str] = ()) -> list[str]:
    """利用者のリポジトリで動かす git の 1 回分。設定を調べ、必要な引数を足した並びを返す。動かしてはいけなければ UnsafeRepository。

    before は、サブコマンドより前に足す引数。"""
    found, words = inspect(cwd, commits=args[:1] == ("commit",)), list(args)
    options = [*OPTIONS, *found.options]
    if found.shows_with_programs:
        options += ["-c", "commit.verbose=false"]
        if words[0] in ("diff", "log", "show"):
            words[1:1] = _NO_DIFF_PROGRAMS
        elif words[0] == "stash" and words[1:2] in (["show"], ["list"]):
            words[2:2] = _NO_DIFF_PROGRAMS
        elif words[0] in ("status", "commit"):         # この 2 つには、切る引数が無い
            shown = words[1:words.index("--")] if "--" in words else words[1:]
            if any(word == "--verbose" or re.match(r"-[aqsnzieobp]*v", word) for word in shown):
                raise UnsafeRepository(f"リポジトリの設定（diff.*.command・diff.*.textconv）が別のプログラムを起こすため、git {words[0]} の -v は使えません{_NEXT_STEP}")
    return ["git", *options, *before, *words]


# ---------------------------------------------------------------- 動かさなかったフック

_MERGE_HOOKS = ("pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-merge")
_REBASE_HOOKS = ("pre-rebase", "post-rewrite")
_HOOKS = {"commit": ("pre-commit", "prepare-commit-msg", "commit-msg", "post-commit"), "merge": _MERGE_HOOKS, "rebase": _REBASE_HOOKS,
          "pull": (*_MERGE_HOOKS, *_REBASE_HOOKS), "push": ("pre-push",), "checkout": ("post-checkout",), "switch": ("post-checkout",)}


def skipped_hooks(cwd: Path | str | None, subcommand: str, *, unverified: bool = False) -> str:
    """このリポジトリにあるのに動かさなかったフックの知らせ（無ければ空）。unverified は --no-verify（git 自身も飛ばす物を除く）。"""
    names = [name for name in _HOOKS.get(subcommand, ()) if not unverified or name not in ("pre-commit", "commit-msg", "pre-merge-commit", "pre-push", "pre-rebase")]
    try:
        repo = find(cwd) if names else None
        if repo is None:
            return ""
        code, out = ask(cwd, "config", "-z", "--type=path", "--get-all", "core.hooksPath")       # 最後の 1 つは、こちらが足した /dev/null
    except UnsafeRepository:
        return ""
    places = out.split("\0")[:-2] if not code else []
    folder = Path(repo.top or cwd or ".", places[-1]) if places else repo.common_dir / "hooks"
    there = [name for name in names if (folder / name).is_file() and os.access(folder / name, os.X_OK)]
    return f"フックは動かしていません（{'・'.join(there)}）" if there else ""
