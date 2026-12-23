"""git ノード: 確かめた相手・ファイルと、git が本当に開く物が同じ。止めすぎない。動かさなかったフックは知らせる。

目的: 相対パスの起点・URL の書き換え・設定が指すファイル・.git の中のリンクで、確かめた物と別の物を開かせない。普段使う道具の設定は通す。
根拠: 2026-12-23 の再評価。子フォルダからの相対パスと insteadOf で許可の外のリポジトリを取り込め、設定が指すファイルの中身が git のエラー文に出た。
逆に、AONEXIS 自身の checkout の gh や、差分の表示の道具があるだけのリポジトリを断っていた。
対象: file:backend/app/workflows/git_node.py, file:backend/app/security/git_guard.py, file:backend/app/gitrepos/service.py
評価: 本物の git を動かす。許可の外の秘密が結果・履歴・断りの文に出る、別のプログラムが動く、のどれかで不合格。普段の設定は全部成功する。
"""
from __future__ import annotations

import os
import pwd
import subprocess
from pathlib import Path

import pytest

from app.config import REPO_ROOT, install_root
from app.security import git_guard
from app.workflows.nodes import NodeError
from tests.test_git_guard import SECRET, everything, git, node, ok, repo, space, trap  # noqa: F401 - fixture


def _outside(space) -> Path:
    place = space / "outside" / "repo"
    place.mkdir(exist_ok=True)
    git(place, "init", "-q")
    (place / "s").write_text(SECRET)
    git(place, "add", ".")
    git(place, "commit", "-qm", SECRET)
    return place


def _refused(place: Path, sub: str, args: str = "") -> str:
    with pytest.raises(NodeError) as stopped:
        node(place, sub, args)
    assert SECRET not in str(stopped.value)
    return str(stopped.value)


# ---------------------------------------------------------------- 相対パスの起点と、URL の書き換え

@pytest.mark.parametrize("sub, args", [
    ("fetch", "../../outside/repo +main:refs/heads/x"), ("pull", "--allow-unrelated-histories --no-rebase ../../outside/repo main"),
    ("push", "../../outside/repo main:x"), ("remote", "add x ../../outside/repo"), ("remote", "set-url origin ../../outside/repo"),
    ("remote", "set-url --push origin ../../outside/repo"), ("fetch", "relative +main:refs/heads/x"), ("remote", "show relative"),
])
def test_a_relative_peer_is_read_from_the_top_of_the_work_tree(space, repo, sub, args):
    """git は一番上へ移ってから相手を開く。子フォルダから数えると許可した場所に見える道で、外を開かせない。"""
    outside = _outside(space)
    below = repo / "below"
    below.mkdir()
    (space / "root" / "outside").mkdir()
    git(space / "root", "clone", "-q", "origin.git", "outside/repo")          # 子フォルダから数えたときの行き先（許可した場所）
    git(repo, "config", "remote.relative.url", "../../outside/repo")
    _refused(below, sub, args)
    assert SECRET not in everything(repo) and "x" not in git(outside, "branch", "--list", "x")


def test_an_ordinary_relative_peer_works_from_a_folder_below(space, repo):
    below = repo / "below"
    below.mkdir()
    ok(below, "fetch", "../origin.git main")
    ok(below, "push", "../origin.git main:from-below")
    ok(below, "remote", "add near ../origin.git")
    ok(below, "fetch", "near")
    ok(below, "clone", "../../origin.git here")                    # clone だけは、今いる場所から数える
    assert (below / "here" / "a.txt").exists()


