"""端末を許していない機械が使った会話・作業場の AI に、この機械の上で直接動く道具を渡さない（docs/one-desk.md の「許可」）。

目的: AI の道具は許した管理者の権限で動くので、端末を許していない相手の会話では、道具の権限を 1 か所で減らし、どの引き継ぎでも落とさない。
評価: 本物の HTTP の口で借り手が会話・作業場を触り、発行された鍵で道具の一覧と呼び出しの両方を叩く。許しを外した直後・許し直した後・取り消した後・つなぎ直した後も見る。
  引き継ぎ（鍵の更新・持ち主の返事の途中・作業場の中継・チームの担い手・仕事の番号・分岐）は、1 つずつ同じ検査に通す。
対象: file:backend/app/addons/desk_marks.py, file:backend/app/addons/agent_mcp.py, file:backend/app/integrations/opencode/chat_server.py, feature:one-desk
根拠: 2027-01-02 の改修の段 S1 の、別のチームの点検。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.addons import agent_mcp, desk_marks, tokens
from tests.conftest import CSRF_HEADERS
from tests.test_desk import served, two, until  # noqa: F401 - served・two は fixture

STRONG = {*agent_mcp.NEXARCH_TOOLS, agent_mcp.DIAGNOSTICS_TOOL, agent_mcp.MACHINE_FILES_TOOL, agent_mcp.ops_tools.OPS_STATUS_TOOL}
BOX = "marked-box"


@pytest.fixture()
def desk(two, monkeypatch):          # noqa: F811
    """借り手が触れる会話と作業場。中の API は、受け取ったことにする。"""
    from app.addons import desk as relay
    from app.database import SessionLocal
    from app.maintenance import sandbox
    from app.models import Conversation, User

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"{}"})

    monkeypatch.setattr(relay, "_app", app)
    monkeypatch.setattr(sandbox, "load", lambda name, **_kw: SimpleNamespace(name=name, capabilities=["tools", "ops"]))
    with SessionLocal() as db:
        user = db.query(User).filter(User.username == "admin").one()
        talk = uuid.uuid4().hex
        db.add(Conversation(id=talk, owner_user_id=user.id, title="t"))
        db.commit()
        owner = user.id
    tools = FastAPI()
    tools.include_router(agent_mcp.router, prefix="/api/v1")
    with TestClient(tools) as client:
        yield SimpleNamespace(two=two, talk=talk, owner=owner, client=client, touch=lambda path: two.ask("POST", path, json={}))
    two.http.delete(f"/api/v1/chat/conversations/{talk}")


def strong(desk, job: str, token: str = "", **issued) -> set[str]:
    """この鍵で見える、強い道具。見えない物は、呼んでも断られることも確かめる。"""
    token = token or agent_mcp.issue_opencode_token(desk.owner, job, project_id="demo", **issued)
    headers = {**CSRF_HEADERS, "Authorization": f"Bearer {token}", agent_mcp.SANDBOX_HEADER: BOX}
    answer = desk.client.get("/api/v1/addons/agent-mcp/tools", headers=headers)
    assert answer.status_code == 200, answer.text
    seen = {tool["name"] for tool in answer.json()["tools"]} & STRONG
    for name in STRONG - seen:
        called = desk.client.post("/api/v1/addons/agent-mcp/call", headers=headers, json={"name": name, "arguments": {}})
        assert called.status_code in (403, 404), (name, called.text)
    return seen


def chat_key(desk) -> str:
    from app.integrations.opencode import chat_server

    return chat_server.server_key(Path("/synthetic/demo"), desk.owner, desk_marks.who(desk_marks.TALK + desk.talk))


# ---------------------------------------------------------------- 許しと道具
def test_the_tools_follow_the_permission_of_who_asked(desk):
    """画面だけの相手の会話に、強い道具は出ない。許しを変えると、同じ鍵のまますぐ変わる。持ち主の会話は変わらない。"""
    own = agent_mcp.issue_opencode_token(desk.owner, "chat-" + "0" * 12, project_id="demo")
    full = strong(desk, "", own)
    assert set(agent_mcp.NEXARCH_TOOLS) <= full and agent_mcp.DIAGNOSTICS_TOOL in full
    assert desk.touch(f"chat/conversations/{desk.talk}/send").status_code == 200
    lent = desk_marks.who(desk_marks.TALK + desk.talk)
    assert lent == [desk.two.id]
    token = agent_mcp.issue_opencode_token(desk.owner, f"chat-{chat_key(desk)}", project_id="demo", lent=lent)
    assert strong(desk, "", token) == full, "端末も許した相手は、今までどおり"
    desk.two.allow(desk=True, shell=False)
    assert strong(desk, "", token) == set() and strong(desk, "", own) == full
    desk.two.allow(desk=True, shell=True)
    assert strong(desk, "", token) == full
    desk.two.http.delete(f"/api/v1/addon-lending/{desk.two.id}")
    assert strong(desk, "", token) == set(), "取り消した相手が触った会話"


def test_reading_and_renaming_leave_no_mark(desk):
    desk.two.ask("GET", f"chat/conversations/{desk.talk}/messages")
    for harmless in ({"title": "x"}, {"archived": True}, {"title": "x", "code_team": None}):
        desk.two.ask("PATCH", f"chat/conversations/{desk.talk}", json=harmless)
    assert desk_marks.who(desk_marks.TALK + desk.talk) == []


def test_a_setting_the_owners_next_message_would_use_leaves_a_mark(desk, admin_client):
    """目的: 借り手が、後の持ち主の送信で AI の力が増える設定（AI チームの入切など）を会話に書いたら、印を付ける。持ち主がその会話で送っても、チームの道具は渡らない。
    評価: 本物の口で設定だけを変え、印・道具・持ち主の送信の答えを見る。会話の設定に項目が増えても、題名としまうことのほかは印が付く。対象: desk_marks.note・desk.Relay
    根拠: 2027-01-02 の別のチームの点検（設定の書き換えだけは、印が付かなかった）。"""
    desk.two.allow(desk=True, shell=False)
    for body in ({"code_team": True}, {"title": "x", "later": "y"}):
        assert desk_marks.who(desk_marks.TALK + desk.talk) == []
        assert desk.two.ask("PATCH", f"chat/conversations/{desk.talk}", json=body).status_code == 200
        assert desk_marks.who(desk_marks.TALK + desk.talk) == [desk.two.id], body
        if "code_team" not in body:
            break
        sent = admin_client.post(f"/api/v1/chat/conversations/{desk.talk}/send", json={"content": "x", "mode": "code", "code_team": True}, headers=CSRF_HEADERS)
        assert sent.status_code == 403 and "端末を許していない機械" in sent.json()["detail"]
        desk_marks.ended(desk_marks.TALK + desk.talk)


def test_a_workspace_made_by_the_borrower_is_marked(desk, monkeypatch):
    """目的: 作業場の AI の道具は、作る時に選ぶ。借り手が選んで作った作業場を、後で持ち主が使っても、強い道具は出ない。評価: 名前を任せて作り、答えが届いた時にはもう印が付いているか、作れなかったときは付かないかを見る。対象: desk_marks.made"""
    from app.addons import desk as relay

    async def app(scope, receive, send, status=201):
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": f'{{"name": "{BOX}"}}'.encode()})

    def slow(*given, mark=desk_marks.made):          # 印が付く前に「作れた」と答えると、その間だけ、制限の無い作業場になる
        time.sleep(0.2)
        mark(*given)

    monkeypatch.setattr(desk_marks, "made", slow)
    desk.two.allow(desk=True, shell=False)
    monkeypatch.setattr(relay, "_app", lambda *a: app(*a, status=422))
    desk.touch("opencode/workspaces")
    assert desk_marks.who(desk_marks.BOX + BOX) == []
    monkeypatch.setattr(relay, "_app", app)
    desk.touch("opencode/workspaces")
    assert desk_marks.who(desk_marks.BOX + BOX) == [desk.two.id] and strong(desk, f"sandbox-{BOX}") == set()
    desk_marks.ended(desk_marks.BOX + BOX)


# ---------------------------------------------------------------- 引き継ぎ
def _renewed(desk, monkeypatch):
    desk.touch(f"chat/conversations/{desk.talk}/resume-turn")
    old = agent_mcp.issue_opencode_token(desk.owner, "chat-" + "1" * 12, project_id="demo", lent=desk_marks.who(desk_marks.TALK + desk.talk))
    claims = tokens.verify(old, addon_id="control-deck", kind="agent-mcp", max_ttl_seconds=agent_mcp.MCP_TOKEN_TTL_SECONDS)
    return "", agent_mcp._renewed_token({**claims, "exp": int(time.time()) + 60})


def _during_the_owners_turn(desk, monkeypatch):
    desk_marks.started("2" * 12, desk.talk)
    desk.touch(f"chat/conversations/{desk.talk}/queue/x/steer")
    return "chat-" + "2" * 12, ""


def _before_the_server_is_known(desk, monkeypatch):
    desk.touch(f"chat/conversations/{desk.talk}/queue")
    desk_marks.started("3" * 12, desk.talk)
    return "chat-" + "3" * 12, ""


def _workspace(desk, monkeypatch):
    desk.touch(f"opencode/workspaces/{BOX}/lab/run")
    return f"sandbox-{BOX}", ""


def _talk_in_a_workspace(desk, monkeypatch):
    desk.touch(f"chat/conversations/{desk.talk}/send")
    desk_marks.started("4" * 12, desk.talk, BOX)
    return f"sandbox-{BOX}", ""


def _during_a_workspace_turn(desk, monkeypatch):
    desk_marks.started("5" * 12, desk.talk, BOX)
    desk.touch(f"chat/conversations/{desk.talk}/opencode/permission")
    return f"sandbox-{BOX}", ""


def _team_worker(desk, monkeypatch):
    from app.commander import leader_mcp

    monkeypatch.setattr(leader_mcp, "_read", lambda _id: {"origin": {"conversation_id": desk.talk}})
    desk.touch(f"chat/conversations/{desk.talk}/send")
    return "team-t0123abcd-1", ""


def _job(desk, monkeypatch):
    from app.database import SessionLocal
    from app.models import ChatMessage

    job = uuid.uuid4().hex[:10] + "-j"
    with SessionLocal() as db:
        db.add(ChatMessage(id=uuid.uuid4().hex, conversation_id=desk.talk, role="assistant", content="", status="completed", job_id=job, meta_json="{}"))
        db.commit()
    desk.touch(f"chat/conversations/{desk.talk}/send")
    return job, ""


def _fork(desk, monkeypatch):
    desk.touch(f"chat/conversations/{desk.talk}/send")
    desk_marks.copy(desk.talk, "forked")
    desk_marks.started("6" * 12, "forked")
    return "chat-" + "6" * 12, ""


@pytest.mark.parametrize("way", [_renewed, _during_the_owners_turn, _before_the_server_is_known, _workspace, _talk_in_a_workspace, _during_a_workspace_turn, _team_worker, _job, _fork])
def test_the_mark_survives_every_handover(desk, monkeypatch, way):
    job, token = way(desk, monkeypatch)
    before = strong(desk, job, token)
    assert before, "端末も許した相手なら、道具はある"
    desk.two.allow(desk=True, shell=False)
    assert strong(desk, job, token) == set()


def test_a_forked_conversation_keeps_the_mark_through_the_real_entry(desk, admin_client):
    from app.database import SessionLocal
    from app.models import ChatMessage

    message = uuid.uuid4().hex
    with SessionLocal() as db:
        db.add(ChatMessage(id=message, conversation_id=desk.talk, role="user", content="a", status="completed", meta_json="{}"))
        db.commit()
    desk.touch(f"chat/conversations/{desk.talk}/send")
    made = admin_client.post(f"/api/v1/chat/conversations/{desk.talk}/fork", json={"message_id": message}, headers=CSRF_HEADERS)
    assert made.status_code == 201, made.text
    assert desk_marks.who(desk_marks.TALK + made.json()["id"]) == [desk.two.id]
    admin_client.delete(f"/api/v1/chat/conversations/{made.json()['id']}", headers=CSRF_HEADERS)


def test_linking_again_hands_the_marks_to_the_new_permission(desk):
    """同じ機械がつなぎ直すと、許しの行の id が変わる。前に使っていた会話は、新しい許しで決まる。"""
    from app.addons import lending

    desk.touch(f"chat/conversations/{desk.talk}/send")
    [row] = [one for one in lending._borrowers() if one["id"] == desk.two.id]
    asked = lending.ask(row["name"], row["instance_id"])
    asyncio.run(lending.approve(asked["borrower_id"], [], desk.owner, desk=True, shell=False))
    try:
        assert desk_marks.who(desk_marks.TALK + desk.talk) == [asked["borrower_id"]] and desk_marks.limited([asked["borrower_id"]])
        asyncio.run(lending.change(asked["borrower_id"], [], desk=True, shell=True))
        assert not desk_marks.limited(desk_marks.who(desk_marks.TALK + desk.talk))
    finally:
        asyncio.run(lending.revoke(asked["borrower_id"]))


# ---------------------------------------------------------------- 会話のサーバー
def test_a_lent_conversation_gets_its_own_server_and_key(desk, monkeypatch, tmp_path):
    """借り手が触った会話は、サーバーも道具の鍵も、持ち主の会話と別。持ち主のサーバーに印が付いたら、空いた時に作り直す。"""
    from app.integrations.opencode import chat_server

    begun, project = [], tmp_path / "demo"
    project.mkdir()

    async def healthy(_server):
        return True

    def start(where, owner, key, lent=()):
        begun.append((key, list(lent)))
        server = chat_server.Server(key=key, port=1, password="x", unit="u", config=str(tmp_path / key), project=str(where), permission_file="p",
                                    started_at=0, last_used=0, owner=owner, app_version=chat_server.app_version())
        chat_server._save(server)
        return server

    (tmp_path / "servers").mkdir()
    monkeypatch.setattr(chat_server, "_state_dir", lambda: tmp_path / "servers")
    monkeypatch.setattr(chat_server, "workspace_box", lambda *_a: None)
    monkeypatch.setattr(chat_server, "reap_idle", lambda **_k: [])
    monkeypatch.setattr(chat_server, "_healthy", healthy)
    monkeypatch.setattr(chat_server, "_start", start)
    monkeypatch.setattr(chat_server, "_stop_unit", lambda _unit: None)
    monkeypatch.setattr(chat_server, "_busy", lambda _key: False)
    ask = lambda talk: asyncio.run(chat_server.ensure(project, desk.owner, conversation=talk))          # noqa: E731
    own = ask(desk.talk)
    assert ask("other").key == own.key and begun == [(own.key, [])]
    desk.touch(f"chat/conversations/{desk.talk}/send")
    lent = ask(desk.talk)
    assert lent.key != own.key and begun[-1] == (lent.key, [desk.two.id])
    old = chat_server.load(own.key)
    old.last_used = 0
    chat_server._save(old)
    assert chat_server.stale(old) and not chat_server.stale(chat_server.load(lent.key))
    assert ask("other").key == own.key and len(begun) == 3 and desk_marks.who(desk_marks.SERVER + own.key) == []


def test_the_key_written_for_the_server_names_the_borrower(monkeypatch, tmp_path):
    from app.integrations.opencode import provider

    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path)
    payload = provider._config_payload("chat-1", "http://127.0.0.1:8090/v1", "local", owner_user_id=1, project_id="demo", lent=["b1"])
    token = payload["mcp"]["controldeck_addons"]["environment"]["CONTROL_DECK_ADDON_MCP_TOKEN"]
    assert tokens.verify(token, addon_id="control-deck", kind="agent-mcp", max_ttl_seconds=agent_mcp.MCP_TOKEN_TTL_SECONDS)["lent"] == ["b1"]


# ---------------------------------------------------------------- AI チームに頼む送信
@pytest.mark.parametrize("mode", ["chat", "code"])
def test_a_lent_conversation_cannot_ask_for_a_team(desk, admin_client, mode):
    desk.touch(f"chat/conversations/{desk.talk}/send")
    desk.two.allow(desk=True, shell=False)
    answer = admin_client.post(f"/api/v1/chat/conversations/{desk.talk}/send", json={"content": "x", "mode": mode, "code_team": True}, headers=CSRF_HEADERS)
    assert answer.status_code == 403 and "端末を許していない機械" in answer.json()["detail"]


def test_marks_of_a_removed_workspace_do_not_reach_the_next_one(desk):
    desk.touch(f"opencode/workspaces/{BOX}/check")
    assert desk_marks.who(desk_marks.BOX + BOX) == [desk.two.id]
    desk_marks.ended(desk_marks.BOX + BOX)
    assert desk_marks.who(desk_marks.BOX + BOX) == []


@pytest.mark.parametrize("broken", ['{"by": {"talk:', "[]", '{"by": []}'])
def test_a_broken_store_restricts_instead_of_opening(desk, broken):
    """印の控えが壊れたら、だれが触ったか分からない。新しく出す鍵も、端末を許していない機械がある間は制限する（書き直しても解けない）。"""
    path = desk_marks._path()
    desk.two.allow(desk=True, shell=False)
    assert desk.touch(f"chat/conversations/{desk.talk}/send").status_code == 200
    kept = path.read_text()
    try:
        path.write_text(broken)
        job = "chat-" + uuid.uuid4().hex[:12]
        lent = desk_marks.who(desk_marks.TALK + desk.talk)
        assert lent == [desk_marks.UNKNOWN] and strong(desk, job, lent=lent) == set() == strong(desk, job)
        desk_marks.started(job.removeprefix("chat-"), desk.talk)
        assert strong(desk, job) == set(), "書き直しただけで解けた"
        desk.two.allow(desk=True, shell=True)
        assert set(agent_mcp.NEXARCH_TOOLS) <= strong(desk, job), "触れる機械の全部に端末を許しているなら、減らす理由が無い"
        path.unlink()
        assert desk_marks.who(desk_marks.TALK + desk.talk) == [], "まだ 1 度も触られていない（控えが無い）"
    finally:
        path.write_text(kept)


def test_deleting_the_conversation_does_not_free_a_team_started_from_it(desk, admin_client):
    desk.two.allow(desk=True, shell=False)
    desk.touch(f"chat/conversations/{desk.talk}/send")
    assert desk.two.http.delete(f"/api/v1/chat/conversations/{desk.talk}").status_code == 204
    assert desk_marks.limited(desk_marks.who(desk_marks.TALK + desk.talk))
