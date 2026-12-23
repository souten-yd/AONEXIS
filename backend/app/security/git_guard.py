"""利用者のリポジトリで git を動かすときの守り: リポジトリの中の設定・フックから、別のプログラムを起こさせない。

git は、作業フォルダの ``.git/config`` に書かれた命令（変換フィルタ・差分の表示・鍵の道具・ssh など）と ``.git/hooks`` を、status のような
読むだけの操作でも動かす。``.git`` の中は Files・箱の AI・取り込んだ書庫が書けるので、git を呼ぶ側で効かないようにする。

- いつも同じ値で上書きできる物（フック・fsmonitor・編集の道具・頁送り・通信の補助）は、``CONFIG`` と ``environment`` で止める。
- 差分の表示の道具は、引数で切る。署名の道具は、利用者と OS の設定の値で上書きする（どちらもリポジトリの側の値だけを効かなくする）。
- 名前が決まっていない物（``filter.<名前>.clean`` など）は上書きできないので、動かす前に設定を読み、あれば断る。
- 設定が指すファイルは Files と同じ決まりで見る。git は、読めない書き方のファイルの中身をエラー文に出す。
- 変わっていない設定と索引のために git を起こさない。控えの鍵は中身そのもの（更新時刻や大きさは、書き換えた側が元に戻せる）。
  どのファイルを読むか・そのファイルを開いてよいかは、毎回確かめる。
- 信用するのは、利用者と OS の設定（``~/.gitconfig`` など。Files では書けない）。リポジトリの中の設定だけを見る。サブモジュールの設定も同じ。
"""
from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from app.config import install_root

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
    r"(command|cmd|program|helper|editor|pager|hook|driver|external|(?<!cache)textconv|askpass|exec|uploadpack|receivepack|vcs|clean|smudge|process|gitproxy"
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


def as_text(raw: bytes) -> str:
    """git の出力とファイルの中身を、そのままの文字で受ける。行の区切りを直さず、文字として読めない所も失わない（名前を取り違えないため）。"""
    return raw.decode("utf-8", "surrogateescape")