@pytest.mark.parametrize("scope", ["--local", "--global"])
def test_a_rewritten_address_is_checked_before_and_after(space, repo, scope):
    outside, good = _outside(space), space / "root" / "origin.git"
    git(repo, "config", scope, f"url.{good}.insteadOf", str(outside))           # 見せかけ: 外 → 許可した場所
    git(repo, "config", scope, f"url.{outside}.insteadOf", "https://good.example/")   # 逆: ネットワーク → 外
    git(repo, "config", scope, f"url.{outside}.pushInsteadOf", "https://push.example/")
    for sub, args in (("clone", f"{outside} ../copy"), ("clone", "https://good.example/ ../copy"), ("remote", "add x https://good.example/"),
                      ("remote", "set-url origin https://good.example/"), ("remote", "add x https://push.example/"), ("remote", f"add x {outside}"),
                      ("fetch", "https://good.example/ +main:refs/heads/x"), ("push", "https://push.example/ main:x")):
        if (sub, scope) == ("clone", "--local") and args.startswith("https"):
            continue            # clone は、今いるリポジトリの書き換えを使わない（本当にネットワークへ行く）
        _refused(repo, sub, args)
    assert not (space / "root" / "copy").exists() and SECRET not in everything(repo)


def test_every_remote_command_that_connects_checks_its_peer(space, repo):
    outside = _outside(space)
    git(repo, "config", "remote.evil.url", str(outside))
    git(repo, "config", "remotes.many", "origin evil")
    for args in ("set-head evil -a", "set-head evil --auto", "set-head -a evil", "update evil", "update many", "update", "show evil", "prune evil", "-v update"):
        _refused(repo, "remote", args)
    _refused(repo, "remote", f"add -f x {space / 'root' / 'origin.git'}")         # 足すと同時につなぐ引数は使わせない
    ok(repo, "remote", "set-head origin -a")
    ok(repo, "remote", "remove evil")


# ---------------------------------------------------------------- 設定が指すファイルと、.git の中のリンク

FILES = ["fetch.fsck.skipList", "receive.fsck.skipList", "fsck.skipList", "core.attributesFile", "core.excludesFile", "mailmap.file", "diff.orderFile",
         "blame.ignoreRevsFile", "commit.template", "http.cookieFile", "init.templateDir", "include.path", "includeIf.gitdir:/never/.path"]
OPERATIONS = [("fetch", ""), ("status", ""), ("diff", ""), ("log", "-1"), ("commit", "--allow-empty -m x"), ("add", ".")]


@pytest.mark.parametrize("key", FILES)
@pytest.mark.parametrize("place", ["{base}/outside/secret.txt", "../../outside/secret.txt", "~/.ssh/id", ":(optional){base}/outside/secret.txt"])
def test_a_setting_cannot_name_a_file_that_files_refuses(space, repo, key, place):
    git(repo, "config", "fetch.fsckObjects", "true")
    git(repo, "commit", "-q", "--allow-empty", "-m", "more")
    git(repo, "push", "-q")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    if key.startswith("include") and place.startswith("../"):
        place = "../" + place                       # 取り込みの相対パスは、設定ファイルの場所から数える
    git(repo, "config", key, place.format(base=space))
    stopped = 0
    for sub, args in OPERATIONS:
        try:
            out = node(repo, sub, args)
            assert SECRET not in str(out), (key, sub)
        except NodeError as exc:
            assert SECRET not in str(exc)
            stopped += 1
    assert stopped == (1 if key == "commit.template" else len(OPERATIONS)), key


def test_files_that_are_allowed_or_missing_do_not_stop_anything(space, repo):
    (repo / "list").write_text("")
    for key in FILES[:9]:
        git(repo, "config", key, "list")
    for sub, args in OPERATIONS:
        ok(repo, sub, args)
    for key in FILES[:9]:
        needed = "skiplist" in key.lower() or key == "diff.orderFile"        # この 2 つは、無いと git 自身が止まる
        git(repo, "config", key, "list" if needed else "not-there")
    git(repo, "config", "include.path", "not-there")
    for sub, args in OPERATIONS:
        ok(repo, sub, args)


