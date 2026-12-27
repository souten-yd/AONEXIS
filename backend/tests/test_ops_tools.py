"""本番の操作の道具（control_deck.ops_*。addons/ops_tools.py）の許可・断り・秘密の伏せ・更新と戻しの失敗時の復元。

目的（何を守るか）:
- 許可の無い箱・権限の無い利用者・AI チームの担い手からは、一覧に出ず呼べない（404。有無を教えない）。
- 許可外の unit（sshd・更新ジョブ・箱の中継）は再起動もログの閲覧もできない。
- ログ・履歴の出力に鍵・トークンが出ない。
- 本体の更新・戻しは dry_run で何も始めない。戻しが途中で失敗したら元の版へ自動で戻る（模擬）。DB の移行を含む範囲は戻さない。
- 操作は成否とも監査（ops.tool）に残り、reason が要る。
- 箱の中継は ops の箱にだけ ops の道具を通す（OPS_TOOLS は ops_tools の集合と同じ）。
- 第 2 段（2026-11-30）: 読むだけの箱（capability `ops_read`。クラウドの CLI の既定）には操作の道具が出ず・呼べない（中継と agent_mcp の両方）。
  ログとジョブの題は守る資料の照合（content_guard）を通し、照合できないときは返さない。薄い操作（unit・Add-on の更新・ランタイム・ジョブ）は
  既存の関所を呼ぶだけで、止める系は dry_run と confirmed_by_user が要る。戻した版の保留は自動更新が最新へ上げ直すのを止め、新しい Release か手動の更新で解ける。

根拠: 2026-11-29 利用者「本番更新したらもう動かなくなって手動で何とかしないといけないのが面倒」。本番の操作を道具で渡す以上、
許可の外し忘れ・unit の取り違え・秘密の漏れ・更新の失敗が、そのまま本番の事故になる。
本番の systemctl・self_update は呼ばない（すべて模擬）。OS の窓口は Linux のものに替える（Mac の窓口は test_macos_ops_tools.py）。
"""
import asyncio
import json
import os
import subprocess
import types

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.addons import agent_mcp, ops_tools
from app.database import SessionLocal, get_db
from app.maintenance import sandbox, sandbox_gateway as gw, self_update, workspaces
from app.models import AuditLog, Role, User
from app.platforms import linux
from app.platforms.linux import LinuxPlatform
from tests.conftest import CSRF_HEADERS

BASE = "/api/v1/addons/agent-mcp"


class FakeBox:
    def __init__(self, caps):
        self.capabilities = frozenset(caps)


@pytest.fixture
def ops(admin_client, monkeypatch):
    boxes = {"ops-box": FakeBox({"llm", "tools", "ops"}), "plain-box": FakeBox({"llm", "tools"}),
             "read-box": FakeBox({"llm", "tools", "ops_read"})}
    monkeypatch.setattr(sandbox, "load", lambda name, **kw: boxes[name])
    users = {}
    with SessionLocal() as db:
        role = db.execute(select(Role).where(Role.name == "role-ops-plain")).scalar_one_or_none()
        if role is None:
            role = Role(name="role-ops-plain", permissions_json=json.dumps(["workflows.run"]))
            db.add(role)
            db.commit()
        user = db.execute(select(User).where(User.username == "ops-plain")).scalar_one_or_none()
        if user is None:
            user = User(username="ops-plain", password_hash="x", role_id=role.id)
            db.add(user)
            db.commit()
        users["plain"] = user.id
        users["admin"] = db.execute(select(User).where(User.username == "admin")).scalar_one().id
        db.query(AuditLog).filter(AuditLog.action == "ops.tool").delete()
        db.commit()
    app = FastAPI()
    app.include_router(agent_mcp.router, prefix="/api/v1")

    def database():
        with SessionLocal() as db:
            yield db

    app.dependency_overrides[get_db] = database
    http = TestClient(app)

    def headers(who="admin", box="ops-box", token=None):
        token = token or agent_mcp.issue_opencode_token(users[who], f"sandbox-{box}" if box else "ops-test")
        out = {"Authorization": f"Bearer {token}", "X-Requested-With": "ControlDeck"}
        if box:
            out["x-control-deck-sandbox"] = box
        return out

    def call(name, arguments=None, **kw):
        return http.post(f"{BASE}/call", headers=headers(**kw), json={"name": name, "arguments": arguments or {}})

    def tools(**kw):
        return [t["name"] for t in http.get(f"{BASE}/tools", headers=headers(**kw)).json()["tools"]]

    return type("Ops", (), {"call": staticmethod(call), "tools": staticmethod(tools), "users": users,
                            "headers": staticmethod(headers)})


def _audits():
    with SessionLocal() as db:
        return db.execute(select(AuditLog).where(AuditLog.action == "ops.tool")).scalars().all()


def _fake_run(monkeypatch, stdout="", returncode=0, record=None):
    def run(argv, **kw):
        if record is not None:
            record.append(list(argv))
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    monkeypatch.setattr(ops_tools, "_run", run)
    monkeypatch.setattr(ops_tools, "host", LinuxPlatform())
    monkeypatch.setattr(linux, "subprocess", types.SimpleNamespace(**{**vars(subprocess), "run": run}))


# ---------------------------------------------------------------- 許可
def test_tools_listed_only_for_ops_box_and_settings_manage(ops):
    assert set(ops_tools.OPS_TOOLS) <= set(ops.tools())
    assert not set(ops_tools.OPS_TOOLS) & set(ops.tools(box="plain-box")), "ops の無い箱には出さない"
    assert not set(ops_tools.OPS_TOOLS) & set(ops.tools(box=None)), "箱の頭が無い（箱の外から直接）なら出さない"
    assert not set(ops_tools.OPS_TOOLS) & set(ops.tools(who="plain")), "settings.manage の無い利用者には出さない"


@pytest.mark.parametrize("kwargs", [{"box": "plain-box"}, {"box": None}, {"who": "plain"}, {"box": "no-such-box!"}])
def test_call_is_refused_without_permission_as_if_missing(ops, monkeypatch, kwargs):
    _fake_run(monkeypatch, "x")
    for name in ops_tools.OPS_TOOLS:
        response = ops.call(name, {"unit": "control-deck-web.service", "reason": "試験のため"}, **kwargs)
        assert response.status_code == 404, name
    assert _audits() == []


