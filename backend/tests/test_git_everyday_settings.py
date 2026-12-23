"""リポジトリの .git/config によくある設定 39 種類で、アプリの更新・git ノード・チーム・範囲の監査が、前と同じに動くか。

目的: 設定から別のプログラムを起こさせない守りが、普段の設定まで止めていないか。止まる物の一覧を固定し、増えたら（減っても）気づく。
根拠: 2026-12-23 の再評価。守りを入れたとき、gh の置き場や差分の表示の道具があるだけのリポジトリで、更新もチームも止まっていた。
対象: file:backend/app/security/git_guard.py, file:backend/app/gitrepos/service.py, file:backend/app/workflows/git_node.py,
      file:backend/app/commander/team_git.py, file:backend/app/board/scope_guard.py
評価: 道具は身代わり（中身を素通しする小さなプログラム）を置き、本物の git を動かす。守りを入れる前の版（2026-12-23 に同じ試験の measure で測った）では、
39 種類 × 4 つの使い方の 156 通りが全部動いた。今、止まってよいのは STOPPED だけ。
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path

import pytest

PASS_THROUGH = "#!/bin/sh\nfor last; do :; done\n[ -f \"$last\" ] && exec cat \"$last\"\nexec cat\n"
TOOLS = {
    "nbstripout": PASS_THROUGH, "git-crypt": PASS_THROUGH, "exiftool": PASS_THROUGH, "difft": "#!/bin/sh\nexit 0\n", "delta": "#!/bin/sh\nexec cat\n",
    "git-lfs": "#!/bin/sh\n[ \"$1\" = filter-process ] && exit 1\nexec cat\n", "npx": "#!/bin/sh\nexit 0\n",
    "gpg": "#!/bin/sh\ncat >/dev/null\nprintf '\\n[GNUPG:] SIG_CREATED ' >&2\necho signature\n",
    "ssh-keygen": "#!/bin/sh\nfor last; do :; done\necho signature > \"$last.sig\"\n",
}
SSH_SIGNING = {"gpg.format": "ssh", "user.signingkey": "{home}/key", "commit.gpgsign": "true"}
SETTINGS: dict[str, dict[str, str]] = {
    "名前だけ": {"user.name": "t"},
    "gh": {"credential.https://github.com.helper": "!{home}/.local/bin/gh auth git-credential"},
    "gh（MacPorts）": {"credential.https://github.com.helper": "!/opt/local/bin/gh auth git-credential"},
    "glab": {"credential.https://gitlab.com.helper": "!glab auth git-credential"},
    "AWS CodeCommit": {"credential.helper": "!aws codecommit credential-helper $@", "credential.UseHttpPath": "true"},
    "store": {"credential.helper": "store"},
    "store の場所つき": {"credential.helper": "store --file={home}/creds"},
    "cache": {"credential.helper": "cache --timeout=3600"},
    "osxkeychain": {"credential.helper": "osxkeychain"},
    "GCM": {"credential.helper": "manager"},
    "GCM の場所つき": {"credential.helper": "/usr/local/share/gcm-core/git-credential-manager"},
    "ssh の鍵": {"core.sshCommand": "ssh -i ~/.ssh/deploy -o IdentitiesOnly=yes"},
    "ssh の自動化": {"core.sshCommand": "ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o BatchMode=yes -o ConnectTimeout=10"},
    "ssh の設定なし": {"core.sshCommand": "ssh -F /dev/null -i {home}/key"},
    "Git LFS": {"filter.x.clean": "", "filter.lfs.clean": "git-lfs clean -- %f", "filter.lfs.smudge": "git-lfs smudge -- %f", "filter.lfs.required": "true",
                "lfs.repositoryformatversion": "0"},
    "nbstripout": {"filter.x.clean": "nbstripout", "filter.x.smudge": "cat"},
    "git-crypt": {"filter.x.clean": "git-crypt clean", "filter.x.smudge": "git-crypt smudge", "filter.x.required": "true"},
    "diff の textconv": {"diff.x.textconv": "exiftool"},
    "diff の道具": {"diff.x.command": "difft"},
    "diff.external": {"diff.external": "difft"},
    "difftool・mergetool": {"difftool.v.cmd": "code --diff $LOCAL $REMOTE", "mergetool.v.cmd": "code $MERGED", "diff.tool": "v"},
    "merge=ours": {"merge.x.driver": "true"},
    "npm の merge": {"merge.x.driver": "npx npm-merge-driver merge %A %O %B %P"},
    "競合の表示": {"merge.conflictstyle": "diff3", "rerere.enabled": "true"},
    "gpg の署名": {"gpg.program": "{bin}/gpg", "commit.gpgsign": "true", "user.signingkey": "ABC"},
    "ssh の署名": SSH_SIGNING,
    "1Password の署名": {**SSH_SIGNING, "gpg.ssh.program": "{bin}/ssh-keygen"},
    "署名の相手の一覧": {**SSH_SIGNING, "gpg.ssh.allowedSignersFile": "~/.ssh/allowed_signers"},
    "husky": {"core.hooksPath": ".husky"},
    "commit.template": {"commit.template": ".gitmessage"},
    "commit.template が無い": {"commit.template": "~/.gitmessage"},
    "core.excludesFile": {"core.excludesFile": "~/.ignore-mine"},
    "core.attributesFile・orderFile": {"core.attributesFile": ".mine", "blame.ignoreRevsFile": ".git-blame-ignore-revs", "mailmap.file": ".mailmap2"},
    "fsmonitor": {"core.fsmonitor": "true", "core.untrackedCache": "true"},
    "delta と編集の道具": {"core.pager": "delta", "interactive.diffFilter": "delta --color-only", "core.editor": "code --wait", "alias.x": "!echo"},
    "改行と大文字小文字": {"core.autocrlf": "input", "core.ignorecase": "false"},
    "pull.rebase・autostash": {"pull.rebase": "true", "rebase.autoStash": "true", "fetch.prune": "true"},
    "submodule.recurse": {"submodule.recurse": "true", "push.recurseSubmodules": "check"},
    "insteadOf・部分取得": {"url.ssh://git@host.example/.insteadOf": "https://host.example/", "remote.origin.partialclonefilter": "blob:none"},
}
# 今は止まる物（どの使い方でも、別のプログラムを起こす設定として断る）。ここへ足すのは、使っている人ができなくなる物を増やすこと。
STOPPED = {"glab", "AWS CodeCommit", "nbstripout", "git-crypt", "npm の merge"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


def _place(tmp_path: Path, monkeypatch, name: str) -> Path:
    """設定を 1 つ入れた作業フォルダ。相手（origin）には、まだ取り込んでいない更新が 1 つある。"""
    from app.files import service as files
    from app.gitrepos import service as gitrepos

    home, tools = tmp_path / "home", tmp_path / "bin"
    for folder in (home, tools, home / ".ssh"):
        folder.mkdir()
    for tool, text in TOOLS.items():
        (tools / tool).write_text(text)
        (tools / tool).chmod(0o755)
    (home / ".gitconfig").write_text("[init]\n defaultBranch = main\n[user]\n name = t\n email = t@example.com\n")
    for file in ("key", ".ssh/allowed_signers", ".ignore-mine"):
        (home / file).write_text("x\n")
    for key, value in {"HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1", "PATH": f"{tools}:{os.environ['PATH']}"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(files.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(files, "allowed_roots", lambda: [home])
    monkeypatch.setattr(gitrepos, "repos_dir", lambda: home)
    first = home / "first"
    first.mkdir()
    git(first, "init", "-q")
    (first / ".gitattributes").write_text("a.txt filter=x diff=x merge=x\n")
    for file in ("a.txt", ".gitmessage", ".mine", ".mailmap2", ".git-blame-ignore-revs"):
        (first / file).write_text("")
    (first / "a.txt").write_text("a\n")
    git(first, "add", ".")
    git(first, "commit", "-qm", "first")
    git(home, "clone", "-q", "--bare", "first", "origin.git")
    git(home, "clone", "-q", "origin.git", "repo")
    (first / "a.txt").write_text("a\nnew\n")
    git(first, "commit", "-qam", "update")
    git(first, "push", "-q", str(home / "origin.git"), "main")
    repo = home / "repo"
    for key, value in SETTINGS[name].items():
        git(repo, "config", key, value.replace("{home}", str(home)).replace("{bin}", str(tools)))
    return repo


def _update(repo: Path) -> None:
    from app.gitrepos import service as gitrepos

    gitrepos.update(str(repo))
    assert (repo / "a.txt").read_text() == "a\nnew\n"
    (repo / "mine.txt").write_text("x")
    assert gitrepos.status(str(repo))["dirty"] is True
    gitrepos.save(str(repo), "mine")
    assert gitrepos.log(str(repo))[0]["message"] == "mine"


def _node(repo: Path) -> None:
    from app.workflows import nodes

    (repo / "a.txt").write_text("node\n")
    for sub, args in (("fetch", ""), ("status", ""), ("diff", ""), ("add", "a.txt"), ("commit", "-m x"), ("log", "-p -1"), ("push", "origin main:mine")):
        out = asyncio.run(nodes.node_git({"subcommand": sub, "args": args, "cwd": str(repo)}, {}))
        assert out["exit_code"] == 0, (sub, out)


def _team(repo: Path) -> None:
    from app.commander import team_git

    info = team_git.ensure_repo(str(repo), "t")
    wt, branch = team_git.create_item_worktree(str(repo), info, "t", 1)
    (Path(wt) / "a.txt").write_text("team\n")
    assert team_git.commit_all(wt, "work") is True
    assert team_git.merge_into_team(info, branch, "m")["merged"] is True
    assert team_git.team_numstat(info)["files"] == ["a.txt"]
    assert team_git.land(str(repo), info)["ok"] is True
    team_git.release(str(repo), "t")
    assert not Path(wt).exists()


def _audit(repo: Path) -> None:
    from app.board import scope_guard

    (repo / "a.txt").write_text("audit\n")
    assert scope_guard.audit(repo, ["docs/"]) == ["a.txt"]


USES = {"アプリの更新": _update, "git ノード": _node, "チーム": _team, "範囲の監査": _audit}


def measure(tmp_path: Path, monkeypatch, name: str) -> dict[str, str]:
    """使い方ごとに、動いたら空、止まったら理由。"""
    repo, out = _place(tmp_path, monkeypatch, name), {}
    for use, run in USES.items():
        git(repo, "-c", "filter.x.required=false", "-c", "submodule.recurse=false", "reset", "-q", "--hard", "origin/main")
        try:
            run(repo)
            out[use] = ""
        except Exception as exc:  # noqa: BLE001 - 断り方は使い方ごとに違う
            out[use] = str(exc) or type(exc).__name__
    return out


@pytest.mark.parametrize("name", SETTINGS)
def test_everyday_settings_work_as_before(tmp_path, monkeypatch, name):
    seen = measure(tmp_path.resolve(), monkeypatch, name)
    stopped = {use for use, reason in seen.items() if reason}
    assert stopped == (set(USES) if name in STOPPED else set()), seen


def test_the_list_is_whole():
    assert len(SETTINGS) == 39 and STOPPED <= set(SETTINGS)