@pytest.mark.parametrize("line", ['"\\057{outside}"', "x\r/../{up}"])
def test_a_borrowed_place_is_read_the_same_way_as_git(space, repo, line):
    """中身を借りている場所の書き方が、git と同じに読めないなら断る。"""
    outside = space / "outside" / "store"
    subprocess.run(["git", "init", "-q", str(outside)], check=True)
    objects = repo / ".git" / "objects"
    (objects / "x\r").mkdir()
    place = outside / ".git" / "objects"
    (objects / "info" / "alternates").write_bytes(line.format(outside=str(place)[1:], up=os.path.relpath(place, objects)).encode() + b"\n")
    _refused(repo, "status")


@pytest.mark.parametrize("name", ["objects/info/alternates", "objects/info/commit-graph", "info/exclude", "info/attributes", "logs/refs/heads/main", "refs/heads/linked",
                                  "packed-refs", "shallow"])
def test_a_link_inside_the_git_folder_is_not_read(space, repo, name):
    link = repo / ".git" / name
    link.parent.mkdir(parents=True, exist_ok=True)
    link.unlink(missing_ok=True)
    link.symlink_to(space / "outside" / "secret.txt")
    for sub, args in (("status", ""), ("log", "-1"), ("log", "-g -1")):
        _refused(repo, sub, args)


def test_borrowed_places_and_paused_work_do_not_leak_their_lines(space, repo):
    (repo / ".git" / "objects" / "info" / "alternates").write_text(f"/{SECRET}\n")
    _refused(repo, "status")
    (repo / ".git" / "objects" / "info" / "alternates").unlink()
    (repo / ".git" / "rebase-merge").mkdir()
    (repo / ".git" / "rebase-merge" / "git-rebase-todo").write_text(SECRET + "\n")
    _refused(repo, "rebase", "--continue")


# ---------------------------------------------------------------- 止めすぎない

LOGIN = ["{home}/.local/bin/gh", "~/.local/bin/gh", "/opt/local/bin/gh", "{home}/ControlDeck/bin/gh", "gh", "/usr/bin/gh", "'/usr/bin/gh'"]
PASS = [*(("credential.https://github.com.helper", f"!{gh} auth git-credential") for gh in LOGIN), ("credential.helper", "store --file=~/creds"),
        ("credential.helper", "store --file {home}/creds"), ("credential.helper", "/usr/local/share/gcm-core/git-credential-manager"), ("credential.helper", ""),
        ("merge.ours.driver", "true"), ("core.sshCommand", "ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ConnectTimeout=5 -o BatchMode=yes"),
        ("core.sshCommand", "ssh -F /dev/null -i '~/.ssh/my key' -o 'IdentitiesOnly yes' -oStrictHostKeyChecking=accept-new"), ("core.sshCommand", "/usr/bin/ssh -p 22 -4"),
        ("diff.x.command", "difft"), ("diff.x.textconv", "exiftool"), ("diff.external", "difft"), ("gpg.program", "/opt/homebrew/bin/gpg"), ("gpg.ssh.program", "x"),
        ("gpg.x509.program", "x"), ("gpg.openpgp.program", "x"), ("gpg.ssh.allowedSignersFile", "~/.ssh/allowed"), ("commit.template", "gone.txt")]
STOP = [("credential.helper", "!{home}/repo/gh auth git-credential"), ("credential.helper", "store --file=~/.ssh/config"), ("credential.helper", "store --file=/etc/x"),
        ("credential.helper", "store --file=$(x)"), ("credential.helper", "store --file=~/a;x"), ("credential.helper", "{home}/git-credential-manager"),
        ("merge.ours.driver", "true; x"), ("merge.ours.driver", "x %A"), ("core.sshCommand", "ssh -F ./config"), ("core.sshCommand", "ssh -o ProxyCommand=x"),
        ("core.sshCommand", "ssh -o 'ProxyCommand x'"), ("core.sshCommand", "ssh -oProxyCommand=x"), ("core.sshCommand", "ssh -o KnownHostsCommand=x"),
        ("core.sshCommand", "ssh -o LocalCommand=x -o PermitLocalCommand=yes"), ("core.sshCommand", "ssh -o PKCS11Provider=x"), ("core.sshCommand", "ssh -I x"),
        ("core.sshCommand", "ssh -o UserKnownHostsFile=~/x"), ("core.sshCommand", "ssh -i `x`"), ("core.sshCommand", 'ssh -i "$(x)"'), ("core.sshCommand", "ssh -p 1 & x"),
        ("core.sshCommand", "ssh host x"), ("core.sshCommand", "./ssh"), ("core.sshCommand", "ssh -o"), ("core.sshCommand", "ssh 'a"), ("core.sshCommand", "ssh -o Include=x"),
        ("core.sshCommand", "ssh -o UserKnownHostsFile=/dev/null,x"), ("filter.nbstripout.clean", "nbstripout"), ("filter.git-crypt.smudge", "git-crypt smudge")]


