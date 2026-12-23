"""Workflow の git ノード: 使ってよい引数の表と、触ってよい場所の検査。

git は、引数 1 つで別のプログラムを起こし（``--upload-pack``・``--exec``）、作業フォルダの外のファイルを読み書きする（``commit -F``・
``diff --no-index``・clone の行き先）。危ない物を並べて断る形は、省略した綴り・短い引数の束・新しい版の引数で抜けるので、逆にする。

1. 引数は ``COMMANDS`` の表にある物だけ。表に無い引数・省略した綴りは断る。値の取り方も表に従って読み、``--名前=値`` の 1 通りに
   書き直して git へ渡す（こちらの読み方と git の読み方がずれると、値のふりをした引数が通るため）。
2. 値がファイルの引数・diff の比べる相手・取得と送信の相手・clone の行き先は、Files と同じ決まり（許可ルート・拒否の一覧）で確かめる。
3. リポジトリ自身（``.git`` の実体・借りている物・作業ツリーに入る秘密）も同じ決まりで見る。
4. リポジトリの設定・フックからは何も起こさせない（``security/git_guard.py``）。

引数を足すときは、git の文書で「別のプログラムを起こさない・どこにも書かない・ファイルを読まない」を確かめる。値がファイルなら ``@`` にする。
"""
from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote_to_bytes

from app.config import REPO_ROOT
from app.files import service as files
from app.security import git_guard


class Refused(ValueError):
    """この git の呼び出しは動かさない（理由つき）。"""


# ---------------------------------------------------------------- 使ってよい引数の表
# 書き方: 名前だけ＝値なし / 名前=＝値が要る / 名前?＝値は続けて書いたときだけ / 名前~＝値は省ける（次の引数も値になる）
#         名前@＝値がファイル / 名前!＝値は必ず次の引数（= を付けて書けない）。1 文字は短い引数。
_TALK = "q quiet v verbose progress"
_DIFF = (
    "p u patch no-patch s U= unified? function-context W raw numstat shortstat dirstat? X? cumulative dirstat-by-file? check summary name-only "
    "name-status stat? stat-width= stat-name-width= stat-graph-width= stat-count= compact-summary binary full-index z color? "
    "ws-error-highlight= abbrev? src-prefix= dst-prefix= line-prefix= no-prefix default-prefix inter-hunk-context= output-indicator-new= "
    "output-indicator-old= output-indicator-context= B? break-rewrites? M? find-renames? D irreversible-delete C? find-copies? "
    "find-copies-harder l= rename-empty minimal w ignore-all-space b ignore-space-change ignore-space-at-eol no-renames ignore-cr-at-eol "
    "ignore-blank-lines I= ignore-matching-lines= indent-heuristic patience histogram diff-algorithm= anchored= word-diff? word-diff-regex= "
    "color-words? color-moved? color-moved-ws= relative? a text R exit-code ignore-submodules? submodule? S= G= pickaxe-all pickaxe-regex "
    "rotate-to= skip-to= find-object= diff-filter= max-depth= m c cc combined-all-paths no-ext-diff no-textconv patch-with-stat patch-with-raw")
_LOG = (
    _DIFF + " " + _TALK + " n= max-count= skip= since= after= until= before= since-as-filter= author= committer= grep= all-match invert-grep "
    "i regexp-ignore-case E extended-regexp F fixed-strings P perl-regexp basic-regexp all branches? tags? remotes? glob= exclude= merges "
    "no-merges first-parent min-parents= max-parents= reverse graph oneline pretty? format= date= relative-date abbrev-commit parents children "
    "left-right cherry-mark cherry-pick cherry left-only right-only boundary simplify-by-decoration simplify-merges full-history dense sparse "
    "ancestry-path? no-walk? show-pulls remerge-diff topo-order date-order author-date-order decorate? decorate-refs= decorate-refs-exclude= clear-decorations source follow L= "
    "walk-reflogs g not mailmap use-mailmap show-signature show-notes? notes? diff-merges= expand-tabs? encoding= t r root no-commit-id")
_REMOTE_IO = "all a append depth= deepen= shallow-since= shallow-exclude= unshallow update-shallow f force k keep p prune t tags j= jobs= dry-run refmap= " \
             "4 ipv4 6 ipv6 set-upstream recurse-submodules? show-forced-updates filter= o= server-option="
_MERGE = "n stat summary compact-summary log? squash commit e edit cleanup= ff ff-only rerere-autoupdate verify-signatures s= strategy= X= " \
         "strategy-option= S? gpg-sign? autostash signoff verify allow-unrelated-histories"
