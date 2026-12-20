"""司令塔の依頼に添える参考の資料（inputs → チームの保管 → 箱の /team-inputs）の試験（2026-12-05）。

目的: Git の対象外の私物の絵などを、担い手の worktree へ置かずに全員へ渡す。
- 添付がチームの保管（data/ai-commander/team-inputs/<team>/）へ読み取り専用で写り、箱へ /team-inputs として読むだけで見える。
- 許されない場所（鍵・.ssh・.config・data の決まった場所の外・作業場所の外・リンクでの逃げ）は断る。上限（合計・ファイル数・件数）。
- 守る資料はローカル LLM だけのチーム（local_only）にだけ渡す。区分の無い私物はクラウドの担い手でも通る。
- worktree・作業場所へは置かない（Git に入らない）。依頼文・担い手・リーダーの説明に /team-inputs が載る。
評価: 実ファイルで写しと権限を確かめ、podman の argv で mount の mode を確かめ、依頼の経路（agent_mcp → create_and_start）を通す。
対象: file:backend/app/commander/team_attachments.py, file:backend/app/commander/team_leader.py, file:backend/app/addons/agent_mcp.py, file:backend/app/maintenance/cli_box.py
根拠: 2026-12-05 時計の相棒の絵を Codex に作らせたとき、参考の絵を担い手へ渡す道が無く質問で止まった。
隔離テストは env -u CONTROL_DECK_CONFIG で流す。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.addons import agent_mcp
from app.commander import team_attachments as att
from app.commander import team_leader, team_runner, teams
from app.config import data_dir
from app.maintenance import sandbox
from tests.test_commander_team_t3a import env  # noqa: F401 - fixture
from tests.test_commander_team_t3b import _clean_settings_and_models  # noqa: F401


@pytest.fixture(autouse=True)
def _exe(monkeypatch):
    from app.commander import accounts

    monkeypatch.setattr(accounts, "executable_path", lambda cli: f"/opt/bin/{cli.id}")
    monkeypatch.setattr(team_runner, "_spawn", lambda *a: None)    # リーダーは走らせない（依頼の組み立てだけ見る）


def _pic(env_, name="ref.png", data=b"PNGDATA"):  # noqa: ANN001
    base = env_.work.parent / "private"
    base.mkdir(exist_ok=True)
    (base / name).write_bytes(data)
    return base / name


def _proj(env_):  # noqa: ANN001
    path = env_.work.parent / "proj"
    if not path.exists():
        path.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    return str(path)


def test_inputs_are_copied_read_only_to_store_and_not_to_worktree(env):  # noqa: F811
    pic = _pic(env)
    items = att.classify([str(pic)])
    assert not items[0].protected
    team = teams.create_team("資料")
    rows = att.stage(team["id"], items)
    store = att.inputs_dir(team["id"])
    assert rows[0]["label"] == "ref.png" and (store / "ref.png").read_bytes() == b"PNGDATA"
    assert (store / "ref.png").stat().st_mode & 0o222 == 0                # 読み取り専用の写し
    assert str(store).startswith(str(data_dir()))                          # data の保管（作業場所の外＝Git に入らない）
    workdir = Path(teams.ensure_workdir(team["id"]))
    assert not any(workdir.rglob("ref.png"))
    att.remove(team["id"])
    assert not store.exists()


def test_folder_copy_skips_links_secrets_and_git(env, tmp_path):  # noqa: F811
    base = env.work.parent / "refs"
    (base / "sub").mkdir(parents=True)
    (base / "sub" / "a.png").write_bytes(b"a")
    (base / ".env").write_text("K=1")
    (base / "id_rsa").write_text("k")
    (base / ".git").mkdir()
    (base / ".git" / "config").write_text("x")
    (base / "link").symlink_to(tmp_path)
    team = teams.create_team("フォルダ")
    att.stage(team["id"], att.classify([str(base)]))
    names = sorted(p.relative_to(att.inputs_dir(team["id"])).as_posix() for p in att.inputs_dir(team["id"]).rglob("*"))
    assert names == ["refs", "refs/sub", "refs/sub/a.png"]
    att.remove(team["id"])


def test_refuses_secret_places_outside_roots_and_bad_forms(env, tmp_path, monkeypatch):  # noqa: F811
    for bad in (str(Path.home() / ".ssh" / "id_rsa"), str(Path.home() / ".config" / "x"), str(Path.home() / ".gnupg"),
                str(data_dir() / "control-deck.db"), str(data_dir() / "secret.key"), str(data_dir() / "knowledge" / "standards.sqlite3"),
                str(data_dir() / "ai-commander" / "teams.json"), str(tmp_path / "outside.png"), "relative.png", "/etc/passwd"):
        with pytest.raises(teams.TeamError):
            att.classify([bad])
    with pytest.raises(teams.TeamError):
        att.classify("not-a-list")
    with pytest.raises(teams.TeamError):
        att.classify([str(i) for i in range(att.INPUTS_MAX + 1)])
    # 許した作業場所の中のリンクで外（.ssh）へ出る道は realpath で断る
    link = env.work.parent / "sshlink"
    link.symlink_to(Path.home() / ".ssh")
    with pytest.raises(teams.TeamError):
        att.classify([str(link)])


def test_data_allowed_place_passes_and_other_data_refused(env):  # noqa: F811
    place = data_dir() / "chat-uploads"
    place.mkdir(parents=True, exist_ok=True)
    f = place / "mine.png"
    f.write_bytes(b"x")
    items = att.classify([str(f)])
    assert items and not items[0].protected      # 利用者の私物の画像には区分が無い＝通る
    with pytest.raises(teams.TeamError):
        att.classify([str(data_dir() / "ai-commander")])


def test_limits_total_and_file_count(env, monkeypatch):  # noqa: F811
    base = env.work.parent / "big"
    base.mkdir()
    (base / "a").write_bytes(b"x" * 10)
    (base / "b").write_bytes(b"x" * 10)
    monkeypatch.setattr(att, "TOTAL_MAX", 15)
    with pytest.raises(teams.TeamError, match="大きすぎ"):
        att.classify([str(base)])
    monkeypatch.setattr(att, "TOTAL_MAX", 1000)
    monkeypatch.setattr(att, "FILES_MAX", 1)
    with pytest.raises(teams.TeamError, match="多すぎ"):
        att.classify([str(base)])


def test_protected_blob_only_goes_to_local_only_team(env, monkeypatch):  # noqa: F811
    blob = data_dir() / "knowledge" / "blobs" / "ab" / ("ab" + "0" * 62)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"std")
    from app.knowledge import store

    monkeypatch.setattr(store, "blob_info", lambda sha: ("standards", {}))
    items = att.classify([str(blob)])
    assert items[0].protected
    with pytest.raises(teams.TeamError, match="local_only"):
        att.require_closed_team(items, False)
    att.require_closed_team(items, True)
    # 判定できない blob も守る側（fail-closed）
    monkeypatch.setattr(store, "blob_info", lambda sha: None)
    assert att.classify([str(blob)])[0].protected
    # 公開の分野で方針も守らない文書だけが通る
    monkeypatch.setattr(store, "blob_info", lambda sha: ("general", {}))

    class Conn:
        def execute(self, *a):
            class R:
                def fetchall(self_):  # noqa: N805
                    return [{"sensitivity": "public", "meta": "{}"}]
            return R()

        def close(self):
            pass

    monkeypatch.setattr(store, "connect", lambda shard: Conn())
    from app.knowledge import policy_sheet

    monkeypatch.setattr(policy_sheet, "read", lambda doc: {"protected": False})
    assert not att.classify([str(blob)])[0].protected


def test_create_and_start_stages_and_tells_the_leader(env, monkeypatch):  # noqa: F811
    pic = _pic(env)
    team = team_leader.create_and_start("絵を作る", "t", _proj(env), inputs=[str(pic)])
    got = [t for t in teams.list_teams() if t["id"] == team["id"]][0]
    assert got["attachments"][0]["label"] == "ref.png" and got["attachments"][0]["protected"] is False
    assert (att.inputs_dir(team["id"]) / "ref.png").exists()
    goal = got["leader_run"]["goal"]
    assert "/team-inputs/ref.png" in goal and "Git には入っていない" in goal
    assert "/team-inputs" not in team_leader.request_text(goal)             # 画面の依頼の欄には出さない
    assert "/team-inputs" in team_leader.PROMPT and "/team-inputs" in team_runner.task_notes(True, "explore") \
        and "/team-inputs" in team_runner.task_notes(False, "implement")


def test_create_and_start_protected_refused_for_cloud_team_and_allowed_when_closed(env, monkeypatch):  # noqa: F811
    from app.knowledge import store

    blob = data_dir() / "knowledge" / "blobs" / "cd" / ("cd" + "0" * 62)
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"pat")
    monkeypatch.setattr(store, "blob_info", lambda sha: ("patents", {}))
    before = len(teams.list_teams())
    with pytest.raises(teams.TeamError, match="local_only"):
        team_leader.create_and_start("g", "t", _proj(env), inputs=[str(blob)])
    assert len(teams.list_teams()) == before                                # チームは作られない
    team = team_leader.create_and_start("g", "t", _proj(env), inputs=[str(blob)], local_only=True)
    got = [t for t in teams.list_teams() if t["id"] == team["id"]][0]
    assert got["local_only"] and got["attachments"][0]["protected"]
    with pytest.raises(teams.TeamError, match="外せません"):                # 後から開けて守りを外せない
        teams.update_team(team["id"], {"local_only": False})


def test_stage_failure_removes_team_and_store(env, monkeypatch):  # noqa: F811
    pic = _pic(env)
    monkeypatch.setattr(att, "_copy", lambda s, d: (_ for _ in ()).throw(OSError("full")))
    before = len(teams.list_teams())
    with pytest.raises(teams.TeamError):
        team_leader.create_and_start("g", "t", _proj(env), inputs=[str(pic)])
    assert len(teams.list_teams()) == before


def test_delete_team_removes_inputs(env):  # noqa: F811
    pic = _pic(env)
    team = team_leader.create_and_start("g", "t", _proj(env), inputs=[str(pic)])
    store = att.inputs_dir(team["id"])
    assert store.exists()
    teams.delete_team(team["id"])
    assert not store.exists()


def test_orchestrator_request_passes_inputs_and_schema(monkeypatch):
    claims = {"sub": agent_mcp.ORCHESTRATOR_SUBJECT, "actor_user_id": 1}
    perms = {"terminal.use"}
    got = {}
    monkeypatch.setattr(team_leader, "create_and_start", lambda goal, name="", work_path="", **kw: got.update(kw) or {"id": "t0123abcd", "name": "n"})
    agent_mcp._run_nexarch(agent_mcp.NEXARCH_REQUEST_TOOL, {"goal": "g", "workdir": "/w", "inputs": ["/a/b.png"], "local_only": True}, claims, perms)
    assert got["inputs"] == ["/a/b.png"] and got["local_only"] is True
    request = next(t for t in agent_mcp._nexarch_tools(None, perms, orchestrator=True) if t["name"] == agent_mcp.NEXARCH_REQUEST_TOOL)
    assert {"inputs", "local_only"} <= set(request["inputSchema"]["properties"])
    # 会話の鍵（司令塔でない）の依頼は inputs を受けない
    plain = next(t for t in agent_mcp._nexarch_tools("p1", perms) if t["name"] == agent_mcp.NEXARCH_REQUEST_TOOL)
    assert "inputs" not in plain["inputSchema"]["properties"]


def test_box_gets_team_inputs_read_only(tmp_path, monkeypatch):
    from tests.conftest import _FakeBoxRun

    store = tmp_path / "in"
    store.mkdir()
    monkeypatch.setattr(att, "inputs_dir", lambda tid: store)
    monkeypatch.setattr(teams, "outputs_dir", lambda tid: tmp_path / "out" / tid)
    team_runner.build_launch({"cli": "codex", "account": "default"}, "x", tmp_path, tmp_path / "last", outputs_for=("tq", 1))
    assert _FakeBoxRun.last.team_inputs == store
    argv = sandbox.container_argv(["true"], workdir=tmp_path, writable=[tmp_path], ro_binds=[(store, Path("/team-inputs"))])
    assert f"{store}:/team-inputs:ro" in argv and not any(a.endswith("/team-inputs:rw") for a in argv)


def test_real_box_source_mounts_inputs_read_only():
    from app.maintenance import cli_box

    src = Path(cli_box.__file__).read_text(encoding="utf-8")
    assert cli_box.TEAM_INPUTS_BOX == "/team-inputs" and "(self.team_inputs, Path(TEAM_INPUTS_BOX))" in src
