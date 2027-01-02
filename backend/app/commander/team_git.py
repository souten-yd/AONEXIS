"""Nexarch の AI チームの git の作業場所（T3c・コード・LLM なし）。

- チームの作業場所が git ならチームのブランチ `nexarch/<team>`、implement の仕事ごとに worktree＋ブランチ `nexarch/<team>-<n>` を作る
  （git は `nexarch/<team>` と `nexarch/<team>/<n>` を同時に持てない（ref のディレクトリが衝突する）ので `-` でつなぐ）。
  worktree は作業場所の中の `.nexarch-wt/` に置く（`.git` の外・`.git/info/exclude` へ足すので未管理に見えない・
  作業フォルダの許可の中に収まる）。`.worktreeinclude`（1 行 1 パターンの glob）があれば、未管理のファイルを worktree へ写す。
- git でなければ、チームの設定 `git_init`（既定 true）なら最初に `git init` してから同じ形にする。false なら使わない（enabled=False。
  担当ファイルの重なりで待つ従来の形）。作業場所が git の入れ子の中（toplevel でない）のときも使わない。
- 統合（merge）はチームのブランチの worktree で `git merge --no-ff`。競合したら競合のファイルを返して abort する（元のブランチは触らない）。
- 「取り込む」（land）は元から git だった作業場所だけ: 元のブランチへチームのブランチを merge する（作業場所が汚れていれば断る）。
  Nexarch が `git init` した作業場所は、終わりに元のブランチへ fast-forward で反映する（元の状態が無いので）。
- 消す・作り直すのは、git の状態を確かに読めて、失う物が無いと分かったときだけ。読めなければ Unreadable（「変更なし」「競合」と言い換えない）。
- shell=True は使わない。環境は最小限・コミットの名前は Nexarch・フックは動かさない（core.hooksPath=/dev/null）・端末の入力を待たない。
"""
from __future__ import annotations

import filecmp
import fnmatch
import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from app.security import git_guard

logger = logging.getLogger(__name__)

WT_DIR = ".nexarch-wt"
TIMEOUT = 120
DIFF_MAX = 30000
COPY_MAX_BYTES = 5 * 1024 * 1024
COPY_MAX_FILES = 200
_IDENT = {"GIT_AUTHOR_NAME": "Nexarch", "GIT_AUTHOR_EMAIL": "nexarch@localhost",
          "GIT_COMMITTER_NAME": "Nexarch", "GIT_COMMITTER_EMAIL": "nexarch@localhost"}
_BRANCH_OK = re.compile(r"^[A-Za-z0-9._/-]{1,120}$")


class GitError(Exception):
    def __init__(self, message: str = "") -> None:
        super().__init__(git_guard.shown(message))          # 画面と保存へ渡る文


class Unreadable(GitError):
    """git の状態を読めなかった（動かすのを断った・時間切れ・git の故障）。「空だった」「変更が無かった」とは違う。"""


@dataclass
class Cleared:
    """片付けの結果。kept は、消さずに残した物とその理由（利用者へ出す）。"""
    removed: int = 0
    kept: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)          # 消した物の知らせ（.gitignore に当たる成果など）


