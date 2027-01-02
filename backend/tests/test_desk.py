"""ほかの機械のファイル・プロジェクト・会話を、手元の画面で使う（docs/one-desk.md）。

目的: 許可した機械の画面の API が、手元の /api/v1/at/<機械>/… でそのまま（流れ・途中から・WebSocket も）使え、書いてある道の外・鍵つきの会話・取り消した後には使えないこと。
評価: このアプリを本物の HTTP（127.0.0.1 の uvicorn）で立て、自分自身を「相手」に登録する。手元の口 → 通信（remote.Link）→ 相手の口 → 中の API を、差し替えずに通す。
  途中で切れる・取り消す・敵意のある答えは、中のアプリだけを差し替えて作る。2 つの機械と本物の代理での確かめは別に行う（この試験は 1 つのプロセス）。
対象: feature:one-desk, file:backend/app/addons/desk.py, file:backend/app/addons/at.py, file:backend/app/security/deps.py, file:backend/app/addons/remote.py, api:GET /api/v1/at
根拠: 2026-12-28 利用者「推論 PC で開発し、データを読み、プロジェクトを開いて保存する。シームレスにつながっているように」。
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
import websockets
from fastapi import FastAPI

from tests.conftest import CSRF_HEADERS
from tests.routes_of import routes_of

LEND = "/api/v1/llm/v1/lend/desk"
AT = "/api/v1/at/pc"


def code(response: httpx.Response) -> str:
    return response.json()["detail"]["code"]


def until(done, seconds: float = 5.0) -> None:
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "待っても、そうならない"
        time.sleep(0.01)


@pytest.fixture(scope="module")
def served(client):
    from app.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until(lambda: server.started)
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture()
def two(served, admin_client, monkeypatch, tmp_path):
    """手元と相手（どちらもこのアプリ）。desk と shell（端末）を許可したところから始まる。"""
    from app.addon_runtime import grants
    from app.addons import at, desk, lending, registry, remote
    from app.config import get_config
    from app.models_mgmt import node_wake, nodes

    async def quiet(*_args, **_kw):
        return None

    for module in (registry, remote, grants):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(nodes, "probe_all", quiet)
    monkeypatch.setattr(node_wake, "_send_udp", lambda *_args: pytest.fail("勝手に起こした"))
    lending.reset_for_tests()
    remote.reset_for_tests()
    for kept in (desk._last, at._keys):
        kept.clear()
    http = httpx.Client(base_url=served, headers={**CSRF_HEADERS, "Cookie": "; ".join(f"{c.name}={c.value}" for c in admin_client.cookies.jar)}, trust_env=False, timeout=20)
    key = http.post("/api/v1/models/llm-gateway/key").json()["api_key"]
    made = http.post("/api/v1/inference-nodes", json={"id": "pc", "name": "推論 PC", "base_url": f"{served}/api/v1/llm/v1", "api_key": key, "trust": "home_lan", "trust_ack": True})
    assert made.status_code == 201, made.text
    folder = Path(get_config().files.allowed_roots[0]) / f"desk {uuid.uuid4().hex[:6]}"
    folder.mkdir()
    assert http.post("/api/v1/addon-borrow/machines/pc/request").status_code < 300
    row = http.get("/api/v1/addon-lending").json()["pending"][0]

    def allow(**allows) -> None:
        response = http.put(f"/api/v1/addon-lending/{row['id']}", json={"addons": [], **allows})
        assert response.status_code == 200, response.text

    assert http.post(f"/api/v1/addon-lending/{row['id']}/approve", json={"addons": [], "desk": True, "shell": True}).status_code == 200
    secret = lambda: remote.keystore.unseal(remote.permission(nodes.get("pc"))["secret"])          # noqa: E731
    yield SimpleNamespace(http=http, folder=folder, id=row["id"], allow=allow, url=served, ask=lambda method, path="", **kw: http.request(method, f"{AT}/{path}", **kw),
                          lend=lambda version=None: {"Authorization": f"Bearer {key}", "X-Control-Deck-Lend": secret(), desk.VERSION: version or at._version()[desk.VERSION]})
    http.delete(f"/api/v1/addon-lending/{row['id']}")
    http.delete("/api/v1/inference-nodes/pc")
    http.close()
    until(lambda: not desk._uses and not desk._sockets)              # 使い終えた流れが残らない
    lending.reset_for_tests()


def socket(two, path: str, **kw):
    return websockets.connect(f"{two.url.replace('http', 'ws')}{AT}/{path}", additional_headers={"Cookie": two.http.headers["cookie"]}, proxy=None, **kw)


async def closing(ws) -> tuple[int, str]:
    async with asyncio.timeout(10):
        try:
            while True:
                await ws.recv()
        except websockets.ConnectionClosed as exc:
            return exc.rcvd.code, exc.rcvd.reason


def audits(action: str) -> list[tuple[str, str, dict]]:
    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        return [(row.username, row.result, json.loads(row.metadata_json)) for row in db.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.id)]


# ---------------------------------------------------------------- 通す道
def test_the_table_names_real_entries_and_catches_no_others():
    """表の道は全部、本当にある入口と同じ字。{path} の幅で、書いていない入口を巻き込まない。"""
    from app.addons import desk
    from app.integrations.opencode.router import router as opencode
    from app.main import app

    with_opencode = FastAPI()
    with_opencode.include_router(opencode, prefix="/api/v1")           # 機能を入れた機械にだけある入口
    real = {(method, route.path.removeprefix("/api/v1").removeprefix("/")) for routes in (app.routes, with_opencode.routes)
            for route in routes_of(routes) for method in (getattr(route, "methods", None) or {"WS"})}
    table = {(method, shape) for _kind, method, shape, _pattern in desk._TABLE}
    assert len(real) > 800 and not table - real
    caught = [(method, path, shape) for method, path in real - table for _kind, allowed, shape, pattern in desk._TABLE
              if allowed == method and pattern.fullmatch(re.sub(r"\{[^}]+\}", "x1", path))]
    assert not caught


def test_a_request_not_to_wake_reaches_the_other_machine(two, monkeypatch):
    """目的: ほかの機械の画面から「起こさずに」と頼んだ事が、その機械の中でも効く。付けなければ、付けない頼みのまま。評価: 見出しを付けた・付けない頼みを中継し、中の API で見える設定を比べる。対象: desk.PASSED・prefs.ReadSkip"""
    from app.addons import desk
    from app.placement import prefs

    seen = []

    async def app(scope, receive, send):
        seen.append(prefs.wanted() == prefs.SKIP)
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"{}"})

    monkeypatch.setattr(desk, "_app", prefs.ReadSkip(app))
    for more in ({"headers": {prefs.NO_WAKE_HEADER: "no"}}, {}):
        assert two.ask("GET", "chat/conversations", **more).status_code == 200
        assert two.ask("POST", "chat/conversations", json={}, **more).status_code == 200
    assert seen == [True, True, False, False]


CLOSED = ("users", "settings", "inference-nodes", "addon-lending", "addon-borrow", "audit", "power/shutdown", "updates", "standby", "models", "llm/v1/models", "at", "at/pc/files/roots",
          "auth/me", "llm/v1/lend/desk/api", "opencode/settings", "files", "files/list/", "files/../users", "files//roots", "project-view/1/", "")


@pytest.mark.parametrize("path", CLOSED)
def test_other_entries_are_not_offered(two, path):
    """設定・利用者・鍵・機械・貸し出し・控え・電源・更新・監査・モデル・/at/ 自身は、管理者が頼んでも通らない。相手の側だけで断る。"""
    from app.addons import desk

    direct = two.http.get(f"{LEND}/api", headers={**two.lend(), desk.PLACE: path})
    assert direct.status_code == 404 and code(direct) == "desk_not_offered" and desk.MARK not in direct.headers
    if path and ".." not in path:                          # httpx は、送る前に「..」を畳む
        assert code(two.ask("GET", path)) == "desk_not_offered"


def test_encoded_dots_do_not_reach_another_entry(two):
    assert code(two.ask("GET", "files/%2E%2E/users")) == "desk_not_offered"
    r = two.ask("GET", "project-lab/projects/none/artifacts/%2E%2E/%2E%2E/%2E%2E/%2E%2E/users")
    assert r.status_code >= 400 and "admin" not in r.text


def test_consoles_of_the_other_machine_are_listed_but_their_accounts_and_settings_stay_closed(two, monkeypatch):
    """目的: ほかの機械で動く Nexarch のコンソール（Claude Code・Codex・OpenCode）の様子を、手元の画面に並べられる。その機械のログインや設定には届かない。
    評価: /at/<機械>/commander/consoles が相手の一覧（状態つき）を返し、CLI の一覧も読める。アカウント・設定・自動再開の文・鍵かけ・一括で閉じる・チームは desk_not_offered。許可を取り消すと一覧も 403。
    対象: file:backend/app/addons/desk.py, file:backend/app/commander/router.py, feature:one-desk
    根拠: docs/design-board-and-cli.md 3.1（足すのは通す道の数行）・利用者 2026-12-28「CLI はそれぞれの別のコンピューターで起動して、情報を Mac mini に集約する」。"""
    from app.commander import consoles

    monkeypatch.setattr(consoles, "list_consoles", lambda: [{"id": "cdterm-far1", "commander_cli": "codex", "commander_state": "waiting", "cwd": "/x/proj", "alive": True}])
    got = two.ask("GET", "commander/consoles")
    assert got.status_code == 200 and [(row["id"], row["commander_state"]) for row in got.json()["consoles"]] == [("cdterm-far1", "waiting")]
    assert two.ask("GET", "commander/clis").status_code == 200
    for method, path in (("GET", "commander/accounts/claude"), ("GET", "commander/settings"), ("PUT", "commander/settings"), ("DELETE", "commander/consoles"),
                         ("PUT", "commander/consoles/cdterm-far1/lock"), ("PUT", "commander/consoles/cdterm-far1/resume-message"), ("GET", "commander/teams")):
        assert code(two.ask(method, path)) == "desk_not_offered", (method, path)
    two.http.delete(f"/api/v1/addon-lending/{two.id}")
    refused = two.ask("GET", "commander/consoles")
    assert (refused.status_code, code(refused)) == (403, "desk_not_allowed")


# ---------------------------------------------------------------- 許可
def test_only_an_allowed_machine_is_answered(two, client):
    """desk は別に許可する。ほかの許可だけ・取り消し後・違う秘密・違う版は断り、一覧がその理由を言う。"""
    from app.addons import desk

    state = lambda: [(row["id"], row["state"], row["can_wake"]) for row in two.http.get("/api/v1/at").json()]            # noqa: E731
    assert two.ask("GET", "files/roots").status_code == 200 and state() == [("pc", "ready", False)]
    two.allow(work=True, teams=True)
    refused = two.ask("GET", "files/roots")
    assert (refused.status_code, code(refused)) == (403, "desk_not_allowed") and state() == [("pc", "not_allowed", False)]
    assert "推論 PC" in two.http.get("/api/v1/at").json()[0]["message"]
    two.allow(desk=True)
    assert two.ask("GET", "files/roots").status_code == 200
    for headers, status in (({}, 200), ({"X-Control-Deck-Lend": "x"}, 403), ({"Authorization": "Bearer x"}, 401)):          # client は、外の機械として届く（この機械の中からは、鍵は要らない）
        assert client.get(f"{LEND}/api", headers={**two.lend(), desk.PLACE: "files/roots", **headers}).status_code == status, headers
    old = two.http.get(f"{LEND}/api", headers={**two.lend("0.0.1"), desk.PLACE: "files/roots"})
    assert (old.status_code, code(old)) == (409, "desk_version")
    two.http.delete(f"/api/v1/addon-lending/{two.id}")
    assert (r := two.ask("GET", "files/roots")).status_code == 403 and code(r) == "desk_not_allowed" and state() == [("pc", "not_allowed", False)]


def test_a_new_permission_starts_without_desk():
    from app.addons.lending_router import LendBody

    assert LendBody.model_validate({"addons": []}).desk is False


def test_who_is_acting_cannot_be_claimed_from_outside(two, client):
    """「だれとして動くか」の印は scope にだけある。見出し・query・Cookie に書いても、形の違う印でも、だれにもならない。"""
    from app.database import SessionLocal
    from app.security.deps import ACTING, Acting, acting_user

    claims = {ACTING: "1", "X-Aonexis-Acting": "1", "Cookie": f"{ACTING}=1"}
    with httpx.Client(base_url=two.url, trust_env=False) as nobody:
        assert nobody.get("/api/v1/files/roots", headers=claims, params={ACTING: "1"}).status_code == 401
        assert nobody.get(f"{AT}/files/roots", headers=claims).status_code == 401 and nobody.get("/api/v1/at", headers=claims).status_code == 401
        assert nobody.get(f"{LEND}/api", headers={**claims, "X-Control-Deck-Desk-Path": "files/roots"}).status_code == 401
    with SessionLocal() as db:
        assert acting_user(SimpleNamespace(scope={ACTING: Acting(1, "手元")}), db).id == 1
        for forged in ({"user_id": 1, "borrower": "x"}, 1, "1", (1, "x")):
            assert acting_user(SimpleNamespace(scope={ACTING: forged}), db) is None
        assert acting_user(SimpleNamespace(scope={ACTING: Acting(10 ** 9, "手元")}), db) is None


def test_only_chosen_headers_go_in(two, monkeypatch):
    """Cookie・鍵・借り手の秘密・知らない見出しは中へ渡らず、中の Set-Cookie は外へ出ない。"""
    from app.addons import desk
    from app.security.deps import ACTING

    seen: dict = {}

    async def app(scope, receive, send):
        seen.update(scope, body=(await receive())["body"])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json"), (b"set-cookie", b"a=b"), (b"x-inner", b"1")]})
        await send({"type": "http.response.body", "body": b"{}"})

    monkeypatch.setattr(desk, "_app", app)
    r = two.ask("PUT", "files/text", params={"q": "日本 語"}, content=b"abc", headers={"Range": "bytes=0-1", "X-Other": "1", "Authorization": "Bearer mine", "X-Forwarded-For": "192.168.1.9"})
    names = {key.decode() for key, _value in seen["headers"]}
    assert r.status_code == 200 and names == {"host", "x-requested-with", "range", "content-length", "accept"}
    assert (seen["method"], seen["path"], seen["body"], seen["query_string"]) == ("PUT", "/api/v1/files/text", b"abc", b"q=%E6%97%A5%E6%9C%AC+%E8%AA%9E")
    assert seen[ACTING].user_id == 1 and seen["client"][0].startswith("lend:")
    assert "set-cookie" not in r.headers and "x-inner" not in r.headers and r.headers["x-content-type-options"] == "nosniff"
    assert "set-cookie" not in two.http.get(f"{LEND}/api", headers={**two.lend(), desk.PLACE: "files/roots"}).headers           # 相手の側でも落とす


# ---------------------------------------------------------------- 控えにある、表の写しの会話
def test_the_standby_offers_only_what_was_said_after_it_was_copied(two, monkeypatch):
    """目的: 司令塔を移した後、同じ会話が「手元」と「控え」で二つずつ並ばないこと。控えになった後に控えで話した物は出ること。
    対象: chat_persist.list_conversations。根拠: 2027-01-01 利用者「なんか二つあるのは何で？」。"""
    from datetime import datetime, timedelta, timezone

    from app.database import SessionLocal
    from app.models import Conversation
    from app.standby import role

    old, new = (two.ask("POST", "chat/conversations", json={}).json()["id"] for _ in range(2))
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        db.get(Conversation, old).updated_at = now + timedelta(hours=1)         # どちらも先の時刻にする（一覧は新しい順に上限まで。ほかの試験の会話に押し出されない）
        db.get(Conversation, new).updated_at = now + timedelta(hours=3)
        db.commit()

    def listed(asked):
        return {row["id"] for row in asked.json()} & {old, new}

    assert listed(two.ask("GET", "chat/conversations")) == {old, new}                       # 控えでなければ、全部
    monkeypatch.setattr(role, "load", lambda: {**role.DEFAULT, "role": "standby", "shared_until": (now + timedelta(hours=2)).timestamp()})
    assert listed(two.ask("GET", "chat/conversations")) == {new}
    assert listed(two.http.get("/api/v1/chat/conversations")) == {old, new}                 # その機械の画面では、全部


# ---------------------------------------------------------------- 鍵つきの会話・守る資料
def test_locked_conversations_are_neither_listed_nor_opened(two):
    from app.database import SessionLocal
    from app.models import ChatMessage

    mine = two.ask("POST", "chat/conversations", json={}).json()["id"]
    locked = two.http.post("/api/v1/chat/conversations", json={"confidential": True}).json()["id"]
    with SessionLocal() as db:
        db.add(ChatMessage(id="locked-message", conversation_id=locked, role="assistant", content="ひみつ", job_id="locked-job"))
        db.add(ChatMessage(id="open-message", conversation_id=mine, role="assistant", content="話", job_id="open-job"))
        db.commit()
    listed = {row["id"] for row in two.ask("GET", "chat/conversations").json()}
    assert mine in listed and locked not in listed and locked in {row["id"] for row in two.http.get("/api/v1/chat/conversations").json()}
    assert two.ask("GET", f"chat/conversations/{mine}/messages").status_code == 200
    asked = [("GET", f"chat/conversations/{locked}/messages", {}), ("DELETE", f"chat/conversations/{locked}", {}), ("PATCH", f"chat/conversations/{locked}", {"json": {"title": "x"}}),
             ("POST", f"chat/conversations/{locked}/send", {"json": {"content": "x"}}), ("POST", f"chat/conversations/{locked}/fork", {"json": {}}),
             ("POST", "chat/route", {"json": {"content": "x", "conversation_id": locked}}), ("POST", "chat/conversations", {"json": {"confidential": True}}),
             ("POST", "chat/conversations", {"content": b'{"confidential": true}', "headers": {"Content-Type": "application/x+json"}})]          # 種類の書き方では抜けられない
    for method, path, kw in asked:
        r = two.ask(method, path, **kw)
        assert (r.status_code, code(r)) == (403, "desk_protected"), (method, path, r.text)

    async def stream() -> tuple[int, str]:
        async with socket(two, "chat/messages/locked-message/stream") as ws:
            return await closing(ws)

    assert asyncio.run(stream()) == (4503, "desk_protected")


def test_jobs_with_private_titles_are_not_shown(two, monkeypatch):
    from app.jobs import service

    rows = [{"id": "open-job", "kind": "chat.completion"}, {"id": "locked-job", "kind": "chat.completion"}, {"id": "gone", "kind": "chat.completion"}, {"id": "a", "kind": "files.url_save"},
            {"id": "b", "kind": "opencode.run"}, {"id": "c", "kind": "research.run"}, {"id": "d", "kind": None}]
    from app.addons import desk

    monkeypatch.setattr(desk, "_conversation_of", lambda **wanted: {"open-job": "open", "locked-job": "locked"}.get(wanted.get("job_id", ""), ""))
    monkeypatch.setattr(desk, "_locked", lambda ids: ids & {"locked"})
    assert [row["id"] for row in desk._SIFT["GET", "jobs"](rows)] == ["open-job", "a", "b"]

    async def one(job_id):
        return next((row for row in rows if row["id"] == job_id), None)

    monkeypatch.setattr(service, "get_any", one)
    for path, method in (("jobs/locked-job", "GET"), ("jobs/c/cancel", "POST")):
        assert code(two.ask(method, path)) == "desk_not_offered"


def test_a_team_with_protected_material_is_closed(two, monkeypatch):
    from app.addons import desk

    monkeypatch.setattr(desk, "_closed_team", lambda project: project == "closed")
    for path in ("team", "team/output", "team/diff"):
        assert code(two.ask("GET", f"project-lab/projects/closed/{path}")) == "desk_protected"
        assert two.ask("GET", f"project-lab/projects/other/{path}").json()["detail"] != "desk_protected"


# ---------------------------------------------------------------- ファイル
def test_files_are_read_written_and_sent_in_pieces(two):
    """日本語・空白・% の名前でも、読む・途中から読む・書く・分けて上げる・名前を変える・捨てるが、手元の Files と同じに動く。画面の 1 回分（4 MiB）が収まり、8 MiB を超えると断る。"""
    data = bytes(range(256)) * 20000                       # 5 MB
    place = two.folder / "図 面 100%.bin"
    place.write_bytes(data)
    whole = two.ask("GET", "files/download", params={"path": str(place)})
    assert whole.status_code == 200 and whole.content == data and "attachment" in whole.headers["content-disposition"]
    part = two.ask("GET", "files/download", params={"path": str(place)}, headers={"Range": "bytes=100-299"})
    assert part.status_code == 206 and part.content == data[100:300] and part.headers["content-range"] == f"bytes 100-299/{len(data)}"
    again = two.ask("GET", "files/download", params={"path": str(place)}, headers={"Range": "bytes=100-299", "If-Range": '"old"'})
    assert again.status_code == 200 and len(again.content) == len(data)
    assert two.ask("PUT", "files/text", json={"path": str(two.folder / "a.txt"), "content": "書いた"}).status_code == 200 and (two.folder / "a.txt").read_text() == "書いた"
    made = two.ask("POST", "files/uploads", json={"directory": str(two.folder), "filename": "上げた.bin", "size": len(data)}).json()["id"]
    step = 4 * 1024 * 1024
    for offset in range(0, len(data), step):
        r = two.ask("PUT", f"files/uploads/{made}/chunk", params={"offset": offset}, content=data[offset:offset + step])
        assert r.status_code == 200, r.text
    assert two.ask("POST", f"files/uploads/{made}/complete").status_code == 200 and (two.folder / "上げた.bin").read_bytes() == data
    assert two.ask("PATCH", "files/rename", json={"path": str(two.folder / "上げた.bin"), "new_name": "替えた.bin"}).status_code == 200
    assert two.ask("DELETE", "files", params={"path": str(two.folder / "替えた.bin")}).status_code < 300 and not (two.folder / "替えた.bin").exists()
    outside = two.ask("GET", "files/download", params={"path": "/etc/hosts"})
    assert outside.status_code == two.http.get("/api/v1/files/download", params={"path": "/etc/hosts"}).status_code >= 400          # 置き場の決まりは相手のまま


def test_a_body_over_the_limit_is_refused_on_both_sides(two):
    from app.addons import desk

    big = b"x" * (desk.BODY_LIMIT + 1)
    here = two.ask("PUT", "files/uploads/x/chunk", content=big)
    there = two.http.put(f"{LEND}/api", content=big, headers={**two.lend(), desk.PLACE: "files/uploads/x/chunk"})
    assert [(r.status_code, code(r)) for r in (here, there)] == [(413, "body_too_large")] * 2
    pieces = two.http.put(f"{LEND}/api", content=iter([b"x"]), headers={**two.lend(), desk.PLACE: "files/uploads/x/chunk"})           # 長さを言わない本文
    assert pieces.status_code == 413


# ---------------------------------------------------------------- 流れ
class Slow:
    """1 つ目を送り、許すまで次を送らない中のアプリ。"""

    def __init__(self, length: int = 0) -> None:
        self.go, self.left, self.done, self.length = threading.Event(), threading.Event(), threading.Event(), length

    async def __call__(self, scope, receive, send):
        async def watch():
            while (await receive())["type"] != "http.disconnect":
                pass
            self.left.set()

        watching = asyncio.create_task(watch())
        headers = [(b"content-type", b"application/octet-stream")] + ([(b"content-length", str(self.length).encode())] if self.length else [])
        try:
            await send({"type": "http.response.start", "status": 200, "headers": headers})
            await send({"type": "http.response.body", "body": b"first" * 1000, "more_body": True})
            while not self.go.is_set() and not self.left.is_set():
                await asyncio.sleep(0.01)
            await send({"type": "http.response.body", "body": b"last"})
            self.done.set()
        except asyncio.CancelledError:
            self.left.set()
            raise
        finally:
            watching.cancel()


def test_an_answer_flows_and_stops_with_the_reader(two, monkeypatch):
    """溜めずに流す。使っている間は眠らせない理由になり、読むのをやめると中の要求も止まる。"""
    from app.addons import desk
    from app.models_mgmt import node_status

    slow = Slow()
    monkeypatch.setattr(desk, "_app", slow)
    ask = lambda: two.http.stream("GET", f"{AT}/files/download", headers={"Accept-Encoding": "identity"})          # noqa: E731
    with ask() as r:
        chunks = r.iter_raw()
        assert next(chunks).startswith(b"first") and not slow.done.is_set()
        assert any("ほかの機械の画面" in why for why in node_status.in_use())
        slow.go.set()
        assert b"".join(chunks).endswith(b"last")
    slow.go.clear()
    slow.left.clear()
    with ask() as r:
        next(r.iter_raw())
    assert slow.left.wait(5)
    until(lambda: not desk._uses)
    assert desk.in_use()                                      # 使い終えても、10 分は眠らせない
    monkeypatch.setattr(desk, "RECENT_S", 0.0)
    assert not desk.in_use()


@pytest.mark.parametrize("length", [0, 5004])
def test_revoking_cuts_a_running_answer(two, monkeypatch, length):
    """取り消すと、流れている答えは途中で切れる（終わりまで届いたように見せない）。"""
    from app.addons import desk

    slow = Slow(length)
    monkeypatch.setattr(desk, "_app", slow)
    with two.http.stream("GET", f"{AT}/files/download", headers={"Accept-Encoding": "identity"}) as r:
        chunks = r.iter_raw()
        next(chunks)
        two.allow(work=True)
        with pytest.raises(httpx.RemoteProtocolError):
            list(chunks)
    assert slow.left.is_set() and not slow.done.is_set() and not desk.in_use()


def test_a_change_under_way_is_finished(two, monkeypatch):
    """変更の途中で取り消しても、書きかけを残さない。次からは断る。"""
    from app.addons import desk

    slow = Slow()
    monkeypatch.setattr(desk, "_app", slow)
    with two.http.stream("PUT", f"{AT}/files/text", content=b"{}", headers={"Accept-Encoding": "identity"}) as r:
        chunks = r.iter_raw()
        next(chunks)
        two.allow(work=True)
        slow.go.set()
        assert b"".join(chunks).endswith(b"last")
    until(lambda: not desk._uses)
    assert not desk.in_use()                                  # 取り消した後に終わった変更が、「使用中」を 10 分延ばさない
    assert code(two.ask("PUT", "files/text", json={})) == "desk_not_allowed"


# ---------------------------------------------------------------- WebSocket
async def echo(scope, receive, send):
    """来た物をそのまま返す中の WebSocket。「end」で 4321 を付けて閉じる。"""
    assert (await receive())["type"] == "websocket.connect"
    await send({"type": "websocket.accept", "subprotocol": (scope["subprotocols"] or [None])[0]})
    echo.path, echo.left = (scope["path"], scope["query_string"]), None
    while (message := await receive())["type"] == "websocket.receive":
        if message.get("text") == "end":
            return await send({"type": "websocket.close", "code": 4321, "reason": "終わり"})
        await send({"type": "websocket.send", **{key: message[key] for key in ("text", "bytes") if key in message}})
    echo.left = message["code"]


def test_a_websocket_goes_there_and_back(two, monkeypatch):
    from app.addons import desk

    monkeypatch.setattr(desk, "_app", echo)
    many = [f"{n}: 打鍵\n" for n in range(500)]

    async def talk() -> None:
        async with asyncio.timeout(20), socket(two, "terminals/x1/connect?rows=2&name=%E5%90%8D", subprotocols=["vite-hmr"]) as ws:
            assert ws.subprotocol == "vite-hmr"
            await ws.send("こんにちは")
            await ws.send(bytes(range(256)))
            assert [await ws.recv(), await ws.recv()] == ["こんにちは", bytes(range(256))]
            odd = "😀\x00\x1f\"\\\u2028é" * 50
            await ws.send(odd)
            assert await ws.recv() == odd
            for line in many:
                await ws.send(line)
            assert [await ws.recv() for _ in many] == many                 # 順は変わらず、抜けない
            assert any("ほかの機械の画面" in why for why in desk.in_use())
            await ws.send("end")
            assert await closing(ws) == (4321, "終わり")
        async with asyncio.timeout(20), socket(two, "terminals/x1/connect") as ws:
            await ws.send("a")
            await ws.recv()

    asyncio.run(talk())
    until(lambda: echo.left is not None and not desk._sockets)              # 手元が閉じると、中も閉じる
    assert echo.path == ("/api/v1/terminals/x1/connect", b"")
    assert [(name, meta["path"]) for name, _result, meta in audits("desk.terminal")][-2:] == [(f"lend:{two.id}", "terminals/x1/connect")] * 2


def test_a_websocket_is_cut_or_refused_with_the_reason(two, monkeypatch):
    from app.addons import desk

    async def refused(path: str) -> tuple[int, str]:
        async with socket(two, path) as ws:
            return await closing(ws)

    assert asyncio.run(refused("jobs/stream")) == (4503, "desk_not_offered")
    assert asyncio.run(refused("terminals/none/connect"))[0] >= 4400           # 相手の番号のまま
    monkeypatch.setattr(desk, "_app", echo)

    async def cut() -> tuple[int, str]:
        async with socket(two, "terminals/x1/connect") as ws:
            await ws.send("a")
            await ws.recv()
            await asyncio.to_thread(two.allow, work=True)
            return await closing(ws)

    assert asyncio.run(cut()) == (4403, "lend_not_allowed")
    assert asyncio.run(refused("terminals/x1/connect")) == (4503, "desk_not_allowed")

    async def nobody() -> int:
        try:
            async with websockets.connect(f"{two.url.replace('http', 'ws')}{AT}/terminals/x1/connect", proxy=None) as ws:
                return (await closing(ws))[0]
        except websockets.InvalidStatus as exc:
            return exc.response.status_code

    assert asyncio.run(nobody()) in (403, 4401)


def test_a_talk_that_gets_locked_stops_flowing(two, monkeypatch):
    """流している間に会話へ鍵がかかったら、次の 1 つから流さない。"""
    from app.addons import desk
    from app.database import SessionLocal
    from app.models import ChatMessage

    talk = two.ask("POST", "chat/conversations", json={}).json()["id"]
    with SessionLocal() as db:
        db.add(ChatMessage(id="later-locked", conversation_id=talk, role="assistant", content="話"))
        db.commit()
    monkeypatch.setattr(desk, "_app", echo)

    async def stream() -> tuple[int, str]:
        async with socket(two, "chat/messages/later-locked/stream") as ws:
            await ws.send("a")
            assert await ws.recv() == "a"
            monkeypatch.setattr(desk, "_locked", lambda ids: ids)
            await ws.send("ひみつ")
            return await closing(ws)

    assert asyncio.run(stream()) == (4403, "desk_protected")


def test_a_lost_line_closes_the_inner_socket(two, monkeypatch):
    """手元が「閉じる」を言えずに消えても（電源・通信が切れた）、中の WebSocket を残さない。"""
    from app.addons import desk

    monkeypatch.setattr(desk, "_app", echo)
    with two.http.stream("POST", f"{LEND}/sockets", json={"path": "terminals/x1/connect"}, headers=two.lend()) as r:
        lines = r.iter_lines()                                        # 持っておく（捨てると、線が閉じる）
        opened = json.loads(next(lines))["socket"]
        assert opened in desk._sockets and echo.left is None
    until(lambda: echo.left == 1006 and not desk._sockets)
    assert two.http.post(f"{LEND}/sockets/{opened}", json={"frames": [{"t": "a"}]}, headers=two.lend()).status_code == 404


@pytest.mark.parametrize("how", ["closes", "returns", "revoked", "locked"])
def test_frames_waiting_for_a_socket_that_stopped_reading_are_let_go(two, monkeypatch, how):
    """中の WebSocket が読まずに終わっても、渡すのを待っている送り込み（本文つきの要求）を残さない。取り消しで切れたときも。"""
    from app.addons import desk

    go = threading.Event()

    async def deaf(scope, receive, send):
        await send({"type": "websocket.accept"})
        while not go.is_set():
            await asyncio.sleep(0.01)
        if how == "locked":
            await send({"type": "websocket.send", "text": "x"})
        if how != "returns":
            await send({"type": "websocket.close", "code": 1000})
            await asyncio.sleep(3600)                           # 閉じた後も、すぐには戻らない

    monkeypatch.setattr(desk, "_app", deaf)
    monkeypatch.setattr(desk, "LEAVE_S", 0.3)
    if how == "locked":
        monkeypatch.setattr(desk, "_locked", lambda *_a, **_kw: go.is_set())
    with two.http.stream("POST", f"{LEND}/sockets", json={"path": "terminals/x1/connect"}, headers=two.lend()) as r:
        lines = r.iter_lines()                                        # 持っておく（捨てると、線が閉じる）
        opened = json.loads(next(lines))["socket"]
        if how == "locked":
            desk._sockets[opened].conversation = "c1"
        frames = {"frames": [{"t": "x" * 1000}] * 300}                # 待ち行列（256）より多い
        with ThreadPoolExecutor(4) as pool:
            sent = [pool.submit(two.http.post, f"{LEND}/sockets/{opened}", json=frames, headers=two.lend(), timeout=10) for _ in range(4)]
            until(lambda: desk._sockets[opened]._in.full())
            time.sleep(0.2)
            assert not any(one.done() for one in sent)                 # 中が読むのを待っている
            two.allow(work=True) if how == "revoked" else go.set()
            assert [(one.result().status_code, code(one.result())) for one in sent] == [(404, "socket_closed")] * 4
        if how == "returns":
            until(lambda: opened not in desk._sockets)
    until(lambda: opened not in desk._sockets, 2)                  # 中が閉じた後に戻らなくても、手元が去れば片づく
    go.set()


def test_a_revocation_between_the_checks_is_not_missed(two, monkeypatch):
    """許可を確かめた後、流れを数え始める前に取り消しても、中の API は呼ばれない。"""
    from app.addons import desk

    monkeypatch.setattr(desk, "_app", lambda *_a: pytest.fail("取り消した後に、中を呼んだ"))
    monkeypatch.setattr(desk, "_guard", lambda *_a: two.allow(work=True))
    assert code(two.ask("GET", "files/roots")) == "desk_not_allowed"
    until(lambda: not desk._uses)
    assert not desk.in_use()                                  # 断った頼みは、使ったことにしない
    two.allow(desk=True, shell=True)
    with two.http.stream("POST", f"{LEND}/sockets", json={"path": "terminals/x1/connect"}, headers=two.lend()) as r:
        assert json.loads("".join(r.iter_lines())) == {"close": 4403, "reason": "lend_not_allowed"}
    until(lambda: not desk._uses)
    assert not desk.in_use()


def test_a_disabled_administrator_ends_the_permission(two, monkeypatch, tmp_path):
    """許可した管理者が無効になったら、次の頼みを断り、開いている WebSocket も切る。"""
    from app.addons import desk
    from app.database import SessionLocal
    from app.models import User

    monkeypatch.setattr(desk, "_app", echo)
    kept = tmp_path / "addon-lending/borrowers.json"

    def disable() -> None:
        rows = json.loads(kept.read_text())
        with SessionLocal() as db:
            admin = db.get(User, rows["borrowers"][0]["approved_by"])
            gone = User(username=f"gone-{uuid.uuid4().hex[:6]}", display_name="x", password_hash="x", role_id=admin.role_id, is_active=False)
            db.add(gone)
            db.commit()
            rows["borrowers"][0]["approved_by"] = gone.id
        kept.write_text(json.dumps(rows))

    async def cut() -> tuple[int, str]:
        async with socket(two, "terminals/x1/connect") as ws:
            await ws.send("a")
            await ws.recv()
            disable()
            assert code(await asyncio.to_thread(two.ask, "GET", "files/roots")) == "desk_not_allowed"
            return await closing(ws)

    assert asyncio.run(cut()) == (4403, "lend_not_allowed")


def test_a_socket_belongs_to_its_borrower(two, monkeypatch):
    from app.addons import desk

    monkeypatch.setitem(desk._sockets, "f" * 32, SimpleNamespace(session=SimpleNamespace(id="another"), push=lambda _frames: pytest.fail("ほかの借り手の WebSocket へ書いた")))
    assert code(two.http.post(f"{LEND}/sockets/{'f' * 32}", json={"frames": [{"t": "a"}]}, headers=two.lend())) == "socket_closed"
    monkeypatch.delitem(desk._sockets, "f" * 32)
    frames = {"frames": [{"t": "rm -rf"}]}
    r = two.http.post(f"{LEND}/sockets/{'0' * 32}", json=frames, headers=two.lend())
    assert (r.status_code, code(r)) == (404, "socket_closed")
    for wrong in ({"frames": []}, {"frames": [{}]}, {"frames": [{"t": "a", "close": 1000}]}, {"frames": [{"b": "a"}]}, {"frames": [{"t": "a"}], "more": 1}):
        assert two.http.post(f"{LEND}/sockets/x", json=wrong, headers=two.lend()).status_code == 422, wrong


# ---------------------------------------------------------------- 相手の答えを信じない
def answer(kind: str = "text/html", status: int = 200, **headers) -> httpx.Response:
    return httpx.Response(status, headers={"content-type": kind, **{key.replace("_", "-"): value for key, value in headers.items()}})


def shown(given: httpx.Response, app: bool = False) -> dict[str, str]:
    from app.addons import at

    return at._shown(given, "推論 PC", "http://192.168.1.2:8765", "/api/v1/at/pc/", "GET", "project-view/r/1/k/" if app else "files/preview")[1]


@pytest.mark.parametrize("kind", ["text/html", "TEXT/HTML; charset=utf-8", "image/svg+xml", "application/xhtml+xml", "text/xml", "application/x-unknown", "", "multipart/x-mixed-replace"])
def test_anything_that_may_run_is_boxed(kind):
    """HTML・SVG・XML・分からない種類は、相手が何と言っても、この画面の生まれでは動かない。"""
    for policy in ("", "default-src *", "sandbox allow-scripts allow-same-origin", "sandbox allow-same-origin allow-top-navigation; img-src *"):
        last = shown(answer(kind, **({"content_security_policy": policy} if policy else {})))["content-security-policy"].split(", ")[-1]
        assert last.split()[0] == "sandbox" and "same-origin" not in last and "top-navigation" not in last
        assert ("allow-scripts" in last) == ("allow-scripts" in policy)
    assert "allow-scripts" in shown(answer(kind), app=True)["content-security-policy"]


@pytest.mark.parametrize("kind", ["application/json", "image/png", "video/mp4", "text/plain; charset=utf-8", "application/pdf", "application/octet-stream"])
def test_plain_kinds_are_left_alone(kind):
    headers = shown(answer(kind, etag='"1"', cache_control="no-store"))
    assert "content-security-policy" not in headers and headers["x-content-type-options"] == "nosniff" and headers["etag"] == '"1"'


def test_foreign_headers_and_redirects_are_dropped():
    from app.addons.remote import RemoteError

    headers = shown(answer("application/json", set_cookie="session=1", access_control_allow_origin="https://example.com", access_control_allow_credentials="true",
                           clear_site_data='"*"', refresh="0; url=https://example.com", link="</x>; rel=preload", service_worker_allowed="/", x_frame_options="ALLOWALL", strict_transport_security="max-age=1"))
    assert headers == {"content-type": "application/json", "x-content-type-options": "nosniff"}
    assert shown(answer(status=307, location="/api/v1/files/roots?a=1"))["location"] == "/api/v1/at/pc/files/roots?a=1"
    assert shown(answer(status=307, location="http://desk.invalid/api/v1/jobs"))["location"] == "/api/v1/at/pc/jobs"
    assert shown(answer(status=302, location="/project-view/r/1/k/x"), app=True)["location"] == "/project-view/r/1/k/x"
    for away in ("https://example.com/", "//example.com/api/v1/", "/settings", "http://desk.invalid.example.com/api/v1/"):
        with pytest.raises(RemoteError, match="別の宛先"):
            shown(answer(status=302, location=away))


# ---------------------------------------------------------------- 寝ている・版が違う・届かない
def test_a_sleeping_machine_is_not_woken(two, monkeypatch):
    """寝ている機械へは何も送らず、理由と、起こせることを返す。"""
    from app.models_mgmt import nodes

    view = nodes.view
    monkeypatch.setattr(nodes, "view", lambda node: {**view(node), "status": "asleep"})
    monkeypatch.setattr(nodes, "http_client", lambda *_a, **_kw: pytest.fail("寝ている機械へ送った"))
    r = two.ask("GET", "files/roots")
    assert r.status_code == 409 and r.json()["detail"]["can_wake"] is True and code(r) == "machine_asleep"
    assert [(row["state"], row["can_wake"]) for row in two.http.get("/api/v1/at").json()] == [("asleep", True)]

    async def refused() -> tuple[int, str]:
        async with socket(two, "terminals/x1/connect") as ws:
            return await closing(ws)

    assert asyncio.run(refused()) == (4503, "machine_asleep")


def test_each_reason_has_its_own_code(two, monkeypatch):
    from app.addons import at, desk
    from app.models_mgmt import nodes

    with monkeypatch.context() as patch:
        patch.setattr(at, "_version", lambda: {desk.VERSION: "0.0.1"})
        assert (r := two.ask("GET", "files/roots")).status_code == 409 and code(r) == "desk_version"
    missing = two.http.get("/api/v1/at/none/files/roots")
    assert (missing.status_code, code(missing)) == (404, "machine_missing")

    async def gone(node):
        nodes.state(node["id"]).healthy = False

    monkeypatch.setattr(nodes, "probe", gone)
    monkeypatch.setattr(nodes, "http_client", lambda *_a, **_kw: httpx.AsyncClient(transport=httpx.MockTransport(lambda _r: (_ for _ in ()).throw(httpx.ConnectError("x")))))
    r = two.ask("GET", "files/roots")
    assert (r.status_code, code(r)) == (503, "machine_unreachable")
    assert [row["state"] for row in two.http.get("/api/v1/at").json()] == ["unreachable"]
    nodes.state("pc").healthy = None


def test_a_machine_never_asked_is_not_listed(two):
    from app.addons import remote

    two.http.delete("/api/v1/addon-borrow/machines/pc")
    remote.reset_for_tests()
    assert two.http.get("/api/v1/at").json() == []


# ---------------------------------------------------------------- 下見
def test_a_preview_opens_without_a_cookie_only_with_a_given_key(two, monkeypatch):
    """sandbox の枠は Cookie を送れない。この機械が管理者に渡した鍵だけを、その機械の下見として通す。動かしている Web アプリの下見も同じ道で開く。"""
    from app.addons import at, desk

    asked: list[str] = []

    async def app(scope, receive, send):
        asked.append(scope["path"])
        body = {"/api/v1/project-lab/projects/p/preview-token": {"token": "page-key", "expires_in": 60}, "/api/v1/project-lab/runs/7": {"previewUrl": "/project-view/r/7/run-key_1/"}}.get(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json" if body else b"text/html")]})
        await send({"type": "http.response.body", "body": json.dumps(body).encode() if body else b"<h1>x</h1>"})

    monkeypatch.setattr(desk, "_app", app)
    with httpx.Client(base_url=two.url, trust_env=False) as nobody:
        assert code(nobody.get(f"{AT}/project-lab/preview/page-key/a.html")) == "preview_expired"
        assert nobody.get("/project-view/r/7/run-key_1/x").status_code == 404 and not asked
        assert two.ask("POST", "project-lab/projects/p/preview-token").json()["token"] == "page-key" and two.ask("GET", "project-lab/runs/7").status_code == 200
        page = nobody.get(f"{AT}/project-lab/preview/page-key/深い/a%20b.html")
        assert page.status_code == 200 and asked[-1] == "/api/v1/project-lab/preview/page-key/深い/a b.html" and "sandbox" in page.headers["content-security-policy"]
        assert code(nobody.get("/api/v1/at/other/project-lab/preview/page-key/a.html")) == "preview_expired"
        view = nobody.post("/project-view/r/7/run-key_1/src/a%3Fb.js?v=1", content=b"{}")
        assert view.status_code == 200 and asked[-1] == "/project-view/r/7/run-key_1/src/a?b.js" and "allow-same-origin" not in view.headers["content-security-policy"]
        assert nobody.get("/project-view/r/7/other/x").status_code == 404
        monkeypatch.setattr(at, "_keys", {key: (machine, 0.0) for key, (machine, _until) in at._keys.items()})
        assert code(nobody.get(f"{AT}/project-lab/preview/page-key/a.html")) == "preview_expired" and nobody.get("/project-view/r/7/run-key_1/x").status_code == 404


def test_a_running_apps_own_refusal_is_passed_but_never_asks_for_credentials_here(two, monkeypatch):
    """相手で動かしている Web アプリ自身の 401 は、そのまま返す（アプリの画面）。相手の AONEXIS 自身の 401 は 403 に替える。
    どちらも、この機械の名前で資格情報を尋ねる窓（WWW-Authenticate）は出さない。"""
    from app.addons import at, desk

    said: dict[str, str] = {}

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"text/html"), (b"www-authenticate", b'Basic realm="AONEXIS"'), *((key.encode(), value.encode()) for key, value in said.items())]})
        await send({"type": "http.response.body", "body": b"<h1>login</h1>"})

    monkeypatch.setattr(desk, "_app", app)
    monkeypatch.setattr(at, "_keys", {"run-key": ("pc", time.monotonic() + 60)})
    with httpx.Client(base_url=two.url, trust_env=False) as nobody:
        refused = nobody.get("/project-view/r/7/run-key/admin")                # 印が無い: アプリの答えではない
        assert (refused.status_code, code(refused)) == (403, "desk_not_allowed")
        said[desk.APP] = "1"
        own = nobody.get("/project-view/r/7/run-key/admin")
        assert (own.status_code, own.text) == (401, "<h1>login</h1>") and "www-authenticate" not in own.headers and desk.APP not in own.headers
        assert "allow-same-origin" not in own.headers["content-security-policy"]
    refused = two.ask("GET", "files/roots")                                    # アプリの道でなければ、印を名乗っても替える
    assert (refused.status_code, code(refused)) == (403, "desk_not_allowed") and "www-authenticate" not in refused.headers


def test_the_preview_relay_marks_the_apps_own_answers(monkeypatch):
    """印は下見の中継が付ける。アプリが自分で名乗った値は残さない。"""
    from starlette.requests import Request

    from app.addons import desk
    from app.project_lab import webview

    def upstream(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"content-type": "text/html", "www-authenticate": "Basic", "X-Control-Deck-App": "no"}, content=b"x")

    real = httpx.AsyncClient
    monkeypatch.setattr(webview.httpx, "AsyncClient", lambda **_kw: real(transport=httpx.MockTransport(upstream)))
    async def nothing() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    request = Request({"type": "http", "method": "GET", "path": "/", "query_string": b"", "headers": []}, nothing)
    response = asyncio.run(webview._proxy_http(1, False, "", request, prefix="/project-view/r/1/k/", cors=True))
    assert response.status_code == 401 and response.headers.getlist(desk.APP) == ["1"]


def test_a_frame_never_outgrows_one_delivery():
    """画面から来た 1 枠は、何の字でも、まとめた 1 回分（手前の 1 MiB と合わせて）が相手の本文の上限に収まる。"""
    from app.addons import at, desk

    for text in ("😀", "\x00", "あ", '"', "\\"):
        assert len(at._frame(text * at.FRAME_LIMIT, None)) + at.FRAME_LIMIT + 64 <= desk.BODY_LIMIT, text
    assert len(at._frame(None, b"\xff" * at.FRAME_LIMIT)) + at.FRAME_LIMIT + 64 <= desk.BODY_LIMIT
    assert json.loads(at._frame("😀\x00", None)) == {"t": "😀\x00"}


def test_a_running_apps_socket_opens_with_the_given_key(two, monkeypatch):
    """開発サーバーの書き換えの知らせ（HMR）と live.js の口も、鍵だけで相手までつながる。"""
    from app.addons import at, desk

    monkeypatch.setattr(desk, "_app", echo)
    monkeypatch.setattr(at, "_keys", {"run-key": ("pc", time.monotonic() + 60)})

    async def talk(path: str) -> str:
        async with asyncio.timeout(10), websockets.connect(f"{two.url.replace('http', 'ws')}/project-view/{path}", subprotocols=["vite-hmr"], proxy=None) as ws:
            await ws.send(path)
            return str(ws.subprotocol) + str(await ws.recv())

    for path in ("r/7/run-key/", "r/7/run-key/__cd/live", "w/box/run-key/a/b?token=1"):
        assert asyncio.run(talk(path)) == f"vite-hmr{path}"
        assert echo.path[0] == f"/project-view/{path.partition('?')[0]}"
    with pytest.raises(websockets.InvalidStatus):
        asyncio.run(talk("r/7/other/"))


# ---------------------------------------------------------------- 記録
def test_changes_are_written_with_the_borrowers_name(two):
    """変更は、借り手の名前つきで相手の監査に残る。読むだけの物と、上げる途中の 1 回ずつは残さない。"""
    before = len(audits("desk.change"))
    two.ask("GET", "files/roots")
    two.ask("PUT", "files/uploads/none/chunk", params={"offset": 0}, content=b"x")
    two.ask("PUT", "files/text", json={"path": str(two.folder / "b.txt"), "content": "本文は残さない"})
    two.ask("DELETE", "files", params={"path": "/etc/hosts"})
    until(lambda: len(audits("desk.change")) >= before + 2)              # 答えを返した後に書く
    rows = audits("desk.change")[before:]
    assert [(name, result, meta["method"], meta["path"]) for name, result, meta in rows] == [
        (f"lend:{two.id}", "success", "PUT", "files/text"), (f"lend:{two.id}", "failure", "DELETE", "files")]
    assert all(meta["name"] for _name, _result, meta in rows) and "本文は残さない" not in json.dumps(rows, ensure_ascii=False)