def test_header_of_another_box_with_a_different_token_is_refused(ops, monkeypatch):
    """箱の名前の頭を偽っても通らない: token の持ち主（中継が箱の名前で発行）と頭の箱が同じときだけ。
    根拠: 2026-11-29 Claude のレビュー。AI アシスタントの OpenCode（network host）は管理者の MCP の token を持ち、
    頭だけなら ops の箱を名乗れた。"""
    _fake_run(monkeypatch, "x")
    for correlation in ("assistant-chat-1", "sandbox-plain-box"):
        token = agent_mcp.issue_opencode_token(ops.users["admin"], correlation)
        assert ops.call(ops_tools.OPS_STATUS_TOOL, token=token).status_code == 404, correlation
        assert not set(ops_tools.OPS_TOOLS) & set(ops.tools(token=token))


def test_team_worker_token_cannot_use_ops(ops, monkeypatch):
    _fake_run(monkeypatch, "x")
    token = agent_mcp.issue_worker_token(ops.users["admin"], "t0123abcd", 1)
    assert ops.call(ops_tools.OPS_STATUS_TOOL, token=token).status_code == 404
    assert not set(ops_tools.OPS_TOOLS) & set(ops.tools(token=token))


# ---------------------------------------------------------------- unit の許可
@pytest.mark.parametrize("unit", ["sshd.service", "control-deck-update-abc123.service", "cd-sandbox-box-gateway.service",
                                  "control-deck-web.service;reboot", "../x.service", "", 5])
def test_restart_refuses_units_outside_the_allowlist(ops, monkeypatch, unit):
    seen = []
    _fake_run(monkeypatch, "LoadState=loaded", record=seen)
    response = ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": unit, "reason": "試験のため"})
    assert response.status_code == 403
    assert not any("restart" in argv for argv in seen), "断った unit に systemctl restart を打たない"


@pytest.mark.parametrize("unit", ["sshd.service", "nginx.service", "x.service\n-n 1"])
def test_logs_refuse_units_outside_managed_set(ops, monkeypatch, unit):
    seen = []
    _fake_run(monkeypatch, "", record=seen)
    assert ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": unit}).status_code == 403
    assert seen == []


def test_restart_of_other_unit_runs_systemctl_and_audits(ops, monkeypatch):
    seen = []
    _fake_run(monkeypatch, "LoadState=loaded\nActiveState=active\nSubState=running\nNRestarts=0\nMainPID=1", record=seen)
    response = ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": "noesis.service", "reason": "Noesis が止まった"})
    assert response.status_code == 200 and response.json()["restarted"] is True
    assert ["systemctl", "--user", "restart", "noesis.service"] in seen
    rows = _audits()
    assert len(rows) == 1 and rows[0].result == "success"
    assert json.loads(rows[0].metadata_json or "{}")["unit"] == "noesis.service"


def test_status_and_logs_ask_systemd_the_same_way(ops, monkeypatch):
    """目的: 常駐・ポート・ログの読み取りを OS の窓口へ移しても、Linux で打つ命令と答えの形が変わらないこと。
    評価: 一覧・様子・ポート・ログの命令の引数と、答えの値。
    対象: ops_tools の _managed_units・_unit_state・_listening_ports・_log_rows と platforms/linux.py。
    根拠: 2026-12-28 利用者「MACで色々な機能が使えない」への対応で窓口へ移した。Linux の動きは変えない約束。
    """
    replies = {"show": "LoadState=loaded\nActiveState=active\nSubState=running\nNRestarts=2\nActiveEnterTimestamp=Mon 2026-12-28 01:02:03 JST\nMainPID=7",
               "list-units": "cdapp-demo.service loaded active running x\nsshd.service loaded active running x\ncd-box-gateway.service loaded active running x\n\n",
               "-ltnH": "LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*\nLISTEN 0 128 127.0.0.1:9000 0.0.0.0:*\nLISTEN 0 128 [::1]:9000 [::]:*\nLISTEN 0 128 *:9100 *:*"}
    seen = []

    def run(argv, **kw):
        seen.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, next((text for key, text in replies.items() if key in argv), "2026-12-28T01:02:03+0900 host x: line"), "")

    _fake_run(monkeypatch)
    monkeypatch.setattr(linux.subprocess, "run", run)
    assert ops_tools._managed_units() == ["cd-box-gateway.service", "cdapp-demo.service", "control-deck-web.service", "noesis.service"]
    assert ops_tools._unit_state("noesis.service") == {"unit": "noesis.service", "load": "loaded", "active": "active", "sub": "running", "restarts": 2,
                                                       "since": "Mon 2026-12-28 01:02:03 JST", "pid": 7}
    assert ops_tools._listening_ports() == [{"port": 8080, "scope": "all"}, {"port": 9000, "scope": "loopback"}, {"port": 9100, "scope": "all"}]
    body = ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "noesis.service", "minutes": 5, "priority": "err"}).json()
    assert set(body) == {"unit", "minutes", "lines", "truncated", "protected_lines_hidden", "log"}, "Linux の答えの形は変えない"
    assert seen == [
        ["systemctl", "--user", "list-units", "--all", "--no-legend", "--plain", "--type=service"],
        ["systemctl", "--user", "show", "noesis.service", "-p", "LoadState", "-p", "ActiveState", "-p", "SubState",
         "-p", "NRestarts", "-p", "ActiveEnterTimestamp", "-p", "MainPID"],
        ["ss", "-ltnH"],
        ["journalctl", "--user", "-u", "noesis.service", "--since", "-5min", "-n", "500", "--no-pager", "-o", "short-iso", "-p", "err"]]


def test_restart_web_is_delayed_and_refused_during_an_update(ops, monkeypatch):
    seen = []
    _fake_run(monkeypatch, "LoadState=loaded", record=seen)
    monkeypatch.setattr(self_update, "_saved_state", lambda: {"phase": "running"})
    assert ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": "control-deck-web.service", "reason": "試験のため"}).status_code == 409
    assert not any(argv[0] == "systemd-run" for argv in seen)
    monkeypatch.setattr(self_update, "_saved_state", lambda: {})
    monkeypatch.setattr(LinuxPlatform, "web_active", lambda _self, _run: True)
    body = ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": "control-deck-web.service", "reason": "試験のため"}).json()
    assert body["scheduled"] is True
    delayed = next(argv for argv in seen if argv[0] == "systemd-run")
    assert "--on-active=3s" in delayed, "自分自身は遅らせた独立のジョブから再起動する"
    assert not any(argv[:3] == ["systemctl", "--user", "restart"] for argv in seen), "要求の中で直接止めない"


def test_mutating_tools_require_a_reason_and_failures_are_audited(ops, monkeypatch):
    _fake_run(monkeypatch, "LoadState=loaded", returncode=1)
    assert ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": "noesis.service"}).status_code == 422
    assert ops.call(ops_tools.OPS_RESTART_TOOL, {"unit": "noesis.service", "reason": "試験のため"}).status_code == 502
    rows = _audits()
    assert [r.result for r in rows] == ["failure", "failure"], "断りも実行の失敗も、操作の道具は failure で監査に残す"