def _env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", **_IDENT}
    for key in ("HOME", "TMPDIR"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def _start(cwd: Path | str, *args: str, timeout: float = TIMEOUT, looking: bool = False) -> tuple[int, str, str]:
    """git を 1 回（shell なし）。(終了コード, 標準出力, 標準エラー)。git を動かせなかったときは Unreadable。

    作業フォルダの .git は担い手が書けるので、設定から別のプログラムを起こす物があれば動かさない。
    looking は様子を読むだけの呼び出し: 索引（.git/index）を書き直さない（status と diff は、頼まなくても書く）。"""
    env = {**_env(), **({"GIT_OPTIONAL_LOCKS": "0"} if looking else {})}
    try:
        argv = git_guard.command(cwd, *args, before=("-c", "commit.gpgsign=false", "-c", "core.quotepath=off"))
        done = subprocess.run(  # noqa: S603 - shell=False・引数は固定の語と検証済みのブランチ名・パスだけ
            argv, cwd=str(cwd), capture_output=True, timeout=timeout, env=git_guard.environment(env), check=False, stdin=subprocess.DEVNULL)
    except git_guard.UnsafeRepository as exc:
        raise Unreadable(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise Unreadable(f"git {args[0]} が時間切れです") from exc
    except OSError as exc:
        raise Unreadable(f"git を実行できません: {exc.strerror or 'OSError'}") from exc
    return done.returncode, git_guard.as_text(done.stdout), git_guard.as_text(done.stderr)


def run(cwd: Path | str, *args: str, timeout: int = TIMEOUT) -> tuple[int, str]:
    """git を 1 回。(終了コード, 標準出力＋標準エラー)。動かせなければ Unreadable。"""
    code, out, err = _start(cwd, *args, timeout=timeout)
    return code, out + err


def read(cwd: Path | str, *args: str, timeout: float = TIMEOUT) -> str:
    """様子を読む git の標準出力。失敗したら Unreadable（空の結果にしない）。"""
    code, out, err = _start(cwd, *args, timeout=timeout, looking=True)
    if code != 0:
        raise Unreadable(f"git の状態を読めませんでした（git {args[0]}）: {(out + err).strip()[:300] or f'終了コード {code}'}")
    return out


def changes_summary(cwd: Path | str) -> str:
    """作業フォルダの `git status --short` と `git diff --stat`（15 秒）。git が無い・リポジトリでなければ空。読めなければその理由。"""
    if shutil.which("git") is None or not Path(cwd).is_dir() or not _inside_repo(Path(cwd)):
        return ""
    try:
        return git_guard.shown("\n\n".join(f"git {' '.join(args)}:\n{read(cwd, *args, timeout=15).strip() or '（変更なし）'}"
                           for args in (("status", "--short"), ("diff", "--stat")))[:3000])
    except Unreadable as exc:
        return f"（git の状態を読めませんでした: {exc}）"[:3000]


def _ok(cwd: Path | str, *args: str) -> str:
    code, out = run(cwd, *args)
    if code != 0:
        raise GitError(f"git {args[0]} に失敗しました: {out.strip()[:300]}")
    return out


def branch_name(team_id: str, n: int | None = None) -> str:
    name = f"nexarch/{team_id}" + (f"-{n}" if n is not None else "")
    if not _BRANCH_OK.fullmatch(name):
        raise GitError("ブランチ名が正しくありません")
    return name


def wt_root(workdir: Path | str) -> Path:
    return Path(workdir) / WT_DIR


def team_root(workdir: Path | str, team_id: str) -> Path:
    """チームごとの worktree の置き場（`.nexarch-wt/<team_id>/`）。

    2026-12-05 の実使用: 道が `.nexarch-wt/team`・`.nexarch-wt/<n>` でチームに依らず、終わった 1 つ目のチームの残りを
    2 つ目のチームが踏んで（別のブランチを指したまま）担い手への委任が invalid reference で失敗した。チーム id で分ける。"""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", team_id):
        raise GitError("チーム id が正しくありません")
    return wt_root(workdir) / team_id


def _listed(path: Path) -> list[tuple[Path, str]]:
    """git が知っている作業フォルダの全部: (パス, ブランチ。分離 HEAD なら空)。"""
    found: list[tuple[Path, str]] = []
    for line in read(path, "worktree", "list", "--porcelain", "-z").split("\0"):
        if line.startswith("worktree "):
            found.append((Path(line[len("worktree "):]), ""))
        elif line.startswith("branch refs/heads/") and found:
            found[-1] = (found[-1][0], line[len("branch refs/heads/"):])
    return found


def _worktrees(path: Path) -> dict[str, str]:
    """{ブランチ名: worktree の絶対パス}（分離 HEAD は含めない）。"""
    return {branch: str(wt) for wt, branch in _listed(path) if branch}


def _head(cwd: Path | str) -> tuple[str, str]:
    """(今のコミット。まだ無ければ空, 今のブランチ。分離 HEAD なら空)。"""
    found = dict(line[2:].partition(" ")[::2] for line in read(cwd, "status", "--porcelain=v2", "--branch", "--untracked-files=no").split("\n")
                 if line.startswith("# branch."))
    oid, branch = found.get("branch.oid", ""), found.get("branch.head", "")
    if not oid or not branch:
        raise Unreadable("git の今のブランチを読めませんでした")
    return "" if oid == "(initial)" else oid, "" if branch == "(detached)" else branch


def _refs(path: Path | str, *args: str) -> list[str]:
    return read(path, "for-each-ref", "--format=%(refname)", *args).split("\n")[:-1]


_HALFWAY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply", "BISECT_LOG")


def _work_left(path: Path, wt: Path) -> str:
    """この作業フォルダを消すと失われる物の説明。無ければ空。確かめられなければ Unreadable。"""
    try:
        ours, theirs = git_guard.find(path), git_guard.find(wt)
        if ours is None:
            raise Unreadable("作業場所のリポジトリを読めませんでした")
        if theirs is None or theirs.top != wt.resolve() or theirs.common_dir != ours.common_dir:
            return "git の作業フォルダとして読めません（中身を確かめてから手で片付けてください）"
        left = _left_in(theirs, (theirs.top, theirs.git_dir))
        if left:
            return left
        # 取り出した物を片付けた後の、サブモジュールの控え（作業フォルダと一緒に消える）
        for folder in git_guard.stored_modules(theirs.git_dir):
            if not (folder / "config").is_file():
                return f"サブモジュール {folder.name} の控えが壊れています（設定のファイルがありません）"
            git_guard.check(folder, f"--git-dir={folder}")
            if _unsent(folder):
                return f"サブモジュール {folder.name} に、送っていないコミットか退避した変更があります"
        return ""
    except git_guard.UnsafeRepository as exc:
        raise Unreadable(str(exc)) from exc


def _left_in(repo: git_guard.Repository, going: tuple[Path, ...]) -> str:
    """1 つの作業フォルダと、その中に取り出してあるサブモジュールに残る物。going は、一緒に消える場所。"""
    wt = repo.top
    assert wt is not None
    changed = []
    for line in read(wt, "status", "--porcelain=v2", "-z", "--no-renames", "--untracked-files=all", "--ignore-submodules=none").split("\0")[:-1]:
        name = line[2:]
        if not (line.startswith("? ") and name in SHARED_LINKS and (wt / name).is_symlink()):
            changed.append(line)
    if changed:
        return f"未コミットの変更が {len(changed)} 件あります"
    if any((repo.git_dir / name).exists() for name in _HALFWAY):
        return "途中のマージなどがあります"
    # 変更を git に見せない印の付いたファイル（assume-unchanged・skip-worktree）は、変わっていても status に出ない
    if any(line[:1].islower() or line.startswith("S ") and os.path.lexists(wt / line[2:]) for line in read(wt, "ls-files", "-v", "-z").split("\0")):
        return "変更を git に見せない印の付いたファイルがあります"
    if any(repo.common_dir == place or place in repo.common_dir.parents for place in going):        # コミットの置き場ごと消える（サブモジュール）
        if (repo.git_dir / "worktrees").is_dir() and any((repo.git_dir / "worktrees").iterdir()):
            return "別の作業フォルダがつながっています"
        if _unsent(repo.git_dir):
            return "送っていないコミットか退避した変更があります"
    else:
        oid, branch = _head(wt)
        if oid and not branch and not _refs(wt, "--contains", oid, "refs/heads", "refs/remotes", "refs/tags"):
            return "どのブランチにも入っていないコミットがあります"
    for rel in git_guard.gitlinks(repo):
        place = wt / rel
        if os.path.lexists(place / ".git"):
            inner = git_guard.find(place)
            if inner is None or inner.top != place.resolve():
                return f"サブモジュール {rel} を読めません"
            left = _left_in(inner, going)
            if left:
                return f"サブモジュール {rel} に、{left}"
        elif place.is_dir() and any(place.iterdir()):
            return f"取り出していないサブモジュールの場所 {rel} に、ファイルがあります"
    return ""


def _unsent(git_dir: Path) -> bool:
    """取得元に無いコミット（どのブランチ・退避・分離 HEAD の物でも）があるか。設定は、呼ぶ前に git_guard が確かめている。"""
    code, out = git_guard.ask("/", f"--git-dir={git_dir}", "rev-list", "--max-count=1", "--all", "--not", "--remotes")
    if code != 0:
        raise Unreadable("サブモジュールのコミットを確かめられませんでした")
    return bool(out.strip())


def _is_product(rel: str) -> bool:
    """生成物・依存・AONEXIS が置いた物か（消えても成果は失われない）。"""
    parts = rel.rstrip("/").split("/")
    return any(fnmatch.fnmatch(part, pattern.strip("/")) for pattern in (WT_DIR, ".nexarch", "node_modules", ".venv", "venv", *GENERATED) for part in parts)


def _ignored_results(path: Path, wt: Path) -> list[str]:
    """作業フォルダの中の、.gitignore に当たるファイル（「変更」に出ない）。生成物・依存と、作業場所に同じ物がある写しは除く。"""
    found: list[str] = []
    for item in read(wt, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory", "-z").split("\0"):
        if not item or _is_product(item):
            continue
        if not item.endswith("/"):
            files = [item]
        else:
            files = [os.path.relpath(os.path.join(folder, name), wt) for folder, _names, held in os.walk(wt / item) for name in held]
        for rel in files:
            try:
                same = (path / rel).is_file() and filecmp.cmp(path / rel, wt / rel, shallow=False)
            except OSError:
                same = False
            if not same and not _is_product(rel):
                found.append(rel)
    return found


def _drop_worktree(path: Path, wt: Path, notes: list[str] | None = None) -> str:
    """失う物が無いと確かめてから、作業フォルダを消す。消さなかったら、その理由。notes には、.gitignore に当たって一緒に消えた成果を書く。"""
    left = _work_left(path, wt)
    if left:
        return left
    ignored = _ignored_results(path, wt)
    code, out = run(path, "worktree", "remove", "--force", str(wt))
    if code != 0 or os.path.lexists(wt):
        return f"git が消せませんでした: {out.strip()[:200]}"
    if ignored:
        note = git_guard.shown(f"{wt} を片付けました。.gitignore に当たるため取り込まれなかったファイル {len(ignored)} 件も消えています（例: {'、'.join(sorted(ignored)[:3])}）")
        logger.info("%s", note)
        if notes is not None:
            notes.append(note)
    return ""


def _ensure_worktree(path: Path, wt: Path, branch: str, base: str) -> Path:
    """wt にブランチ branch の worktree を用意する（冪等）。

    - すでに別の場所（以前の道 `.nexarch-wt/team` など）でそのブランチを出していて実在するなら、それを使う（動いている仕事を壊さない）。
    - wt が別のブランチを指していたら、失う物が無いときだけ、その wt を消して作り直す（他の worktree は触らない）。あれば GitError。
    - ブランチが無ければ base から作る。"""
    held = _worktrees(path).get(branch)
    if held and Path(held).is_dir():
        return Path(held)
    if wt.is_dir() and not any(wt.iterdir()):
        wt.rmdir()
    if os.path.lexists(wt):
        left = _drop_worktree(path, wt)
        if left:
            raise GitError(f"作業フォルダを作り直せません。{wt} を残しました: {left}")
        logger.warning("worktree %s が別のブランチを指していたので作り直します", wt)
    run(path, "worktree", "prune")
    wt.parent.mkdir(parents=True, exist_ok=True)
    if _refs(path, f"refs/heads/{branch}"):
        _ok(path, "worktree", "add", str(wt), branch)
    else:
        _ok(path, "worktree", "add", "-b", branch, str(wt), base)
    return wt


def _inside_repo(path: Path) -> bool:
    return any(os.path.lexists(place / ".git") for place in (path, *path.parents))


def _toplevel(path: Path) -> Path | None:
    """作業場所のリポジトリの一番上。リポジトリでなければ None。.git はあるのに読めなければ Unreadable（作り直さない）。"""
    code, out, err = _start(path, "rev-parse", "--show-toplevel")
    if code != 0:
        if _inside_repo(path):
            raise Unreadable(f"作業場所の git を読めませんでした: {(out + err).strip()[:300]}")
        return None
    return Path(out.removesuffix("\n")).resolve()


# 試験・道具が作る生成物。未管理のものだけに効く（リポジトリに入っている物には影響しない）。
# 2026-11-29 の本番の評価: 担い手が試験を流すと .pyc ができ、統合で「生成物が混ざった」と何度も差し戻されて
# チームが同じ所を回った。git の除外へ入れて、差分・統合に出さない。
# 担い手の作業フォルダへリンクで渡す依存（team_inputs.share_worktree）。「node_modules/」の形の除外はリンクに当たらず、
# コミットされると、取り込みのとき git が利用者の本物のフォルダを消してリンクに替える。末尾の / を付けずに除く。
SHARED_LINKS = ("frontend/node_modules", ".venv")
GENERATED = ("__pycache__/", "*.py[cod]", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/", ".coverage", "htmlcov/")


def _exclude(path: Path) -> None:
    code, out, _err = _start(path, "rev-parse", "--git-path", "info/exclude")
    if code != 0:
        return
    target = path / out.removesuffix("\n")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        existing = target.read_bytes() if target.exists() else b""
        lines = {line.rstrip(b"\r") for line in existing.split(b"\n")}
        add = [line for line in (WT_DIR + "/", ".nexarch/", *(f"/{link}" for link in SHARED_LINKS), *GENERATED) if line.encode() not in lines]
        if add:
            target.write_bytes(existing + (b"" if existing.endswith(b"\n") or not existing else b"\n") + "".join(line + "\n" for line in add).encode())
    except OSError:
        logger.warning("worktree の除外を書けませんでした")


def base_repo(path: Path, *, git_init: bool = True) -> dict:
    """作業場所を、ブランチのある git にする（git でなければ init する）。できなければ reason（base_branch は空）。"""
    info = {"enabled": False, "origin_was_git": False, "base_branch": "", "team_branch": "", "team_wt": "", "reason": ""}
    top = _toplevel(path)
    if top is not None and top != path:
        info["reason"] = "作業場所が別の git リポジトリの中にあります（入れ子には作りません）"
        return info
    if top is None:
        if not git_init:
            info["reason"] = "git ではなく、git_init が false です"
            return info
        _ok(path, "init", "-q", "-b", "main")
        info["origin_was_git"] = False
    else:
        info["origin_was_git"] = True
    if not _head(path)[0]:  # コミットが 1 つも無い
        if not info["origin_was_git"]:
            _ok(path, "add", "-A")
        _ok(path, "commit", "-q", "--allow-empty", "-m", "Nexarch: 初期状態")
    info["base_branch"] = _head(path)[1]
    if not info["base_branch"]:
        info["reason"] = "HEAD が分離しています（ブランチへ戻してください）"
    return info


def ensure_repo(workdir: str, team_id: str, *, git_init: bool = True) -> dict:
    """チームの git の状態（作る）。冪等。返す dict: enabled・origin_was_git・base_branch・team_branch・team_wt・reason。"""
    path = Path(workdir).resolve()
    info = base_repo(path, git_init=git_init)
    if not info["base_branch"]:
        return info
    _exclude(path)
    team_branch = branch_name(team_id)
    info["team_branch"] = team_branch
    team_wt = _ensure_worktree(path, team_root(path, team_id) / "team", team_branch, "HEAD")
    info["team_wt"] = str(team_wt)
    info["enabled"] = True
    return info


def _copy_includes(src: Path, dest: Path) -> int:
    """`.worktreeinclude` の glob に合う、git が管理していないファイルを worktree へ写す（上限つき・外へ出るパスは使わない）。"""
    listing = src / ".worktreeinclude"
    try:
        patterns = [ln.strip() for ln in listing.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    except OSError:
        return 0
    copied = 0
    code, out = run(src, "ls-files", "--others", "-i", "--exclude-standard", "-z")
    untracked = [p for p in out.split("\0") if p] if code == 0 else []
    code, out = run(src, "ls-files", "--others", "--exclude-standard", "-z")
    untracked += [p for p in out.split("\0") if p] if code == 0 else []
    for rel in dict.fromkeys(untracked):
        if rel.startswith(WT_DIR + "/") or rel.startswith("/") or ".." in Path(rel).parts:
            continue
        if not any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(Path(rel).name, pat) for pat in patterns):
            continue
        source = src / rel
        try:
            if source.is_symlink() or not source.is_file() or source.stat().st_size > COPY_MAX_BYTES:
                continue
            target = dest / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        except OSError:
            continue
        copied += 1
        if copied >= COPY_MAX_FILES:
            break
    return copied


def create_item_worktree(workdir: str, info: dict, team_id: str, n: int) -> tuple[str, str]:
    """implement の仕事 n の worktree とブランチ（チームのブランチの今の先頭から）。(パス, ブランチ)。あれば使い回す。

    worktree へ .nexarch（依頼全文・資料）と node_modules・.venv のリンクを渡す（brief E・2026-11-28。
    今まではチームリーダーが手で写していた）。"""
    from app.commander import team_inputs

    path = Path(workdir).resolve()
    branch = branch_name(team_id, n)
    fresh = _worktrees(path).get(branch) is None
    wt = _ensure_worktree(path, team_root(path, team_id) / str(n), branch, info["team_branch"])
    if fresh:
        _copy_includes(path, wt)
    try:
        team_inputs.share_worktree(str(path), str(wt))
    except OSError as exc:
        logger.warning("worktree へ .nexarch を渡せませんでした: %s", exc)
    return str(wt), branch


def commit_all(wt: Path | str, message: str) -> bool:
    """worktree の変更をコミットする。コミットした（変更があった）か。読めない・コミットできないときは GitError（False にしない）。"""
    if not Path(wt).is_dir():       # 片付けた後の作業フォルダ。コミットする物はもう無い
        return False
    if not read(wt, "status", "--porcelain", "--untracked-files=all").strip():
        return False
    _ok(wt, "add", "-A")
    if run(wt, "diff", "--cached", "--quiet")[0] == 0:      # 除外している物だけだった
        return False
    _ok(wt, "commit", "-q", "-m", message[:200])
    return True


def _conflicts(cwd: Path | str) -> list[str]:
    return [git_guard.shown(name) for name in read(cwd, "diff", "--name-only", "-z", "--diff-filter=U").split("\0")[:-1]][:50]


def merge_into_team(info: dict, branch: str, message: str) -> dict:
    """item のブランチをチームのブランチへ merge。{"merged": bool, "conflicts": [ファイル]}。競合なら abort する。競合でない失敗は GitError。"""
    team_wt = info["team_wt"]
    conflicts: list[str] = []
    try:
        code, out = run(team_wt, "merge", "--no-ff", "-m", message[:200], branch)
        if code == 0:
            return {"merged": True, "conflicts": []}
        conflicts = _conflicts(team_wt)
    finally:
        _abort(team_wt)
    if not conflicts:
        raise GitError(f"merge に失敗しました: {out.strip()[:300]}")
    return {"merged": False, "conflicts": conflicts}


def _abort(cwd: Path | str) -> None:
    """途中で止まったマージを戻す（途中でなければ何も起きない）。元の失敗の理由を隠さない。"""
    try:
        run(cwd, "merge", "--abort")
    except Unreadable as exc:
        logger.warning("途中のマージを戻せませんでした: %s", exc)


def start_conflict_merge(wt: Path | str, team_branch: str) -> list[str]:
    """implement の worktree へチームのブランチを取り込む（競合は印を残したまま。担い手が直す）。競合のファイルを返す。競合でない失敗は GitError。"""
    code, out = run(wt, "merge", "--no-ff", "-m", "Nexarch: チームのブランチを取り込み", team_branch)
    if code == 0:
        return []
    files = _conflicts(wt)
    if not files:
        raise GitError(f"チームのブランチを取り込めませんでした: {out.strip()[:300]}")
    return files


def diff(info: dict, branch: str, limit: int = DIFF_MAX) -> dict:
    """チームのブランチからの差分（stat と本体。大きさの上限つき）。"""
    team_wt = info["team_wt"]
    spec = f"{info['team_branch']}...{branch}"
    stat, body = read(team_wt, "diff", "--stat", spec), read(team_wt, "diff", spec)
    return {"stat": stat.strip()[-2000:], "diff": body[:limit], "truncated": len(body) > limit}


def changed_lines(cwd: Path | str, spec: str) -> list[tuple[str, int | None, int | None]]:
    """変更ファイルごとの (名前, 足した行, 消した行)。文字でないファイルの行数は None。画面に出す形。"""
    rows = []
    for line in read(cwd, "diff", "--numstat", spec).split("\n"):          # 改行などのある名前は、git が引用符で囲む
        added, _, rest = line.partition("\t")
        removed, _, name = rest.partition("\t")
        if name:
            rows.append((git_guard.shown(name), int(added) if added.isdigit() else None, int(removed) if removed.isdigit() else None))
    return rows


def _count(cwd: Path | str, spec: str) -> tuple[list[str], int, int]:
    rows = changed_lines(cwd, spec)
    return [name for name, _added, _removed in rows], sum(added or 0 for _name, added, _removed in rows), sum(removed or 0 for _name, _added, removed in rows)


def numstat(info: dict, branch: str) -> dict:
    """変更ファイルと行数（追加・削除）。"""
    files, added, removed = _count(info["team_wt"], f"{info['team_branch']}...{branch}")
    return {"files": files[:100], "added": added, "removed": removed}


def since(info: dict) -> str:
    """チームの変更を数える元。ほかの機械へ任せたチームは、任せた時の姿（利用者の未コミットの変更を、チームの変更と数えない）。"""
    return str(info.get("base_commit") or info.get("base_branch") or "")


def team_numstat(info: dict, cwd: str = "") -> dict:
    """チームのブランチ全体（元のブランチからの）の変更ファイルと行数。"""
    files, added, removed = _count(cwd or info["team_wt"], f"{since(info)}...{info['team_branch']}")
    return {"files": files[:200], "count": len(files), "added": added, "removed": removed}


def land(workdir: str, info: dict) -> dict:
    """チームのブランチを元のブランチへ取り込む（元から git の作業場所だけ）。{"ok": bool, "message": str}。"""
    if not info.get("enabled"):
        return {"ok": False, "message": "git の作業場所ではありません"}
    try:
        return _land(Path(workdir).resolve(), info)
    except GitError as exc:
        return {"ok": False, "message": f"取り込めませんでした: {exc}"}


def _land(path: Path, info: dict) -> dict:
    if _head(path)[1] != info["base_branch"]:
        return {"ok": False, "message": f"作業場所が元のブランチ（{info['base_branch']}）にありません"}
    if read(path, "status", "--porcelain").strip():
        return {"ok": False, "message": "作業場所に未コミットの変更があります（コミットか退避をしてから取り込んでください）"}
    message = f"Nexarch: {info['team_branch']} を取り込み"
    if info.get("base_commit"):
        # 任せた時の姿からの変更だけを入れる。未コミットのまま任せた変更は、後で直しても捨てても、利用者の今の姿が正しい
        code, out = run(path, "merge-tree", "--write-tree", "--name-only", f"--merge-base={info['base_commit']}", "HEAD", info["team_branch"])
        tree, _, rest = out.partition("\n")
        if code == 1:
            names = rest.split("\n\n")[0].split("\n")
            return {"ok": False, "message": f"取り込めませんでした。次のファイルが競合しました: {', '.join(git_guard.shown(n) for n in names[:10] if n)}"}
        if code == 0:
            done = _ok(path, "commit-tree", tree, "-p", "HEAD", "-p", info["team_branch"], "-m", message).strip()
            _ok(path, "merge", "--ff-only", done)
            return {"ok": True, "message": "取り込みました"}
    code, out = run(path, "merge", "--no-ff", "-m", message, info["team_branch"])
    if code != 0:
        try:
            files = _conflicts(path)
        finally:
            _abort(path)
        why = f"次のファイルが競合しました: {', '.join(files[:10])}" if files else out.strip()[:300]
        return {"ok": False, "message": f"取り込めませんでした。{why}"}
    return {"ok": True, "message": "取り込みました"}


def fast_forward_base(workdir: str, info: dict) -> None:
    """Nexarch が git init した作業場所の終わり: 元のブランチをチームのブランチへ進める（fast-forward だけ）。進められなければ理由つきの GitError。"""
    _head(workdir)
    code, out = run(workdir, "merge", "--ff-only", info["team_branch"])
    if code != 0:
        raise GitError(f"元のブランチへ反映できませんでした: {out.strip()[:300]}")


def _team_branches(path: Path, team_id: str) -> list[str]:
    """このチームのブランチ（`nexarch/<id>` と `nexarch/<id>-<n>`。別のチームの id が前方一致しても拾わない）。"""
    own = re.compile(rf"nexarch/{re.escape(team_id)}(-\d+)?")
    return [name for ref in _refs(path, "refs/heads/nexarch") if own.fullmatch(name := ref.removeprefix("refs/heads/")) and _BRANCH_OK.fullmatch(name)]


def release(workdir: str, team_id: str) -> Cleared:
    """チームが終わったとき: このチームの worktree だけ片付ける（ブランチは結果として残す）。

    他のチームの worktree・以前の道（`.nexarch-wt/team`・`<n>`）のうちこのチームのブランチを出しているものも対象。例外は出さない。
    未コミットの変更などが残る物・状態を読めない物は消さず、理由を kept に入れる。"""
    done, path = Cleared(), Path(workdir)
    if path.is_dir():
        try:
            _release(path, team_id, done)
        except (GitError, git_guard.UnsafeRepository, OSError) as exc:
            done.kept.append(f"{wt_root(path)} の作業フォルダを片付けられませんでした: {exc}")
    return done


def _release(path: Path, team_id: str, done: Cleared) -> None:
    root, mine = team_root(path.resolve(), team_id), set(_team_branches(path, team_id))
    seen: set[Path] = set()
    for wt, branch in _listed(path):
        place = wt.resolve()
        if place == path.resolve() or not (branch in mine or root in place.parents) or not wt.is_dir():
            continue
        seen.add(place)
        try:
            left = _drop_worktree(path, place, done.notes)
        except (GitError, OSError) as exc:
            left = str(exc)
        if left:
            done.kept.append(f"{place} を残しました: {left}")
        else:
            done.removed += 1
    run(path, "worktree", "prune")
    if root.is_dir():
        for entry in root.iterdir():
            if entry.resolve() in seen:
                continue
            if entry.is_dir() and not entry.is_symlink() and not any(entry.iterdir()):
                entry.rmdir()
            else:
                done.kept.append(f"{entry} を残しました: git の作業フォルダではありません（中身を確かめてから手で片付けてください）")
        if not any(root.iterdir()):
            root.rmdir()
    everyone = wt_root(path)
    if everyone.is_dir() and not any(everyone.iterdir()):       # ほかのチームの物も無い
        everyone.rmdir()


def cleanup(workdir: str, team_id: str) -> Cleared:
    """チームを消すとき: このチームの worktree とブランチを片付ける（他のチームのものは触らない・例外は出さない）。

    ほかのどのブランチにも入っていないコミットを持つブランチは残し、理由を kept に入れる。"""
    done, path = release(workdir, team_id), Path(workdir)
    if not path.is_dir():
        return done
    try:
        for name in sorted(_team_branches(path, team_id), key=len, reverse=True):        # 仕事のブランチから。チームのブランチは最後
            ref = f"refs/heads/{name}"
            if not set(_refs(path, "--contains", ref, "refs/heads", "refs/remotes", "refs/tags")) - {ref}:
                done.kept.append(f"ブランチ {name} を残しました: まだ取り込んでいないコミットがあります")
                continue
            code, out = run(path, "branch", "-D", name)
            if code != 0:
                done.kept.append(f"ブランチ {name} を残しました: {out.strip()[:200]}")
    except (GitError, OSError) as exc:
        done.kept.append(f"ブランチを片付けられませんでした: {exc}")
    return done