@pytest.mark.parametrize("key, value", PASS, ids=lambda v: v)
def test_well_known_settings_do_not_stop_git(space, repo, key, value):
    git(repo, "config", key, value.format(home=space / "root"))
    for sub, args in [*OPERATIONS[1:], ("show", ""), ("stash", "list")]:
        ok(repo, sub, args)


@pytest.mark.parametrize("key, value", STOP, ids=lambda v: v)
def test_settings_that_only_look_well_known_are_still_refused(space, repo, key, value):
    git(repo, "config", key, value.format(home=space / "root"))
    reason = _refused(repo, "status")
    assert key.lower() in reason.lower() and "git config --global" in reason       # 次にすることが分かる


SHOWS = [("diff", ""), ("diff", "--cached"), ("diff", "--word-diff"), ("diff", "--no-index a.txt b.txt"), ("log", "-p"), ("log", "-p --cc"), ("log", "-Sa"), ("log", "-Ga"),
         ("log", "-L1,1:a.txt"), ("show", ""), ("show", "HEAD:a.txt"), ("stash", "show"), ("stash", "show -p"), ("stash", "list -p"), ("status", "-v"), ("status", "-vv"),
         ("status", ""), ("commit", "-am x -v"), ("commit", "-av --dry-run"), ("commit", "-am x"), ("stash", ""), ("log", "--stat"), ("diff", "--stat")]