# ---------------------------------------------------------------- 秘密
def test_logs_redact_secrets_and_bound_output(ops, monkeypatch):
    secret = "sk" + "-" + "abcdef1234567890ABCDEF"   # 見本の鍵は実行時に組み立てる（関門の「秘密の値」に当たらないように）
    KEY, BEARER = "api" + "_key", "Bea" + "rer"
    raw = "\n".join([f"Nov 29 12:00:0{i} host x: {KEY}=hunter2hunter2 Authorization: {BEARER} abcdefghijklmnop {secret}" for i in range(9)]
                    + ["ordinary line"])
    _fake_run(monkeypatch, raw)
    body = ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service", "contains": "ordinary"}).json()
    assert body["log"].endswith("ordinary line") and body["lines"] == 1
    body = ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service"}).json()
    assert secret not in json.dumps(body) and "hunter2hunter2" not in body["log"] and "abcdefghijklmnop" not in body["log"]
    assert ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service", "lines": 100000}).status_code == 422
    assert ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service", "extra": 1}).status_code == 422


def test_history_hides_secret_in_error(ops, monkeypatch):
    monkeypatch.setattr(self_update, "status", lambda refresh=True: {"current_sha": "a" * 40, "job": {"phase": "failed", "error": "token=abcd1234efgh5678"}})
    monkeypatch.setattr(self_update, "history", lambda: [{"phase": "failed", "error": "password: supersecretvalue1", "old_sha": "a" * 40}])
    text = json.dumps(ops.call(ops_tools.OPS_HISTORY_TOOL).json())
    assert "supersecretvalue1" not in text


# ---------------------------------------------------------------- 更新・戻し
def _status(available=True):
    return {"error": "", "can_update": True, "current_release_tag": "ControlDeck_v0.223", "release_tag": "ControlDeck_v0.224",
            "update_available": available, "remote_sha": "b" * 40, "current_sha": "a" * 40, "job": {}}


def test_update_dry_run_starts_nothing_and_mismatch_is_refused(ops, monkeypatch):
    started = []
    monkeypatch.setattr(self_update, "status", lambda refresh=True: _status())
    monkeypatch.setattr(self_update, "start", lambda sha, **kw: started.append(sha) or {"unit": "u"})
    body = ops.call(ops_tools.OPS_UPDATE_TOOL, {"reason": "確認のため", "dry_run": True}).json()
    assert body["started"] is False and body["plan"]["release"] == "ControlDeck_v0.224" and started == []
    assert ops.call(ops_tools.OPS_UPDATE_TOOL, {"reason": "試験のため", "expected_release": "ControlDeck_v0.999"}).status_code == 409
    assert started == []
    body = ops.call(ops_tools.OPS_UPDATE_TOOL, {"reason": "v0.224 を入れる", "expected_release": "ControlDeck_v0.224"}).json()
    assert body["started"] is True and started == ["b" * 40]
    assert ops.call(ops_tools.OPS_UPDATE_TOOL, {"reason": "試験のため", "expected_release": "main; rm -rf /"}).status_code == 422


def test_update_when_already_latest_does_not_start(ops, monkeypatch):
    started = []
    monkeypatch.setattr(self_update, "status", lambda refresh=True: _status(available=False))
    monkeypatch.setattr(self_update, "start", lambda sha, **kw: started.append(sha))
    assert ops.call(ops_tools.OPS_UPDATE_TOOL, {"reason": "試験のため"}).json()["started"] is False and started == []


def test_rollback_dry_run_and_schema_refusal(ops, monkeypatch):
    started = []
    plan = {"target_sha": "a" * 40, "release_tag": "ControlDeck_v0.222", "current_sha": "b" * 40, "current_release_tag": "ControlDeck_v0.223"}
    monkeypatch.setattr(self_update, "rollback_target", lambda target="previous": plan)
    monkeypatch.setattr(self_update, "start_rollback", lambda sha, **kw: started.append(sha) or {"unit": "u"})
    assert ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "確認のため", "dry_run": True}).json()["plan"] == plan and started == []
    assert ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "更新で壊れた"}).json()["started"] is True and started == ["a" * 40]
    assert ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "試験のため", "target": "HEAD~1"}).status_code == 422

    def refuse(target="previous"):
        raise self_update.SelfUpdateError("この範囲には DB の移行が含まれます")

    monkeypatch.setattr(self_update, "rollback_target", refuse)
    started.clear()
    assert ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "試験のため"}).status_code == 409 and started == []


class _Git:
    """self_update._git / _cmd の模擬。呼ばれた順を残し、指定の段で失敗させる。"""

    def __init__(self, monkeypatch, tmp_path, fail_health_first=True):
        self.calls = []
        self.health = 0
        self.fail_health_first = fail_health_first
        monkeypatch.setattr(self_update, "host", LinuxPlatform())
        monkeypatch.setattr(self_update, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "updates" / "control-deck.json")
        monkeypatch.setattr(self_update, "_history_path", lambda: tmp_path / "updates" / "history.json")
        monkeypatch.setattr(self_update, "_preflight", lambda: "a" * 40)
        monkeypatch.setattr(self_update, "_git", self.git)
        monkeypatch.setattr(self_update, "_cmd", self.cmd)
        monkeypatch.setattr(self_update, "_prepare", lambda: self.calls.append("prepare"))
        monkeypatch.setattr(self_update, "_health_check", self.check)

    def git(self, *args, **kw):
        self.calls.append("git " + " ".join(args))
        return "commit" if args[:1] == ("cat-file",) else ""

    def cmd(self, argv, **kw):
        self.calls.append(" ".join(argv[:3]))
        return "active"

    def check(self):
        self.health += 1
        self.calls.append("health")
        if self.fail_health_first and self.health == 1:
            raise self_update.SelfUpdateError("更新後のControlDeckが正常応答しません")


def test_rollback_restores_old_version_when_health_check_fails(tmp_path, monkeypatch):
    fake = _Git(monkeypatch, tmp_path)
    with pytest.raises(self_update.SelfUpdateError):
        self_update.rollback("c" * 40)
    resets = [c for c in fake.calls if c.startswith("git reset --hard")]
    assert resets == [f"git reset --hard {'c' * 40}", f"git reset --hard {'a' * 40}"], "戻し先へ移し、失敗したら元の版へ戻す"
    assert fake.calls.index("health") < fake.calls.index(resets[1]) and fake.health == 2, "戻した後にもう一度健康確認する"
    state = json.loads((tmp_path / "updates" / "control-deck.json").read_text())
    assert state["phase"] == "failed" and state["kind"] == "rollback"
    assert any("deck.sh backup" in c or c.startswith("bash") for c in fake.calls), "移す前にバックアップを取る"