_PATHSPEC = "pathspec-from-file@ pathspec-file-nul"
_REFS = "contains~ no-contains~ merged~ no-merged~ sort= format= column? color? i ignore-case omit-empty"

COMMANDS: dict[str, str] = {
    "status": "s short b branch show-stash ahead-behind porcelain? long v verbose u? untracked-files? ignored? ignore-submodules? z null column? "
              "renames find-renames?",
    "log": _LOG,
    "show": _LOG,
    "diff": _DIFF + " " + _TALK + " cached staged merge-base no-index 0 1 2 3 base ours theirs",
    "add": "n dry-run v verbose f force u update A all ignore-removal N intent-to-add refresh ignore-errors ignore-missing renormalize sparse "
           "chmod= " + _PATHSPEC,
    "commit": "a all m= message= F@ file@ C= reuse-message= fixup= squash= reset-author author= date= cleanup= s signoff n verify allow-empty "
              "allow-empty-message amend e edit S? gpg-sign? q quiet v verbose dry-run short branch porcelain? long z null i include o only "
              "post-rewrite u? untracked-files? trailer= status " + _PATHSPEC,
    "checkout": "b= B= d detach f force t? track? l orphan= 2 ours 3 theirs m merge conflict= guess ignore-skip-worktree-bits "
                "ignore-other-worktrees overlay overwrite-ignore recurse-submodules " + _TALK + " " + _PATHSPEC,
    "switch": "c= create= C= force-create= d detach f force discard-changes m merge conflict= t? track? orphan= guess ignore-other-worktrees "
              "overwrite-ignore recurse-submodules " + _TALK,
    "branch": "v verbose q quiet t? track? set-upstream-to= unset-upstream r remotes a all d D delete m M move c C copy l list show-current "
              "create-reflog f force abbrev? points-at= " + _REFS + " u=",
    "merge": _MERGE + " m= message= F@ file@ into-name= abort continue quit overwrite-ignore " + _TALK,
    "rebase": "onto= keep-base verify signoff committer-date-is-author-date reset-author-date ignore-date ignore-whitespace C= f force-rebase ff "
              "no-ff continue skip abort quit apply m merge rerere-autoupdate empty= keep-empty update-refs S? gpg-sign? autostash r? "
              "rebase-merges? fork-point s= strategy= X= strategy-option= root reapply-cherry-picks n stat " + _TALK,
    "reset": "q quiet refresh mixed soft hard merge keep recurse-submodules N intent-to-add " + _PATHSPEC,
    "stash": "",                # 下の STASH で、続く語ごとに決める
    "tag": "l list d delete v verify a annotate m= message= F@ file@ s sign cleanup= u= local-user= f force create-reflog n? points-at= trailer= "
           + _REFS,
    "remote": "v verbose",      # 下の REMOTE
    "rev-parse": "abbrev-ref? short? verify quiet q symbolic symbolic-full-name all branches? tags? remotes? glob= exclude= show-toplevel "
                 "show-prefix show-cdup show-superproject-working-tree git-dir absolute-git-dir git-common-dir is-inside-work-tree "
                 "is-inside-git-dir is-bare-repository is-shallow-repository show-object-format? show-ref-format path-format= git-path! "
                 "revs-only no-revs flags no-flags not since= after= until= before= default!",
    "fetch": _REMOTE_IO + " n atomic multiple P prune-tags porcelain write-fetch-head update-head-ok refetch auto-maintenance auto-gc "
             "write-commit-graph " + _TALK,
    "pull": _REMOTE_IO.replace("p prune", "prune").replace("j= jobs=", "j? jobs?") + " " + _MERGE + " r? rebase? " + _TALK,
    "push": "all branches mirror d delete tags n dry-run porcelain f force force-with-lease? force-if-includes recurse-submodules= thin u "
            "set-upstream prune verify follow-tags signed? atomic o= push-option= 4 ipv4 6 ipv6 " + _TALK,
    "clone": "l local hardlinks s shared n checkout bare mirror o= origin= b= branch= revision= single-branch tags depth= shallow-since= "
             "shallow-exclude= shallow-submodules recurse-submodules? recursive? j= jobs= filter= also-filter-submodules remote-submodules sparse "
             "reject-shallow 4 ipv4 6 ipv6 server-option= reference@ reference-if-able@ dissociate " + _TALK,
}
STASH: dict[str, str] = {
    "push": "k keep-index S staged u include-untracked a all q quiet m= message= " + _PATHSPEC,
    "save": "k keep-index S staged u include-untracked a all q quiet m= message=",
    "show": _DIFF + " include-untracked only-untracked",
    "list": _LOG,
    "pop": "index q quiet", "apply": "index q quiet", "drop": "q quiet", "clear": "", "branch": "", "create": "", "store": "m= message= q quiet",
}
REMOTE: dict[str, str] = {
    "": "v verbose", "show": "n v verbose", "get-url": "push all", "add": "t= track= m= master= tags mirror?", "remove": "", "rm": "",
    "rename": "progress", "set-url": "push add delete", "set-branches": "add", "set-head": "a auto d delete", "prune": "n dry-run",
    "update": "p prune v verbose",
}
# 値の中身が別のプログラムの名前になる引数は、決まった値だけ
_STRATEGIES = {"ort", "recursive", "resolve", "octopus", "ours", "subtree"}
_VALUES = {"strategy": _STRATEGIES, "rebase": {"true", "false", "merges"}, "push recurse-submodules": {"check", "no"}}
_LONG_OF = {"s": "strategy", "r": "rebase"}       # 値を絞る短い引数（merge・rebase・pull だけ）
_MERGING = {"merge", "rebase", "pull"}
_COUNTED = {"log", "show", "stash list"}           # -5 のように、数だけを書ける

