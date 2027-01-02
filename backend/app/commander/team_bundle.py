"""チームの作業場所を、git の束（bundle）で別の機械とやり取りする（約束は docs/remote-teams.md）。

- 送る側: 作業場所の今の姿（未コミットの変更も）を 1 つのコミットにして束にする。別の index で作るので、利用者のブランチ・index・
  作業中のファイル・stash は変わらない。増えるのは `refs/nexarch/<チーム>/base` と、そこから指す中身だけ。
- 受ける側: 束は信じない。使い捨てのリポジトリで、決まった 1 つの ref・大きさ・fsck・つながり・中身の名前（.git・外へのリンク・submodule）を
  確かめ、通った物だけを本物のリポジトリへ入れる。フックと、束を作った側の git の設定は使わない（git_guard）。
- 外からのリンク・submodule・途中のマージなど、そのままでは戻せない物があれば、送る前に名前を出して断る。
"""
from __future__ import annotations

import hashlib
import logging
import os
import posixpath
import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from app.commander import team_attachments, team_git
from app.commander.team_git import GitError
from app.config import data_dir
from app.security import git_guard

logger = logging.getLogger(__name__)

BUNDLE_MAX = 1024 ** 3                    # 束 1 つ（渡せる資料 1 つの上限と同じ）
TREE_MAX = 8 * 1024 ** 3                  # 取り出したときの合計
FILES_MAX = 200_000
LINK_MAX = 4096
HEADER_MAX = 1024 * 1024
TIMEOUT = 600
SIGNATURE = b"# v2 git bundle\n"
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_TEMPLATE = re.compile(r"\.(example|sample|template|dist)$", re.I)          # 鍵の書き方の見本（.env.example など）
# 知識の原本と見くらべる物（守る資料が作業場所に写してあれば、ローカル LLM だけのチームでなければ送らない）
_DOCUMENTS = (".pdf", ".docx", ".xlsx", ".pptx", ".epub", ".html", ".htm", ".txt", ".md")


class MissingBase(GitError):
    """束の前提のコミットが、受ける側に無い（初めから全部を送り直してもらう）。"""


@dataclass
class Snapshot:
    commit: str                          # 送るコミット（未コミットの変更が無ければ、今の HEAD）
    branch: str                          # 元のブランチの名前
    uncommitted: bool                    # 未コミットの変更を含むか
    left_out: list[str] = field(default_factory=list)       # 送らない物と理由（札に出す）


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def base_ref(team_id: str) -> str:
    return f"refs/{team_git.branch_name(team_id)}/base"


def valid_commit(value: object) -> bool:
    return isinstance(value, str) and bool(_OID.fullmatch(value))


def _git(cwd: Path, *args: str, bare: bool = False, index: Path | None = None, given: bytes | None = None, stream=None, out=None,
         when: str = "", over: Path | None = None, ok: tuple[int, ...] = (0,)) -> tuple[int, bytes]:
    """git を 1 回（shell なし）。(終了コード, 標準出力)。ok に無い終了コードと、動かせなかったときは GitError。over は、cwd を作業場所として見る空のリポジトリ。"""
    env = {**git_guard.environment(team_git._env()), "GIT_OPTIONAL_LOCKS": "0", "GIT_LITERAL_PATHSPECS": "1",
           "GIT_LFS_SKIP_SMUDGE": "1"}  # noqa: SLF001
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    if when:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = when
    before = ("-c", "commit.gpgsign=false", "-c", "core.quotepath=off", "-c", "core.splitIndex=false", *((f"--git-dir={cwd}",) if bare else ()),
              *((f"--git-dir={over}", f"--work-tree={cwd}") if over else ()))
    try:
        source = {"stdin": stream} if stream is not None else {"input": given or b""}
        done = subprocess.run(git_guard.command(cwd, *args, before=before), cwd=cwd, env=env, stdout=out or subprocess.PIPE, stderr=subprocess.PIPE,  # noqa: S603
                              timeout=TIMEOUT, check=False, **source)
    except git_guard.UnsafeRepository as exc:
        raise GitError(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError(f"git {args[0]} が時間切れです") from exc
    except OSError as exc:
        raise GitError(f"git を実行できません: {exc.strerror or 'OSError'}") from exc
    if done.returncode not in ok:
        raise GitError(f"git {args[0]} に失敗しました: {git_guard.as_text(done.stderr).strip()[-300:] or f'終了コード {done.returncode}'}")
    return done.returncode, done.stdout or b""


def _line(cwd: Path, *args: str, **options) -> str:
    return git_guard.as_text(_git(cwd, *args, **options)[1]).removesuffix("\n")


def _rows(raw: bytes) -> list[str]:
    return git_guard.as_text(raw).split("\0")[:-1]


@contextmanager
def _scratch() -> Iterator[Path]:
    root = data_dir() / "ai-commander" / "tmp"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="bundle-", dir=root) as folder:
        yield Path(folder)