def test_rollback_success_records_history(tmp_path, monkeypatch):
    fake = _Git(monkeypatch, tmp_path, fail_health_first=False)
    self_update.rollback("c" * 40)
    state = json.loads((tmp_path / "updates" / "control-deck.json").read_text())
    assert state["phase"] == "succeeded" and state["new_sha"] == "c" * 40 and state["kind"] == "rollback"
    assert self_update.history()[0]["kind"] == "rollback"
    assert fake.health == 1


def test_rollback_target_refuses_schema_changes_and_non_ancestors(tmp_path, monkeypatch):
    head, older = "b" * 40, "a" * 40
    monkeypatch.setattr(self_update, "host", LinuxPlatform())
    monkeypatch.setattr(self_update, "_preflight", lambda: head)
    monkeypatch.setattr(self_update, "_release_names", lambda: {older: "ControlDeck_v0.222", head: "ControlDeck_v0.223"})
    monkeypatch.setattr(self_update, "history", lambda: [{"phase": "succeeded", "old_sha": older, "new_sha": head}])
    diff = {"value": "backend/alembic/versions/x_new.py"}
    monkeypatch.setattr(self_update, "_git", lambda *a, **k: diff["value"] if a[0] == "diff" else "")
    ancestor = {"code": 0}
    monkeypatch.setattr(self_update.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, ancestor["code"], b"", b""))
    with pytest.raises(self_update.SelfUpdateError, match="DB の移行"):
        self_update.rollback_target("previous")
    diff["value"] = ""
    assert self_update.rollback_target("previous")["target_sha"] == older
    assert self_update.rollback_target("ControlDeck_v0.222")["release_tag"] == "ControlDeck_v0.222"
    ancestor["code"] = 1
    with pytest.raises(self_update.SelfUpdateError, match="より前"):
        self_update.rollback_target("previous")
    with pytest.raises(self_update.SelfUpdateError):
        self_update.rollback_target("HEAD~3")


# ---------------------------------------------------------------- バックアップ
def test_backup_goes_outside_update_markers_and_never_returns_contents(ops, monkeypatch, tmp_path):
    from app import config

    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(ops_tools, "_repo", lambda: tmp_path)

    def run(argv, **kw):
        (tmp_path / "backups" / "ops" / "control-deck-backup-1.tar.gz").write_bytes(b"x" * 10)
        return subprocess.CompletedProcess(argv, 0, "SECRET-IN-STDOUT", "")

    monkeypatch.setattr(ops_tools, "_run", run)
    body = ops.call(ops_tools.OPS_BACKUP_CREATE_TOOL, {"reason": "更新の前"}).json()
    assert body["created"] is True and "SECRET" not in json.dumps(body)
    assert not list((tmp_path / "updates").glob("backup-*")), "restarts.planned_update_restart の印（updates/backup-*）を作らない"
    listing = ops.call(ops_tools.OPS_BACKUP_LIST_TOOL).json()
    assert listing["backups"][0]["name"].endswith("control-deck-backup-1.tar.gz")
    assert set(listing["backups"][0]) == {"kind", "name", "size_mb", "created_at"}


def test_git_state_uses_read_only_git_commands(ops, monkeypatch):
    seen = []
    _fake_run(monkeypatch, "main", record=seen)
    assert ops.call(ops_tools.OPS_GIT_TOOL).status_code == 200
    verbs = {argv[3] for argv in seen if argv[0] == "git"}
    assert verbs <= {"status", "rev-parse", "log", "describe", "branch", "rev-list", "worktree"}, verbs
    assert not verbs & {"pull", "checkout", "reset", "fetch", "merge", "clean"}


# ---------------------------------------------------------------- 箱の中継・作業場
class _Chunks(httpx.AsyncByteStream):
    def __init__(self, body):
        self.body = body

    async def __aiter__(self):
        yield self.body


def _json(value):
    return httpx.Response(200, stream=_Chunks(json.dumps(value).encode()))


def _relay(**kwargs):
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith("/tools"):
            names = ["control_deck.report", "control_deck.ops_restart", "control_deck.diagnostics"]
            return _json({"tools": [{"name": n} for n in names]})
        return _json({"ok": True})

    app = gw.create_app(name="box", upstream="http://prod.invalid", transport=httpx.MockTransport(handler), mcp_token="t", **kwargs)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://relay"), seen


def test_relay_passes_ops_tools_only_with_allow_ops():
    async def go(allow_ops):
        client, seen = _relay(allow_ops=allow_ops)
        async with client as c:
            call = await c.post(f"{gw.MCP_API}/call", json={"name": "control_deck.ops_restart", "arguments": {}})
            listed = (await c.get(f"{gw.MCP_API}/tools")).json()["tools"]
            health = (await c.get("/healthz")).json()
        return call.status_code, [t["name"] for t in listed], health["ops"]

    assert asyncio.run(go(False)) == (403, ["control_deck.report"], False)
    assert asyncio.run(go(True)) == (200, ["control_deck.report", "control_deck.ops_restart"], True)

    async def no_tools():
        client, _ = _relay(allow_ops=True, allow_tools=False)
        async with client as c:
            return (await c.post(f"{gw.MCP_API}/call", json={"name": "control_deck.ops_restart"})).status_code

    assert asyncio.run(no_tools()) == 403, "道具を許さない箱は ops も通さない"


def test_relay_ops_names_match_the_tool_module():
    assert gw.OPS_TOOLS == frozenset(ops_tools.OPS_TOOLS)
    assert gw.OPS_READ_TOOLS == frozenset(ops_tools.READ_TOOLS), "読むだけの箱へ通す集合は、状態を変えない道具と同じ"
    assert set(ops_tools.ASYNC_TOOLS) == set(ops_tools._ASYNC_HANDLERS) | {ops_tools.OPS_LOGS_TOOL}
    assert not gw.OPS_TOOLS & gw.MCP_ALLOWED_TOOLS
    assert {t["name"] for t in ops_tools.tool_definitions()} == set(ops_tools.OPS_TOOLS)


def test_ops_capability_needs_tools_and_settings_manage():
    assert "ops" in sandbox.CAPABILITIES
    assert workspaces.required_permission("llm_app", ["llm", "tools", "ops"]) == "settings.manage"
    assert workspaces.required_permission("app", ["tools"]) == "terminal.use"
    with pytest.raises(sandbox.SandboxError):
        workspaces.plan("controldeck", "llm_app", ["llm", "ops"])
    assert "ops" in workspaces.plan("controldeck", "llm_app", ["tools", "ops"])[1]