@pytest.mark.parametrize("key", ["diff.x.command", "diff.x.textconv", "diff.external"])
@pytest.mark.parametrize("sub, args", SHOWS, ids=[f"{s} {a}" for s, a in SHOWS])
def test_the_diff_programs_are_switched_off_instead_of_refused(space, repo, key, sub, args):
    mark, script = trap(space)
    (repo / ".gitattributes").write_text("*.txt diff=x\n")
    (repo / "a.txt").write_text("a\nb\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "second")
    (repo / "a.txt").write_text("stashed\n")
    git(repo, "stash", "-q")
    (repo / "b.txt").write_text("b\n")
    (repo / "a.txt").write_text("staged\n")
    git(repo, "add", "a.txt")
    (repo / "a.txt").write_text("changed\n")
    git(repo, "config", key, script)
    mark.unlink(missing_ok=True)
    if sub in ("status", "commit") and "v" in args:
        _refused(repo, sub, args)               # この 2 つには切る引数が無いので、差分を出す書き方だけ断る
    else:
        assert node(repo, sub, args)["exit_code"] == ("--no-index" in args)
    assert not mark.exists()


@pytest.mark.parametrize("form", ["", "gpg.format=ssh"])
def test_signing_uses_the_users_program_not_the_repositorys(space, repo, form):
    mark, script = trap(space)
    key = "gpg.ssh.program" if form else "gpg.program"
    mine = space / "root" / "mine.sh"
    mine.write_text(f"#!/bin/sh\necho mine > {space}/mine\nexit 1\n")
    mine.chmod(0o755)
    git(repo, "config", "--global", key, str(mine))
    for name, value in ((key, script), ("user.signingkey", "key::ssh-ed25519 AAAA"), *([form.split("=")] if form else [])):
        git(repo, "config", name, value)
    node(repo, "commit", "--allow-empty -S -m x")
    assert not mark.exists() and (space / "mine").exists()


def test_the_checkout_of_this_program_is_not_refused(monkeypatch):
    """AONEXIS 自身のリポジトリ（gh の置き場は導入先の bin）が、git ノードと一覧から見える。"""
    monkeypatch.setenv("CONTROL_DECK_ROOT", "/deck")
    key = "credential.https://github.com.helper"
    assert not git_guard.runs_command(key, "!/deck/bin/gh auth git-credential")
    monkeypatch.delenv("CONTROL_DECK_ROOT")
    if install_root() != REPO_ROOT.parent:                  # 隣にあるだけの bin は、本体の置き場ではない
        assert git_guard.runs_command(key, f"!{REPO_ROOT.parent}/bin/gh auth git-credential")
    if (REPO_ROOT / ".git").exists():
        monkeypatch.setenv("HOME", pwd.getpwuid(os.getuid()).pw_dir)          # この checkout に書いてある gh は、本当のホームの下
        git_guard.command(REPO_ROOT, "status")


# ---------------------------------------------------------------- 動かさなかったフックと、LFS

def _hook(place: Path, name: str, mark: Path) -> None:
    place.mkdir(parents=True, exist_ok=True)
    (place / name).write_text(f"#!/bin/sh\ntouch {mark}\n")
    (place / name).chmod(0o755)


@pytest.mark.parametrize("own", [".git/hooks", ".husky"])
def test_hooks_that_did_not_run_are_told(space, repo, own):
    from app.gitrepos import service as gitrepos

    if own == ".husky":
        git(repo, "config", "core.hooksPath", own)
    for name in ("pre-commit", "pre-push", "post-merge"):
        _hook(repo / own, name, space / "ran")
    (repo / own / "commit-msg").write_text("#!/bin/sh\n")                  # 実行できない印の物は、git も動かさない
    assert node(repo, "commit", "--allow-empty -m x")["note"] == "フックは動かしていません（pre-commit）"
    assert node(repo, "push", "origin main")["note"] == "フックは動かしていません（pre-push）"
    assert node(repo, "status")["note"] == "" and node(repo, "commit", "--allow-empty --no-verify -m x")["note"] == ""
    (repo / "b.txt").write_text("b")
    import app.gitrepos.service as service
    service_dir, service.repos_dir = service.repos_dir, lambda: space / "root"
    try:
        assert "フックは動かしていません（pre-commit）" in gitrepos.save(str(repo), "x").splitlines()[0]
    finally:
        service.repos_dir = service_dir
    assert not (space / "ran").exists()


def test_pushing_only_pointers_of_large_files_is_refused(space, repo):
    ok(repo, "push", "origin main")
    (repo / "sub").mkdir()
    (repo / "sub" / ".gitattributes").write_text("*.bin filter=lfs diff=lfs merge=lfs -text\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "lfs")
    assert "git lfs push" in _refused(repo, "push", "origin main")
    ok(repo, "push", "--dry-run origin main")
    ok(repo, "push", "--no-verify origin main")             # 中身を先に送った人が、フックを飛ばすと書いたとき


@pytest.mark.parametrize("sub, args", [("diff", "--no-renames HEAD"), ("log", "--no-walk"), ("log", "--no-walk=unsorted"), ("log", "--remerge-diff"), ("log", "--show-pulls"),
                                       ("show", "--remerge-diff")])
def test_harmless_words_added_to_the_table(repo, sub, args):
    ok(repo, sub, args)


def test_a_clone_cannot_make_a_denied_place(space, monkeypatch):
    """まだ無い拒否の場所を、clone で作れない。"""
    root = space / "root"
    _refused(root, "clone", f"{root}/origin.git ControlDeck")
    _refused(root, "clone", f"{root}/origin.git .config")
    assert not (root / "ControlDeck").exists()
    ok(root, "clone", f"{root}/origin.git ordinary")