# ---------------------------------------------------------------- 中身の名前

def _leaves(name: str, target: str) -> bool:
    """リンク name の指す先が、作業場所の外か .git に届くか。

    途中の `..` は、手前がリンクだと見た目と違う所へ出るので、頭に並ぶ物だけを許す（どのリンクも中を指すなら、つないでも外へ出ない）。"""
    parts = target.split("/")
    ups = next((i for i, part in enumerate(parts) if part != ".."), len(parts))
    return (not target or target.startswith("/") or ".." in parts[ups:] or ups > len(Path(name).parent.parts)
            or any(part.casefold() == ".git" for part in posixpath.normpath(target).split("/")))


def _refused_names(cwd: Path, entries: Iterable[tuple[str, str, str]], **options) -> dict[str, str]:
    """(種類, 中身の id, 名前) の並びから、受け渡しできない物（名前 → 画面に出す名前と理由）。"""
    bad, links = {}, []
    for mode, oid, name in entries:
        if any(part.casefold() == ".git" for part in name.split("/")):
            bad[name] = f"{name}（.git という名前）"
        elif mode == "160000":
            bad[name] = f"{name}（submodule）"
        elif mode == "120000":
            links.append((oid, name))
    if links:
        out = _git(cwd, "cat-file", "--batch", given="".join(f"{oid}\n" for oid, _name in links).encode(), **options)[1]
        at = 0
        for _oid, name in links:
            end = out.index(b"\n", at)
            size = int(out[at:end].split(b" ")[2])
            target = out[end + 1:end + 1 + size]
            at = end + 2 + size
            if size > LINK_MAX or _leaves(name, git_guard.as_text(target)):
                bad[name] = f"{name}（作業場所の外を指すリンク）"
    return {name: git_guard.shown(why) for name, why in bad.items()}


def _named(items: list[str]) -> str:
    return "・".join(items[:5]) + (f" ほか {len(items) - 5} 件" if len(items) > 5 else "")


# ---------------------------------------------------------------- 送る