# 作業ツリーのファイルを書き換える・取り込む操作
_WRITES = {"add", "commit", "checkout", "switch", "merge", "rebase", "reset", "stash", "pull"}
_HISTORY = {"log", "show"}
_ANY_CONTENT = _WRITES | _HISTORY | {"diff"}
_PULLS = {"fetch", "pull", "push"}


@dataclass
class Parsed:
    """読み取った引数。words は git へ渡す形に書き直した並び（`--` より前）、options はそのうちの引数、positional は引数でない語。"""
    words: list[str] = field(default_factory=list)
    options: list[str] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    paths: list[str] = field(default_factory=list)
    before: list[str] = field(default_factory=list)        # `--` より前の語
    after: list[str] | None = None                         # `--` より後ろの語（無ければ None）

    @property
    def positional(self) -> list[str]:
        return [*self.before, *(self.after or [])]


def table(spec: str) -> dict[str, str]:
    """表の 1 行を {名前: 値の取り方} にする。"""
    out: dict[str, str] = {}
    for word in spec.split():
        name = word.rstrip("=?~@!")
        out[name] = word[len(name):]
    return out


def _spec(subcommand: str, args: list[str]) -> tuple[str, list[str], list[str]]:
    """使う表の行・先に書く語（stash の push など）・残りの引数。"""
    if subcommand not in ("stash", "remote"):
        return COMMANDS[subcommand], [], args
    inner = STASH if subcommand == "stash" else REMOTE
    if not args or args[0].startswith("-"):
        if subcommand == "stash":
            return STASH["push"], (["push"] if args else []), args
        if args[1:] and args[0] in ("-v", "--verbose") and args[1] in inner:       # git remote -v show
            return inner[args[1]], [args[1]], args[2:]
        return REMOTE[""], [], args
    if args[0] not in inner:
        raise Refused(f"git {subcommand} {args[0]} は使えません")
    return inner[args[0]], [args[0]], args[1:]


def parse(subcommand: str, args: list[str]) -> tuple[list[str], Parsed]:
    """引数を表に従って読む。表に無い物・省略した綴り・値の取り方が違う物は Refused。返すのは（先に書く語, 読み取った引数）。"""
    if any("\0" in item for item in args):
        raise Refused("git の引数に使えない文字が含まれます")
    if subcommand not in COMMANDS:
        raise Refused(f"git {subcommand} は使えません")
    spec, head, rest = _spec(subcommand, args)
    known, out = table(spec), Parsed()
    label = " ".join([subcommand, *head])
    waiting = list(rest)

    def take(name: str, kind: str, attached: str | None, shown: str) -> None:
        long = len(name) > 1
        value = attached
        if kind == "" and attached is not None:
            raise Refused(f"git {label} の引数 {shown} は値を取りません")
        if kind and kind in "=@!~" and attached is None:
            if waiting and (kind != "~" or not waiting[0].startswith("-")):
                value = waiting.pop(0)
            elif kind != "~":
                raise Refused(f"git {label} の引数 {shown} には値が要ります")
        if value is not None:
            _check_value(subcommand, name, value)
        if kind == "@":
            out.paths.append(value or "")
        out.names.add(name)
        dash = "--" if long else "-"
        if value is None:
            write = [dash + name]
        elif kind == "!" or (not long and value == ""):
            write = [dash + name, value]
        else:
            write = [f"--{name}={value}" if long else f"-{name}{value}"]
        out.options += write
        out.words += write

    while waiting:
        item = waiting.pop(0)
        if item == "--":
            out.after = waiting
            break
        if item == "-" or not item.startswith("-"):
            out.before.append(item)
            out.words.append(item)
        elif item.startswith("--"):
            name, equals, value = item[2:].partition("=")
            kind = known.get(name) if len(name) > 1 else None
            if kind is None and name.startswith("no-") and len(name) > 4 and name[3:] in known:
                kind = ""                                   # --no-名前 は、その引数を取り消すだけ
            if kind is None:
                raise Refused(f"git {label} の引数 --{name} は使えません（省略せずに書いた、許した引数だけを使えます）")
            take(name, kind, value if equals else None, f"--{name}")
        elif label in _COUNTED and re.fullmatch(r"-\d+", item):
            out.words.append(item)
        else:
            letters = item[1:]
            while letters:
                name, letters = letters[0], letters[1:]
                kind = known.get(name)
                if kind is None:
                    raise Refused(f"git {label} の引数 -{name} は使えません")
                if kind == "":
                    take(name, kind, None, f"-{name}")
                else:                                       # 値を取る引数の後ろは、全部その値
                    take(name, kind, letters or None, f"-{name}")
                    break
    return head, out


