"""AI Commander のコンソール（app/commander/consoles.py・manager の env と印・/consoles API）の試験。

目的: 「コンソール = Terminal の tmux セッション + 印」を守る。
- 既定のアカウントは環境変数を付けない・名前付きアカウントは CLI の表の環境変数を
  tmux へ配列引数で渡すこと（shell を使わない）。
- 印（@cd-commander-*）がセッションへ付き、一覧で読み返せること。
- Terminal の上限に当たったら部分的に開いて理由を返すこと。作業フォルダは許可の外なら 400。

根拠: c1-spec.md（2026-11-26）と AGENTS.md の「shell=True 禁止」「async の中で
  同期的に待たない」（endpoint は def）。env をシェル文字列へ連結すると
  パスに空白が含まれるだけで壊れるので、配列引数であることを機械的に確かめる。
  Terminal の manager を広げたので test_terminals.py と役割を分担する
  （あちらは engine・PTY の既存の振る舞い、こちらは env と印）。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from sqlalchemy import select

import app.terminals.manager as terminal_manager_module
from app.commander import accounts, consoles
from app.database import SessionLocal
from app.models import AuditLog
from app.terminals.manager import TerminalManager
from tests.conftest import CSRF_HEADERS
from tests.machine import needs


def _root() -> str:
    from app.config import get_config

    return str(Path(get_config().files.allowed_roots[0]).resolve())


# ---------------------------------------------------------------- manager: env と印

@needs("tmux")
def test_create_session_passes_env_as_array_arguments(monkeypatch):
    """環境変数は tmux へ配列引数として渡ること（シェルの文字列に連結しない）。

    根拠: AGENTS.md「subprocess は必ず配列引数。ユーザー入力をシェル文字列へ連結しない」。
    tmux new-session -e は KEY=VALUE を 1 引数で受け取る。
    """
    calls: list[list[str]] = []

    def fake_run(argv, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003 - subprocess 互換
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(terminal_manager_module.subprocess, "run", fake_run)
    mgr = TerminalManager()
    session = mgr.create_session(
        cwd=_root(), command="claude", env={"CLAUDE_CONFIG_DIR": "/tmp/cd-acct/claude/work"},
    )
    assert session["id"]
    new_session_calls = [argv for argv in calls if "new-session" in argv]
    assert new_session_calls, calls
    for argv in new_session_calls:
        # 配列引数: KEY=VALUE が 1 要素。シェル文字列への連結（1 要素に複数の -e など）が無い。
        assert "-e" in argv
        assert "CLAUDE_CONFIG_DIR=/tmp/cd-acct/claude/work" in argv
        assert argv[0] in ("tmux", "systemd-run")  # shell=True の形は argv が 1 個の文字列になる
        assert all(isinstance(a, str) for a in argv)
    # 環境変数の名前・値が不正ならセッションを作らない
    for bad in ({"BAD KEY": "x"}, {"K": ""}, {"K": "a\nb"}, {"K": "a\x00b"}):
        before = len([argv for argv in calls if "new-session" in argv])
        try:
            mgr.create_session(env=bad)
        except ValueError:
            pass
        after = len([argv for argv in calls if "new-session" in argv])
        assert after == before, bad


def test_commander_marks_roundtrip_with_real_tmux():
    """印（@cd-commander-*）を付けたセッションが一覧で読み返せること。

    根拠: c1-spec.md「C2 以降で使う印は C1 で付けておく」。tmux の user option は
    list-sessions の形式文字列で読むので、形式を変えたときに壊れないか確かめる。
    tmux が無い環境（フォールバック）では同じ印を in-memory で持つ。
    """
    mgr = TerminalManager()
    session = mgr.create_session(cwd=_root(), command="bash")
    try:
        mgr.tag_session(session["id"], {
            "cli": "claude", "account": "default",
            "label": "検証ラベル", "created_by": "tester",
        })
        listed = next(s for s in mgr.list_sessions() if s["id"] == session["id"])
        assert listed["commander_cli"] == "claude"
        assert listed["commander_account"] == "default"
        assert listed["commander_label"] == "検証ラベル"
        assert listed["commander_created_by"] == "tester"
        # 印の無いセッションには鍵を足さない（既存の Terminal と同じ形を保つ）
        plain = mgr.create_session(cwd=_root())
        try:
            plain_row = next(s for s in mgr.list_sessions() if s["id"] == plain["id"])
            assert not any(k.startswith("commander_") for k in plain_row)
        finally:
            mgr.kill_session(plain["id"])
    finally:
        mgr.kill_session(session["id"])
    assert all(s["id"] != session["id"] for s in mgr.list_sessions())


def test_env_reaches_tmux_session_environment():
    """create_session(env=) の値が tmux のセッション環境に実際に届くこと。

    根拠: アカウント分離はこの 1 本（CLAUDE_CONFIG_DIR など）で成り立つ。
    引数の形だけ見て実際に効かないと意味が無いので、実 tmux で確かめる。
    """
    if not terminal_manager_module.tmux_available():
        return  # tmux の無い環境ではフォールバック経路を別に試験する
    mgr = TerminalManager()
    target_dir = Path(_root()) / "cd-env-probe"
    target_dir.mkdir(exist_ok=True)
    session = mgr.create_session(
        cwd=_root(), command="bash", env={"CLAUDE_CONFIG_DIR": str(target_dir)},
    )
    try:
        shown = subprocess.run(
            ["tmux", "show-environment", "-t", f"cdterm-{session['id']}", "CLAUDE_CONFIG_DIR"],
            capture_output=True, text=True, timeout=10,
        )
        assert shown.returncode == 0, shown.stderr
        assert shown.stdout.strip() == f"CLAUDE_CONFIG_DIR={target_dir}"
    finally:
        mgr.kill_session(session["id"])


# ---------------------------------------------------------------- /consoles API

class FakeManager:
    """tmux を呼ばない置き換え。呼ばれ方（コマンド・env・印）を記録する。"""

    def __init__(self, existing: int = 0) -> None:
        self.existing = existing
        self.created: list[dict] = []
        self.envs: list[dict | None] = []
        self.calls: list[dict] = []
        self.marks: dict[str, dict] = {}
        self.killed: list[str] = []

    def list_sessions(self) -> list[dict]:
        return [{"id": f"{i:08x}"} for i in range(self.existing)]

    def create_session(self, cwd=None, command=None, *, engine="v1", env=None, owner=0):  # noqa: ANN001
        sid = f"aa{len(self.created):06x}"
        self.existing += 1
        row = {"id": sid, "name": f"cdterm-{sid}", "persistent": True, "engine": engine}
        self.created.append(row)
        self.envs.append(env)
        self.calls.append({"cwd": cwd, "command": command, "env": env})
        return row

    def tag_session(self, sid: str, marks: dict) -> None:
        self.marks[sid] = marks

    def capture_text(self, sid: str, lines: int = 60) -> str:  # noqa: ARG002
        return self.screens.get(sid, "") if hasattr(self, "screens") else ""

    def kill_session(self, sid: str) -> None:
        self.killed.append(sid)


def test_consoles_api_flow_default_account_and_batch(admin_client, monkeypatch):
    """コンソールの作成: 既定アカウントは環境変数無し・コマンドは表の実行ファイル名だけ。

    根拠: c1-spec.md「コマンドは CLI の表の実行ファイル名だけ（利用者の入力を混ぜない）」
    「既定アカウントは環境変数を付けない」。監査ログもこの操作で必須。
    """
    fake = FakeManager()
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)

    body = {"cli": "claude", "account": "default", "cwd": _root(), "count": 3, "label": "調査"}
    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS, json=body)
    assert r.status_code == 201, r.text
    result = r.json()
    assert len(result["opened"]) == 3
    assert result["not_opened"] == 0
    assert result["reason"] == ""
    assert [row["commander_cli"] for row in result["opened"]] == ["claude"] * 3
    assert len(fake.created) == 3
    for call in fake.calls:
        # 表の実行ファイル名を見つけた絶対パスだけ（利用者の入力を混ぜない）
        # Claude は使用率を受け取る statusline を --settings で渡す（鍵は読まない）
        head = call["command"].split(" --settings ")[0].removeprefix(accounts.UNSET_API_KEYS + " ")
        assert head in ("claude", accounts.executable_path(accounts.CLIS["claude"]))
        assert " --settings " in call["command"]
        assert call["cwd"] == _root()
        # 既定のアカウント: アカウントの環境変数は付けない（付くのは CLI の場所の PATH だけ）
        assert call["env"] is None or set(call["env"]) == {"PATH"}
    sid = result["opened"][0]["id"]
    assert fake.marks[sid]["cli"] == "claude"
    assert fake.marks[sid]["account"] == "default"
    assert fake.marks[sid]["label"] == "調査"
    assert fake.marks[sid]["created_by"] == "admin"

    with SessionLocal() as db:
        row = db.execute(
            select(AuditLog).where(AuditLog.action == "commander.console.create")
        ).scalars().first()
        assert row is not None
        assert row.resource_id == "claude/default"


def test_consoles_api_named_account_uses_env(admin_client, monkeypatch):
    """名前付きアカウントは CLI の表の環境変数（パスは accounts の管理下だけ）を付ける。"""
    accounts.create_account(accounts.CLIS["claude"], "work")
    fake = FakeManager()
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)

    body = {"cli": "claude", "account": "work", "cwd": _root(), "count": 1}
    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS, json=body)
    assert r.status_code == 201, r.text
    env = fake.envs[0]
    assert set(env) - {"PATH"} == {"CLAUDE_CONFIG_DIR"}
    assert env["CLAUDE_CONFIG_DIR"].startswith(str(accounts.accounts_root()))
    assert "claude" in env["CLAUDE_CONFIG_DIR"]
    assert fake.marks[fake.created[0]["id"]]["account"] == "work"
    # 後の試験（アカウントの API）が同じ名前で作れるよう片付ける（順序に依存させない）
    accounts.delete_account(accounts.CLIS["claude"], "work")


def test_consoles_api_limit_reports_partial_open(admin_client, monkeypatch):
    """Terminal の上限に当たったら、開けた分と理由を返す（例外にしない）。

    根拠: c1-spec.md「何個開けて何個開けなかったかを返す（上限は設定で変えられる
    ことを案内）」。config.terminal.max_sessions は config/config.yaml で変える。
    """
    fake = FakeManager(existing=9)  # 既定の上限は 10
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)

    body = {"cli": "claude", "cwd": _root(), "count": 3}
    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS, json=body)
    assert r.status_code == 201, r.text
    result = r.json()
    assert len(result["opened"]) == 1
    assert result["not_opened"] == 2
    assert "上限（10）" in result["reason"]
    assert "terminal.max_sessions" in result["reason"]


def test_consoles_api_rejects_bad_requests(admin_client, monkeypatch):
    """入力の断り: 不明な CLI・未導入・許可の外の作業フォルダ・無いアカウント・個数。

    根拠: c1-spec.md「作業フォルダは files.resolve で許可ルートの中か検証」「未導入は
    開けないようにする」。個数は 1〜8。
    """
    fake = FakeManager()
    monkeypatch.setattr(consoles, "manager", fake)

    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "ghost", "cwd": _root()},
    ).status_code == 400
    # claude が未導入の環境では断る（この環境に有るかに関わらず判定は is_installed）
    monkeypatch.setattr(accounts, "is_installed", lambda cli: False)
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": _root()},
    ).status_code == 400
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)

    # 作業フォルダが許可の外・存在しない
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": "/etc"},
    ).status_code == 400
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": "/nonexistent-cd-test-dir"},
    ).status_code == 404

    # gemini は名前付きアカウントを断る・無いアカウントは 404
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "gemini", "account": "work", "cwd": _root()},
    ).status_code == 400
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "account": "ghost", "cwd": _root()},
    ).status_code == 404

    # 個数は 1〜8
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": _root(), "count": 9},
    ).status_code == 422
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": _root(), "count": 0},
    ).status_code == 422
    # 表示名の tab は一覧（tab 区切り）を壊すので断る
    assert admin_client.post(
        "/api/v1/commander/consoles", headers=CSRF_HEADERS,
        json={"cli": "claude", "cwd": _root(), "label": "a\tb"},
    ).status_code == 422
    assert fake.created == []


def test_consoles_api_delete_only_marked_sessions(admin_client, monkeypatch):
    """コンソールの削除: 印のあるセッションだけを閉じられる（Terminal と同じ閉じ方）。

    根拠: c1-spec.md「閉じる: Terminal のセッションを閉じるのと同じ」。既存の
    Terminal のセッション（印が無い）を commander から消せないようにする。
    """
    fake = FakeManager(existing=1)
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)

    assert admin_client.delete(
        "/api/v1/commander/consoles/0123abcd", headers=CSRF_HEADERS,
    ).status_code == 404

    # 一覧は印のあるものだけ（fake の一覧に印を付けて出す）
    fake.list_sessions = lambda: [{
        "id": "0123abcd", "commander_cli": "claude", "commander_account": "default",
    }]
    r = admin_client.delete("/api/v1/commander/consoles/0123abcd", headers=CSRF_HEADERS)
    assert r.status_code == 200 and r.json() == {"ok": True}
    assert "0123abcd" in fake.killed
    with SessionLocal() as db:
        row = db.execute(
            select(AuditLog).where(AuditLog.action == "commander.console.kill")
        ).scalars().first()
        assert row is not None
        assert row.resource_id == "0123abcd"


def test_opencode_console_uses_the_controldeck_opencode_api(admin_client, monkeypatch):
    """OpenCode は OpenCode 画面と同じ tui_command（OpenCode の設定の API）で開く。素の opencode は使わない。

    根拠: 2026-11-27 利用者「OpenCode のアカウントは API で登録しているはずなので、その API で接続して」。
    アカウントの画面の名前はコンソールの一覧にも出る。
    """
    from app.integrations.opencode import provider
    from app.commander import router as commander_router

    calls = []

    def fake_tui(*, project_path, owner_user_id=None, **_):
        calls.append((project_path, owner_user_id))
        return "XDG_CONFIG_HOME=/x exec /opt/opencode2 --standalone " + project_path, project_path

    fake = FakeManager()
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)
    monkeypatch.setattr(provider, "tui_command", fake_tui)
    monkeypatch.setattr(commander_router, "_warm_opencode_llm", lambda: None)
    accounts.set_account_label(accounts.CLIS["opencode"], "default", "ControlDeck の API")

    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS,
                          json={"cli": "opencode", "cwd": _root(), "count": 2})
    assert r.status_code == 201, r.text
    assert len(calls) == 1 and calls[0][1] is not None, "OpenCode の設定は 1 回だけ作り、利用者の id を渡す"
    assert all(c["command"].startswith("XDG_CONFIG_HOME=/x exec /opt/opencode2") for c in fake.calls)
    assert fake.envs == [None, None], "アカウントの環境変数は付けない（接続先は OpenCode の設定）"
    assert r.json()["opened"][0]["commander_account_label"] == "ControlDeck の API"
    marked = [{"id": "aa000000", "commander_cli": "opencode", "commander_account": "default"},
              {"id": "aa000001", "commander_cli": "claude", "commander_account": "default"}]
    monkeypatch.setattr(fake, "list_sessions", lambda: [dict(row) for row in marked])
    listed = {row["id"]: row for row in admin_client.get("/api/v1/commander/consoles").json()["consoles"]}
    assert listed["aa000000"]["commander_account_label"] == "ControlDeck の API"
    assert "commander_account_label" not in listed["aa000001"], "名前の無いアカウントには付けない"
    # 登録に無い接続は選べない
    assert admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS,
                             json={"cli": "opencode", "account": "work", "cwd": _root()}).status_code == 404


def test_opencode_accounts_are_the_registered_api_connections(admin_client, monkeypatch):
    """OpenCode のアカウント = OpenCode 画面に登録した接続（設定のモデル＋送信を許した外部モデル）。

    根拠: 2026-11-27 利用者「対象のコンソールを選んで、登録済みのアカウントが出るように」。選んだ接続の
    モデルで開き、接続ごとに設定フォルダを分ける（並べて開いた TUI の設定を書き換えない）。
    """
    from app.integrations.opencode import provider
    from app.commander import router as commander_router

    monkeypatch.setattr(provider, "get_settings", lambda: {"model": "auto", "base_url": "http://x/v1"})
    monkeypatch.setattr(provider, "_cloud_models_for_opencode", lambda: [
        {"id": "cloud:openrouter/deepseek/deepseek-v4.1-flash", "name": "DeepSeek V4.1 Flash", "provider": "openrouter"},
    ])
    rows = admin_client.get("/api/v1/commander/accounts/opencode").json()["accounts"]
    assert [r["default"] for r in rows] == [True, False]
    assert "auto" in rows[0]["title"] and rows[1]["title"] == "DeepSeek V4.1 Flash（openrouter）"
    api_name = rows[1]["name"]
    assert accounts.ACCOUNT_NAME_RE.fullmatch(api_name) and api_name.startswith("api-")
    # 接続にも名前を付けられる
    assert admin_client.put(f"/api/v1/commander/accounts/opencode/{api_name}/label", headers=CSRF_HEADERS,
                            json={"label": "DeepSeek"}).status_code == 200

    calls = []

    def fake_tui(*, project_path, owner_user_id=None, model="", config_key="", **_):
        calls.append((model, config_key))
        return "exec /opt/opencode2", project_path

    fake = FakeManager()
    monkeypatch.setattr(consoles, "manager", fake)
    monkeypatch.setattr(accounts, "is_installed", lambda cli: True)
    monkeypatch.setattr(provider, "tui_command", fake_tui)
    monkeypatch.setattr(commander_router, "_warm_opencode_llm", lambda: None)
    r = admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS,
                          json={"cli": "opencode", "account": api_name, "cwd": _root()})
    assert r.status_code == 201, r.text
    assert calls == [("cloud:openrouter/deepseek/deepseek-v4.1-flash", api_name)]
    assert r.json()["opened"][0]["commander_account_label"] == "DeepSeek"
    admin_client.post("/api/v1/commander/consoles", headers=CSRF_HEADERS,
                      json={"cli": "opencode", "cwd": _root()})
    assert calls[-1] == ("auto", ""), "設定のモデルは今までどおりの設定フォルダ"


def test_cli_found_outside_the_service_path_is_opened_by_absolute_path(monkeypatch, tmp_path):
    """service の PATH に無い利用者の bin（~/.local/npm-global/bin など）の CLI も見つけ、絶対パスで開く。

    根拠: 2026-11-27 実機。claude・codex は ~/.local/npm-global/bin にあるのに、ControlDeck の service の
    PATH に入っておらず「未導入」と出た。codex は `#!/usr/bin/env node` なので、その場所を PATH の先頭に足す。
    """
    home = tmp_path / "home"
    bindir = home / ".local" / "npm-global" / "bin"
    bindir.mkdir(parents=True)
    exe = bindir / "codex"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(accounts.Path, "home", lambda: home)
    monkeypatch.setattr(accounts.shutil, "which", lambda name: None)
    codex = accounts.CLIS["codex"]
    assert accounts.executable_path(codex) == str(exe)
    assert accounts.is_installed(codex) is True
    assert accounts.executable_path(accounts.CLIS["gemini"]) is None
    command, env = consoles._command_for(codex, "/tmp", 1)
    assert command == f"{accounts.UNSET_API_KEYS} {exe} -c 'forced_login_method=\"chatgpt\"'"
    assert env["PATH"].split(":")[0] == str(bindir)