def snapshot(workdir: Path | str, team_id: str, *, history: bool = True) -> Snapshot:
    """作業場所の今の姿を 1 つのコミットにし、`refs/nexarch/<チーム>/base` へ置く。利用者のブランチ・index・ファイルは変えない。

    history が偽なら、親の無いコミットにする（コマンドを動かすだけなら、履歴は要らない。shallow や、ブランチの外でもよく、過去のコミットは送らない）。
    取り込まないので、受け渡しできない物は断らずに抜いて、名前を left_out に残す。"""
    path = Path(workdir).resolve()
    try:
        repo = git_guard.find(path)
    except git_guard.UnsafeRepository as exc:
        raise GitError(str(exc)) from exc
    if repo is None or repo.top != path:
        raise GitError("作業場所が git の一番上のフォルダではないため、ほかの機械へ送れません")
    if history and _line(path, "rev-parse", "--is-shallow-repository") == "true":
        raise GitError("履歴の一部だけを取得したリポジトリ（shallow）は、ほかの機械へ送れません")
    branch = _line(path, "symbolic-ref", "--short", "-q", "HEAD", ok=(0, 1))
    if history and not branch:
        raise GitError("HEAD が分離しています（ブランチへ戻してください）")
    head = _line(path, "rev-parse", "--verify", "HEAD^{commit}")
    with _scratch() as folder:
        index = folder / "index"
        if (repo.git_dir / "index").is_file():
            # 覚えてある更新時刻を使い、変わっていないファイルを読み直さない。index その物の更新時刻も写す: git は、それと同じ秒に変わったファイルだけを
            # 読み直すので、写した時刻（今）のままだと、コミットと同じ秒に同じ大きさで書き換えたファイルを見落とす
            shutil.copy2(repo.git_dir / "index", index)
        if any((repo.git_dir / name).exists() for name in team_git._HALFWAY) or _git(path, "ls-files", "-u", "-z", index=index)[1]:  # noqa: SLF001
            raise GitError("作業場所に途中のマージなどがあります。済ませてから任せてください")
        new, left_out = _untracked(path, index)
        _git(path, "add", "-u", index=index)
        if new:
            _git(path, "add", "--pathspec-from-file=-", "--pathspec-file-nul", index=index, given=os.fsencode("\0".join(new)))
        entries = [(line.split(" ")[0], line.split(" ")[1], line.partition("\t")[2]) for line in _rows(_git(path, "ls-files", "-s", "-z", index=index)[1])]
        bad = _refused_names(path, entries)
        if bad and history:                # 抜いて送ると、取り込むときに「消した」ことになる
            raise GitError(f"ほかの機械へ送れない物が git に入っています: {_named(list(bad.values()))}")
        if bad:                            # 返ってくるのは、抜いた姿からの差分だけ
            _git(path, "rm", "--cached", "--quiet", "--pathspec-from-file=-", "--pathspec-file-nul", index=index, given=os.fsencode("\0".join(bad)))
            left_out += bad.values()
        tree = _line(path, "write-tree", index=index)
    uncommitted = tree != _line(path, "rev-parse", "HEAD^{tree}")
    commit = head
    if not history:                       # 日付は決まった値（同じ姿なら同じコミットになり、送り直さずに済む）
        commit = _line(path, "commit-tree", tree, "-m", "AONEXIS: 作業場所の姿", when="1000000000 +0000")
    elif uncommitted:                     # 日付は元のコミットに合わせる（同じ姿なら同じコミットになり、送り直さずに済む）
        commit = _line(path, "commit-tree", tree, "-p", head, "-m", "Nexarch: 任せたときの作業場所の姿",
                       when=_line(path, "log", "-1", "--format=%cd", "--date=raw", head))
    _git(path, "update-ref", base_ref(team_id), commit)
    if _uses_lfs(path):
        left_out.append("Git LFS の実体（目印のファイルだけを送ります）")
    return Snapshot(commit, branch, uncommitted, left_out)


def _untracked(path: Path, index: Path) -> tuple[list[str], list[str]]:
    """git に入っていないファイルを、(送る物, 送らない物と理由) に分ける。依存・生成物は黙って除く。"""
    new, left_out = [], []
    for name in _rows(_git(path, "ls-files", "--others", "--exclude-standard", "-z", index=index)[1]):
        if team_git._is_product(name):  # noqa: SLF001
            continue
        place = path / name
        if name.endswith("/"):
            left_out.append(f"{name}（別の git リポジトリ）")
        elif place.is_symlink() and _leaves(name, os.readlink(place)):
            left_out.append(f"{name}（作業場所の外を指すリンク）")
        elif place.is_symlink() or place.is_file():
            new.append(name)
    return new, [git_guard.shown(item) for item in left_out]


