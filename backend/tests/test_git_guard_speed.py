"""git の守りの調べ物を減らしても、書き換えを見落とさない。

目的: 変わっていない設定と索引のために git を何度も起こさない。一方で、更新時刻や大きさが同じでも、中身が変われば必ず気づく。
根拠: 2026-12-23 の再評価。git 1 回ごとの調べ物が増え、status が 14ms から 104ms、サブモジュールのあるチームの 1 周が 0.5 秒から 14 秒になった。
更新時刻と大きさで控える案は、同じ長さで書き換えて時刻を戻すと抜けた。中身そのものを鍵にする。
対象: file:backend/app/security/git_guard.py, file:backend/app/workflows/git_node.py
評価: 起こした git の数を数える（時間は機械で変わるため）。書き換えの手ごとに、断りが出る。
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app.security import git_guard
from tests.test_git_guard import git, node, ok, repo, space  # noqa: F401 - fixture


@pytest.fixture()
def calls(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = git_guard.ask

    def ask(cwd, *args, **more):
        seen.append(" ".join(args))
        return real(cwd, *args, **more)

    monkeypatch.setattr(git_guard, "ask", ask)
    return seen


def _submodules(space: Path, repo: Path, count: int) -> None:
    for number in range(count):
        git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(space / "root" / "origin.git"), f"m{number}")
    git(repo, "commit", "-qm", "subs")


def test_an_unchanged_repository_is_asked_once_per_command(space, repo, calls):
    ok(repo, "status")
    calls.clear()
    ok(repo, "status")
    assert len(calls) == 1, calls
    calls.clear()
    git_guard.command(repo, "status")
    assert len(calls) == 1, calls


def test_submodules_cost_one_question_each(space, repo, calls):
    _submodules(space, repo, 3)
    git_guard.command(repo, "status")
    calls.clear()
    git_guard.command(repo, "status")
    assert len(calls) == 4, calls            # 自分とサブモジュール 3 つ


def _keep_times(path: Path, text: str) -> None:
    """同じ長さで中身だけを替え、更新時刻も戻す。"""
    before = path.stat()
    assert len(text.encode()) == before.st_size
    path.write_text(text)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert (path.stat().st_mtime_ns, path.stat().st_size) == (before.st_mtime_ns, before.st_size)


def _stopped(repo: Path) -> None:
    with pytest.raises(git_guard.UnsafeRepository):
        git_guard.command(repo, "status")


def test_a_rewrite_that_keeps_the_time_and_the_size_is_seen(repo):
    git(repo, "config", "filter.x.harmle", "/tmp/x")
    git_guard.command(repo, "status")
    config = repo / ".git" / "config"
    text = config.read_text()
    for _again in range(3):
        _keep_times(config, text.replace("harmle", "smudge"))
        _stopped(repo)
        _keep_times(config, text)
        git_guard.command(repo, "status")


def test_a_change_only_in_an_included_file_is_seen(space, repo):
    more, deeper = space / "root" / "more", space / "root" / "deeper"
    deeper.write_text("[filter \"x\"]\n\tharmle = /tmp/x\n")
    more.write_text(f"[include]\n\tpath = {deeper}\n")
    git(repo, "config", "include.path", str(more))
    git_guard.command(repo, "status")
    _keep_times(deeper, deeper.read_text().replace("harmle", "smudge"))
    _stopped(repo)
    deeper.unlink()
    git_guard.command(repo, "status")
    deeper.symlink_to(space / "outside" / "secret.txt")          # 取り込み先を開けるかの判断は、控えない
    _stopped(repo)


def test_a_swapped_link_or_folder_is_seen(space, repo):
    good, bad, link = (space / "root" / name for name in ("good", "bad", "link"))
    good.write_text("[user]\n\tname = t\n")
    bad.write_text("[filter \"x\"]\n\tsmudge = /tmp/x\n")
    link.symlink_to(good)
    git(repo, "config", "include.path", str(link))
    git_guard.command(repo, "status")
    link.unlink()
    link.symlink_to(bad)
    _stopped(repo)
    link.unlink()
    link.symlink_to(good)
    git_guard.command(repo, "status")
    (repo / ".git").rename(repo.parent / "aside")               # .git ごと、別のリポジトリへ替える
    git(repo, "init", "-q")
    git(repo, "config", "filter.x.smudge", "/tmp/x")
    _stopped(repo)


@pytest.mark.parametrize("version", ["2", "4", "split"])
def test_a_submodule_added_with_the_index_time_kept_is_seen(space, repo, version):
    git(repo, "update-index", "--split-index" if version == "split" else f"--index-version={version}")
    git_guard.command(repo, "status")
    index = repo / ".git" / "index"
    before = index.stat()
    inner = repo / "inner"
    inner.mkdir()
    git(inner, "init", "-q")
    git(inner, "commit", "-q", "--allow-empty", "-m", "x")
    git(inner, "config", "filter.x.smudge", "/tmp/x")
    git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "inner")
    os.utime(index, ns=(before.st_atime_ns, before.st_mtime_ns))
    _stopped(repo)


def test_a_folder_name_with_a_line_break_does_not_hide_the_settings(space):
    odd = space / "root" / "a\nb"
    odd.mkdir()
    git(odd, "init", "-q")
    git(odd, "config", "filter.x.smudge", "/tmp/x")
    _stopped(odd)


@pytest.mark.parametrize("name", ["config", "index"])
def test_a_pipe_in_place_of_a_file_does_not_hang(repo, name, monkeypatch):
    monkeypatch.setattr(git_guard, "TIMEOUT", 2)
    place = repo / ".git" / name
    place.unlink()
    os.mkfifo(place)
    _stopped(repo)


def test_the_text_conversion_cache_is_not_a_program(repo):
    git(repo, "config", "diff.x.cachetextconv", "true")
    ok(repo, "status")
    assert git_guard.runs_command("diff.x.textconv", "x") and not git_guard.runs_command("diff.x.cachetextconv", "true")


def test_the_remembered_settings_hold_only_that_file(space, repo):
    """控えるのは、そのファイルに書いてある事だけ。取り込み先の中身まで一緒に控えると、取り込み先を直しても古い答えのままになる。"""
    more = space / "root" / "more"
    more.write_text("[filter \"x\"]\n\tsmudge = /tmp/x\n")
    git(repo, "config", "include.path", str(more))
    _stopped(repo)
    more.write_text("[user]\n\tname = t\n")
    git_guard.command(repo, "status")
    assert not [key for key, _value in git_guard._parse((repo / ".git" / "config").read_bytes()) if key == "user.name"]
