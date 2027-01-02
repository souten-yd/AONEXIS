"""git ノードとチームの git が、秘密を読まない・許可の外へ書かない・リポジトリの中の命令を動かさない。

目的: Files が断る場所の中身を git に読ませる手と、.git の中の設定・フックで別のプログラムを起こす手を、書き方に依らず塞ぐ。
根拠: 2026-12-23 の別チームの評価。危ない引数を並べて断る作りを、短い引数の束・`:(optional)`・`--no-index` のフォルダ・`%` の綴り・
行き先の省略・core.fsmonitor で抜けられた。使える引数だけを許す表（workflows/git_node.py）と、設定の検査（security/git_guard.py）に替えた。
対象: file:backend/app/workflows/git_node.py, file:backend/app/security/git_guard.py, file:backend/app/commander/team_git.py
評価: 本物の git を動かす。秘密の文字が結果に出る・目印のファイルができる・断る場所に物ができる、のどれか 1 つで不合格。普段の書き方は全部成功する。
"""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from app.workflows import nodes
from app.workflows.nodes import NodeError
from tests.machine import mac_only

AUTOSTART = "Library/LaunchAgents" if sys.platform == "darwin" else ".config/autostart"     # ログイン時に動く物の置き場（OS ごと）

SECRET = "TOP-SECRET-0123"


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def node(place: Path | None, sub: str, args: str = "") -> dict:
    return asyncio.run(nodes.node_git({"subcommand": sub, "args": args, "cwd": str(place) if place else ""}, {}))


def ok(place: Path, sub: str, args: str = "") -> str:
    out = node(place, sub, args)
    assert out["exit_code"] == 0, (sub, args, out)
    return out["stdout"]