def _check_value(subcommand: str, name: str, value: str) -> None:
    long = _LONG_OF.get(name, name) if subcommand in _MERGING else name
    allowed = _VALUES.get(f"{subcommand} {long}") or (_VALUES.get(long) if subcommand in _MERGING else None)
    if name == "r" and subcommand != "pull":
        allowed = None                                      # rebase の -r は rebase-merges
    if allowed and value not in allowed:
        raise Refused(f"git {subcommand} の引数 {name} に使える値は {'・'.join(sorted(allowed))} だけです")


# ---------------------------------------------------------------- 場所の検査

def _allowed(path: str, *, write: bool = False, whole: bool = False) -> Path:
    """Files で開ける場所か。whole はフォルダの中身ごと読む物。"""
    try:
        return files.resolve_tree(path, write=write) if whole else files.resolve(path, write=write)
    except (files.FileAccessError, OSError) as exc:
        raise Refused(f"git の引数が指す場所は使えません: {exc}") from exc


def _file(base: str, value: str) -> None:
    """値がファイルの引数。"""
    if value in ("-", os.devnull):
        return
    if value.startswith(":"):                               # :(optional) などの前置きを、git は外してから開く
        raise Refused("git のファイルの指定に、: で始まる書き方は使えません")
    if not _allowed(os.path.join(base, value)).is_file():
        raise Refused(f"git の引数が指すファイルがありません: {value}")


def local_path(url: str) -> str | None:
    """取得・送信の相手が、この機械の中の場所ならそのパス。ネットワークの相手なら None。使えない方式は Refused。"""
    if re.match(r"[A-Za-z0-9][A-Za-z0-9+.-]*::", url):
        raise Refused("git の転送方式は https・http・ssh・git・ファイルだけです")
    scheme, found, rest = url.partition("://")
    if found and re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", scheme):
        if scheme.lower() == "file":
            place = os.fsdecode(unquote_to_bytes(rest))
            if not place.startswith("/"):                   # file://localhost/… の機械の名前を、git は場所の一部として読む
                raise Refused("file:// の後ろは / で始まる場所だけです")
            return place
        if scheme in ("http", "https", "ssh", "git", "git+ssh", "ssh+git"):
            return None
        raise Refused("git の転送方式は https・http・ssh・git・ファイルだけです")
    if ":" in url.partition("/")[0]:                        # 利用者@機械:場所
        return None
    return url


def _source(base: str, value: str, *, write: bool = False, listed: bool = False) -> str | None:
    """この機械の中のリポジトリ（か束のファイル）を相手にするときの検査。ネットワークの相手なら None、そうでなければ確かめた場所。"""
    # URL の形でも、その名前の場所が作業フォルダに在れば、git はそちらを使う
    place = value if os.path.lexists(os.path.join(base, value)) else local_path(value)
    if place is None:
        return None
    joined = os.path.join(base, place)
    # git は名前を補って探す（x → x/.git・x.git・x.bundle）ので、在る物を全部確かめる
    found = [path for path in (joined, joined + ".git", joined + ".bundle") if os.path.lexists(path)]
    if not found:
        if listed:                                          # 名指していない、今は無い相手（外したディスクなど）
            return joined
        raise Refused(f"git の相手が見つかりません: {value}")
    for path in found:
        real = _allowed(path, write=write)
        if real.is_file() and not path.endswith(".git"):
            continue
        inner = next((folder for folder in (real / ".git", real) if (folder.is_file() or (folder / "HEAD").exists())), None)
        if inner is None:
            continue
        code, out = git_guard.ask(None, f"--git-dir={inner}", "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir")
        lines = out.split("\n")[:-1]
        if code or len(lines) != 2:
            raise Refused(f"git の相手をリポジトリとして読めません: {value}")
        top = real if inner != real else None
        _repository(git_guard.Repository(Path(lines[0]).resolve(), Path(lines[1]).resolve(), top), write=write)
        if write:                                           # 送る先の受け取りの処理は、その設定で動く。作業ツリーを進める設定もある
            _settings(*((real,) if top else (inner, f"--git-dir={inner}")))
            if top is not None:
                _work_tree("reset", Parsed(), git_guard.Repository(Path(lines[0]).resolve(), Path(lines[1]).resolve(), top), [])
    return joined