def test_gateway_health_distinguishes_ops(monkeypatch):
    import io
    import urllib.request

    def fake(url, timeout=2):
        return io.BytesIO(json.dumps({"llm": True, "tools": True, "mcp": True, "ops": False}).encode())

    class Resp(io.BytesIO):
        status = 200
        __enter__ = lambda self: self
        __exit__ = lambda self, *a: None

    monkeypatch.setattr(urllib.request, "urlopen", lambda url, timeout=2: Resp(json.dumps({"llm": True, "tools": True, "mcp": True}).encode()))
    assert sandbox._gateway_healthy(1, llm=True, tools=True)
    assert not sandbox._gateway_healthy(1, llm=True, tools=True, ops=True), "ops を付けた箱は、ops 無しの中継を作り直す"


def test_ops_skill_names_only_real_tools_and_is_in_the_catalog():
    """復旧のスキル（controldeck-ops）が、存在しない道具を教えない。第 2 段の道具には印を付ける。"""
    import re
    from pathlib import Path

    from app.skills import catalog

    text = (Path(catalog.bundled_source("controldeck-ops")) / "SKILL.md").read_text(encoding="utf-8")
    named = set(re.findall(r"control_deck\.ops_[a-z_]+", text))
    assert named <= set(ops_tools.OPS_TOOLS) and named, named - set(ops_tools.OPS_TOOLS)
    assert "controldeck-ops" in catalog.BY_ID
    for phrase in ("前の版へ戻す", "本番の checkout を直接書き換えない", "ターミナル", "（第 3 段で追加）", "watchdog"):
        assert phrase in text, phrase


# ================================================================ 第 2 段（2026-11-30）
ALL_NEW_MUTATING = (ops_tools.OPS_UNIT_STOP_TOOL, ops_tools.OPS_UNIT_START_TOOL, ops_tools.OPS_ADDON_UPDATE_TOOL,
                    ops_tools.OPS_RUNTIME_START_TOOL, ops_tools.OPS_RUNTIME_STOP_TOOL, ops_tools.OPS_JOB_CANCEL_TOOL)


@pytest.mark.parametrize("name", ops_tools.OPS_TOOLS)
def test_every_ops_tool_refuses_a_token_that_is_not_the_boxs_own(ops, monkeypatch, name):
    """能力の検査: 箱の名前の頭だけ偽っても、token の持ち主が箱と一致しなければ全ての道具が 404（新しい道具を足しても外れない）。"""
    _fake_run(monkeypatch, "x")
    token = agent_mcp.issue_opencode_token(ops.users["admin"], "assistant-chat-1")
    response = ops.call(name, {"unit": "noesis.service", "reason": "試験のため"}, token=token)
    assert response.status_code == 404
    assert _audits() == []


def test_read_only_box_gets_read_tools_only(ops, monkeypatch):
    _fake_run(monkeypatch, "LoadState=loaded")
    listed = set(ops.tools(box="read-box"))
    assert set(ops_tools.READ_TOOLS) <= listed
    assert not listed & set(ops_tools.MUTATING_TOOLS), "読むだけの箱には操作の道具を出さない"
    for name in ops_tools.MUTATING_TOOLS:
        response = ops.call(name, {"unit": "noesis.service", "reason": "試験のため", "confirmed_by_user": True}, box="read-box")
        assert response.status_code == 404, name
    assert _audits() == []
    assert ops.call(ops_tools.OPS_GIT_TOOL, box="read-box").status_code == 200
    assert set(ops.tools(box="ops-box")) >= set(ops_tools.OPS_TOOLS)


def test_relay_read_only_passes_read_tools_only():
    async def go(**kwargs):
        client, _ = _relay(allow_ops=True, **kwargs)
        async with client as c:
            codes = {}
            for name in ("control_deck.ops_status", "control_deck.ops_restart", "control_deck.ops_unit_stop"):
                codes[name] = (await c.post(f"{gw.MCP_API}/call", json={"name": name, "arguments": {}})).status_code
            return codes, (await c.get("/healthz")).json()

    codes, health = asyncio.run(go(ops_read_only=True))
    assert codes == {"control_deck.ops_status": 200, "control_deck.ops_restart": 403, "control_deck.ops_unit_stop": 403}
    assert health["ops"] is True and health["ops_write"] is False
    codes, health = asyncio.run(go())
    assert set(codes.values()) == {200} and health["ops_write"] is True


def test_workspace_ops_level_is_set_by_admin_and_needs_tools(monkeypatch, tmp_path):
    saved, stopped = [], []

    class Box:
        name = "ws-1"
        path = tmp_path
        meta = {"capabilities": ["llm", "tools"]}

        @property
        def capabilities(self):
            return frozenset(self.meta["capabilities"])

    box = Box()
    monkeypatch.setattr(workspaces, "get", lambda name, username: box)
    monkeypatch.setattr(sandbox, "_save_meta", lambda path, meta: saved.append(list(meta["capabilities"])))
    monkeypatch.setattr(sandbox, "gateway_stop", lambda b: stopped.append(b.name))
    assert workspaces.set_ops("ws-1", "u", "read")["capabilities"] == ["llm", "tools", "ops_read"]
    assert sandbox.ops_level(box.capabilities) == "read"
    assert workspaces.set_ops("ws-1", "u", "write")["capabilities"] == ["llm", "tools", "ops"], "操作は読むを含む。二重に持たない"
    assert workspaces.set_ops("ws-1", "u", "write")["changed"] is False
    assert workspaces.set_ops("ws-1", "u", "none")["capabilities"] == ["llm", "tools"]
    assert len(saved) == 3 and stopped == ["ws-1"] * 3, "変えたら古い設定の中継を止める"
    with pytest.raises(sandbox.SandboxError):
        workspaces.set_ops("ws-1", "u", "root")
    box.meta["capabilities"] = ["llm"]
    with pytest.raises(sandbox.SandboxError):
        workspaces.set_ops("ws-1", "u", "read")
    assert workspaces.required_permission("app", ["tools", "ops_read"]) == "settings.manage"
    assert "ops_read" in workspaces.plan("controldeck", "llm_app", ["tools", "ops_read"])[1]
    assert "ops_read" not in workspaces.plan("controldeck", "llm_app", ["tools", "ops", "ops_read"])[1]