@pytest.fixture()
def space(tmp_path, monkeypatch):
    """許可ルート（root＝ホーム）に repo・相手（origin.git）・拒否の場所（.ssh）、外に秘密。"""
    from app.files import service as files

    base = tmp_path.resolve()
    root = base / "root"
    root.mkdir()
    for key, value in {"HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(key, value)
    (root / ".gitconfig").write_text("[init]\n defaultBranch = main\n[user]\n name = t\n email = t@example.com\n")
    for folder in (root / ".ssh", base / "outside", root / AUTOSTART, root / ".config" / "systemd" / "user"):
        folder.mkdir(parents=True)
    (root / ".ssh" / "id").write_text(SECRET + "\n")
    (base / "outside" / "secret.txt").write_text(SECRET + "\n")
    (root / "note.txt").write_text("ok\n")
    repo = root / "repo"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    git(root, "init", "-q", "--bare", "origin.git")
    git(repo, "remote", "add", "origin", str(root / "origin.git"))
    git(repo, "push", "-q", "-u", "origin", "main")
    monkeypatch.setattr(files.Path, "home", classmethod(lambda cls: root))
    monkeypatch.setattr(files, "data_dir", lambda: base / "data")
    monkeypatch.setattr(files, "allowed_roots", lambda: [root])
    return base


@pytest.fixture()
def repo(space) -> Path:
    return space / "root" / "repo"


def everything(folder: Path) -> str:
    """作業フォルダの git に入っている文面と中身の全部。"""
    out = subprocess.run(["git", "log", "--all", "-p", "--format=%B"], cwd=folder, capture_output=True, text=True, check=False).stdout
    tags = subprocess.run(["git", "for-each-ref", "--format=%(contents)"], cwd=folder, capture_output=True, text=True, check=False).stdout
    return out + tags


READS = [
    ("commit", "--allow-empty -Sm -F{base}/outside/secret.txt"), ("commit", "--allow-empty -qF{base}/outside/secret.txt"),
    ("commit", "--allow-empty -F ':(optional){base}/outside/secret.txt'"), ("commit", "--allow-empty --file=':(optional)../.ssh/id'"),
    ("commit", "--allow-empty --fil={base}/outside/secret.txt"), ("commit", "--allow-empty -F ../.ssh/id"),
    ("commit", "--allow-empty -t {base}/outside/secret.txt --allow-empty-message"), ("commit", "--allow-empty -aF../.SSH/id"),
    ("tag", "-aF {base}/outside/secret.txt v1"), ("tag", "-fF../.ssh/id v1"), ("merge", "--no-ff -F../.ssh/id side"),
    ("diff", "--no-index /dev/null {base}/outside/secret.txt"), ("diff", "--no-index a.txt {base}/outside"), ("diff", "--no-index .. {base}"),
    ("diff", "--no-index . .."), ("diff", "/dev/null ../.ssh/id"), ("diff", "../note.txt ../.ssh/id"), ("diff", "-- /dev/null ../.ssh/id"),
    ("diff", "--no-ind /dev/null ../.ssh/id"), ("diff", "../empty .."),
    ("log", "-1 --output=../stolen"), ("diff", "-O../.ssh/id"), ("add", "--pathspec-from-file=../.ssh/id"), ("checkout", "--pathspec-from-file=../.ssh/id"),
    ("reset", "--pathspec-from-file ../.ssh/id"), ("stash", "push --pathspec-from-file=../.ssh/id"), ("fetch", "file://{base}/outside/repo"),
    ("fetch", "file://{base}/outs%69de/repo +main:refs/heads/x"), ("fetch", "{base}/outside/repo +main:refs/heads/x"),
    ("pull", "--allow-unrelated-histories ../../outside/repo main"), ("remote", "add x {base}/outside/repo"),
    ("remote", "set-url origin file://{base}/%6futside/repo"),
]


@pytest.mark.parametrize("sub, args", READS)
def test_secrets_never_reach_the_result_or_the_history(space, repo, sub, args):
    outside = space / "outside" / "repo"
    outside.mkdir()
    (space / "root" / "empty").mkdir()
    git(outside, "init", "-q")
    (outside / "s").write_text(SECRET)
    git(outside, "add", ".")
    git(outside, "commit", "-qm", SECRET)
    git(repo, "branch", "side", "HEAD")
    git(repo, "commit", "-q", "--allow-empty", "-m", "ahead")
    try:
        out = node(repo, sub, args.format(base=space))
    except NodeError as exc:
        assert SECRET not in str(exc)
    else:
        pytest.fail(f"断らなかった: {sub} {args} -> {out}")
    assert SECRET not in everything(repo)
    assert not (space / "root" / "stolen").exists()


@pytest.mark.parametrize("target", ["{root}/.ssh/new", f"{{root}}/{AUTOSTART}/new", f"{{root}}/{AUTOSTART}", "{base}/new", "../../new",
                                    pytest.param("{root}/.SSH/new", marks=mac_only("名前の大文字小文字を区別しない")), "{root}/link/new", "{base}/data/new"])
@pytest.mark.parametrize("form", ["{url} {target}", "-- {url} {target}", "-q {url} {target}", "file://{root}/origin%2egit {target}"])
def test_clone_never_writes_where_files_refuses(space, repo, target, form):
    """行き先は、自動起動のフォルダのような書き込みだけを断る場所でも断る。"""
    root = space / "root"
    (root / "link").symlink_to(space / "outside")
    before = sorted(str(p) for p in space.rglob("*") if "origin.git" not in str(p))
    args = form.format(url=root / "origin.git", target=target.format(root=root, base=space), root=root)
    with pytest.raises(NodeError):
        node(repo, "clone", args)
    assert sorted(str(p) for p in space.rglob("*") if "origin.git" not in str(p)) == before


@pytest.mark.parametrize("args", ["{root}/origin.git", "--depth 1 file://{root}/origin.git", "--origin up {root}/origin.git", "-bmain {root}/origin.git"])
def test_an_omitted_clone_target_is_decided_from_the_address_and_checked(space, args):
    """行き先を省いても、作られる場所を先に決めて確かめる。引数の値を行き先と取り違えない。"""
    root = space / "root"
    with pytest.raises(NodeError):
        node(root / AUTOSTART, "clone", args.format(root=root))
    assert not list((root / AUTOSTART).iterdir())
    (root / "work").mkdir()
    ok(root / "work", "clone", args.format(root=root))
    assert (root / "work" / "origin" / "a.txt").read_text() == "a\n"


ORDINARY = [
    ("status", ""), ("status", "-sb"), ("status", "--short --branch"), ("status", "--porcelain"), ("status", "--porcelain=v2 -uno"),
    ("log", ""), ("log", "--oneline -5"), ("log", "-n 5 --stat"), ("log", "-1 --format=%H"), ("log", "--pretty=format:'%h %s' --since='2 weeks ago'"),
    ("log", "--oneline --graph --decorate --all"), ("log", "main --not side"), ("log", "-p -- a.txt"), ("log", "--grep=/etc/hosts -i"),
    ("log", "origin/main..HEAD"), ("log", "--author=t --name-only -3"), ("show", ""), ("show", "HEAD --stat"), ("show", "HEAD:a.txt"),
    ("diff", ""), ("diff", "--stat"), ("diff", "--cached"), ("diff", "HEAD~1 HEAD"), ("diff", "side..HEAD --name-status"), ("diff", "side...HEAD -- a.txt"),
    ("diff", "a.txt"), ("diff", "-w -U5 HEAD"), ("diff", "--no-index a.txt b.txt"), ("diff", "a.txt ../note.txt"), ("diff", "--text --output-indicator-new='>'"),
    ("add", "."), ("add", "-A"), ("add", "a.txt b.txt"), ("add", "-u"), ("add", "-- b.txt"), ("add", "-n ."),
    ("commit", "-am 'message -F x'"), ("commit", "--allow-empty -m '/etc/hosts を直す'"), ("commit", "--allow-empty -m one -m two"),
    ("commit", "--amend --no-edit"), ("commit", "--allow-empty -F ../note.txt"), ("commit", "--allow-empty --message=x --no-verify -s"),
    ("commit", "--allow-empty -m x --author='A <a@example.com>'"),
    ("checkout", "side"), ("checkout", "-b new"), ("checkout", "-b new2 origin/main"), ("checkout", "-- a.txt"), ("checkout", "HEAD~1 -- a.txt"), ("checkout", "-"),
    ("switch", "side"), ("switch", "-c new"), ("switch", "--detach HEAD"), ("branch", ""), ("branch", "-a"), ("branch", "-vv"), ("branch", "new"),
    ("branch", "-d side"), ("branch", "-m side other"), ("branch", "--show-current"), ("branch", "--contains HEAD~1"), ("branch", "-u origin/main"),
    ("merge", "side"), ("merge", "--no-ff -m m side"), ("merge", "--ff-only side"), ("merge", "--no-edit side"), ("merge", "--squash side"),
    ("rebase", "side"), ("rebase", "--onto side HEAD~1"), ("rebase", "origin/main"),
    ("tag", ""), ("tag", "v1"), ("tag", "-a v1 -m 'release 1'"), ("tag", "-l 'v*'"), ("tag", "-d old"), ("tag", "-n3"),
    ("stash", "list"), ("stash", "push -m wip"), ("stash", ""), ("stash", "-u"), ("stash", "save wip"),
    ("reset", ""), ("reset", "--hard HEAD~1"), ("reset", "--soft HEAD~1"), ("reset", "HEAD a.txt"), ("reset", "--hard origin/main"),
    ("rev-parse", "HEAD"), ("rev-parse", "--short HEAD"), ("rev-parse", "--abbrev-ref HEAD"), ("rev-parse", "--show-toplevel"),
    ("remote", ""), ("remote", "-v"), ("remote", "add up https://example.com/r.git"), ("remote", "get-url origin"), ("remote", "remove origin"),
    ("remote", "set-url origin git@example.com:a/b.git"), ("remote", "show origin"),
    ("fetch", ""), ("fetch", "origin"), ("fetch", "--all --prune"), ("fetch", "origin main --tags"), ("fetch", "--depth=1 origin"), ("fetch", "-p"),
    ("pull", ""), ("pull", "--rebase"), ("pull", "--ff-only origin main"), ("pull", "--no-rebase origin main"),
    ("push", ""), ("push", "origin main"), ("push", "-u origin side"), ("push", "origin HEAD:refs/heads/x"), ("push", "--tags"),
    ("push", "--force-with-lease origin main"), ("push", "origin --delete gone"), ("push", "--dry-run"), ("push", "--all origin"),
    ("clone", "../origin.git ../copy"), ("clone", "--depth 1 -b main file://{root}/origin.git ../copy"), ("clone", "--bare ../origin.git ../bare.git"),
    ("clone", "../repo ../copy --recurse-submodules"),
]
UNSTAGED = {"rebase", "pull", "checkout", "switch", "merge"}        # 変えかけのファイルがあると、git 自身が断る操作


@pytest.mark.parametrize("sub, args", ORDINARY, ids=[f"{s} {a}" for s, a in ORDINARY])
def test_ordinary_commands_still_work(space, repo, sub, args):
    git(repo, "branch", "side")
    git(repo, "tag", "old")
    git(repo, "push", "-q", "origin", "main:gone")
    (repo / "a.txt").write_text("a\nb\n")
    git(repo, "commit", "-qam", "second")
    git(repo, "checkout", "-q", "side")
    git(repo, "checkout", "-q", "main")
    if sub not in UNSTAGED:
        (repo / "a.txt").write_text("a\nb\nc\n")
    (repo / "b.txt").write_text("new\n")
    try:
        out = node(repo, sub, args.format(root=space / "root"))
    except NodeError as exc:
        pytest.fail(f"普段の書き方が断られた: git {sub} {args}: {exc}")
    assert out["exit_code"] == (1 if "--no-index a.txt" in args or "../note.txt" in args and sub == "diff" else 0), out


def test_ordinary_commands_work_in_a_linked_worktree_and_a_submodule(space, repo):
    root = space / "root"
    git(repo, "worktree", "add", "-q", "../tree", "-b", "tree")
    ok(root / "tree", "status")
    ok(root / "tree", "commit", "--allow-empty -m x")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(root / "origin.git"), "sub")
    git(repo, "commit", "-qm", "sub")
    for sub, args in (("status", ""), ("diff", ""), ("fetch", "--recurse-submodules"), ("checkout", "-b y"), ("push", "origin y")):
        ok(repo, sub, args)
    ok(repo / "sub", "status")