def _repository(repo: git_guard.Repository, *, write: bool = False) -> None:
    """リポジトリの実体と、中身を借りている別のリポジトリも、Files で開ける場所か。

    作業フォルダの .git をファイルにして外のリポジトリを指す・借りる先（alternates）に書く、で外の中身を読ませない。"""
    for place in {repo.git_dir, repo.common_dir}:
        _allowed(str(place), write=write)
        # 途中の文面（MERGE_MSG など）や控えの置き場が、外を指すリンクになっていないか
        for folder, names, held in os.walk(place):
            for name in (*names, *held):
                path = os.path.join(folder, name)
                if os.path.islink(path) and os.path.exists(path):
                    _allowed(path, write=write)
            if folder == str(place / "objects"):                # 中身の番号で分けた置き場（読めても、git の形でなければ使われない）
                names[:] = [name for name in names if name.casefold() in ("info", "pack")]
            elif folder == str(place):                          # サブモジュールは別に見る。フックは動かさない
                names[:] = [name for name in names if name not in ("modules", "hooks", "lfs")]
    todo, seen = [repo.common_dir / "objects"], set()
    while todo:
        objects = todo.pop()
        if objects in seen:
            continue
        seen.add(objects)
        try:
            lines = git_guard.as_text((objects / "info" / "alternates").read_bytes()).split("\n")
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise Refused("リポジトリが借りている場所を確かめられません") from exc
        for line in lines:
            if line.startswith('"') and "\\" in line:         # 引用符の中の書き換えは、git と同じには読めない
                raise Refused("リポジトリが中身を借りている場所（objects/info/alternates）の書き方は使えません")
            if line and not line.startswith("#"):
                try:
                    todo.append(_allowed(os.path.join(objects, line.strip('"'))))
                except Refused as exc:          # 書いてある行は、よそのファイルの中身かもしれない。文に入れない
                    raise Refused("リポジトリが中身を借りている場所（objects/info/alternates）を、Files で開けないため使えません") from exc


def _work_tree(subcommand: str, parsed: Parsed, repo: git_guard.Repository, head: list[str], base: str = "") -> None:
    """作業ツリーに入る秘密を拾わない・書き換えないか。base は、repo を見つけた場所。"""
    top = repo.top
    if top is None:
        return
    seen = repo if base == str(top) else git_guard.find(top)
    if not os.path.lexists(top / ".git") or seen is None or seen.git_dir != repo.git_dir or seen.top != top:
        raise Refused("リポジトリの設定（core.worktree）が、作業ツリーを別の場所にしています")
    reads_only = subcommand == "stash" and head[:1] in (["list"], ["show"], ["drop"], ["clear"])
    writes = subcommand in _WRITES and not reads_only
    if writes:
        _allowed(str(top), write=True)
        blocked = files.denied_inside(top, write=True, existing=False)
        if blocked and top != files.normalize(str(REPO_ROOT)):        # 自分のソースには、控えと設定の置き場がある（中身は下で見る）
            raise Refused(f"作業ツリーが、書き換えを断っている場所を含むため使えません: {blocked[0]}")
    if subcommand not in _ANY_CONTENT:
        return
    inside = [os.path.join(*place.parts[len(top.parts):]) for place in files.denied_inside(top)]
    if inside:
        # 索引にある物と、無視されていない物は git が読む。-f と stash -a は、無視している物も拾う。履歴を見るだけなら索引にある物だけ
        everything = parsed.names & {"f", "force"} if subcommand == "add" else parsed.names & {"a", "all"} if subcommand == "stash" else set()
        kinds = ["--cached"] if reads_only or subcommand not in _WRITES else ["--cached", "--others", *([] if everything else ["--exclude-standard"])]
        fold = ",icase" if files.host.folds_case else ""
        code, out = git_guard.ask(top, "ls-files", "-z", *kinds, "--", *(f":(top,literal{fold}){path}" for path in inside))
        if code or out:
            raise Refused(f"アクセスが拒否されている場所を git が読むため使えません: {top / inside[0]}")


