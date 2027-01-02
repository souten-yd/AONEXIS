"""Nexarch の箱の成果物の保管を全部の箱へ広げ、担い手どうしの受け渡し道（/team-outputs）を足した（2026-12-05）。

目的:
- review・explore（読むだけ）とチームリーダーの箱でも、成果物（.codex/generated_images と担い手が明示した出力のフォルダ）が
  片付けの前にチームの保管へ写る。以前は tools_mcp があり readonly でない担い手だけで、review の絵は消えた。
  鍵・ログインの写し・リンクは写さない。明示した出力のフォルダは絶対パス・..・ログインの置き場を拒む。
- チームの保管は後の担い手の箱へ /team-outputs として「読むだけ」で見える（書ける役でも書けない）。
- 結果に保管の一覧が載り、blocked でも summary に道と一覧が書かれる。Project Lab のチームの画面から取り出せる（一覧にあるものだけ）。
評価: 実ファイルで写しを確かめ、podman の argv で mount の mode を確かめ、_finalize の結果を読む。
対象: file:backend/app/maintenance/cli_box.py, file:backend/app/commander/team_runner.py, file:backend/app/commander/team_leader.py, file:backend/app/project_lab/team_view.py
根拠: 2026-12-05 チーム t3167d30d（review と確かめの箱の絵が消え、implement へ渡す道が無かった）。
隔離テストは env -u CONTROL_DECK_CONFIG で流す。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.commander import team_leader, team_runner, teams
from app.maintenance import cli_box, sandbox
from app.maintenance.cli_box import Run as RealRun
from tests.test_commander_team_t3a import env  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401
from tests.test_commander_team_t3c import call, get_team, mk_leader_team


def ANYONE(_owner): return True                    # 見せてよい人の決まり（security/deps.py の sight）は tests/test_owned_shells_and_teams.py が見る


@pytest.fixture(autouse=True)
def _exe(monkeypatch):
    from app.commander import accounts

    monkeypatch.setattr(accounts, "executable_path", lambda cli: f"/opt/bin/{cli.id}")


def _launch(tmp_path, **kw):
    from tests.conftest import _FakeBoxRun

    team_runner.build_launch({"cli": "codex", "account": "default"}, "x", tmp_path, tmp_path / "last", **kw)
    return _FakeBoxRun.last


def test_readonly_reviewer_and_leader_boxes_also_keep_outputs(tmp_path, monkeypatch):
    monkeypatch.setattr(teams, "outputs_dir", lambda tid: tmp_path / "store" / tid)
    review = _launch(tmp_path, readonly=True, tools_mcp={"owner": 1, "team": "tq", "task": 3, "readonly": True}, outputs_for=("tq", 3))
    assert review.keep_to.parent == tmp_path / "store" / "tq" and review.keep_to.name.startswith("task3-")
    assert review.team_outputs == tmp_path / "store" / "tq"
    leader = _launch(tmp_path, mcp={"url": "http://x/api", "token": "t"}, outputs_for=("tq", 0))
    assert leader.keep_to.name.startswith("task0-") and leader.team_outputs == tmp_path / "store" / "tq"


def test_box_without_team_is_unchanged(tmp_path):
    run = _launch(tmp_path)
    assert getattr(run, "keep_to", None) is None and getattr(run, "team_outputs", None) is None


def test_rescue_copies_explicit_output_dirs_but_not_secrets_or_links(tmp_path):
    home = tmp_path / "h"
    (home / "out").mkdir(parents=True)
    (home / "out" / "a.png").write_bytes(b"p")
    (home / ".codex").mkdir()
    (home / ".codex" / "auth.json").write_text("secret", encoding="utf-8")
    (home / "out" / "l").symlink_to(tmp_path)
    fake = SimpleNamespace(keep_to=tmp_path / "k", home=home, extra_outputs=("out", ".codex", "../x", "/etc", ".ssh", ".claude/x"))
    assert RealRun.rescue_outputs(fake) == 1
    assert (tmp_path / "k" / "out" / "a.png").exists() and not (tmp_path / "k" / ".codex").exists()


def test_safe_output_dirs_rules():
    assert cli_box.safe_output_dirs(["out", "a/b", ".codex/generated_images", ".codex", "..", "a/../b", "/abs", ".ssh/x", ""]) \
        == ["out", "a/b", ".codex/generated_images"]


def test_team_outputs_is_mounted_read_only_in_box_argv(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    argv = sandbox.container_argv(["true"], workdir=tmp_path, writable=[tmp_path], ro_binds=[(store, Path("/team-outputs"))])
    assert f"{store}:/team-outputs:ro" in argv and not any(a.endswith("/team-outputs:rw") for a in argv)


def test_task_notes_and_leader_prompt_mention_handoff():
    for readonly in (True, False):
        assert "/team-outputs" in team_runner.task_notes(readonly, "implement")
    assert "/team-outputs" in team_leader.PROMPT


def test_list_outputs_skips_links_and_text_lists_paths(env, tmp_path):  # noqa: F811
    team = teams.create_team("保管")
    root = teams.outputs_dir(team["id"])
    (root / "task2-x").mkdir(parents=True)
    (root / "task2-x" / "a.png").write_bytes(b"12345")
    (root / "task2-x" / "l.png").symlink_to(tmp_path)
    rows = teams.list_outputs(team["id"])
    assert rows == [{"path": "task2-x/a.png", "size": 5}]
    text = teams.outputs_text(team["id"])
    assert str(root) in text and "/team-outputs" in text and "task2-x/a.png" in text
    assert teams.list_outputs("../x") == []


def test_blocked_summary_carries_outputs_and_result_has_list(env):  # noqa: F811
    team = mk_leader_team()
    root = teams.outputs_dir(team["id"])
    (root / "task1-r").mkdir(parents=True)
    (root / "task1-r" / "pic.png").write_bytes(b"x")
    call(team["id"], "finish", summary="止まった", outcome="blocked")
    team_leader._finalize(team["id"])  # noqa: SLF001
    result = get_team(team["id"])["result"]
    assert result["outputs"][0]["path"] == "task1-r/pic.png" and result["outputs_dir"] == str(root)
    assert "止まった" in result["summary"] and "task1-r/pic.png" in result["summary"] and str(root) in result["summary"]


def test_done_result_lists_outputs_without_changing_summary(env):  # noqa: F811
    team = mk_leader_team()
    root = teams.outputs_dir(team["id"])
    root.mkdir(parents=True)
    (root / "a.png").write_bytes(b"x")
    call(team["id"], "finish", summary="完了", outcome="done")
    team_leader._finalize(team["id"])  # noqa: SLF001
    result = get_team(team["id"])["result"]
    assert result["summary"] == "完了" and result["outputs"][0]["path"] == "a.png"


def test_project_lab_output_file_only_from_listing(tmp_path, monkeypatch):
    from app.project_lab import team_view

    work = tmp_path / "w"
    work.mkdir()
    root = tmp_path / "store"
    (root / "t").mkdir(parents=True)
    (root / "t" / "a.png").write_bytes(b"x")
    (tmp_path / "secret").write_text("s")
    monkeypatch.setattr(teams, "list_teams", lambda: [{"id": "t9", "workdir": str(work)}])
    monkeypatch.setattr(teams, "outputs_dir", lambda tid: root)
    assert team_view.output_file(work, "t/a.png", ANYONE) == root / "t" / "a.png"
    for bad in ("../secret", "/etc/passwd", "t", "t/nope"):
        with pytest.raises(KeyError):
            team_view.output_file(work, bad, ANYONE)
    with pytest.raises(KeyError):
        team_view.output_file(tmp_path, "t/a.png", ANYONE)
