"""チームの作業場所を git の束で渡す・受け取る部分の試験（docs/remote-teams.md）。

目的: ほかの機械へ任せるとき、利用者の作業場所を 1 つも変えずに今の姿を送り、戻ってきた束は信じない物として確かめてから入れる。
評価: 本物の git で、束を作る前後の status・HEAD・index の中身（バイトまで）・stash が同じこと。悪い束（別の ref・壊れた中身・.git・外へのリンク・
submodule・つながらない履歴・頭の改ざん）が、どれも本物のリポジトリに何も残さずに断られること。
対象: file:backend/app/commander/team_bundle.py
根拠: 2026-12-27 利用者「Mac で開始した AI アシスタントの作業も、ネクサークを使いたい」と docs/remote-teams.md の約束。
"""
from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from app.commander import team_bundle, team_git
from app.commander.team_git import GitError
from app.commander.teams import TeamError

TEAM = "t0a1b2c3d"
OTHER = "t99999999"


def git(cwd: Path | str, *args: str, given: str | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, input=given).stdout


@pytest.fixture()
def work(tmp_path, monkeypatch) -> Path:
    for key, value in {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(key, value)
    path = tmp_path / "work"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    (path / "a.txt").write_text("a\n")
    (path / "b.txt").write_text("b\n")
    (path / ".gitignore").write_text("*.log\n")
    git(path, "add", ".")
    git(path, "commit", "-qm", "first")
    return path


@pytest.mark.parametrize("history", [True, False])
def test_a_change_in_the_same_second_as_the_commit_is_not_missed(work, history):
    """目的: コミットと同じ 1 秒の間に、同じ大きさで書き換えたファイルも、変わったと分かること（古い中身を、ほかの機械で動かさない）。
    評価: ファイルと index の更新時刻を同じ秒にそろえ、中身だけを替えて姿を取る。取った姿の中身が新しい。利用者の index は 1 バイトも変わらない。
    対象: team_bundle.snapshot（index の写しの更新時刻）。根拠: 2027-01-02 test_work_run の「2 回目は差分だけを送る」が、1 度だけ「何も送らない」で落ちた。"""
    git(work, "config", "core.trustCtime", "false")          # ctime は試験で決められないので、更新時刻だけで比べさせる
    then = (time.time_ns() // 10**9 - 10) * 10**9
    os.utime(work / "a.txt", ns=(then, then))
    git(work, "add", "a.txt")
    (work / "a.txt").write_text("A\n")
    index = work / ".git" / "index"
    os.utime(work / "a.txt", ns=(then, then))
    os.utime(index, ns=(then, then))
    before = index.read_bytes()
    snap = team_bundle.snapshot(work, TEAM, history=history)
    assert git(work, "show", f"{snap.commit}:a.txt") == "A\n"
    assert index.read_bytes() == before


def _bundle(repo: Path, tmp: Path, ref: str, *more: str) -> Path:
    out = tmp / "x.bundle"
    git(repo, "bundle", "create", "-q", "--version=2", str(out), ref, *more)
    return out


class Lender:
    """貸す側の代わり: 控えへ受けて取り出し、チームのブランチに 1 つコミットして束を返す。"""

    def __init__(self, tmp: Path, work: Path) -> None:
        self.tmp, self.work = tmp, work
        self.store, self.dest = tmp / "store.git", tmp / "lent"
        self.ref = team_bundle.base_ref(TEAM)

    def take(self, snap: team_bundle.Snapshot, have: str = "") -> None:
        out = self.tmp / "send.bundle"
        team_bundle.pack(self.work, self.ref, out, have=have)
        team_bundle.keep(self.store, out, ref=self.ref, base=snap.commit)
        team_bundle.checkout(self.store, self.dest, ref=self.ref, branch=snap.branch)

    def commit(self, change) -> str:
        if git(self.dest, "branch", "--show-current").strip() != f"nexarch/{OTHER}":
            git(self.dest, "checkout", "-q", "-b", f"nexarch/{OTHER}")
        change(self.dest)
        git(self.dest, "add", "-A")
        git(self.dest, "commit", "-qm", "team")
        return git(self.dest, "rev-parse", "HEAD").strip()

    def back(self, have: str) -> Path:
        out = self.tmp / "back.bundle"
        team_bundle.pack(self.dest, f"refs/heads/nexarch/{OTHER}", out, have=have)
        return out


def _receive(work: Path, bundle: Path, snap, head: str, known: str = "") -> None:
    team_bundle.receive(work, TEAM, bundle, ref=f"refs/heads/nexarch/{OTHER}", head=head, base=snap.commit, known=known)


def test_snapshot_leaves_the_workspace_exactly_as_it_was(work):
    (work / "a.txt").write_text("staged\n")
    git(work, "stash", "push", "-q")
    (work / "a.txt").write_text("staged\n")
    git(work, "add", "a.txt")
    (work / "a.txt").write_text("staged and edited\n")          # index と作業中のファイルで中身が違う
    (work / "b.txt").unlink()
    (work / "new 日本語.txt").write_text("new\n")
    (work / "debug.log").write_text("ignored\n")
    (work / "__pycache__").mkdir()
    (work / "__pycache__" / "x.pyc").write_text("x")

    def look() -> tuple:
        return (git(work, "status", "--porcelain=v2", "--branch"), git(work, "rev-parse", "HEAD"), git(work, "stash", "list"), git(work, "branch", "-a"),
                (work / ".git" / "index").read_bytes(), (work / ".git" / "info" / "exclude").read_text(), (work / "a.txt").read_text())

    before = look()
    index = (work / ".git" / "index").read_bytes()
    snap = team_bundle.snapshot(work, TEAM)
    assert (work / ".git" / "index").read_bytes() == index
    assert look() == before
    assert snap.uncommitted and snap.branch == "main" and snap.left_out == []
    names = git(work, "-c", "core.quotepath=off", "ls-tree", "-r", "--name-only", snap.commit).split("\n")[:-1]
    assert sorted(names) == [".gitignore", "a.txt", "new 日本語.txt"]             # 無視・生成物は入らず、消した物は消えている
    assert git(work, "show", f"{snap.commit}:a.txt") == "staged and edited\n"
    assert git(work, "rev-parse", f"{snap.commit}^") == git(work, "rev-parse", "HEAD")
    assert team_bundle.snapshot(work, TEAM).commit == snap.commit                    # 同じ姿なら同じコミット


def test_clean_workspace_sends_head_itself(work):
    snap = team_bundle.snapshot(work, TEAM)
    assert not snap.uncommitted and snap.commit == git(work, "rev-parse", "HEAD").strip()


def test_untracked_things_that_cannot_travel_are_named_and_tracked_ones_stop(work):
    (work / "out").symlink_to("/etc")
    (work / "up").symlink_to("../work/a.txt")
    (work / "in").symlink_to("a.txt")
    (work / "nested").mkdir()
    git(work / "nested", "init", "-q")
    (work / "nested" / "f").write_text("f")
    git(work / "nested", "add", ".")
    git(work / "nested", "commit", "-qm", "n")
    snap = team_bundle.snapshot(work, TEAM)
    assert sorted(item.split("（")[0] for item in snap.left_out) == ["nested/", "out", "up"]
    names = git(work, "ls-tree", "-r", "--name-only", snap.commit)
    assert "in\n" in names and "out" not in names and "nested" not in names
    git(work, "add", "-f", "out")                            # git に入っている物は、抜くと取り込むときに消えるので断る
    git(work, "commit", "-qm", "link")
    with pytest.raises(GitError, match="out"):
        team_bundle.snapshot(work, TEAM)


@pytest.mark.parametrize("name,target,leaves", [
    ("a", "b", False), ("d/a", "../b", False), ("d/a", "../../b", True), ("a", "/etc", True), ("a", "..", True), ("a", "x/../../y", True),
    ("d/e/a", "../..", False), ("a", "d/l/../x", True), ("a", ".git/config", True), ("d/a", "../.GIT/hooks", True), ("a", "", True), ("a", "./b", False)])
def test_links_that_leave_the_workspace(name, target, leaves):
    assert team_bundle._leaves(name, target) is leaves  # noqa: SLF001


def test_halfway_merge_detached_and_shallow_are_refused(work, tmp_path):
    git(work, "checkout", "-qb", "other")
    (work / "a.txt").write_text("other\n")
    git(work, "commit", "-qam", "o")
    git(work, "checkout", "-q", "main")
    (work / "a.txt").write_text("main\n")
    git(work, "commit", "-qam", "m")
    subprocess.run(["git", "merge", "other"], cwd=work, capture_output=True, check=False)
    with pytest.raises(GitError, match="途中のマージ"):
        team_bundle.snapshot(work, TEAM)
    git(work, "merge", "--abort")
    git(work, "clone", "-q", "--depth=1", f"file://{work}", str(tmp_path / "thin"))
    with pytest.raises(GitError, match="shallow"):
        team_bundle.snapshot(tmp_path / "thin", TEAM)
    git(work, "checkout", "-q", "--detach")
    with pytest.raises(GitError, match="分離"):
        team_bundle.snapshot(work, TEAM)


def test_secrets_are_named_even_in_the_past(work):
    (work / ".env.example").write_text("KEY=\n")
    team_bundle.check_contents(work, team_bundle.snapshot(work, TEAM).commit, local_only=False)          # 書き方の見本は送れる
    (work / "deep").mkdir()
    (work / "deep" / ".env").write_text("KEY=1\n")
    with pytest.raises(GitError, match="deep/.env"):
        team_bundle.check_contents(work, team_bundle.snapshot(work, TEAM).commit, local_only=False)
    git(work, "add", "-A")
    git(work, "commit", "-qm", "oops")
    git(work, "rm", "-q", "deep/.env")
    git(work, "commit", "-qm", "removed")
    with pytest.raises(GitError, match="過去のコミット.*deep/.env"):
        team_bundle.check_contents(work, team_bundle.snapshot(work, TEAM).commit, local_only=False)


def test_protected_documents_go_only_to_closed_teams(work, monkeypatch):
    from app.commander import team_attachments
    from app.knowledge import store

    (work / "standard.pdf").write_bytes(b"%PDF protected")
    commit = team_bundle.snapshot(work, TEAM).commit
    team_bundle.check_contents(work, commit, local_only=False)                           # 知識に無い物は、そのまま送れる
    monkeypatch.setattr(store, "known_blobs", lambda digests: set(digests))
    monkeypatch.setattr(team_attachments, "_knowledge_blob_protected", lambda path: True)
    with pytest.raises(TeamError, match="standard.pdf"):
        team_bundle.check_contents(work, commit, local_only=False)
    team_bundle.check_contents(work, commit, local_only=True)


def test_round_trip_then_only_the_missing_part(work, tmp_path):
    (work / "a.txt").write_text("not committed\n")
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    assert (lender.dest / "a.txt").read_text() == "not committed\n" and git(lender.dest, "status", "--porcelain") == ""
    assert git(lender.dest, "branch", "--format=%(refname)") == "refs/heads/main\n"
    head = lender.commit(lambda d: (d / "made.txt").write_text("made\n"))
    before = git(work, "status", "--porcelain"), (work / ".git" / "index").read_bytes()
    _receive(work, lender.back(snap.commit), snap, head)
    assert git(work, "rev-parse", f"nexarch/{TEAM}").strip() == head
    assert (git(work, "status", "--porcelain"), (work / ".git" / "index").read_bytes()) == before
    second = lender.commit(lambda d: (d / "made.txt").write_text("again\n"))
    _receive(work, lender.back(head), snap, second, known=head)
    assert git(work, "show", f"nexarch/{TEAM}:made.txt") == "again\n"
    # 次に任せるときは、変わった分だけの束で足りる。相手が無くしていたら、足りないと分かる
    (work / "b.txt").write_text("later\n")
    later = team_bundle.snapshot(work, TEAM)
    lender.take(later, have=snap.commit)
    assert (lender.dest / "b.txt").read_text() == "later\n"
    with pytest.raises(team_bundle.MissingBase):
        team_bundle.keep(tmp_path / "empty.git", tmp_path / "send.bundle", ref=lender.ref, base=later.commit)
    with pytest.raises(team_bundle.MissingBase):
        team_bundle.keep(tmp_path / "empty.git", None, ref=lender.ref, base=later.commit)


def test_landing_brings_only_what_the_team_changed(work, tmp_path):
    (work / "a.txt").write_text("one\ntwo\nthree\nfour\nfive\nmine\n")
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    head = lender.commit(lambda d: (d / "a.txt").write_text("ONE\ntwo\nthree\nfour\nfive\nmine\n"))
    _receive(work, lender.back(snap.commit), snap, head)
    info = {"enabled": True, "base_branch": "main", "team_branch": f"nexarch/{TEAM}", "base_commit": snap.commit}
    counted = team_git.team_numstat(info, str(work))
    assert (counted["files"], counted["added"], counted["removed"]) == (["a.txt"], 1, 1)       # 利用者の未コミットの変更は数えない
    assert "未コミット" in team_git.land(str(work), info)["message"]                    # 今までと同じ確かめ
    (work / "a.txt").write_text("one\ntwo\nthree\nfour\nfive\nchanged later\n")           # 任せた後に自分でも直した
    git(work, "commit", "-qam", "mine")
    assert team_git.land(str(work), info)["ok"]
    assert (work / "a.txt").read_text() == "ONE\ntwo\nthree\nfour\nfive\nchanged later\n"
    assert git(work, "status", "--porcelain") == "" and git(work, "merge-base", "--is-ancestor", head, "HEAD") == ""


def test_landing_says_which_file_conflicts_and_changes_nothing(work, tmp_path):
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    head = lender.commit(lambda d: (d / "a.txt").write_text("team\n"))
    _receive(work, lender.back(snap.commit), snap, head)
    (work / "a.txt").write_text("mine\n")
    git(work, "commit", "-qam", "mine")
    before = git(work, "rev-parse", "HEAD")
    done = team_git.land(str(work), {"enabled": True, "base_branch": "main", "team_branch": f"nexarch/{TEAM}", "base_commit": snap.commit})
    assert not done["ok"] and "a.txt" in done["message"]
    assert git(work, "rev-parse", "HEAD") == before and (work / "a.txt").read_text() == "mine\n" and git(work, "status", "--porcelain") == ""


def test_receive_never_drops_commits_added_here(work, tmp_path):
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    head = lender.commit(lambda d: (d / "made.txt").write_text("made\n"))
    git(work, "branch", f"nexarch/{TEAM}")
    with pytest.raises(GitError, match="変わっています"):
        _receive(work, lender.back(snap.commit), snap, head)
    git(work, "checkout", "-q", f"nexarch/{TEAM}")
    with pytest.raises(GitError, match="開いている間"):
        _receive(work, lender.back(snap.commit), snap, head, known=snap.commit)


# ---------------------------------------------------------------- 悪い束

def _hash(repo: Path, content: str) -> str:
    return git(repo, "hash-object", "-w", "--stdin", given=content).strip()


def _tree_with(repo: Path, mode: str, name: str, oid: str) -> str:
    """git が作らせない名前も書ける tree（1 項目）。"""
    raw = f"{mode} {name}\0".encode() + bytes.fromhex(oid)
    return subprocess.run(["git", "hash-object", "-w", "-t", "tree", "--literally", "--stdin"], cwd=repo, input=raw, check=True,
                          capture_output=True).stdout.decode().strip()


def test_bad_bundles_leave_nothing_behind(work, tmp_path):
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    repo, ref = lender.dest, f"refs/heads/nexarch/{OTHER}"
    good = lender.commit(lambda d: (d / "made.txt").write_text("made\n"))
    raw = lender.back(snap.commit).read_bytes()
    before = {str(p) for p in (work / ".git").rglob("*")}

    def refused(expect: str, bundle: Path, head: str = good) -> None:
        with pytest.raises(GitError, match=expect or None):
            _receive(work, bundle, snap, head)
        assert {str(p) for p in (work / ".git").rglob("*")} == before, expect            # 中身も ref も増えない

    def written(data: bytes) -> Path:
        (tmp_path / "made").write_bytes(data)
        return tmp_path / "made"

    git(repo, "branch", "evil")
    refused("決めた物と違う", _bundle(repo, tmp_path, "refs/heads/evil", f"^{snap.commit}"))
    refused("決めた物と違う", _bundle(repo, tmp_path, ref, "refs/heads/evil", f"^{snap.commit}"))
    refused("決めた物と違う", written(raw), snap.commit[::-1])
    refused("コミットの形", written(raw), "--upload-pack=x")
    refused("形が違います", written(b"PK\x03\x04 not a bundle\n\n"))
    refused("形が違います", written(raw.split(b"\n\n")[0]))
    refused("失敗しました", written(raw[:-40] + bytes(40)))                                # 中身が壊れている
    refused("失敗しました", written(raw[:-60]))                                            # 途中で切れている
    refused("前提のコミット", written(raw.replace(f"-{snap.commit}".encode(), b"-" + b"1" * 40)))
    # 外へのリンク・.git を指すリンク・submodule・.git という名前（git の道具では作れない物は手で書く）
    for mode, name, oid, expect in (("120000", "leak", _hash(repo, "/etc/passwd"), "外を指すリンク"), ("120000", "up", _hash(repo, "../x"), "外を指すリンク"),
                                    ("120000", "hooks", _hash(repo, ".git/hooks"), "外を指すリンク"), ("160000", "sub", good, "submodule"),
                                    ("100644", ".git", _hash(repo, "[core]\n"), ""), ("100644", ".GIT", _hash(repo, "[core]\n"), ""),
                                    ("100644", "git~1", _hash(repo, "[core]\n"), ""), ("100644", "..", _hash(repo, "x"), "")):
        evil = git(repo, "commit-tree", _tree_with(repo, mode, name, oid), "-p", good, "-m", "evil").strip()
        git(repo, "update-ref", ref, evil)
        refused(expect, lender.back(snap.commit), evil)


def test_history_that_does_not_start_from_the_snapshot_is_refused(work, tmp_path):
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    good = lender.commit(lambda d: (d / "made.txt").write_text("made\n"))
    ref = f"refs/heads/nexarch/{OTHER}"
    orphan = git(lender.dest, "commit-tree", f"{good}^{{tree}}", "-m", "orphan").strip()
    git(lender.dest, "update-ref", ref, orphan)
    with pytest.raises(GitError, match="始まっていません"):
        _receive(work, _bundle(lender.dest, tmp_path, ref), snap, orphan)
    assert git(work, "branch", "--format=%(refname:short)") == "main\n"


def test_limits_and_hooks(work, tmp_path, monkeypatch):
    snap = team_bundle.snapshot(work, TEAM)
    lender = Lender(tmp_path, work)
    lender.take(snap)
    head = lender.commit(lambda d: (d / "made.txt").write_text("made\n"))
    marker = tmp_path / "ran"
    for repo in (work, lender.dest):                         # 持ち込まれたフックは動かない
        (repo / ".git" / "hooks").mkdir(exist_ok=True)
        for name in ("post-checkout", "reference-transaction", "post-update"):
            hook = repo / ".git" / "hooks" / name
            hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
            os.chmod(hook, 0o755)
    bundle = lender.back(snap.commit)
    monkeypatch.setattr(team_bundle, "BUNDLE_MAX", 10)
    with pytest.raises(GitError, match="大きすぎ"):
        _receive(work, bundle, snap, head)
    with pytest.raises(GitError, match="大きすぎ"):
        team_bundle.pack(work, lender.ref, tmp_path / "big")
    assert not (tmp_path / "big").exists()
    monkeypatch.setattr(team_bundle, "BUNDLE_MAX", 1024 ** 2)
    monkeypatch.setattr(team_bundle, "FILES_MAX", 1)
    with pytest.raises(GitError, match="多すぎ"):
        _receive(work, bundle, snap, head)
    monkeypatch.setattr(team_bundle, "FILES_MAX", 100)
    _receive(work, bundle, snap, head)
    team_bundle.snapshot(work, TEAM)
    team_bundle.checkout(lender.store, tmp_path / "again", ref=lender.ref, branch="main")
    assert not marker.exists()
    team_bundle.forget(work, TEAM)
    assert git(work, "for-each-ref", "refs/nexarch") == ""