def test_ops_endpoint_needs_settings_manage(admin_client, monkeypatch):
    from app.integrations.opencode import router as oc_router

    from fastapi.testclient import TestClient

    app = FastAPI()          # opencode のルーターは機能が有効なときだけ main に付くので、同じ DB・同じログインで単体のアプリへ付ける
    app.include_router(oc_router.router, prefix="/api/v1")
    api = TestClient(app, cookies=admin_client.cookies)
    monkeypatch.setattr(workspaces, "set_ops", lambda name, username, level: {"level": level, "capabilities": [], "changed": True})
    response = api.put("/api/v1/opencode/workspaces/ws-1/ops", json={"level": "read"}, headers=CSRF_HEADERS)
    assert response.status_code == 200 and response.json()["level"] == "read"
    assert any(route.path.endswith("/workspaces/{name}/ops") for route in oc_router.router.routes)
    with SessionLocal() as db:
        assert db.execute(select(AuditLog).where(AuditLog.action == "opencode.workspace.ops")).scalars().first() is not None


def test_cli_box_ops_default_is_read_only():
    """クラウドの CLI の箱へ渡す本番の道具の既定は「読むだけ」。start_relay の既定は渡さない（""）で、渡す呼び出しがこの定数を使う。"""
    from app.maintenance import cli_box

    assert cli_box.OPS_DEFAULT == "read"


# ---------------------------------------------------------------- 守る資料の照合（ログ・ジョブ）
PROTECTED = ("本発明は、基板の端部に設けた凹部へ弾性体を嵌合させ、嵌合の深さに応じて共振周波数を連続的に変化させることで、"
             "従来は不可能であった広帯域の振動吸収を実現する。")


def _guard_index(monkeypatch):
    from app.models_mgmt import content_guard

    index = content_guard.build_index([("doc-1", PROTECTED)])

    async def ready():
        return index

    monkeypatch.setattr(content_guard, "ensure_ready", ready)


def test_logs_hide_lines_that_copy_protected_text(ops, monkeypatch):
    _guard_index(monkeypatch)
    raw = "\n".join(["Nov 30 12:00:00 host x: ordinary line", f"Nov 30 12:00:01 host x: prompt={PROTECTED}", "Nov 30 12:00:02 host x: tail line"])
    _fake_run(monkeypatch, raw)
    body = ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service"}).json()
    assert "弾性体" not in body["log"] and body["protected_lines_hidden"] == 1
    assert "ordinary line" in body["log"] and "tail line" in body["log"], "当たらない行は返す"
    for box in ("ops-box", "read-box"):
        assert "弾性体" not in ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service"}, box=box).text


def test_logs_are_refused_when_the_guard_cannot_check(ops, monkeypatch):
    from app.models_mgmt import content_guard

    async def broken():
        raise content_guard.IndexUnavailable()

    monkeypatch.setattr(content_guard, "ensure_ready", broken)
    _fake_run(monkeypatch, "Nov 30 12:00:00 host x: ordinary line")
    response = ops.call(ops_tools.OPS_LOGS_TOOL, {"unit": "control-deck-web.service"})
    assert response.status_code == 503 and "ordinary" not in response.text, "照合できないなら返さない（fail-closed）"


def test_jobs_list_hides_protected_titles_and_secrets(ops, monkeypatch):
    from app.jobs import service as jobs

    _guard_index(monkeypatch)

    async def fake_list(kind_prefix="", limit=30, owner_user_id=None):
        return [{"id": "j1", "kind": "workflow", "title": PROTECTED, "status": "failed", "error": "token=abcd1234efgh5678", "created_at": 1.0},
                {"id": "j2", "kind": "model.pull", "title": "モデル取得", "status": "running", "error": "", "created_at": 2.0}]

    monkeypatch.setattr(jobs, "list_any", fake_list)
    body = ops.call(ops_tools.OPS_JOBS_TOOL, {}, box="read-box").json()
    assert "弾性体" not in json.dumps(body, ensure_ascii=False) and "abcd1234efgh5678" not in json.dumps(body)
    assert body["protected_hidden"] == 1 and [j["title"] for j in body["jobs"]][1] == "モデル取得"
    only = ops.call(ops_tools.OPS_JOBS_TOOL, {"status": "running"}).json()
    assert [j["id"] for j in only["jobs"]] == ["j2"]
    assert ops.call(ops_tools.OPS_JOBS_TOOL, {"status": "x"}).status_code == 422


def test_config_read_redacts_values_and_rejects_unknown_sections(ops, monkeypatch):
    import types

    from app import config

    class Section:
        def model_dump(self, mode="json"):
            return {"host": "127.0.0.1", "api" + "_key": "hunter2hunter2", "nested": {"pass" + "word": "supersecretvalue1"}}

    real = config.get_config()
    monkeypatch.setattr(config, "get_config", lambda: types.SimpleNamespace(data_dir=real.data_dir, server=Section()))
    body = ops.call(ops_tools.OPS_CONFIG_READ_TOOL, {"section": "server"}, box="read-box").json()
    assert "hunter2hunter2" not in json.dumps(body) and "supersecretvalue1" not in json.dumps(body) and body["value"]["host"] == "127.0.0.1"
    assert "server" in ops.call(ops_tools.OPS_CONFIG_READ_TOOL).json()["sections"]
    assert ops.call(ops_tools.OPS_CONFIG_READ_TOOL, {"section": "../../etc"}).status_code == 422
    assert ops.call(ops_tools.OPS_CONFIG_READ_TOOL, {"section": "auto_update"}).json()["value"]["hold_on_rollback"] in (True, False)


def test_addons_and_runtimes_are_read_only_views(ops, monkeypatch):
    from app.features import registry
    from app.models_mgmt import local_llm

    monkeypatch.setattr(registry, "list_features", lambda: [{"id": "demo", "name": "デモ", "kind": "release-bundle", "installed": True,
                                                             "enabled": True, "managed": True, "version": "1.0", "health": "healthy",
                                                             "error": "token=abcd1234efgh5678", "executable": "/secret/path"}])
    monkeypatch.setattr(local_llm, "list_instances", lambda: [{"runtime": "strata", "alias": "m1", "loaded": True, "port": 8101,
                                                              "model_path": "/data/models/dir/model.gguf", "role": "llm"}])
    addons = ops.call(ops_tools.OPS_ADDONS_TOOL, box="read-box").json()
    assert addons["addons"][0]["id"] == "demo" and "executable" not in addons["addons"][0] and "abcd1234efgh5678" not in json.dumps(addons)
    rows = ops.call(ops_tools.OPS_RUNTIMES_TOOL, box="read-box").json()["instances"]
    assert rows[0]["model"] == "model.gguf" and "/data/models" not in json.dumps(rows), "ディレクトリは返さない"