def _settings(cwd: Path | str, *start: str) -> list[str]:
    """設定を調べ、足す -c の並びを返す（security/git_guard）。"""
    try:
        return git_guard.check(cwd, *start)
    except git_guard.UnsafeRepository as exc:
        raise Refused(str(exc)) from exc


def _settings_stay_inside(members: list[git_guard.Member], subcommand: str) -> None:
    """リポジトリの中の設定が、引数や相手を足している物。引数で断る場所を、設定からも指せないようにする（ファイルを指す設定は git_guard が見る）。"""
    for found, place, where in members:
        settings = list(git_guard.own_settings(found))
        here = str(found.top or place)
        for key, value in settings:
            name = key.lower()
            if name.startswith("branch.") and name.endswith(".mergeoptions") and subcommand in ("merge", "pull"):
                for path in parse("merge", shlex.split(value))[1].paths:
                    _file(here, path)
        # 一部だけ取得したリポジトリは、足りない分を見るときにも相手から取り寄せる
        lazy = {key.split(".", 1)[1].rpartition(".")[0] for key, _value in settings if re.fullmatch(r"remote\..*\.(promisor|partialclonefilter)", key.lower())}
        lazy |= {value for key, value in settings if key.lower() == "extensions.partialclone"}
        for name in lazy if not where else ():
            for url in _remote_urls(str(place), _names(str(place)), name, push=False):
                _source(here, url, listed=True)


def _config(cwd: str, pattern: str) -> list[tuple[str, str]]:
    code, out = git_guard.ask(cwd, "config", "--get-regexp", "-z", pattern)
    return [entry.partition("\n")[::2] for entry in out.split("\0") if entry] if not code else []


def _default_remote(cwd: str, names: list[str], *, push: bool) -> str:
    """相手を書かなかったときに git が選ぶ相手（git の決まりと同じ順）。"""
    settings = dict(_config(cwd, r"^(branch\..*\.(remote|pushremote)|remote\.pushdefault)$"))
    branch = git_guard.ask(cwd, "symbolic-ref", "--short", "-q", "HEAD")[1].rstrip("\n")
    order = [f"branch.{branch}.pushremote", "remote.pushdefault"] if push else []
    for key in (*order, f"branch.{branch}.remote"):
        if settings.get(key):
            return settings[key]
    return names[0] if len(names) == 1 else "origin"


def _remote_urls(cwd: str, names: list[str], name: str, *, push: bool) -> list[str]:
    """相手 1 つの URL。設定の書き換え（insteadOf）の後の、git が本当につなぐ先。"""
    if name.startswith("-"):
        raise Refused("git の相手は - で始められません")
    if name in names:
        code, out = git_guard.ask(cwd, "remote", "get-url", *(["--push"] if push else []), "--all", name)
    else:
        if push:                                            # 送るときだけの書き換え。長く一致する物が勝つ
            rules = [(old, key[len("url."):-len(".pushinsteadof")]) for key, old in _config(cwd, r"^url\..*\.pushinsteadof$") if name.startswith(old)]
            if rules:
                old, new = max(rules, key=lambda rule: len(rule[0]))
                return [new + name[len(old):]]
        code, out = git_guard.ask(cwd, "ls-remote", "--get-url", name)
    if code or not out.strip():
        raise Refused(f"git の相手を確かめられません: {name}")
    return out.split("\n")[:-1]


def _names(cwd: str) -> list[str]:
    code, out = git_guard.ask(cwd, "remote")
    if code:
        raise Refused("git の相手の一覧を読めません")
    return out.split("\n")[:-1]


def _rewritten(cwd: str, url: str) -> set[str]:
    """これから覚える・取得する相手の、書いたままの形と、設定の書き換え（insteadOf・pushInsteadOf）の後の形の全部。

    clone は今いるリポジトリの設定を使わないので、利用者と OS の設定だけで書き換えた形も見る。"""
    return {url, *(new for place in (cwd, "/") for push in (False, True) for new in _remote_urls(place, [], url, push=push))}