def shown(value: str) -> str:
    """画面と保存に渡せる文（文字として読めない所は置き換える）。"""
    return value.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def ask(cwd: Path | str | None, *args: str, given: bytes | None = None, index: str = "") -> tuple[int, str]:
    """リポジトリの様子を尋ねる（設定の命令が動かない読み取りだけに使う）。given は標準入力、index は本物の代わりに読む索引。"""
    env = environment(os.environ)
    if index:
        env["GIT_INDEX_FILE"] = index
    try:
        done = subprocess.run(["git", *OPTIONS, *args], cwd=cwd, env=env, input=given or b"", capture_output=True, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired as exc:
        raise UnsafeRepository("リポジトリの様子を時間内に確かめられませんでした") from exc
    except OSError as exc:
        raise UnsafeRepository(f"git を実行できません: {exc.strerror or 'OSError'}") from exc
    return done.returncode, as_text(done.stdout)


def find(cwd: Path | str | None) -> Repository | None:
    """作業フォルダのリポジトリ。リポジトリの中でなければ None。"""
    code, out = ask(cwd, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--show-toplevel")
    lines = out.split("\n")[:-1]
    if code and not lines:
        return None
    if len(lines) != (2 if code else 3):            # 作業ツリーが無ければ、最後の問いだけが失敗する
        raise UnsafeRepository("リポジトリの場所を読めません（フォルダの名前に改行があるなど）")
    return Repository(Path(lines[0]).resolve(), Path(lines[1]).resolve(), None if code else Path(lines[2]).resolve())


def _github_cli() -> set[str]:
    """本物の gh とみなす場所: 本体が使う gh と、決まった置き場。どれも、Files と担い手の箱からは書き換えられない。"""
    folders = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/opt/local/bin", "/home/linuxbrew/.linuxbrew/bin", "/snap/bin", "~/.local/bin",
               "~/ControlDeck/bin", *([str(root / "bin")] if (root := install_root()) else []))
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


_CONFIG_LIMIT = 1 << 20          # 設定のファイルの大きさの上限
_INDEX_LIMIT = 256 << 20        # これより大きい索引は控えない


class _Remembered:
    """調べた結果の控え。結果の大きさの合計で区切り、古い物から捨てる。1 つで上限の 8 分の 1 を超える物は控えない。"""

    def __init__(self, limit: int) -> None:
        self.limit, self.size = limit, 0
        self.held: dict[bytes, tuple[int, tuple]] = {}
        self._lock = threading.Lock()

    def get(self, key: bytes) -> tuple | None:
        found = self.held.get(key)
        return found[1] if found else None

    def put(self, key: bytes, rows: tuple) -> None:
        size = 200 + sum(sys.getsizeof(row) + (sum(map(sys.getsizeof, row)) if isinstance(row, tuple) else 0) for row in rows)
        with self._lock:
            if key in self.held or size > self.limit // 8:
                return
            self.held[key] = (size, rows)
            self.size += size
            while self.size > self.limit:
                self.size -= self.held.pop(next(iter(self.held)))[0]

    def clear(self) -> None:
        with self._lock:
            self.held.clear()
            self.size = 0


_PARSED, _GITLINKS = _Remembered(16 << 20), _Remembered(4 << 20)


def _contents(path: Path, limit: int) -> bytes | None:
    """普通のファイルの中身。無ければ None、上限を超えていたら上限より 1 多い分まで。名前付きパイプなどは、待たされるので断る。"""
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise UnsafeRepository("リポジトリの設定か索引を読めません") from exc
    with open(handle, "rb") as file:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise UnsafeRepository("リポジトリの設定か索引が、普通のファイルではありません")
        return file.read(limit + 1)


def _parse(data: bytes) -> tuple[tuple[str, str], ...]:
    """設定のファイルの中身 → (名前, 値) の並び。中身だけで決まるので、中身の要約ごとに控える。"""
    key = hashlib.sha256(data).digest()
    found = _PARSED.get(key)
    if found is not None:
        return found
    code, out = ask("/", "config", "--file", "-", "--no-includes", "--list", "-z", given=data)      # 標準入力だと、既定では取り込み先まで読む
    if code:
        raise UnsafeRepository("リポジトリの設定（.git/config）を読めません")
    found = tuple((name, value) for name, _, value in (entry.partition("\n") for entry in out.split("\0")[:-1]))
    _PARSED.put(key, found)
    return found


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
        data = _contents(path, _CONFIG_LIMIT)
        if data is None:                            # 切れたリンク。git も読み飛ばす
            continue
        if len(data) > _CONFIG_LIMIT:
            raise UnsafeRepository("リポジトリの設定のファイルが大きすぎます")
        for key, value in _parse(data):
            yield key, value
            if key == "include.path" or key.startswith("includeif.") and key.endswith(".path"):
                if value.startswith("%(prefix)"):
                    raise UnsafeRepository(f"リポジトリの設定 {key} の書き方は使えません")
                waiting += [path.parent / os.path.expanduser(text) for text in {value, value.removeprefix(":(optional)")} - {""}]


def split_index(index: bytes, folders: Iterable[Path]) -> bool:
    """索引の中身が、もう 1 つのファイル（共有索引）にも分かれているか。索引の中の印と、置いてある名前の両方で見る。迷えば True。"""
    # 印は「link」と大きさ（4 バイト）。たまたま同じ並びでも、控えないだけで済む
    if any(20 <= int.from_bytes(index[at.end():at.end() + 4], "big") <= len(index) - at.end() - 4 for at in re.finditer(b"link", index)):
        return True
    try:
        return any(entry.name.casefold().startswith("sharedindex.") for folder in folders for entry in os.scandir(folder))
    except OSError:
        return True


def gitlinks(repo: Repository) -> tuple[str, ...]:
    """索引にあるサブモジュールの場所（作業ツリーの一番上から）。索引と設定の中身だけで決まるので、中身の要約ごとに控える。"""
    if repo.top is None:
        return ()
    index = _contents(repo.git_dir / "index", _INDEX_LIMIT)
    if index is None:
        return ()
    settings = [_contents(path, _CONFIG_LIMIT) or b"" for path in (repo.common_dir / "config", repo.git_dir / "config.worktree")]      # 索引の読み方を決める
    if len(index) > _INDEX_LIMIT or split_index(index, {repo.git_dir, repo.common_dir}):
        return _ask_gitlinks(repo.top)
    key = hashlib.sha256(b"".join(hashlib.sha256(part).digest() for part in (*settings, index))).digest()
    found = _GITLINKS.get(key)
    if found is None:
        # 要約した中身そのものを git に読ませる。本物を読ませると、その間に差し替えた結果を、元の中身の答えとして覚えてしまう
        try:
            with tempfile.NamedTemporaryFile(prefix="git-index-") as copy:
                copy.write(index)
                copy.flush()
                found = _ask_gitlinks(repo.top, copy.name)
        except OSError:                                     # 控えの置き場が無い・一杯
            return _ask_gitlinks(repo.top)
        _GITLINKS.put(key, found)
    return found


def _ask_gitlinks(top: Path, index: str = "") -> tuple[str, ...]:
    code, out = ask(top, "ls-files", "--stage", "-z", index=index)
    if code:
        raise UnsafeRepository("リポジトリの索引を読めません")
    entries = (entry.partition("\t") for entry in out.split("\0")[:-1])
    return tuple(path for head, _, path in entries if int(head.split(" ")[0], 8) & 0o170000 == 0o160000)


def stored_modules(folder: Path) -> Iterable[Path]:
    """サブモジュールの控え（.git/modules の下）の全部。設定のファイルが無い、壊れかけの物も入る。"""
    for place, names, _files in os.walk(folder / "modules"):
        if os.path.lexists(os.path.join(place, "HEAD")):            # 名前の大文字と小文字は、ディスクの決まりに任せる
            yield Path(place)
            names[:] = [name for name in names if name.casefold() == "modules"]


def nested(repo: Repository) -> Iterable[tuple[Path, tuple[str, ...]]]:
    """中のサブモジュール（置いてある物と、控えの .git/modules）。"""
    for base in {repo.git_dir, repo.common_dir}:
        for folder in stored_modules(base):
            yield folder, (f"--git-dir={folder}",)
    for path in gitlinks(repo) if repo.top is not None else ():
        place = repo.top / path
        if os.path.lexists(place / ".git"):
            yield place, ()


Member = tuple[Repository, Path | str | None, tuple[str, ...]]


def family(cwd: Path | str | None, *start: str) -> Iterable[Member]:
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


def inspect(cwd: Path | str | None, *start: str, commits: bool = False, members: list[Member] | None = None) -> Findings:
    """このリポジトリ（とサブモジュール）の設定を調べる。members は、今たどったばかりの family の結果。別のプログラムを起こす物・Files で開けないファイルを指す物があれば UnsafeRepository。"""
    found, blocked = Findings(), set()
    signers: set[str] = set()
    for repo, place, _where in family(cwd, *start) if members is None else members:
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


def command(cwd: Path | str | None, *args: str, before: Iterable[str] = (), members: list[Member] | None = None) -> list[str]:
    """利用者のリポジトリで動かす git の 1 回分。設定を調べ、必要な引数を足した並びを返す。動かしてはいけなければ UnsafeRepository。

    before は、サブコマンドより前に足す引数。members は、今たどったばかりの family の結果（無ければここでたどる）。"""
    found, words = inspect(cwd, commits=args[:1] == ("commit",), members=members), list(args)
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