def _uses_lfs(path: Path) -> bool:
    try:
        return "filter=lfs" in (path / ".gitattributes").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def check_folder(workdir: Path) -> None:
    """git でないフォルダを git にする前に、鍵・秘密らしいファイルが無いかを見る（最初のコミットへ入ると、履歴に残る）。"""
    try:
        if git_guard.find(workdir) is not None:
            return
    except git_guard.UnsafeRepository as exc:
        raise GitError(str(exc)) from exc
    with _scratch() as folder:
        _git(folder, "init", "--quiet", "--bare", str(folder / "empty.git"))
        names = _rows(_git(workdir, "ls-files", "--others", "--exclude-standard", "-z", over=folder / "empty.git")[1])
    _refuse_secrets(names)


def _refuse_secrets(names: Iterable[str]) -> None:
    if secrets := [git_guard.shown(name) for name in names if _secret(name)]:
        raise GitError(f"鍵・秘密らしいファイルがあるため送りません（.gitignore へ足すか、作業場所の外へ移してください）: {_named(secrets)}")


def check_contents(workdir: Path | str, commit: str, *, local_only: bool) -> None:
    """送る中身に、鍵・秘密らしい名前のファイルと、守る資料が無いか。あれば名前を出して GitError（判定は、チームへ資料を渡すときと同じ）。"""
    path = Path(workdir).resolve()
    now = {name: oid for _mode, oid, _size, name in _tree(path, commit)}
    _refuse_secrets(now)
    past = {line.partition(" ")[2] for line in _line(path, "rev-list", "--objects", commit).split("\n")}
    if secrets := sorted(name for name in past if name and _secret(name)):
        raise GitError(f"過去のコミットに、鍵・秘密らしいファイルがあるため送りません: {_named([git_guard.shown(name) for name in secrets])}")
    team_attachments.require_closed_team([team_attachments.Item(Path(name), 0, 1, True) for name in _protected(path, now)], local_only)


def _secret(name: str) -> bool:
    *folders, last = name.split("/")
    return bool(team_attachments._SECRET_NAME.search(last) and not _TEMPLATE.search(last)  # noqa: SLF001
                or team_attachments._SKIP_DIRS.intersection(folders))  # noqa: SLF001


def _protected(path: Path, names: Iterable[str]) -> list[str]:
    """知識の原本と同じ中身で、守る側の物。"""
    from app.knowledge import store

    digests: dict[str, str] = {}
    for name in names:
        place = path / name
        if name.lower().endswith(_DOCUMENTS) and place.is_file() and not place.is_symlink():
            try:
                digests[name] = sha256(place)
            except OSError as exc:
                raise GitError(f"{git_guard.shown(name)} を読めません: {exc.strerror}") from exc
    known = store.known_blobs(set(digests.values()))
    return [git_guard.shown(name) for name, digest in digests.items() if digest in known and team_attachments._knowledge_blob_protected(Path(digest))]  # noqa: SLF001


def pack(repo: Path | str, ref: str, dest: Path, *, have: str = "", bare: bool = False) -> int:
    """ref までの束を dest へ書き、大きさを返す。have（相手が持っているコミット）があれば、そこからの足りない分だけ。"""
    _git(Path(repo), "bundle", "create", "--quiet", "--version=2", str(dest), ref, *([f"^{have}"] if have else []), bare=bare)
    return _measured(dest)


def pack_change(repo: Path | str, ref: str, dest: Path, *, have: str) -> int:
    """履歴を持たないコミットどうし（snapshot の history=False）で、have から変わったファイルだけの束を書く。

    `git bundle` は、つながっていないコミットの中身を差し引かない。同じ形の束を、差し引く方法（pack-objects の --shallow）で組み立てる。"""
    path = Path(repo)
    head = head_of(path, ref)
    with dest.open("wb") as out:
        out.write(SIGNATURE + f"-{have} \n{head} {ref}\n\n".encode())
        out.flush()
        _git(path, "pack-objects", "--quiet", "--revs", "--thin", "--shallow", "--delta-base-offset", "--stdout", given=f"{head}\n^{have}\n".encode(), out=out)
    return _measured(dest)