def _peers(cwd: str, here: str, subcommand: str, parsed: Parsed, repo: git_guard.Repository) -> list[str | None]:
    """取得・送信の相手を全部確かめる。この機械の中の相手ならその場所、ネットワークの相手なら None の並び。"""
    for folder in ("remotes", "branches"):                  # 設定ではなくファイルで相手を決める古い書き方
        place = repo.common_dir / folder
        if place.is_dir() and any(place.iterdir()):
            raise Refused(f"古い書き方の相手の一覧（.git/{folder}）があるため使えません")
    push, names, words = subcommand == "push", _names(cwd), parsed.positional
    groups = {key.partition(".")[2] for key, _value in _config(cwd, r"^remotes\.")}
    every = subcommand != "push" and "all" in parsed.names or subcommand == "remote" and not words
    several = "multiple" in parsed.names or subcommand == "remote"
    chosen = [] if every else words if several else words[:1] or [_default_remote(cwd, names, push=push)]
    listed = every or bool(set(chosen) & groups)
    return [_source(here, url, write=push, listed=listed) for name in (names if listed else chosen) if name != "."
            for url in _remote_urls(cwd, names, name, push=push)]


def _clone_target(base: str, url: str, given: str | None, parsed: Parsed) -> str:
    """clone の行き先を 1 つに決めて確かめる。省いたときも、URL から名前を決めて git へ渡す。"""
    name = given
    if name is None:
        last = re.split(r"[/:]", re.sub(r"/+(\.git/*)?$", "", os.fsdecode(unquote_to_bytes(url)) if url.lower().startswith("file://") else url))[-1]
        name = re.sub(r"\.(git|bundle)$", "", last)
        if not re.fullmatch(r"[^\x00-\x20-][^\x00-\x1f]*", name) or name in (".", ".."):
            raise Refused("clone の行き先を決められません。行き先のフォルダを書いてください")
        if parsed.names & {"bare", "mirror"}:
            name += ".git"
    joined = os.path.normpath(os.path.join(base, name))
    # 在るフォルダは実体で、まだ無い所は、今ある一番近い親の実体に続きを足して確かめる（書き込みの拒否も見る）
    parent, rest = joined, []
    while not os.path.lexists(parent):
        parent, part = os.path.split(parent)
        rest.insert(0, part)
    try:
        real = os.path.join(os.path.realpath(parent, strict=True), *rest)
        files.resolve(real, must_exist=not rest, write=True)
    except (files.FileAccessError, OSError) as exc:
        raise Refused(f"clone の行き先は使えません: {exc}") from exc
    closed = files.denied_inside(Path(real), write=True, existing=False)
    if closed:
        raise Refused(f"clone の行き先が、書き換えを断っている場所を含むため使えません: {closed[0]}")
    return real


def _todo_is_plain(repo: git_guard.Repository) -> None:
    """途中の rebase の続きに、命令を起こす行（exec）が無いか。"""
    known = {"pick", "p", "reword", "r", "edit", "e", "squash", "s", "fixup", "f", "drop", "d", "noop", "break", "b", "label", "l", "reset", "t",
             "merge", "m", "update-ref", "u"}
    for place in (repo.git_dir / "rebase-merge" / "git-rebase-todo", repo.git_dir / "sequencer" / "todo"):
        if place.exists():
            for line in place.read_text(encoding="utf-8", errors="replace").split("\n"):
                words = line.split()
                if words and not words[0].startswith("#") and words[0] not in known:
                    raise Refused("途中の rebase に、使えない行（exec など）があります")


def prepare(subcommand: str, args_text: str, cwd: str | None) -> list[str]:
    """git ノードの 1 回分を確かめ、動かす引数の並びを返す。動かしてはいけない物は Refused。"""
    try:
        args = shlex.split(args_text)
    except ValueError as exc:
        raise Refused(f"git の引数の引用符が閉じていません: {exc}") from exc
    head, parsed = parse(subcommand, args)
    base = os.path.realpath(cwd or os.getcwd())
    try:
        members = list(git_guard.family(base))
        rest = _checked(subcommand, head, parsed, base, cwd, members)
        return git_guard.command(base, subcommand, *head, *rest, before=("-c", "submodule.recurse=false", "-c", "push.recurseSubmodules=no"), members=members)
    except git_guard.UnsafeRepository as exc:
        raise Refused(str(exc)) from exc


