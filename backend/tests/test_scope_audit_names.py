"""担当範囲の監査は、ファイルの名前の書き方に惑わされない。

目的: 範囲の外を変えたファイルを漏らさず、範囲の中の普通の名前を外と言わない。
根拠: 2026-12-23 の再評価。git の出力を文字として受けると、名前の中の文字で行が分かれたり、引用符の付いた名前と照らしたりしていた。
対象: file:backend/app/board/scope_guard.py
評価: 名前の形ごとに、範囲の中と外を取り違えない。
"""
import subprocess

import pytest

from app.board import scope_guard


@pytest.fixture()
def work(tmp_path, monkeypatch):
    for key, value in {"HOME": str(tmp_path), "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}.items():
        monkeypatch.setenv(key, value)
    folder = tmp_path / "work"
    (folder / "src").mkdir(parents=True)
    (folder / "other").mkdir()
    for name in ("src/a.txt", "other/a.txt", "other/move.txt"):
        (folder / name).write_text(f"{name}\n" * 20)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "add", ".")
    git(folder, "commit", "-qm", "first")
    git(folder, "checkout", "-q", "-b", "task")
    return folder


def git(folder, *args):
    subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True)


NAMES = ["資料.txt", "a\rb.txt", "a\nb.txt", "a\tb.txt", 'a"b.txt', "a b.txt", "x -> y.txt", "a\u2028b.txt"]


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize("name", NAMES)
def test_names_are_compared_as_they_are(work, name, committed):
    for folder in ("src", "other"):
        (work / folder / name).write_text("x")
    if committed:
        git(work, "add", ".")
        git(work, "commit", "-qm", "x")
    assert scope_guard.audit(work, ["src/**"]) == [f"other/{name}"]


@pytest.mark.parametrize("committed", [True, False])
def test_a_file_taken_from_outside_is_told(work, committed):
    git(work, "mv", "other/move.txt", "src/move.txt")
    if committed:
        git(work, "commit", "-qm", "x")
    assert scope_guard.audit(work, ["src/**"]) == ["other/move.txt"]


@pytest.mark.parametrize("place", ["other -> src", "other/x -> src"])
def test_a_name_that_looks_like_a_move_is_told(work, place):
    (work / place).mkdir(parents=True)
    (work / place / "b.txt").write_text("x")
    assert scope_guard.audit(work, ["src/**"]) == [f"{place}/b.txt"]


# ---------------------------------------------------------------- 変更の段の判定（change_policy）も、同じ名前と中身を見る


@pytest.mark.parametrize("name", ["資料.txt", "a\rb.txt", "a\nb.txt", 'a"b.txt', "a b/c.txt", "x b"])
def test_the_change_gate_reads_names_and_lines_as_they_are(work, name):
    from app.maintenance import change_policy

    (work / "src" / name).parent.mkdir(exist_ok=True)
    (work / "src" / name).write_bytes(b"one\rtwo\n++ three\ndiff --git a/x b/x\n\xff\n")
    (work / "other" / "a.txt").unlink()
    git(work, "add", ".")
    git(work, "commit", "-qm", "x")
    found = change_policy.changed(work, "main", "HEAD")
    assert sorted(found) == sorted([f"src/{name}", "other/a.txt"])
    assert found[f"src/{name}"][:3] == ["one\rtwo", "++ three", "diff --git a/x b/x"] and len(found["other/a.txt"]) == 20


@pytest.mark.parametrize("back", [False, True])
def test_the_change_gate_reads_a_file_that_became_a_link(work, back):
    """ファイルの種類が変わると、git は 1 つの名前に差分を 2 つ出す。"""
    from app.maintenance import change_policy

    (work / "src" / "a.txt").unlink()
    (work / "src" / "a.txt").symlink_to("target")
    (work / "src" / "z.txt").write_text("last\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "x")
    found = _reverse(work, change_policy) if back else change_policy.changed(work, "main", "HEAD")
    assert len(found["src/a.txt"]) == 21 and "target" in found["src/a.txt"] and found["src/z.txt"] == ["last"]


def _reverse(work, change_policy):
    git(work, "checkout", "-q", "-b", "undo")
    git(work, "revert", "--no-edit", "HEAD")
    return change_policy.changed(work, "task", "undo")


def test_the_change_gate_does_not_follow_the_users_way_of_showing(work):
    """利用者の差分の見せ方の設定で、前のファイルに次のファイルの行が混ざらない。"""
    from app.maintenance import change_policy

    for key, value in {"diff.interHunkContext": "50", "diff.context": "9", "diff.noprefix": "true", "diff.renames": "copies"}.items():
        git(work, "config", key, value)
    rows = (work / "src" / "a.txt").read_text().splitlines()
    rows[2] = rows[9] = "new"
    (work / "src" / "a.txt").write_text("\n".join(rows) + "\n")
    (work / "src" / "b.txt").write_text("other\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "x")
    found = change_policy.changed(work, "main", "HEAD")
    assert {name: sorted(lines) for name, lines in found.items()} == {"src/a.txt": ["new", "new", "src/a.txt", "src/a.txt"], "src/b.txt": ["other"]}