# ---------------------------------------------------------------- 薄い操作（既存の関所を呼ぶだけ・止める系は確認つき）
def test_unit_stop_refuses_web_needs_confirmation_and_dry_run_changes_nothing(ops, monkeypatch):
    seen = []
    _fake_run(monkeypatch, "LoadState=loaded\nActiveState=active\nSubState=running", record=seen)
    base = {"unit": "noesis.service", "reason": "試験のため"}
    assert ops.call(ops_tools.OPS_UNIT_STOP_TOOL, {**base, "unit": "control-deck-web.service"}).status_code == 403, "本体は止めない（道具ごと使えなくなる）"
    assert ops.call(ops_tools.OPS_UNIT_STOP_TOOL, {**base, "unit": "sshd.service"}).status_code == 403
    assert ops.call(ops_tools.OPS_UNIT_START_TOOL, {**base, "unit": "cd-sandbox-x-gateway.service"}).status_code == 403
    assert ops.call(ops_tools.OPS_UNIT_STOP_TOOL, base).status_code == 409, "確認（confirmed_by_user）が無ければ止めない"
    dry = ops.call(ops_tools.OPS_UNIT_STOP_TOOL, {**base, "dry_run": True}).json()
    assert dry["dry_run"] is True and dry["stopped"] is False
    assert not any(argv[:3] == ["systemctl", "--user", "stop"] for argv in seen)
    done = ops.call(ops_tools.OPS_UNIT_STOP_TOOL, {**base, "confirmed_by_user": True}).json()
    assert done["stopped"] is True and ["systemctl", "--user", "stop", "noesis.service"] in seen
    assert ops.call(ops_tools.OPS_UNIT_START_TOOL, {**base, "unit": "cdapp-demo.service"}).json()["started"] is True
    assert ["systemctl", "--user", "start", "cdapp-demo.service"] in seen
    rows = _audits()
    assert [json.loads(r.metadata_json)["tool"] for r in rows if r.result == "success"][-2:] == ["ops_unit_stop", "ops_unit_start"]
    assert any(json.loads(r.metadata_json).get("unit") == "noesis.service" for r in rows)


def test_job_cancel_calls_the_existing_gate_with_confirmation(ops, monkeypatch):
    from app.jobs import router as jobs_router
    from app.jobs import service as jobs

    calls = []

    async def gate(job_id, user_id):
        calls.append((job_id, user_id))
        if job_id == "gone":
            raise LookupError(job_id)
        return True

    async def get_any(job_id):
        return {"id": job_id, "kind": "model.pull", "title": "取得", "status": "running", "owner_user_id": None} if job_id != "none" else None

    monkeypatch.setattr(jobs_router, "cancel_visible_job", gate)
    monkeypatch.setattr(jobs, "get_any", get_any)
    monkeypatch.setattr(jobs, "visible_to", lambda record, uid: True)
    base = {"reason": "止まらないため"}
    assert ops.call(ops_tools.OPS_JOB_CANCEL_TOOL, {**base, "job_id": "j1"}).status_code == 409 and calls == []
    assert ops.call(ops_tools.OPS_JOB_CANCEL_TOOL, {**base, "job_id": "j1", "dry_run": True}).json()["plan"]["id"] == "j1" and calls == []
    assert ops.call(ops_tools.OPS_JOB_CANCEL_TOOL, {**base, "job_id": "none", "confirmed_by_user": True}).status_code == 404
    assert ops.call(ops_tools.OPS_JOB_CANCEL_TOOL, {**base, "job_id": "../x", "confirmed_by_user": True}).status_code == 422
    assert ops.call(ops_tools.OPS_JOB_CANCEL_TOOL, {**base, "job_id": "j1", "confirmed_by_user": True}).json()["canceled"] is True
    assert calls == [("j1", ops.users["admin"])], "取り消しは jobs/router の関所を、箱の持ち主として通る"


def test_job_cancel_endpoint_still_uses_the_same_gate(admin_client, monkeypatch):
    """画面の取り消し API は、道具と同じ関所（cancel_visible_job）を通る（経路を 2 つにしない）。"""
    from app.jobs import router as jobs_router

    async def gate(job_id, user_id):
        return True

    monkeypatch.setattr(jobs_router, "cancel_visible_job", gate)
    assert admin_client.post("/api/v1/jobs/j-x/cancel", headers=CSRF_HEADERS).status_code == 200

    async def missing(job_id, user_id):
        raise LookupError(job_id)

    monkeypatch.setattr(jobs_router, "cancel_visible_job", missing)
    assert admin_client.post("/api/v1/jobs/j-x/cancel", headers=CSRF_HEADERS).status_code == 404


def test_addon_update_goes_through_the_feature_update_gate(ops, monkeypatch):
    import types

    from app.features import registry
    from app.features import router as features_router

    started = []
    monkeypatch.setattr(features_router, "start_update_job", lambda addon_id, user_id, key=None: started.append((addon_id, user_id)) or types.SimpleNamespace(id="job-9"))
    monkeypatch.setattr(registry, "status", lambda feature_id: {"version": "1.0", "managed": True, "installed": True})
    known = sorted(registry.KNOWN_FEATURES)[0]
    base = {"addon_id": known, "reason": "新しい版のため"}
    assert ops.call(ops_tools.OPS_ADDON_UPDATE_TOOL, {**base, "addon_id": "no-such-addon"}).status_code == 404
    assert ops.call(ops_tools.OPS_ADDON_UPDATE_TOOL, {**base, "addon_id": "../x"}).status_code == 404
    assert ops.call(ops_tools.OPS_ADDON_UPDATE_TOOL, base).status_code == 409 and started == []
    assert ops.call(ops_tools.OPS_ADDON_UPDATE_TOOL, {**base, "dry_run": True}).json()["dry_run"] is True and started == []
    assert ops.call(ops_tools.OPS_ADDON_UPDATE_TOOL, {**base, "confirmed_by_user": True}).json()["job_id"] == "job-9"
    assert started == [(known, ops.users["admin"])]