def _measured(dest: Path) -> int:
    size = dest.stat().st_size
    if size > BUNDLE_MAX:
        dest.unlink()
        raise GitError(f"作業場所の履歴が大きすぎて送れません（{size // 1024 ** 2} MB。上限 {BUNDLE_MAX // 1024 ** 2} MB）")
    return size


def has_commit(repo: Path | str, commit: str, *, bare: bool = False) -> bool:
    return _git(Path(repo), "cat-file", "-e", f"{commit}^{{commit}}", bare=bare, ok=(0, 1, 128))[0] == 0


def head_of(repo: Path | str, ref: str, *, bare: bool = False) -> str:
    """ref の指すコミット。無ければ空。"""
    return _line(Path(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", bare=bare, ok=(0, 1))


# ---------------------------------------------------------------- 受ける

def _header(bundle: Path) -> tuple[list[str], list[tuple[str, str]], int]:
    """束の頭: (前提のコミット, [(コミット, ref)], 中身の始まる位置)。"""
    with bundle.open("rb") as stream:
        raw = stream.read(HEADER_MAX)
    end = raw.find(b"\n\n")
    if not raw.startswith(SIGNATURE) or end < 0:
        raise GitError("git の束の形が違います")
    needs, refs = [], []
    for line in raw[len(SIGNATURE):end].decode("utf-8", "replace").split("\n"):
        oid, _, rest = line.removeprefix("-").partition(" ")
        if not _OID.fullmatch(oid):
            raise GitError("git の束の形が違います")
        if line.startswith("-"):
            needs.append(oid)
        else:
            refs.append((oid, rest))
    return needs, refs, end + 2


def _tree(repo: Path, commit: str, **options) -> list[tuple[str, str, int, str]]:
    """(種類, 中身の id, 大きさ, 名前)。"""
    rows = []
    for line in _rows(_git(repo, "ls-tree", "-r", "-l", "-z", "--full-tree", commit, **options)[1]):
        about, _, name = line.partition("\t")
        mode, _kind, oid, size = about.split()
        rows.append((mode, oid, int(size) if size.isdigit() else 0, name))
    return rows


def _unpack(repo: Path, bundle: Path, offset: int, *, bare: bool = False, strict: bool = False) -> None:
    with bundle.open("rb") as stream:
        os.lseek(stream.fileno(), offset, os.SEEK_SET)
        _git(repo, "index-pack", "--stdin", "--fix-thin", *(["--strict"] if strict else []), bare=bare, stream=stream)


def accept(repo: Path | str, bundle: Path, *, ref: str, head: str, bare: bool = False) -> None:
    """束を確かめ、中身だけを repo へ入れる（ref は動かさない。動かすのは、呼ぶ側が決めた名前へだけ）。

    確かめが終わるまで、本物のリポジトリには何も書かない。"""
    repo = Path(repo)
    if not valid_commit(head):
        raise GitError("コミットの形が違います")
    if bundle.stat().st_size > BUNDLE_MAX:
        raise GitError(f"束が大きすぎます（上限 {BUNDLE_MAX // 1024 ** 2} MB）")
    needs, refs, offset = _header(bundle)
    if refs != [(head, ref)]:
        raise GitError("束に、決めた物と違うブランチが入っています")
    if any(not has_commit(repo, oid, bare=bare) for oid in needs):
        raise MissingBase("束の前提のコミットがありません")
    objects = Path(_line(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects", bare=bare))
    with _scratch() as folder:
        trial = folder / "trial.git"
        _git(folder, "init", "--quiet", "--bare", str(trial))
        (trial / "objects/info/alternates").write_bytes(os.fsencode(objects) + b"\n")
        _git(trial, "bundle", "verify", "--quiet", str(bundle), bare=True)
        _unpack(trial, bundle, offset, bare=True, strict=True)          # fsck つき。壊れた物・足りない物があれば失敗する
        _git(trial, "rev-list", "--objects", "--quiet", head, *(f"^{oid}" for oid in needs), bare=True)
        rows = _tree(trial, head, bare=True)
        if len(rows) > FILES_MAX or sum(size for _mode, _oid, size, _name in rows) > TREE_MAX:
            raise GitError("束の中身が多すぎます")
        if bad := _refused_names(trial, ((mode, oid, name) for mode, oid, _size, name in rows), bare=True):
            raise GitError(f"受け取れない物が入っています: {_named(list(bad.values()))}")
    _unpack(repo, bundle, offset, bare=bare)


def receive(workdir: Path | str, team_id: str, bundle: Path, *, ref: str, head: str, base: str, known: str) -> None:
    """チームのブランチの束を、手元の `nexarch/<チーム>` へ入れる。known は、前に受け取った先頭（初めてなら空）。

    手元でこのブランチに足されたコミットや、開いている作業フォルダを壊さない。"""
    path, branch = Path(workdir).resolve(), team_git.branch_name(team_id)
    here = head_of(path, f"refs/heads/{branch}")
    if here == head:
        return
    if here and here != known:
        raise GitError(f"手元のブランチ {branch} が、受け取った物から変わっています。名前を変えるか消すと、続きを受け取ります")
    if branch in team_git._worktrees(path):  # noqa: SLF001
        raise GitError(f"ブランチ {branch} を開いている間は、続きを受け取れません")
    accept(path, bundle, ref=ref, head=head)
    if _git(path, "merge-base", "--is-ancestor", base, head, ok=(0, 1))[0]:
        raise GitError("受け取ったブランチが、任せたときの姿から始まっていません")
    _git(path, "update-ref", f"refs/heads/{branch}", head, here or "0" * len(head))


def forget(workdir: Path | str, team_id: str) -> None:
    """任せたときの姿の印を外す（中身は git が後で片付ける）。片付けなので、外せなくても例外は出さない。"""
    path = Path(workdir)
    try:
        if path.is_dir() and git_guard.find(path) is not None and head_of(path, base_ref(team_id)):
            _git(path, "update-ref", "-d", base_ref(team_id))
    except (GitError, git_guard.UnsafeRepository) as exc:
        logger.warning("任せたときの姿の印を外せませんでした team=%s: %s", team_id, exc)


# ---------------------------------------------------------------- 貸す側の置き場

def keep(store: Path, bundle: Path | None, *, ref: str, base: str) -> None:
    """プロジェクトの控え（bare のリポジトリ）へ、任された姿を足す。bundle が無ければ、前に受けた物に base があること。"""
    if not (store / "HEAD").is_file():
        store.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        _git(store.parent, "init", "--quiet", "--bare", str(store))
    if bundle is not None:
        accept(store, bundle, ref=ref, head=base, bare=True)
    elif not has_commit(store, base, bare=True):
        raise MissingBase("前に受け取ったコミットがありません")
    _git(store, "update-ref", ref, base, bare=True)


def checkout(store: Path, dest: Path, *, ref: str, branch: str) -> None:
    """控えの ref を、新しいフォルダの branch として取り出す（ほかのチームのブランチは持ち込まない）。"""
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True, mode=0o700)
    if _git(dest, "check-ref-format", f"refs/heads/{branch}", ok=(0, 1))[0] or branch.startswith("-"):
        raise GitError("ブランチの名前が正しくありません")
    _git(dest, "init", "--quiet", "-b", branch)
    _git(dest, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--update-head-ok", str(store), f"{ref}:refs/heads/{branch}")
    _git(dest, "reset", "--hard", "--quiet")