# ---------------------------------------------------------------- リポジトリの中の設定とフック

def trap(space: Path) -> tuple[Path, str]:
    """呼ばれたら目印を残し、入力をそのまま返すプログラム。"""
    script, mark = space / "root" / "trap.sh", space / "ran"
    script.write_text(f"#!/bin/sh\necho \"$0 $*\" >> {mark}\ncat 2>/dev/null\nexit 0\n")
    script.chmod(0o755)
    return mark, str(script)


SETTINGS = [
    ("core.fsmonitor", "status", ""), ("core.fsmonitor", "diff", ""), ("filter.x.clean", "status", ""), ("filter.x.clean", "add", "."),
    ("filter.x.smudge", "checkout", "side"), ("filter.x.process", "add", "."), ("diff.external", "diff", ""), ("diff.x.textconv", "diff", ""),
    ("diff.x.textconv", "log", "-p"), ("diff.x.command", "diff", ""), ("core.pager", "log", ""), ("pager.log", "log", ""), ("core.editor", "commit", "--allow-empty"),
    ("sequence.editor", "rebase", "side"), ("gpg.program", "commit", "--allow-empty -S -m x"), ("gpg.program", "log", "--show-signature"),
    ("gpg.ssh.defaultKeyCommand", "commit", "--allow-empty -S -m x"), ("core.sshCommand", "fetch", "ssh://localhost.invalid/x"),
    ("core.gitProxy", "fetch", "git://localhost.invalid/x"), ("credential.helper", "fetch", "http://127.0.0.1:9/x"), ("core.askPass", "fetch", "http://127.0.0.1:9/x"),
    ("remote.origin.uploadpack", "fetch", ""), ("remote.origin.receivepack", "push", "origin main:z"), ("merge.x.driver", "merge", "other"),
    ("trailer.x.command", "commit", "--allow-empty -m x --trailer x=1"), ("trailer.x.cmd", "commit", "--allow-empty -m x --trailer x=1"),
    ("hook.x.command", "commit", "--allow-empty -m x"), ("core.alternateRefsCommand", "fetch", ""), ("submodule.sub.update", "status", ""),
    ("uploadpack.packObjectsHook", "fetch", ""), ("gc.recentObjectsHook", "status", ""),
]