def test_runtime_tools_use_the_local_llm_gate(ops, monkeypatch):
    from app.models_mgmt import local_llm

    calls = []
    items = {"m1": {"runtime": "strata", "alias": "m1", "loaded": False, "port": 8101},
             "m2": {"runtime": "strata", "alias": "m2", "loaded": True, "port": 8102}}

    async def ensure_ready(alias, *, timeout_seconds=240):
        calls.append(("start", alias))
        return alias != "bad"

    monkeypatch.setattr(local_llm, "find", lambda alias: items.get(alias))
    monkeypatch.setattr(local_llm, "ensure_ready", ensure_ready)
    monkeypatch.setattr(local_llm, "stop_instance", lambda alias: calls.append(("stop", alias)) or (True, ""))
    base = {"reason": "試験のため"}
    assert ops.call(ops_tools.OPS_RUNTIME_START_TOOL, {**base, "alias": "nope"}).status_code == 404
    assert ops.call(ops_tools.OPS_RUNTIME_START_TOOL, {**base, "alias": "m1;rm"}).status_code == 422
    assert ops.call(ops_tools.OPS_RUNTIME_START_TOOL, {**base, "alias": "m1", "dry_run": True}).json()["started"] is False and calls == []
    assert ops.call(ops_tools.OPS_RUNTIME_START_TOOL, {**base, "alias": "m2"}).json()["started"] is False and calls == [], "載っていれば何もしない"
    assert ops.call(ops_tools.OPS_RUNTIME_START_TOOL, {**base, "alias": "m1"}).json()["started"] is True and calls == [("start", "m1")]
    assert ops.call(ops_tools.OPS_RUNTIME_STOP_TOOL, {**base, "alias": "m2"}).status_code == 409
    assert ops.call(ops_tools.OPS_RUNTIME_STOP_TOOL, {**base, "alias": "m2", "confirmed_by_user": True}).json()["stopped"] is True
    assert calls == [("start", "m1"), ("stop", "m2")]
    monkeypatch.setattr(local_llm, "stop_instance", lambda alias: (False, "token=abcd1234efgh5678 失敗"))
    failed = ops.call(ops_tools.OPS_RUNTIME_STOP_TOOL, {**base, "alias": "m2", "confirmed_by_user": True})
    assert failed.status_code == 502 and "abcd1234efgh5678" not in failed.text
    assert [r.result for r in _audits()][-1] == "failure"


# ---------------------------------------------------------------- 戻した版を保留にする
@pytest.fixture
def hold_env(tmp_path, monkeypatch):
    from app.maintenance import auto_update

    monkeypatch.setattr(auto_update, "data_dir", lambda: tmp_path)
    return auto_update


def test_rollback_holds_the_latest_release_and_auto_update_skips_it(hold_env, monkeypatch):
    auto_update = hold_env
    # 保留解除を検証するため、他の試験が残した実行中ジョブとは切り離す。
    monkeypatch.setattr(auto_update, "job_reasons", lambda: [])
    started = []
    latest = {"release_tag": "ControlDeck_v0.224", "remote_sha": "b" * 40, "update_available": True, "job": {}}
    monkeypatch.setattr(self_update, "status", lambda *a, **k: dict(latest))
    monkeypatch.setattr(self_update, "start", lambda sha, **kw: started.append(sha) or {})
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v0.224", "b" * 40))

    async def no_notify(*a, **k):
        return None

    monkeypatch.setattr(auto_update, "notify", no_notify)
    assert self_update._hold_latest("a" * 40) == {"sha": "b" * 40, "release_tag": "ControlDeck_v0.224"}
    assert auto_update.get_hold()["sha"] == "b" * 40
    assert asyncio.run(auto_update.tick(None, 1000.0)) is None and started == [], "戻した版を保留にしたので、最新へ上げ直さない"
    latest.update(release_tag="ControlDeck_v0.225", remote_sha="c" * 40)
    asyncio.run(auto_update.tick(None, 1000.0))
    assert started == ["c" * 40] and auto_update.get_hold() is None, "新しい Release が出たら保留は解ける"


def test_hold_is_optional_and_a_manual_update_clears_it(hold_env, monkeypatch):
    auto_update = hold_env
    monkeypatch.setattr(self_update, "_remote_release", lambda: ("ControlDeck_v0.224", "b" * 40))
    auto_update.save_settings({"hold_on_rollback": False})
    assert self_update._hold_latest("a" * 40) is None and auto_update.get_hold() is None, "設定が切なら保留しない"
    auto_update.save_settings({"hold_on_rollback": True})
    assert self_update._hold_latest("b" * 40) is None, "戻し先が最新と同じなら保留しない"
    auto_update.set_hold("b" * 40, "ControlDeck_v0.224")
    monkeypatch.setattr(self_update, "status", lambda *a, **k: {"error": "", "can_update": True, "remote_sha": "b" * 40, "update_available": True,
                                                                 "release_tag": "ControlDeck_v0.224"})
    monkeypatch.setattr(self_update, "host", LinuxPlatform())
    monkeypatch.setattr(self_update, "_cmd", lambda *a, **k: str(os.getpid()))
    monkeypatch.setattr(self_update, "_write_state", lambda state: None)
    self_update.start("b" * 40)
    assert auto_update.get_hold() is None, "利用者・道具の明示の更新は保留を解く"
    auto_update.set_hold("b" * 40)
    self_update.start("b" * 40, automatic=True)
    assert auto_update.get_hold() is not None, "自動の更新は保留を解かない"


def test_history_and_rollback_plan_show_the_hold(ops, hold_env, monkeypatch):
    auto_update = hold_env
    auto_update.set_hold("b" * 40, "ControlDeck_v0.224")
    monkeypatch.setattr(self_update, "status", lambda refresh=True: {"current_sha": "a" * 40, "job": {}})
    monkeypatch.setattr(self_update, "history", lambda: [])
    assert ops.call(ops_tools.OPS_HISTORY_TOOL, box="read-box").json()["held"]["release_tag"] == "ControlDeck_v0.224"
    monkeypatch.setattr(self_update, "rollback_target", lambda target: {"target_sha": "a" * 40, "release_tag": "ControlDeck_v0.223"})
    plan = ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "不具合のため", "dry_run": True}).json()
    assert "自動更新の対象から外します" in plan["warning"]
    auto_update.save_settings({"hold_on_rollback": False})
    plan = ops.call(ops_tools.OPS_ROLLBACK_TOOL, {"reason": "不具合のため", "dry_run": True}).json()
    assert "保留も切" in plan["warning"]


def test_auto_update_settings_api_accepts_hold_flag(admin_client, hold_env):
    response = admin_client.put("/api/v1/system/control-deck-update/auto", json={"hold_on_rollback": False}, headers=CSRF_HEADERS)
    assert response.status_code == 200 and response.json()["hold_on_rollback"] is False, response.text
    assert admin_client.put("/api/v1/system/control-deck-update/auto", json={"hold_on_rollback": "yes"}, headers=CSRF_HEADERS).status_code == 422


def test_selftest_warns_when_a_rollback_hold_lingers(hold_env):
    """戻した版の保留が 3 日以上続くと診断が警告する（気づかないと本番が古い版のまま残る）。"""
    import time

    from app.diagnostics import selftest

    auto_update = hold_env
    assert selftest._update_hold()[0] is True
    auto_update.set_hold("b" * 40, "ControlDeck_v0.224")
    assert selftest._update_hold()[0] is True, "保留したばかりは正常"
    path = auto_update._hold_path()
    old = json.loads(path.read_text())
    old["at"] = int(time.time()) - 4 * 86400
    path.write_text(json.dumps(old))
    status, text = selftest._update_hold()
    assert status == "warn" and "ControlDeck_v0.224" in text and "ops_update" in text