def _checked(subcommand: str, head: list[str], parsed: Parsed, base: str, cwd: str | None, members: list[git_guard.Member]) -> list[str]:
    """場所の検査を全部通し、サブコマンドより後ろの並びを返す。"""
    for value in parsed.paths:
        if subcommand == "clone":                           # --reference
            _source(base, value)
        else:
            _file(base, value)
    if subcommand == "clone":
        words = parsed.positional
        if not 1 <= len(words) <= 2:
            raise Refused("clone は、相手と行き先（省いてもよい）だけを書きます")
        for url in _rewritten(base, words[0]):
            _source(base, url)
        return [*parsed.options, "--", words[0], _clone_target(base, words[0], words[1] if len(words) == 2 else None, parsed)]

    repo = members[0][0] if members else None
    extra: list[str] = []
    # git は、作業ツリーの一番上へ移ってから相手を開く（作業ツリーが無ければ、今いる場所のまま）
    here = str(repo.top) if repo is not None and repo.top is not None else base
    if repo is not None:
        inner = [(found, place) for found, place, where in members if not where and found.git_dir != repo.git_dir]
        if cwd is not None:
            for found in (repo, *(found for found, _place in inner)):
                _repository(found)
        _settings_stay_inside(members, subcommand)             # 別のプログラムを起こす設定は、最後に git_guard.command が見る
        _work_tree(subcommand, parsed, repo, head, base)
        if subcommand == "rebase" and parsed.names & {"continue", "skip"}:
            _todo_is_plain(repo)
        talks = subcommand in _PULLS or subcommand == "remote" and (
            head[:1] in (["update"], ["prune"], ["show"]) or head[:1] == ["set-head"] and bool(parsed.names & {"a", "auto"}))
        if subcommand == "push":
            _large_files_are_sent(repo, parsed)
        if talks:
            local = _peers(base, here, subcommand, parsed, repo)
            if subcommand == "push" and any(local):
                if not all(local):
                    raise Refused("この機械の中の相手と、ネットワークの相手へ、一度には送れません。相手を 1 つ書いてください")
                receiver = ["git", *git_guard.OPTIONS, *(word for place in local for word in _receiver_settings(str(place))), "receive-pack"]
                # 送り先のフックは、送り先の側の git が動かす。こちらの設定は届かないので、受け取りの命令ごと渡す
                extra.append(f"--receive-pack={' '.join(shlex.quote(word) for word in receiver)}")
            if subcommand != "push":                        # 取得は、サブモジュールの相手からも行う
                for _found, place in inner:
                    names = _names(str(place))
                    for name in names:
                        for url in _remote_urls(str(place), names, name, push=False):
                            _source(str(place), url, listed=True)
    if subcommand == "remote" and head[:1] in (["add"], ["set-url"]) and len(parsed.positional) > 1 and "delete" not in parsed.names:
        for url in _rewritten(base, parsed.positional[1]):
            _source(here, url)
    if subcommand == "diff":
        _diff_paths(parsed, repo, base)
    return [*extra, *parsed.words, *([] if parsed.after is None else ["--", *parsed.after])]


def _receiver_settings(place: str) -> list[str]:
    """送り先のリポジトリの設定を効かなくする -c の並び（送り先そのものは _source が確かめた）。"""
    real = next((path for path in (place, place + ".git") if os.path.isdir(path)), None)
    if real is None:
        return []
    return _settings(real) if os.path.lexists(os.path.join(real, ".git")) else _settings(real, f"--git-dir={real}")


def _large_files_are_sent(repo: git_guard.Repository, parsed: Parsed) -> None:
    """Git LFS の中身は pre-push のフックが送る。フックは動かさないので、目印（ポインタ）だけを送って相手を壊さないように断る。"""
    if parsed.names & {"no-verify", "dry-run", "n", "delete", "d"}:
        return
    stored = repo.common_dir / "lfs" / "objects"
    marked = stored.is_dir() and any(stored.iterdir())
    if not marked and repo.top is not None:
        code, _out = git_guard.ask(repo.top, "grep", "-q", "-I", "--no-textconv", "-E", "filter[[:space:]]*=[[:space:]]*lfs", "--", ":(top,glob)**/.gitattributes")
        marked = code == 0
    if marked:
        raise Refused("Git LFS のファイルがあるリポジトリです。中身はフックが送りますが、ここではフックを動かしません。"
                      "先にターミナルで `git lfs push <相手> <ブランチ>` を流して中身を送り、引数に --no-verify を付けて送ってください")


def _diff_paths(parsed: Parsed, repo: git_guard.Repository | None, base: str) -> None:
    """diff は、作業ツリーの外の 2 つの場所も比べる。在る場所は全部確かめ、索引を通さず読まれうるなら中身ごと見る。"""
    places = [(value, os.path.join(base, value)) for value in parsed.positional if value not in ("-", os.devnull)]
    here = [(value, path) for value, path in places if os.path.lexists(path)]
    outside = repo is None or repo.top is None or "no-index" in parsed.names or os.devnull in parsed.positional or "-" in parsed.positional or any(
        not files.is_within(Path(os.path.realpath(path)), repo.top) for _value, path in here)
    for _value, path in here:
        _allowed(path, whole=outside)