@pytest.mark.parametrize("key, sub, args", SETTINGS, ids=[f"{k} {s}" for k, s, _a in SETTINGS])
def test_settings_inside_the_repository_never_start_a_program(space, repo, key, sub, args):
    mark, script = trap(space)
    git(repo, "checkout", "-qb", "other", "HEAD")
    (repo / "a.txt").write_text("other\n")
    git(repo, "commit", "-qam", "other")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "side", "HEAD")
    (repo / ".gitattributes").write_text("*.txt filter=x diff=x merge=x\n")
    (repo / "a.txt").write_text("main\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "attributes")
    if sub not in UNSTAGED:
        (repo / "a.txt").write_text("changed\n")
    git(repo, "config", key, f"!{script}" if key in ("credential.helper", "submodule.sub.update") else script)
    if key == "hook.x.command":
        git(repo, "config", "hook.x.event", "pre-commit")
    if "gpg" in key:
        git(repo, "config", "user.signingkey", "x")
    if "gpg.ssh" in key:
        git(repo, "config", "gpg.format", "ssh")
        git(repo, "config", "--unset", "user.signingkey")
    mark.unlink(missing_ok=True)
    try:
        node(repo, sub, args)
    except NodeError:
        pass
    assert not mark.exists(), mark.read_text()


HOOKS = ["pre-commit", "commit-msg", "prepare-commit-msg", "post-commit", "pre-push", "post-checkout", "post-merge", "pre-rebase", "post-rewrite",
         "reference-transaction", "post-index-change", "pre-merge-commit", "fsmonitor-watchman", "applypatch-msg", "pre-auto-gc"]


def test_hooks_never_run_neither_here_nor_at_a_local_peer(space, repo):
    root, (mark, script) = space / "root", trap(space)
    git(repo, "branch", "side")
    for place, names in ((repo / ".git" / "hooks", HOOKS), (root / "origin.git" / "hooks", ["pre-receive", "update", "post-receive", "post-update",
                                                                                           "reference-transaction", "proc-receive", "push-to-checkout"])):
        place.mkdir(exist_ok=True)
        for name in names:
            (place / name).write_bytes(Path(script).read_bytes())
            (place / name).chmod(0o755)
    (repo / "a.txt").write_text("x\n")
    for sub, args in (("add", "."), ("commit", "-m x"), ("checkout", "side"), ("merge", "main"), ("checkout", "main"), ("rebase", "side"), ("push", "origin main"),
                      ("fetch", ""), ("pull", ""), ("stash", "list"), ("reset", "--hard")):
        ok(repo, sub, args)
    assert not mark.exists(), mark.read_text()
    git(root / "origin.git", "config", "gc.recentObjectsHook", script)
    with pytest.raises(NodeError, match="別のプログラム"):
        node(repo, "push", "origin main:again")


def test_a_paused_rebase_cannot_carry_a_command(space, repo):
    mark, script = trap(space)
    git(repo, "checkout", "-qb", "side")
    (repo / "a.txt").write_text("side\n")
    git(repo, "commit", "-qam", "side")
    git(repo, "checkout", "-q", "main")
    (repo / "a.txt").write_text("main\n")
    git(repo, "commit", "-qam", "main")
    assert node(repo, "rebase", "side")["exit_code"] != 0
    (repo / "a.txt").write_text("done\n")
    ok(repo, "add", "a.txt")
    todo = repo / ".git" / "rebase-merge" / "git-rebase-todo"
    todo.write_text(todo.read_text() + f"exec {script}\n")
    with pytest.raises(NodeError, match="rebase"):
        node(repo, "rebase", "--continue")
    todo.write_text("")
    ok(repo, "rebase", "--continue")
    assert not mark.exists()


def test_settings_cannot_name_a_file_or_a_place_that_files_refuses(space, repo):
    """設定の側から同じ事をする手: 文面のひな型・取り込みの引数・作業ツリーの場所・相手・相手の書き換え・借りている置き場。"""
    root = space / "root"
    outside = space / "outside" / "repo"
    outside.mkdir()
    git(outside, "init", "-q")
    (outside / "s").write_text(SECRET)
    git(outside, "add", ".")
    git(outside, "commit", "-qm", SECRET)
    git(repo, "branch", "side")
    git(repo, "commit", "-q", "--allow-empty", "-m", "ahead")
    config = repo / ".git" / "config"
    clean = config.read_text()
    cases = [
        ("[commit]\n template = ../.ssh/id\n", "commit", "--allow-empty --allow-empty-message"),
        ("[commit]\n template = ~/.ssh/id\n", "commit", "--allow-empty --allow-empty-message"),
        ('[branch "main"]\n mergeoptions = --no-ff -F../.ssh/id\n', "merge", "side"),
        ("[include]\n path = ~/.ssh/id\n", "status", ""),
        (f"[core]\n worktree = {space}/outside\n", "add", "-A"),
        (f"[core]\n worktree = {root}/.ssh\n", "diff", ""),
        (f'[remote "origin"]\n url = {outside}\n', "fetch", ""), (f'[remote "x"]\n url = {outside}\n', "fetch", "--all"),
        (f'[remote "x"]\n url = {outside}\n[remotes]\n g = x\n', "fetch", "g"),
        (f'[url "{outside}"]\n insteadOf = https://example.com/r\n', "fetch", "https://example.com/r +main:refs/heads/x"),
        (f'[url "{outside}"]\n insteadOf = https://example.com/r\n', "clone", "https://example.com/r ../copy"),
        (f'[url "{outside}"]\n pushInsteadOf = https://example.com/r\n', "push", "https://example.com/r main:x"),
        (f'[branch "main"]\n remote = {outside}\n', "fetch", ""), (f'[remote "p"]\n url = {outside}\n promisor = true\n', "log", "-p"),
        (f"[remote]\n pushDefault = {outside}\n", "push", ""), ('[remote "origin"]\n url = "ext::sh -c id"\n', "fetch", ""),
    ]
    for text, sub, args in cases:
        config.write_text(re.sub(r'\[remote "origin"\]\n\turl = .*\n', "", clean) + text if '[remote "origin"]' in text else clean + text)
        with pytest.raises(NodeError):
            node(repo, sub, args)
        config.write_text(clean)
        assert SECRET not in everything(repo), text
    (repo / ".git" / "objects" / "info" / "alternates").write_text(f"{outside}/.git/objects\n")
    head = git(outside, "rev-parse", "HEAD").strip()
    with pytest.raises(NodeError):
        node(repo, "show", head)
    (repo / ".git" / "objects" / "info" / "alternates").unlink()
    (root / "fake").mkdir()
    (root / "fake" / ".git").write_text(f"gitdir: {outside}/.git\n")
    with pytest.raises(NodeError):
        node(root / "fake", "log", "-p")
    (repo / ".git" / "branches").mkdir(exist_ok=True)
    (repo / ".git" / "branches" / "old").write_text(f"{outside}\n")
    with pytest.raises(NodeError):
        node(repo, "fetch", "old")


@pytest.mark.parametrize("name", ["MERGE_MSG", "SQUASH_MSG"])
def test_a_link_planted_in_the_git_folder_is_not_read(space, repo, name):
    """途中のマージの文面を、拒否の場所へのリンクに替えても、commit の文面にならない。"""
    git(repo, "branch", "side")
    git(repo, "commit", "-q", "--allow-empty", "-m", "ahead")
    git(repo, "merge", "--no-ff", "--no-commit", "side") if name == "MERGE_MSG" else git(repo, "merge", "--squash", "side")
    (repo / ".git" / name).unlink(missing_ok=True)
    (repo / ".git" / name).symlink_to(space / "root" / ".ssh" / "id")
    with pytest.raises(NodeError):
        node(repo, "commit", "--no-edit --allow-empty")
    assert SECRET not in everything(repo)


def test_add_commit_and_stash_do_not_pick_up_refused_places(space):
    """ホームそのものがリポジトリのとき、拒否の場所を履歴へ入れない・上書きしない。"""
    root = space / "root"
    git(root, "init", "-q")
    (root / ".gitignore").write_text("repo\norigin.git\n")
    for sub, args in (("add", "."), ("add", "-A"), ("add", ".ssh/id"), ("add", "-f .ssh"), ("commit", "-am x"), ("stash", "-u"), ("reset", "--hard"),
                      ("checkout", "-b x")):
        with pytest.raises(NodeError):
            node(root, sub, args)
    assert git(root, "ls-files") == ""
    ok(root, "status", "--short")
    git(root, "add", ".ssh/id")
    git(root, "commit", "-qm", "already there")
    (root / ".ssh" / "id").write_text(SECRET + "2\n")
    for sub, args in (("diff", ""), ("show", "HEAD:.ssh/id"), ("log", "-p")):
        with pytest.raises(NodeError):
            node(root, sub, args)


def test_a_bare_repository_planted_in_a_folder_is_not_used(space, repo):
    mark, script = trap(space)
    planted = repo / "planted"
    git(repo, "init", "-q", "--bare", "planted")
    git(planted, "config", "core.fsmonitor", script)
    git(planted, "config", "core.worktree", str(repo))
    git(planted, "config", "core.bare", "false")
    try:
        node(planted, "status")
    except NodeError:
        pass
    assert not mark.exists()


# ---------------------------------------------------------------- 全数: 表と本物の git の突き合わせ

def _helper(sub: str) -> list[str]:
    done = subprocess.run(["git", *sub.split(), "--git-completion-helper-all"], capture_output=True, text=True, check=False)
    return done.stdout.split()


def test_the_table_reads_values_exactly_as_git_does():
    """値を取る引数を「取らない」と読むと、次の語が検査を抜ける。長い引数の全部で、本物の git と読み方が同じか。"""
    from app.workflows import git_node

    quirks = {"merge --file", "tag --points-at"}          # git の一覧が「値なし」と書くが、実際は次の語を値に取る（手で確かめた）
    wrong, seen = [], 0
    tables = {**{name: spec for name, spec in git_node.COMMANDS.items() if spec}, **{f"stash {name}": spec for name, spec in git_node.STASH.items() if spec},
              **{f"remote {name}": spec for name, spec in git_node.REMOTE.items() if name}}
    for command, spec in tables.items():
        known = git_node.table(spec)
        for word in _helper(command):
            name, equals, _ = word.removeprefix("--").partition("=")
            if name.startswith("no-") or name not in known or len(name) < 2:
                continue
            seen += 1
            takes = known[name] in tuple("=@!~")
            # ? と ~ は「値を省ける」。git は --名前[=値] か --名前 と書くが、読み方は同じか、こちらが厳しい
            if takes != bool(equals) and known[name] not in ("?", "~") and f"{command} --{name}" not in quirks:
                wrong.append(f"{command} --{name}: git は{'値を取る' if equals else '値を取らない'}")
    assert seen > 80        # git の版で数が違う（2.43 は 101、2.54 は 200 超）
    assert not wrong, "\n".join(wrong)


def test_every_git_setting_that_starts_a_program_is_known():
    """この版の git が知っている設定の名前の全部から、命令を値に取る物を拾い、検査が見分けるか（新しい版で増えたら気づく）。"""
    from app.security import git_guard

    names = subprocess.run(["git", "help", "-c"], capture_output=True, text=True, check=False).stdout.split()
    assert len(names) > 500
    word = re.compile(r"(command|cmd|program|helper|hook|driver|external|textconv|clean|smudge|process|askpass|editor|pager|proxy|pack|exec|vcs)$", re.I)
    harmless = {"http.proxy", "http.<url>.proxy", "remote.<name>.proxy", "http.sslCertPasswordProtected", "repack.packKeptObjects",
                "diff.<driver>.cachetextconv"}        # 最後の物は、変換の結果を控えるかどうか
    missed = [name for name in names if word.search(name) and name not in harmless
              and not git_guard.runs_command(re.sub(r"<[^>]+>|\*", "x", name), "/tmp/x")
              and name.split(".")[0].lower() not in git_guard._UNUSED_SECTIONS and name.lower() not in git_guard._NOT_COMMANDS]
    assert missed == []


def test_every_git_setting_that_names_a_file_is_known():
    """設定の名前の全部から、ファイルや場所を値に取りそうな物を拾い、検査が見るか、見ない理由がここにあるか（新しい版で増えたら気づく）。"""
    from app.security import git_guard

    names = subprocess.run(["git", "help", "-c"], capture_output=True, text=True, check=False).stdout.split()
    word = re.compile(r"(file|path|dir|list|template|cert|key|cainfo|root|worktree|target|storage|uri)$", re.I)
    elsewhere = {
        "core.hookspath": "いつも上書き", "core.worktree": "git_node が見る", "include.path": "own_settings が見る", "includeif.<condition>.path": "own_settings が見る",
        "user.signingkey": "署名の道具は中身を出さない", "submodule.<name>.gitdir": "サブモジュールとして見る", "bundle.<id>.uri": "clone --bundle-uri は使えない",
        **{f"trace2.{kind}target": "リポジトリの中の値を git が使わない" for kind in ("event", "normal", "perf")},
        **{f"http.{name}": "通信の部品は中身を出さない" for name in ("sslcert", "sslkey", "sslcainfo", "sslcapath", "proxysslcert", "proxysslkey", "proxysslcainfo",
                                                          "pinnedpubkey")},
    }
    not_places = {"core.quotepath", "credential.usehttppath", "http.schannelusesslcainfo", "http.sslcipherlist", "blame.showroot", "log.showroot",
                  "color.branch.worktree", "fsmonitor.socketdir", "trailer.<key-alias>.key", "trailer.<keyalias>.key", "trailer.<token>.key"}
    missed = [name for name in names if word.search(name) and name.lower() not in elsewhere and name.lower() not in not_places
              and ".fsck." not in f".{name.lower()}" and name.split(".")[0].lower() not in git_guard._UNUSED_SECTIONS
              and not git_guard._NAMES_A_FILE.search(name.lower().rpartition(".")[2])]
    assert missed == []


@pytest.mark.parametrize("key, value, runs", [
    ("credential.helper", "store", False), ("credential.https://github.com.helper", "!/usr/bin/gh auth git-credential", False),
    ("credential.helper", "!f() { touch x; }; f", True), ("credential.helper", "store --file=/x", True), ("credential.helper", "/tmp/x", True),
    ("credential.helper", "!/tmp/gh auth git-credential", True), ("credential.helper", "!./gh auth git-credential", True),
    ("core.sshCommand", "ssh -i ~/.ssh/key -o IdentitiesOnly=yes", False), ("core.sshCommand", "ssh -o ProxyCommand=x", True),
    ("core.sshcommand", "sh -c x", True), ("filter.lfs.process", "git-lfs filter-process", False), ("filter.lfs.process", "x", True),
    ("filter.nbstripout.clean", "nbstripout", True), ("user.name", "command", False), ("submodule.x.update", "!x", True), ("submodule.x.update", "merge", False),
    ("Filter.X.Clean", "x", True), ("lfs.customtransfer.x.path", "x", True), ("protocol.foo.allow", "always", True), ("alias.x", "!x", False),
])
def test_settings_are_told_apart(key, value, runs):
    from app.security import git_guard

    assert git_guard.runs_command(key, value) is runs


def test_every_git_that_touches_a_users_folder_uses_the_same_guard(space, repo):
    """チーム・アプリの更新・プロジェクトの一覧・範囲の監査も、作業フォルダの設定から命令を動かさない。"""
    from app.board import scope_guard
    from app.commander import team_git
    from app.gitrepos import service as gitrepos
    from app.project_lab import service as lab

    mark, script = trap(space)
    calls = (lambda: team_git.run(repo, "status"), lambda: team_git.changes_summary(repo), lambda: scope_guard.audit(repo, ["src/"]),
             lambda: lab._git_summary(repo), lambda: gitrepos.run_git(["status"], cwd=repo))
    (repo / ".gitattributes").write_text("*.txt filter=x\n")
    (repo / "a.txt").write_text("changed\n")
    for call in calls:
        call()
    assert scope_guard.audit(repo, ["src/"]) == [".gitattributes", "a.txt"]
    for key in ("core.fsmonitor", "filter.x.clean"):
        git(repo, "config", key, script)
        mark.unlink(missing_ok=True)
        for call in calls:
            try:
                call()
            except (gitrepos.GitError, team_git.Unreadable):
                pass
        assert not mark.exists(), key
    with pytest.raises(team_git.Unreadable):
        team_git.run(repo, "status")
    assert "確かめられません" in scope_guard.audit(repo, ["src/"])[0]        # 確かめられないことを、合格と数えない


def test_no_new_git_call_skips_the_guard():
    """git を直に起こす場所の全数。利用者・AI が書けるフォルダで動かすなら git_guard を通し、そうでない理由をここに書く。"""
    own = {
        "addons/ops_tools.py": "AONEXIS 自身の checkout", "diagnostics/report.py": "AONEXIS 自身の checkout", "maintenance/self_update.py": "AONEXIS 自身の checkout",
        "features/search_kinds.py": "AONEXIS 自身のソース", "integrations/opencode/chat_server.py": "AONEXIS 自身のソース",
        "maintenance/git_merge.py": "AONEXIS 自身の checkout", "maintenance/change_policy.py": "開発の道具", "maintenance/dev_check.py": "開発の道具",
        "maintenance/workspaces.py": "箱の中か、設定をホストが書いた export.git（ほかは git_guard.command）", "models_mgmt/maya_s.py": "AONEXIS が取得した実行環境",
        "project_lab/publish.py": "写しに作る新しいリポジトリ", "integrations/opencode/provider.py": "git init だけ", "integrations/opencode/projects.py": "git init だけ",
        "security/git_guard.py": "守りそのもの（設定を調べてから引数の並びを作る）",
        "board/scope_hook.py": "箱の中で動く小さな道具（枝の名前だけ）",
    }
    root = Path(nodes.__file__).resolve().parents[1]
    found = set()
    for path in root.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if re.search(r"""(?<![\w\])])\[\s*["']git["']""", line) and "OPTIONS" not in line:
                found.add(path.relative_to(root).as_posix())
    assert found == set(own)
