"""OpenCode の箱の /tmp（data/sandboxes/project-tmp）の自動の片付け。実際の置き場は触らず、一時の置き場だけで確かめる。

目的: 使われていない下書き（作業場所が消えた・7 日使われない・試験の一時）だけを消し、使われているものと外のものは消さないこと。
根拠: 2026-11-29 本番の置き場 67 個・12.9 GiB（大半は箱の中の pytest-of-*）が溜まっていた。
"""
import os
import time
from pathlib import Path

from app.maintenance import project_tmp, service

DAY = 86400


def _make(base: Path, name: str, *, idle_days: float, origin: Path | None = None, pytest_dir: bool = False) -> Path:
    folder = base / name
    folder.mkdir(parents=True)
    (folder / "scratch.txt").write_text("x" * 1000)
    if pytest_dir:
        (folder / "pytest-of-souten" / "pytest-1").mkdir(parents=True)
        (folder / "pytest-of-souten" / "pytest-1" / "big.bin").write_bytes(b"0" * 5000)
    if origin is not None:
        (folder / ".origin").write_text(str(origin))
    stamp = time.time() - idle_days * DAY
    for path in [*folder.rglob("*"), folder]:
        os.utime(path, (stamp, stamp))
    return folder


def test_cleanup_deletes_only_unused_scratch_and_keeps_live_projects(tmp_path):
    """目的: 消す条件（作業場所が消えた・7 日使われない・試験の一時だけ）を満たすものだけを消し、使われているものは残すこと。
    根拠: 2026-11-29 本番の下書きの置き場 67 個・12.9 GiB（大半は箱の中の pytest-of-*）。自動で片付ける。"""
    base = tmp_path / "project-tmp"
    base.mkdir()
    alive = tmp_path / "alive-project"
    alive.mkdir()
    _make(base, "gone-origin", idle_days=1.5, origin=tmp_path / "removed-worktree")      # 作業場所が消えた → 消す
    _make(base, "gone-but-recent", idle_days=0.2, origin=tmp_path / "removed-worktree")  # 消えたが最近使われた → 残す
    _make(base, "stale-legacy", idle_days=9)                                              # origin 不明・7 日超 → 消す
    _make(base, "alive-old", idle_days=3, origin=alive, pytest_dir=True)                   # 生きている・古い → pytest だけ消す
    _make(base, "alive-new", idle_days=0.1, origin=alive, pytest_dir=True)                 # 最近 → 触らない
    _make(base, "in-use", idle_days=30)                                                    # 古いが動いている箱が使っている → 残す
    result = project_tmp.run(base, busy={"in-use"})
    left = sorted(p.name for p in base.iterdir())
    assert left == ["alive-new", "alive-old", "gone-but-recent", "in-use"]
    assert (base / "alive-old" / "scratch.txt").exists() and not (base / "alive-old" / "pytest-of-souten").exists()
    assert (base / "alive-new" / "pytest-of-souten").exists()
    assert result["deleted"] == 2 and result["trimmed"] == 1
    assert alive.exists()                                                                  # プロジェクト自身には触らない
    assert project_tmp.run(base, busy={"in-use"})["deleted"] == 0                          # 2 回目は何もしない（冪等）


def test_plan_is_read_only_and_symlinks_are_not_followed(tmp_path):
    """目的: plan は何も消さない。置き場の中のリンクは辿らず、root の外を消さない。"""
    base = tmp_path / "project-tmp"
    base.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    link = base / "linked"
    link.symlink_to(outside, target_is_directory=True)
    _make(base, "old", idle_days=20)
    (base / "old" / "escape").symlink_to(outside, target_is_directory=True)
    stamp = time.time() - 20 * DAY
    os.utime(base / "old" / "escape", (stamp, stamp), follow_symlinks=False)
    os.utime(base / "old", (stamp, stamp))
    before = sorted(p.name for p in base.iterdir())
    actions = {row["name"]: row["action"] for row in project_tmp.plan(base, busy=set())}
    assert sorted(p.name for p in base.iterdir()) == before and actions == {"old": "delete"}
    project_tmp.run(base, busy=set())
    assert (outside / "keep.txt").exists() and link.is_symlink()


def test_mark_used_records_origin_once_and_task_is_registered(tmp_path):
    folder = tmp_path / "f"
    folder.mkdir()
    project_tmp.mark_used(folder, Path("/a/b"))
    project_tmp.mark_used(folder, Path("/c/d"))
    assert (folder / ".origin").read_text() == "/a/b" and (folder / ".last-used").exists()
    assert "clean_project_tmp" in service.TASKS


def test_a_folder_owned_by_the_box_does_not_stop_the_cleanup(tmp_path, monkeypatch):
    """目的: 箱の中の番号が持ち主のフォルダが 1 つあっても、片付け全体が止まらず、それも消えること。
    評価: 権限を変えられず消せないフォルダに見せた置き場で、例外が出ず、箱の uid の名前空間で消す命令が 1 回出る。
    対象: project_tmp.drop。根拠: 2027-01-01 GitHub の Ubuntu（古い podman）で PermissionError になった。"""
    from types import SimpleNamespace

    keep = tmp_path / "demo-1"
    (keep / ".cache" / "work" / "work").mkdir(parents=True)
    asked = []

    def refuse(*_args, **_kw):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(type(keep), "chmod", refuse)
    monkeypatch.setattr(project_tmp, "shutil", SimpleNamespace(rmtree=lambda *_a, **_kw: None))
    monkeypatch.setattr(project_tmp.host, "tool", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(project_tmp, "subprocess", SimpleNamespace(run=lambda argv, **_kw: asked.append(argv), SubprocessError=OSError))
    project_tmp.drop(keep)
    assert asked == [["/usr/bin/podman", "unshare", "rm", "-rf", str(keep)]]
