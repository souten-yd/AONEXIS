"""目的: Add-on をほかの機械へ貸す側（docs/addon-lending.md）が、許可した相手の・許可した Add-on の・頼まれた 1 回ぶんだけを動かし、成果物を欠けずに渡すこと。
評価: 許可なし・取り消し後・違う秘密・貸していない Add-on・別の借り手の物は断る。資料は小分けで届き SHA-256 が合う物だけを使う。頼みの中の id は貸す側の物に置き換わる。
同じ key は 1 度しか始まらない。進み具合・取り消し・再起動・Range の続き・受け取り・3 日の掃除が約束どおり動き、頼まれた中身は監査に残らない。
対象: feature:addons, file:backend/app/addons/lending.py, file:backend/app/addons/lending_router.py, file:backend/app/addon_runtime/grants.py
根拠: 2026-12-27 利用者の 3 台の構成（推論 PC の Add-on を司令塔から使う）。docs/design-three-machines.md の段 3。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from types import SimpleNamespace
from urllib.parse import unquote

import httpx
import pytest

from tests.conftest import CSRF_HEADERS, only_in
from tests.test_addon_contract import addon_manifest

BASE = "/api/v1/llm/v1/lend"
ADMIN = "/api/v1/addon-lending"
SCHEMA = {"type": "object", "required": ["prompt"], "properties": {"prompt": {"type": "string"}}}
MOVIE = bytes(range(256)) * 9000                     # 2.3 MB。Add-on 自身の asset の中身
SOUND = "asset:0c9f2a8e-5c1e-4c55-9a4e-9d5f0f6f2b11"


def grant() -> str:
    return f"grant:{uuid.uuid4()}"


class FakeAddon:
    """貸す側で動いている Add-on の役。host の口は本物と同じ道（Add-on runtime API）で呼ぶ。"""

    def __init__(self):
        self.calls: list[dict] = []
        self.asset_reads = 0
        self.reports: dict[str, dict] = {}               # Add-on ごとの health。無ければ正常
        self.open = False                            # hold の実行を終わらせてよいか

    async def host(self, request: httpx.Request, method: str, path: str, **kw) -> httpx.Response:
        from app.main import app

        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
            response = await client.request(method, f"/api/v1/addon-runtime/fake-addon{path}", **kw, headers={
                "Authorization": request.headers["authorization"], "X-Control-Deck-Addon-ID": "fake-addon"})
        assert response.status_code < 300, response.text
        return response

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/schemas/"):
            return httpx.Response(200, json=SCHEMA)
        if path.startswith("/assets/"):
            self.asset_reads += 1
            return httpx.Response(200, content=MOVIE, headers={
                "Content-Type": "video/mp4", "Content-Disposition": "attachment; filename*=UTF-8''%E5%8B%95%E7%94%BB.mp4"})
        body = json.loads(request.content)
        self.calls.append({"path": path, "body": body, "headers": dict(request.headers)})
        given = body["input"]
        job = (body.get("correlation") or {}).get("job_id")
        mode = given.get("mode")
        if mode == "hold":
            await self.host(request, "PATCH", f"/jobs/{job}", json={
                "phase": "generating", "progress": {"completed": 3, "total": 10}, "wait_reason": "gpu_busy"})
            while not self.open:
                await asyncio.sleep(0.01)
        if mode == "refuse":
            return httpx.Response(409, json={"detail": {"code": "source_missing", "message": "/home/someone/private.png"}})
        if mode == "export":
            source = (await self.host(request, "GET", f"/grants/{given['source']}")).json()
            data = (await self.host(request, "GET", f"/grants/{given['source']}/content")).content
            made = data[::-1]
            output = (await self.host(request, "POST", "/files/outputs", json={
                "job_id": job, "grant_id": given["deep"][0]["to"], "filename": f"結果 {source['name']}", "size": len(made), "content_type": "image/png"})).json()
            await self.host(request, "PUT", f"/files/outputs/{output['output_id']}/content", content=made)
            asset = (await self.host(request, "POST", f"/files/outputs/{output['output_id']}/commit")).json()
            return httpx.Response(200, json={"asset_id": asset["asset_id"], "source": source})
        if mode == "asset":
            return httpx.Response(200, json={"asset_ids": ["asset_movie1", "asset_movie1"], "note": "asset の話", "nested": [{"id": "asset_movie2"}]})
        if mode == "sound":
            return httpx.Response(200, json={"result": {"asset_id": SOUND}, "saved": given["saved"]})
        return httpx.Response(200, json={"answer": "できました"})


def lent_rows(client) -> list[tuple[str, str]]:
    """管理者のホームの「動いているもの」に出る、頼まれて動いている物の (題, 下の行)。"""
    from app.home import summary

    summary.reset()
    items = client.get("/api/v1/home/summary").json()["sections"]["jobs"]["items"]
    return [(row["title"], row["progress"]["status"]) for row in items if row["kind"] == "lent"]


class Borrower:
    """借りる側の役。ゲートウェイの鍵と、頼んだときに受け取った秘密の値を持つ。"""

    def __init__(self, client, key: str, name: str = "司令塔"):
        self.client, self.key, self.name = client, key, name
        self.instance = uuid.uuid4().hex
        self.id = self.secret = self.code = ""

    def call(self, method: str, path: str, headers: dict | None = None, **kw):
        return self.client.request(method, BASE + path, headers={
            "Authorization": f"Bearer {self.key}", **({"X-Control-Deck-Lend": self.secret} if self.secret else {}), **(headers or {})}, **kw)

    def ask(self):
        response = self.call("POST", "/borrowers", json={"name": self.name, "instance_id": self.instance})
        if response.status_code == 201:
            body = response.json()
            self.id, self.secret, self.code = body["borrower_id"], body["secret"], body["code"]
        return response

    def approved(self, addons=("fake-addon",), **more) -> "Borrower":
        assert self.ask().status_code == 201
        response = self.client.post(f"{ADMIN}/{self.id}/approve", json={"addons": list(addons), **more}, headers=CSRF_HEADERS)
        assert response.status_code == 200, response.text
        return self

    def send(self, name: str, data: bytes) -> str:
        made = self.call("POST", "/uploads", json={"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()
        while made["received"] < len(data):
            offset = made["received"]
            made |= self.call("PUT", f"/uploads/{made['upload_id']}?offset={offset}", content=data[offset:offset + 1024 * 1024]).json()
        return made["upload_id"]

    def start(self, given: dict | None = None, **kw):
        kind = kw.pop("kind", "agent_tools")
        return self.call("POST", "/runs", headers=kw.pop("headers", None), json={
            "addon": "fake-addon", "kind": kind, "contribution": kw.pop("contribution", "fake.generate"),
            "payload": kw.pop("payload", None) or {"input": {"prompt": "ひみつの絵", **(given or {})}, "correlation": {"job_id": "borrower-job"}},
            "key": kw.pop("key", None) or uuid.uuid4().hex, **kw})

    def finish(self, response) -> dict:
        assert response.status_code == 202, response.text
        run = response.json()
        for _ in range(20):
            if run["state"] in ("succeeded", "failed", "canceled"):
                return run
            run = self.call("GET", f"/runs/{run['run_id']}?after={run['revision']}&wait=2").json()
        raise AssertionError(run)

    def until(self, run: dict, check) -> dict:
        for _ in range(20):
            if check(run):
                return run
            run = self.call("GET", f"/runs/{run['run_id']}?after={run['revision']}&wait=2").json()
        raise AssertionError(run)


def refused(response, status: int, code: str) -> dict:
    assert response.status_code == status, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code and detail["message"], detail
    return detail


@pytest.fixture()
def lender(admin_client, monkeypatch, tmp_path):
    from app.addon_runtime import grants
    from app.addons import execution, health, lending, registry, tokens
    from app.addons.schema import AddonHealthReport
    from app.alerts import events

    data = tmp_path / "lender"
    for module in (registry, tokens, grants):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    registry.reset_runtime_state_for_tests()
    health.reset_for_tests()
    execution.reset_for_tests()
    lending.reset_for_tests()

    async def healthy(addon_id: str, client=None):
        # 本体の見回り（1 秒ごと）も呼ぶ。試験が入れた不調の報告を、正常で上書きしない
        return registry.update_health(addon_id, AddonHealthReport.model_validate({"contract_version": "2.0", **addon.reports.get(addon_id, {"status": "healthy"})}))

    addon = FakeAddon()
    notified: list[dict] = []
    monkeypatch.setattr(health, "recheck", healthy)
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: notified.append({"kind": kind, **kw}))
    monkeypatch.setattr(execution, "_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(addon), timeout=timeout))
    monkeypatch.setitem(execution.ASSET_CONTENT_PATHS, "fake-addon", "/assets/{id}/content")
    capabilities = ["files.pick", "files.export", "jobs.write"]
    for addon_id in ("fake-addon", "other-addon"):
        manifest = deepcopy(addon_manifest())
        manifest = json.loads(json.dumps(manifest).replace("fake-addon", addon_id))
        manifest["host_capabilities"] = ["theme.read", *capabilities]
        assert admin_client.post("/api/v1/addons", json=manifest, headers=CSRF_HEADERS).status_code == 201
        assert admin_client.post(f"/api/v1/addons/{addon_id}/enable", json={"granted_capabilities": capabilities}, headers=CSRF_HEADERS).status_code == 200
    addon.key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    addon.notified, addon.data, addon.client = notified, data / "addon-lending", admin_client
    addon.borrower = lambda name="司令塔": Borrower(admin_client, addon.key, name)
    yield addon
    addon.open = True
    for row in admin_client.get(ADMIN).json()["borrowers"]:
        admin_client.delete(f"{ADMIN}/{row['id']}", headers=CSRF_HEADERS)
    lending.reset_for_tests()


def audits(action: str) -> list:
    from app.database import SessionLocal
    from app.models import AuditLog

    with SessionLocal() as db:
        return [(row.resource_id, row.result, json.loads(row.metadata_json), row.username)
                for row in db.query(AuditLog).filter(AuditLog.action == action).order_by(AuditLog.id)]


# ---------------------------------------------------------------- 許可
def test_nothing_is_lent_before_the_administrator_compares_the_number(lender):
    borrower = lender.borrower()
    asked = borrower.ask().json()
    assert asked["state"] == "pending" and len(asked["code"]) == 6 and asked["code"].isdigit() and asked["expires_in"] == 600
    assert borrower.call("GET", "/borrowers/me").json()["state"] == "pending"
    refused(borrower.call("GET", "/addons"), 403, "lend_not_approved")
    refused(borrower.start(), 403, "lend_not_approved")

    page = lender.client.get(ADMIN).json()
    assert [(row["name"], row["code"]) for row in page["pending"]] == [("司令塔", asked["code"])]
    assert {row["id"] for row in page["addons"]} == {"fake-addon", "other-addon"}
    assert asked["secret"] not in json.dumps(page) and "secret" not in json.dumps(page)
    assert asked["secret"] not in (lender.data / "borrowers.json").read_text()
    [notice] = lender.notified
    assert notice["kind"] == "node_alert" and notice["permission"] == "settings.manage" and "司令塔" in notice["body"]

    assert lender.client.post(f"{ADMIN}/{borrower.id}/approve", json={"addons": ["nobody"]}, headers=CSRF_HEADERS).status_code == 422
    lender.client.post(f"{ADMIN}/{borrower.id}/approve", json={"addons": ["fake-addon"]}, headers=CSRF_HEADERS)
    me = borrower.call("GET", "/borrowers/me").json()
    assert me["state"] == "approved" and me["code"] == asked["code"] and me["addons"] == ["fake-addon"] and me["lender"]["name"]
    listed = borrower.call("GET", "/addons").json()
    assert [row["id"] for row in listed["addons"]] == ["fake-addon"]
    from app.addons.schema import AddonHealthReport, AddonManifestV2
    AddonManifestV2.model_validate(listed["addons"][0]["manifest"])                   # 借りる側はこの形のまま登録する
    AddonHealthReport.model_validate(listed["addons"][0]["health"])
    assert audits("addon.lend.approve")[-1][2]["addons"] == ["fake-addon"]


def test_a_wrong_or_missing_secret_is_refused_everywhere(lender):
    borrower = lender.borrower().approved()
    run = borrower.finish(borrower.start())
    calls = [("GET", "/borrowers/me"), ("GET", "/addons"), ("GET", "/addons/fake-addon/schema?path=/schemas/agent-tool"), ("POST", "/uploads"),
             ("PUT", f"/uploads/{'0' * 32}?offset=0"), ("POST", "/runs"), ("GET", f"/runs/{run['run_id']}"), ("POST", f"/runs/{run['run_id']}/cancel"),
             ("GET", f"/runs/{run['run_id']}/files/x"), ("GET", "/assets/fake-addon/asset_movie1"), ("POST", f"/runs/{run['run_id']}/received")]
    for secret in ("", "x" * 43):
        borrower.secret = secret
        for method, path in calls:
            refused(borrower.call(method, path), 403, "lend_not_approved")
    borrower.key = "wrong"                                                            # 鍵の無い相手には、許可の有無も教えない
    for method, path in [*calls, ("POST", "/borrowers")]:
        refused(borrower.call(method, path), 401, "gateway_key_refused")


def test_pending_requests_are_few_and_short_lived(lender, monkeypatch):
    from app.addons import lending
    from app.security import permits

    monkeypatch.setattr(lending, "TRIAL_SECONDS", 3600)
    me = lender.client.get("/api/v1/auth/me").json()["id"]
    waiting = [Borrower(lender.client, lending.link(f"機械 {i}", uuid.uuid4().hex, [], {}, me)[2], f"機械 {i}") for i in range(6)]      # 機械ごとの鍵
    assert [borrower.ask().status_code for borrower in waiting] == [201] * 5 + [429]
    assert waiting[0].ask().status_code == 201                                        # 同じ機械の頼み直しは、前の待ちと入れ替わる
    assert len({row["code"] for row in lender.client.get(ADMIN).json()["pending"]}) == 5
    now = time.time()
    only_in(monkeypatch, permits, "time", time=lambda: now + 601)
    refused(waiting[1].call("GET", "/borrowers/me"), 403, "lend_not_approved")
    assert lender.client.get(ADMIN).json()["pending"] == []
    assert lender.client.post(f"{ADMIN}/{waiting[1].id}/approve", json={"addons": ["fake-addon"]}, headers=CSRF_HEADERS).status_code == 404


def test_one_key_holds_only_one_waiting_request(lender):
    """1 つの鍵が名前を変えて何度頼んでも、待ちは 1 件。ほかの機械の頼みは届き、ほかの鍵の待ちを消すこともできない。"""
    from app.addons import lending

    me = lender.client.get("/api/v1/auth/me").json()["id"]
    first, other = (Borrower(lender.client, lending.link(name, uuid.uuid4().hex, [], {}, me)[2], name) for name in ("一台目", "二台目"))
    again = [Borrower(lender.client, first.key, f"名前 {i}") for i in range(6)]
    assert first.ask().status_code == 201
    for borrower in again:
        refused(borrower.ask(), 429, "too_many_pending")
    assert other.ask().status_code == 201
    other_waits = other.instance
    thief = Borrower(lender.client, first.key, "なりすまし")
    thief.instance = other_waits
    refused(thief.ask(), 429, "too_many_pending")
    assert {row["name"] for row in lender.client.get(ADMIN).json()["pending"]} == {"一台目", "二台目"}
    assert first.ask().status_code == 201 and other.call("GET", "/borrowers/me").json()["state"] == "pending"
    assert lender.client.post(f"{ADMIN}/{first.id}/approve", json={"addons": ["fake-addon"]}, headers=CSRF_HEADERS).status_code == 200
    assert again[0].ask().status_code == 201                                          # 片づけば、次の頼みを受ける


def test_the_same_machine_connecting_again_replaces_its_old_permission(lender):
    first = lender.borrower().approved()
    again = lender.borrower()
    again.instance = first.instance
    again.approved()
    refused(first.call("GET", "/addons"), 403, "lend_not_approved")
    assert len(lender.client.get(ADMIN).json()["borrowers"]) == 1


def test_only_lent_addons_can_be_seen_and_used(lender):
    borrower = lender.borrower().approved()
    response = borrower.call("POST", "/runs", json={"addon": "other-addon", "kind": "agent_tools", "contribution": "fake.generate",
                                                    "payload": {"input": {"prompt": "x"}}, "key": "k"})
    refused(response, 403, "addon_not_lent")
    refused(borrower.call("GET", "/addons/other-addon/schema?path=/schemas/agent-tool"), 403, "addon_not_lent")
    refused(borrower.call("GET", "/assets/other-addon/asset_movie1"), 403, "addon_not_lent")
    assert borrower.call("GET", "/addons/fake-addon/schema?path=/schemas/agent-tool").json() == SCHEMA
    refused(borrower.call("GET", "/addons/fake-addon/schema?path=/health"), 404, "schema_not_found")
    assert lender.calls == []


def test_the_page_needs_the_administrator(lender):
    from fastapi.testclient import TestClient
    from app.main import app

    outsider = TestClient(app)
    assert outsider.get(ADMIN).status_code == 401
    assert outsider.delete(f"{ADMIN}/x", headers=CSRF_HEADERS).status_code == 401
    assert outsider.post(f"{BASE}/borrowers", json={"name": "x", "instance_id": "x"}).status_code in (401, 503)


# ---------------------------------------------------------------- 渡す資料
def test_uploads_arrive_in_pieces_and_must_match(lender):
    borrower = lender.borrower().approved()
    data = b"picture" * 1000
    ask = {"name": "絵.png", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    made = borrower.call("POST", "/uploads", json=ask).json()
    path = f"/uploads/{made['upload_id']}"
    assert borrower.call("PUT", f"{path}?offset=0", content=data[:100]).json() == {"received": 100}
    assert refused(borrower.call("PUT", f"{path}?offset=50", content=data[50:]), 409, "upload_offset")["received"] == 100
    refused(borrower.start({"source": "x"}, uploads={grant(): made["upload_id"]}), 409, "upload_incomplete")
    assert borrower.call("POST", "/uploads", json=ask).json() == {"upload_id": made["upload_id"], "received": 100, "ahead": 3}      # 続きから
    refused(borrower.call("PUT", f"{path}?offset=100", content=data), 413, "upload_too_large")
    refused(borrower.call("PUT", f"{path}?offset=100", content=b"x" * (4 * 1024 * 1024 + 1)), 413, "body_too_large")
    assert borrower.call("PUT", f"{path}?offset=100", content=data[100:]).json() == {"received": len(data)}
    assert borrower.call("POST", "/uploads", json=ask).json()["received"] == len(data)                                # 送り直さない
    renamed = borrower.call("POST", "/uploads", json={**ask, "name": "別名.png"}).json()
    assert renamed["received"] == len(data) and renamed["upload_id"] != made["upload_id"]

    wrong = borrower.call("POST", "/uploads", json={**ask, "sha256": "0" * 64}).json()
    refused(borrower.call("PUT", f"/uploads/{wrong['upload_id']}?offset=0", content=data), 422, "upload_checksum")
    refused(borrower.call("PUT", f"/uploads/{wrong['upload_id']}?offset=0", content=data), 404, "upload_not_found")
    empty = borrower.call("POST", "/uploads", json={"name": "空", "size": 0, "sha256": hashlib.sha256(b"").hexdigest()})
    assert empty.json()["received"] == 0
    other = lender.borrower("ゲームPC").approved()
    refused(other.call("PUT", f"{path}?offset={len(data)}", content=b""), 404, "upload_not_found")
    refused(other.start(uploads={grant(): made["upload_id"]}), 404, "upload_not_found")


def test_pieces_sent_ahead_wait_for_the_one_before(lender, monkeypatch):
    """目的: 返事を待たずに送られた続きを、順番どおりにつなぐ（送る側が回線を空けない）。
    評価: 3 つを後ろから同時に送ると、全部つながって SHA-256 も合う。前が抜けたままなら、待つ長さで今の長さを答える。遠すぎる・塊の境目でない
    続きは待たせない。
    対象: file:backend/app/addons/lending.py, file:backend/app/addons/lending_router.py
    根拠: 2026-12-28 利用者「スループットを高速化すること」。1 つずつ返事を待つと、回線の 7 割しか使えなかった（実機）。"""
    from app.addons import lending, lending_router

    size = lending.CHUNK_LIMIT
    borrower = lender.borrower().approved()
    data = b"".join(bytes([n]) * size for n in (1, 2)) + b"end"
    made = borrower.call("POST", "/uploads", json={"name": "a", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()

    def put(offset):
        return borrower.call("PUT", f"/uploads/{made['upload_id']}?offset={offset}", content=data[offset:offset + size])
    monkeypatch.setattr(lending_router, "AHEAD_WAIT_S", 0.05)
    assert refused(put(size), 409, "upload_offset")["received"] == 0
    monkeypatch.setattr(lending_router, "AHEAD_WAIT_S", 30.0)
    for offset in (lending.AHEAD * size, 100, 0):
        assert not lending.early(SimpleNamespace(id=borrower.id), made["upload_id"], offset)
    with ThreadPoolExecutor(3) as pool:
        answers = [answer.json() for answer in pool.map(lambda offset: (time.sleep(0.1 * (2 - offset // size)), put(offset))[1], (2 * size, size, 0))]
    assert sorted(answer["received"] for answer in answers) == [size, 2 * size, len(data)]
    assert borrower.call("POST", "/uploads", json={"name": "a", "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}).json()["received"] == len(data)


def test_a_piece_two_ahead_waits_while_an_earlier_one_is_half_written(lender):
    """目的: 前の塊を書いている最中に届いた続きを、「位置が違う」と断らない。
    評価: 書いている間（鍵が取られ、ファイルは半端な大きさ）は、次と 2 つ先は待ち、4 つ先と届き済みの所は待たせない。書き終わった後は元の決まりどおり。
    対象: file:backend/app/addons/lending.py
    根拠: 2027-01-01 Linux の全体の試験で、3 つを同時に送ると 1 つが 409 で断られた（半端な大きさで、丸ごとの塊の数と合わなくなっていた）。"""
    from app.addons import lending

    size = lending.CHUNK_LIMIT
    borrower = lender.borrower().approved()
    upload_id = borrower.call("POST", "/uploads", json={"name": "a", "size": 5 * size, "sha256": "0" * 64}).json()["upload_id"]
    session = SimpleNamespace(id=borrower.id)
    data = lending._upload_paths(borrower.id, upload_id)[1]
    with lending._upload_locks.setdefault(upload_id, threading.Lock()):
        with data.open("wb") as stream:
            stream.truncate(size // 3)
        assert [lending.early(session, upload_id, n * size) for n in (0, 1, 2, 4)] == [False, True, True, False]
    with data.open("wb") as stream:
        stream.truncate(size)
    assert [lending.early(session, upload_id, n * size) for n in (1, 2, 3, 4)] == [False, True, True, False]


def test_an_upload_cut_before_its_last_check_is_checked_when_asked_again(lender):
    """目的: 最後の 1 つを書いた直後（SHA-256 の確認の前）に落ちた・同じ資料をもう一度頼まれた、で「全部届いた」と嘘をつかない。
    評価: 中身が正しければ、済みの印が付いてから全長を答え、そのまま使える。中身が違えば、はじめから受け直す（id も変わる）。
    対象: file:backend/app/addons/lending.py
    根拠: 2026-12-28 の別の点検役の指摘（全長を答えた後の実行が upload_incomplete で失敗する）。"""
    from app.addons import lending

    borrower = lender.borrower().approved()
    for real, kept in ((b"picture", True), (b"broken!", False)):
        ask = {"name": f"{kept}.png", "size": 7, "sha256": hashlib.sha256(b"picture").hexdigest() if kept else hashlib.sha256(b"another").hexdigest()}
        made = borrower.call("POST", "/uploads", json=ask).json()
        _meta, data = lending._upload_paths(borrower.id, made["upload_id"])
        data.write_bytes(real)                                          # 書き終わり、印を付ける前に落ちた形
        again = borrower.call("POST", "/uploads", json=ask).json()
        assert (again["upload_id"] == made["upload_id"]) is kept and again["received"] == (7 if kept else 0)
        if kept:
            assert borrower.start(uploads={grant(): made["upload_id"]}).status_code < 300


def test_room_is_never_made_from_an_upload_that_is_being_written(lender, monkeypatch):
    """目的: 10 分以上止まっていた資料の続きを書いている最中に、置き場を空けるために消さない。
    評価: 書いている印（資料ごとの鍵）があるうちは残り、置き場が無いと断る。終われば消して入る。
    対象: file:backend/app/addons/lending.py
    根拠: 2026-12-28 の別の点検役の指摘。"""
    from app.addons import lending

    monkeypatch.setattr(lending, "UPLOAD_COUNT_LIMIT", 1)
    borrower = lender.borrower().approved()
    made = borrower.call("POST", "/uploads", json={"name": "1", "size": 9, "sha256": "0" * 64}).json()
    now = time.time()
    only_in(monkeypatch, lending, "time", time=lambda: now + 3600)
    more = {"name": "2", "size": 5, "sha256": "1" * 64}
    with lending._upload_locks.setdefault(made["upload_id"], threading.Lock()):
        refused(borrower.call("POST", "/uploads", json=more), 413, "upload_quota")
        assert lending._upload_paths(borrower.id, made["upload_id"])[1].exists()
    assert borrower.call("POST", "/uploads", json=more).json()["received"] == 0


@pytest.mark.parametrize("name", ["../x", "/etc/passwd", "a/b", "a\\b", "..", ".", "a\nb", "a\x00b", "あ" * 100])
def test_an_upload_name_is_only_a_file_name(lender, name):
    borrower = lender.borrower().approved()
    response = borrower.call("POST", "/uploads", json={"name": name, "size": 1, "sha256": "0" * 64})
    refused(response, 422, "invalid_name")
    assert not list(lender.data.glob("uploads/*/*"))


def test_old_uploads_make_room_and_the_rest_is_refused(lender, monkeypatch):
    from app.addons import lending

    monkeypatch.setattr(lending, "UPLOAD_COUNT_LIMIT", 2)
    borrower = lender.borrower().approved()
    borrower.send("1", b"one"), borrower.send("2", b"two")
    refused(borrower.call("POST", "/uploads", json={"name": "3", "size": 5, "sha256": "0" * 64}), 413, "upload_quota")
    now = time.time()
    only_in(monkeypatch, lending, "time", time=lambda: now + 3600)
    assert borrower.send("3", b"three")
    assert len(list(lender.data.glob("uploads/*/*.bin"))) == 2


# ---------------------------------------------------------------- 実行
def test_a_run_reads_the_upload_writes_the_box_and_hands_the_result_over(lender):
    from app.addons import lending
    from app.jobs import service as jobs
    from app.models_mgmt import node_status

    borrower = lender.borrower().approved()
    data = b"\x89PNG" + bytes(range(256)) * 40
    source, target = grant(), grant()
    response = borrower.start({"mode": "export", "source": source, "deep": [{"to": target}]},
                              uploads={source: borrower.send("元の絵.png", data)}, exports=[target])
    run = borrower.finish(response)
    assert run["state"] == "succeeded", run
    call = lender.calls[0]["body"]
    assert call["correlation"]["job_id"] == run["job_id"] != "borrower-job"            # 借りる側の id は 1 つも Add-on へ届かない
    assert source not in json.dumps(call) and target not in json.dumps(call)
    assert run["output"]["source"]["name"] == "元の絵.png" and run["output"]["source"]["size"] == len(data)

    [item] = run["files"]
    made = data[::-1]
    assert item["export"] == target and run["output"]["asset_id"] == item["asset_id"] and item["name"] == "結果 元の絵.png"
    assert item["size"] == len(made) and item["sha256"] == hashlib.sha256(made).hexdigest() and item["content_type"] == "image/png"
    assert "box" not in item and str(lender.data) not in json.dumps(run)
    path = f"/runs/{run['run_id']}/files/{item['id']}"
    whole = borrower.call("GET", path)
    assert whole.content == made and whole.headers["etag"] == f'"{item["sha256"]}"' and whole.headers["x-content-sha256"] == item["sha256"]
    assert unquote(whole.headers["x-file-name"]) == item["name"] and whole.headers["content-type"] == "image/png"
    rest = borrower.call("GET", path, headers={"Range": "bytes=1000-", "If-Range": f'"{item["sha256"]}"'})
    assert rest.status_code == 206 and rest.content == made[1000:] and rest.headers["content-range"] == f"bytes 1000-{len(made) - 1}/{len(made)}"

    job = jobs.get(run["job_id"])
    assert job.kind == "addon.lent.fake-addon.fake.generate" and job.owner_user_id and "ひみつ" not in job.title + json.dumps(job.result)
    other = lender.borrower("ゲームPC").approved()
    refused(other.call("GET", f"/runs/{run['run_id']}"), 404, "run_not_found")
    refused(other.call("GET", path), 404, "run_not_found")

    assert "受け取り待ちの成果物 1 件" in node_status._lent_results()
    received = borrower.call("POST", f"/runs/{run['run_id']}/received", json={"files": [item["id"]]})
    assert received.json() == {"remaining": 0} and node_status._lent_results() == [] and lending.awaiting() == 0
    assert borrower.call("POST", f"/runs/{run['run_id']}/received", json={"files": [item["id"]]}).json() == {"remaining": 0}
    refused(borrower.call("GET", path), 410, "already_received")
    assert borrower.call("GET", f"/runs/{run['run_id']}").json()["output"] == run["output"]       # 記録は残る
    assert len(audits("addon.lend.received")) == 1
    text = json.dumps([audits(f"addon.lend.{name}") for name in ("run.start", "run.finish", "received")], ensure_ascii=False)
    assert run["run_id"] in text and "ひみつ" not in text and "元の絵" not in text


def test_the_box_is_closed_after_the_run_and_never_opens_other_places(lender, tmp_path):
    from app.addon_runtime import grants

    borrower = lender.borrower().approved()
    target = grant()
    run = borrower.finish(borrower.start({"to": target}, exports=[target]))
    kinds = [json.loads(path.read_text()) for path in (lender.data.parent / "addon-grants").glob("*.json")]
    assert run["state"] == "succeeded" and [value for value in kinds if value["kind"] == "export"] == []
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    link = lender.data / "link.txt"
    link.symlink_to(outside)
    for path in (outside, link, lender.data / "runs" / ".." / ".." / "outside.txt"):
        with pytest.raises(grants.GrantError):
            grants.create_lent("fake-addon", 1, path, "read", job_id="j", name="x")


@pytest.mark.parametrize("change,status,code", [
    ({"given": {"path": "/etc/passwd"}}, 422, "unscoped_host_path"),
    ({"given": {"source": "grant:00000000-0000-4000-8000-000000000000"}}, 422, "grant_not_provided"),
    ({"exports": ["grant:not-an-id"]}, 422, "invalid_grant"),
    ({"exports": [f"grant:00000000-0000-4000-8000-00000000000{i}" for i in range(9)]}, 422, "too_many_grants"),
    ({"payload": {"input": {"prompt": 3}}}, 422, "schema_validation_failed"),
    ({"payload": {"input": {"prompt": "x"}, "extra": 1}}, 422, "invalid_payload"),
    ({"contribution": "nothing"}, 404, "contribution_not_found"),
    ({"kind": "quick_actions"}, 422, "invalid_request"),
    ({"kind": "context_actions", "contribution": "fake.inspect",
      "payload": {"input": {}, "context": {"type": "project", "resource_id": "p1"}}}, 422, "invalid_context"),
])
def test_what_a_local_run_would_refuse_is_refused_here_too(lender, change, status, code):
    from app.jobs import service as jobs

    borrower = lender.borrower().approved()
    before = set(jobs._jobs)
    detail = refused(borrower.start(change.pop("given", None), **change), status, code)
    assert "ひみつ" not in detail["message"] and set(jobs._jobs) == before and lender.calls == []


def test_file_actions_commands_and_workflow_nodes_can_be_lent(lender):
    borrower = lender.borrower().approved()
    source = grant()
    upload = borrower.send("a.txt", b"hello")
    run = borrower.finish(borrower.start(kind="context_actions", contribution="fake.inspect", uploads={source: upload}, payload={
        "input": {}, "context": {"type": "file", "resource_id": source, "grant_id": source}}))
    context = lender.calls[-1]["body"]["context"]
    assert run["state"] == "succeeded" and context["resource_id"] == context["grant_id"] != source
    for kind, contribution in (("commands", "generate"), ("workflow_executors", "fake.generate")):
        payload = {"input": {"prompt": "x"}, "correlation": {"execution_id": "7"}}
        assert borrower.finish(borrower.start(kind=kind, contribution=contribution, payload=payload))["output"] == {"answer": "できました"}
        assert lender.calls[-1]["body"]["correlation"] == {"execution_id": "7"}


def test_progress_flows_and_cancel_reaches_the_addon_side(lender):
    from app.jobs import service as jobs
    from app.models_mgmt import node_status
    from app.maintenance.auto_update import busy_reasons

    borrower = lender.borrower().approved()
    run = borrower.start({"mode": "hold"}).json()
    seen = borrower.until(run, lambda view: view["phase"] == "generating")
    assert seen["state"] == "running" and seen["wait_reason"] == "gpu_busy" and seen["progress"] == {"status": "generating", "completed": 3, "total": 10}
    started = time.monotonic()
    same = borrower.call("GET", f"/runs/{run['run_id']}?after={seen['revision']}&wait=0.3").json()
    assert same["revision"] == seen["revision"] and time.monotonic() - started >= 0.3
    assert any("Job" in reason for reason in busy_reasons(titles=False)) and node_status._lent_results() == []

    done = borrower.call("POST", f"/runs/{run['run_id']}/cancel").json()
    assert done["state"] == "canceled" and done["revision"] > seen["revision"] and jobs.get(run["job_id"]).status == "canceled"
    assert borrower.call("POST", f"/runs/{run['run_id']}/cancel").json() == done                                 # 終わっていれば何もしない
    assert audits("addon.lend.run.finish")[-1][2]["state"] == "canceled"
    from app.addons import tokens                                    # Job がメモリから消えた後も、Add-on は取り消しを確かめられる
    row = jobs._jobs.pop(run["job_id"])
    control = lender.client.get(f"/api/v1/addon-runtime/fake-addon/jobs/{row.id}/control", headers={
        "Authorization": f"Bearer {tokens.issue('fake-addon', subject=f'job:{row.id}', kind='service')}", "X-Control-Deck-Addon-ID": "fake-addon"})
    assert control.json()["cancel_requested"] is True


def test_the_same_key_starts_once_even_when_it_arrives_twice(lender):
    borrower = lender.borrower().approved()
    with ThreadPoolExecutor(6) as pool:
        runs = [response.json() for response in pool.map(lambda _: borrower.start({"mode": "hold"}, key="job-1:0"), range(6))]
    assert len({run["run_id"] for run in runs}) == 1
    lender.open = True
    run = borrower.finish(borrower.start(key="job-1:0"))
    assert run["run_id"] == runs[0]["run_id"] and len(lender.calls) == 1
    other = lender.borrower("ゲームPC").approved()
    assert other.finish(other.start(key="job-1:0"))["run_id"] != run["run_id"]                                    # key は借り手ごと


def test_the_addons_reason_comes_back_without_its_private_text(lender):
    borrower = lender.borrower().approved()
    run = borrower.finish(borrower.start({"mode": "refuse"}))
    assert run["state"] == "failed" and run["error"]["code"] == "source_missing" and "private" not in json.dumps(run)
    assert run["output"] is None and run["files"] == [] and not (lender.data / "runs" / run["run_id"] / "box").exists()


@pytest.mark.parametrize("report,code", [
    ({"status": "unavailable", "reason_code": "service_not_running"}, "service_not_running"),
    ({"status": "degraded", "contributions": {"agent_tool:fake.generate": {
        "state": "unavailable", "reason_code": "model_not_installed", "message": "モデルがありません", "action": {"kind": "documentation"}}}}, "model_not_installed"),
])
def test_an_unhealthy_addon_says_why(lender, report, code):
    from app.addons import health, registry

    borrower = lender.borrower().approved()
    lender.reports["fake-addon"] = report
    asyncio.run(health.recheck("fake-addon"))
    refused(borrower.start(), 409, code)
    registry.set_enabled("fake-addon", False)
    refused(borrower.start(), 409, "addon_disabled")
    assert [row["state"] for row in borrower.call("GET", "/addons").json()["addons"]] == ["installed_disabled"]


@pytest.mark.parametrize("how", ["body", "header"])
def test_protected_material_is_marked_all_the_way(lender, how):
    from app.jobs import service as jobs

    borrower = lender.borrower().approved()
    mark = {"local_only": True} if how == "body" else {"headers": {"X-Control-Deck-Confidential": "1"}}
    run = borrower.finish(borrower.start(**mark))
    assert lender.calls[-1]["headers"]["x-control-deck-local-only"] == "1" and jobs.get(run["job_id"]).local_only is True
    borrower.finish(borrower.start())
    assert "x-control-deck-local-only" not in lender.calls[-1]["headers"]


# ---------------------------------------------------------------- Add-on 自身の asset
def test_assets_are_only_the_ones_in_the_answers_and_can_be_resumed(lender):
    borrower = lender.borrower().approved()
    refused(borrower.call("GET", "/assets/fake-addon/asset_movie1"), 404, "asset_not_found")
    run = borrower.finish(borrower.start({"mode": "asset"}))
    assert run["assets"] == [{"id": "asset_movie1", "content_type": None}, {"id": "asset_movie2", "content_type": None}] and run["files"] == []
    refused(borrower.call("GET", "/assets/fake-addon/asset_other"), 404, "asset_not_found")
    refused(lender.borrower("ゲームPC").approved().call("GET", "/assets/fake-addon/asset_movie1"), 404, "asset_not_found")
    assert lender.asset_reads == 0

    with ThreadPoolExecutor(4) as pool:
        got = list(pool.map(lambda _: borrower.call("GET", "/assets/fake-addon/asset_movie1"), range(4)))
    digest = hashlib.sha256(MOVIE).hexdigest()
    assert all(response.content == MOVIE and response.headers["x-content-sha256"] == digest for response in got) and lender.asset_reads == 1
    assert got[0].headers["content-type"] == "video/mp4" and unquote(got[0].headers["x-file-name"]) == "動画.mp4"
    rest = borrower.call("GET", "/assets/fake-addon/asset_movie1", headers={"Range": "bytes=2000000-", "If-Range": f'"{digest}"'})
    assert rest.status_code == 206 and rest.content == MOVIE[2_000_000:]
    assert borrower.call("GET", f"/runs/{run['run_id']}").json()["assets"][0]["content_type"] == "video/mp4"

    box = lender.data / "runs" / run["run_id"] / "box" / "assets"
    assert len(list(box.iterdir())) == 1
    assert borrower.call("POST", f"/runs/{run['run_id']}/received", json={"assets": ["asset_movie1"]}).json() == {"remaining": 1}
    assert list(box.iterdir()) == []
    refused(borrower.call("POST", f"/runs/{run['run_id']}/received", json={"assets": ["asset_other"]}), 404, "item_not_found")


def test_an_assets_name_may_look_like_a_host_file(lender, monkeypatch):
    """目的: id が asset:… の Add-on（SonicForge）の物も渡し、同じ形の、Host が書き出した物は渡さないこと。
    評価: 答えに両方あるとき、渡す一覧に入るのは Add-on の物だけ。中身も取れる。書き出した物は 404。
    対象: lending._own_assets。根拠: 2027-01-01 に推論 PC で作った音が、Mac に届かなかった。"""
    from app.addon_runtime import grants

    host = f"asset:{uuid.uuid4()}"
    monkeypatch.setattr(grants, "asset_record", lambda asset_id: {"id": asset_id} if asset_id == host else None)
    borrower = lender.borrower().approved()
    run = borrower.finish(borrower.start({"mode": "sound", "saved": host}))
    assert [item["id"] for item in run["assets"]] == [SOUND]
    assert borrower.call("GET", f"/assets/fake-addon/{SOUND}").content == MOVIE
    refused(borrower.call("GET", f"/assets/fake-addon/{host}"), 404, "asset_not_found")


def test_an_asset_over_the_limit_leaves_nothing_behind(lender, monkeypatch):
    from app.addons import lending

    borrower = lender.borrower().approved()
    run = borrower.finish(borrower.start({"mode": "asset"}))
    monkeypatch.setattr(lending, "ASSET_LIMIT", 1000)
    refused(borrower.call("GET", "/assets/fake-addon/asset_movie1"), 413, "asset_too_large")
    assert list((lender.data / "runs" / run["run_id"] / "box" / "assets").iterdir()) == []


# ---------------------------------------------------------------- 取り消し・再起動・掃除
def test_revoking_stops_the_run_and_removes_everything(lender):
    from app.jobs import service as jobs

    borrower = lender.borrower().approved()
    borrower.send("a", b"hello")
    run = borrower.start({"mode": "hold"}).json()
    borrower.until(run, lambda view: view["phase"] == "generating")
    assert lender.client.get(ADMIN).json()["borrowers"][0]["active_runs"] == 1
    assert lent_rows(lender.client) == [("fake.generate", f"{borrower.name} から · fake-addon")]
    assert lender.client.delete(f"{ADMIN}/{borrower.id}", headers=CSRF_HEADERS).json()["borrowers"] == []
    assert jobs.get(run["job_id"]).status == "canceled" and lent_rows(lender.client) == []
    refused(borrower.call("GET", f"/runs/{run['run_id']}"), 403, "lend_not_approved")
    assert not list(lender.data.glob("uploads/*")) and not list(lender.data.glob("runs/*"))
    assert audits("addon.lend.revoke")[-1][0] == borrower.id


def test_taking_one_addon_back_stops_only_its_runs(lender):
    borrower = lender.borrower().approved(("fake-addon", "other-addon"))
    run = borrower.start({"mode": "hold"}).json()
    lender.client.put(f"{ADMIN}/{borrower.id}", json={"addons": ["other-addon"]}, headers=CSRF_HEADERS)
    assert borrower.call("GET", f"/runs/{run['run_id']}").json()["state"] == "canceled"
    refused(borrower.start(), 403, "addon_not_lent")


def test_lending_stops_when_the_administrator_is_disabled(lender, monkeypatch):
    from app.addons import lending
    from app.database import SessionLocal
    from app.models import User

    ended = []
    monkeypatch.setattr(lending, "_revoked", [])

    async def note(borrower_id):
        ended.append(borrower_id)

    lending.on_revoke(note)
    borrower = lender.borrower().approved(teams=True)
    run = borrower.start({"mode": "hold"}).json()
    rows = json.loads((lender.data / "borrowers.json").read_text())
    with SessionLocal() as db:                                       # 試験の admin を止めると後の試験が動かないので、許可した人を無効な人に替える
        role = db.query(User).filter(User.username == "admin").one().role_id
        user = User(username=f"former-{uuid.uuid4().hex[:6]}", password_hash="x", role_id=role, is_active=False)
        db.add(user)
        db.commit()
        rows["borrowers"][0]["approved_by"] = user.id
    (lender.data / "borrowers.json").write_text(json.dumps(rows))
    refused(borrower.call("GET", f"/runs/{run['run_id']}"), 403, "lend_owner_unavailable")
    assert ended == [borrower.id]
    asyncio.run(lending.sweep())                                     # 相手が来なくても、見回りが止める
    assert ended == [borrower.id] * 2
    from app.jobs import service as jobs
    assert jobs.get(run["job_id"]).status == "canceled"
    assert lender.client.get(ADMIN).json()["borrowers"][0]["owner_ok"] is False


def test_teams_are_a_separate_permission_that_is_off_unless_chosen(lender):
    from app.addons import lending

    plain = lender.borrower().approved()
    assert plain.call("GET", "/borrowers/me").json()["teams"] is False and plain.call("GET", "/addons").json()["teams"] is False
    assert asyncio.run(lending.open_session(plain.secret)).teams is False

    only = lender.borrower("チームだけの機械")
    only.ask()
    nothing = lender.client.post(f"{ADMIN}/{only.id}/approve", json={"addons": []}, headers=CSRF_HEADERS)
    refused(nothing, 422, "nothing_to_lend")
    waiting = only.call("GET", "/borrowers/me").json()
    assert waiting["state"] == "pending" and waiting["teams"] is False
    page = lender.client.post(f"{ADMIN}/{only.id}/approve", json={"teams": True}, headers=CSRF_HEADERS).json()
    assert {row["name"]: (row["addons"], row["teams"]) for row in page["borrowers"]} == {"司令塔": (["fake-addon"], False), "チームだけの機械": ([], True)}
    assert only.call("GET", "/borrowers/me").json()["teams"] is True
    listed = only.call("GET", "/addons").json()
    assert listed["addons"] == [] and listed["teams"] is True
    refused(only.start(), 403, "addon_not_lent")                     # チームの許可で Add-on は動かない
    session = asyncio.run(lending.open_session(only.secret))
    assert (session.id, session.name, session.teams) == (only.id, "チームだけの機械", True)
    assert session.owner_user_id and "settings.manage" in session.permissions
    assert audits("addon.lend.approve")[-1][2]["teams"] is True


def test_losing_the_team_permission_calls_the_registered_cleanup(lender, monkeypatch):
    from app.addons import lending

    ended = []
    monkeypatch.setattr(lending, "_revoked", [])

    async def broken(borrower_id):
        raise RuntimeError("片づけの失敗")

    async def note(borrower_id):
        ended.append(borrower_id)

    lending.on_revoke(broken)                                        # 1 つの失敗で、取り消しも残りの片づけも止まらない
    lending.on_revoke(note)
    change = lambda who, **body: lender.client.put(f"{ADMIN}/{who.id}", json=body, headers=CSRF_HEADERS)  # noqa: E731
    first = lender.borrower().approved(teams=True)
    run = first.start({"mode": "hold"}).json()
    assert change(first, addons=["fake-addon", "other-addon"], teams=True).status_code == 200 and ended == []
    assert change(first, addons=["fake-addon", "other-addon"]).status_code == 200 and ended == [first.id]
    assert first.call("GET", f"/runs/{run['run_id']}").json()["state"] != "canceled"      # チームだけを切っても、Add-on の貸し出しは続く
    lender.client.delete(f"{ADMIN}/{first.id}", headers=CSRF_HEADERS)
    assert ended == [first.id]                                       # もう許していないチームの片づけは、2 度呼ばない

    second = lender.borrower().approved((), teams=True)
    again = lender.borrower()
    again.instance = second.instance
    again.approved((), teams=True)
    assert ended == [first.id, second.id]                            # つなぎ直した機械の、前の許可
    page = lender.client.delete(f"{ADMIN}/{again.id}", headers=CSRF_HEADERS).json()
    assert ended == [first.id, second.id, again.id] and page["borrowers"] == []


def test_an_addon_taken_back_while_checking_does_not_start(lender, monkeypatch):
    from app.addons import lending

    borrower = lender.borrower().approved(("fake-addon", "other-addon"))
    check = lending._check_contribution

    async def taken_back(session, body):
        await check(session, body)
        await lending.change(borrower.id, ["other-addon"])

    monkeypatch.setattr(lending, "_check_contribution", taken_back)
    refused(borrower.start(), 403, "addon_not_lent")
    assert not list(lender.data.glob("runs/*"))


def test_ready_uploads_gives_only_complete_files_of_the_same_borrower(lender):
    from app.addons import lending

    one, two = lender.borrower("一つ目").approved((), teams=True), lender.borrower("二つ目").approved((), teams=True)
    whole = one.send("束.bundle", b"bundle")
    [(path, name)] = lending.ready_uploads(one.id, {"bundle": whole}).values()
    assert path.read_bytes() == b"bundle" and name == "束.bundle"
    half = one.call("POST", "/uploads", json={"name": "b", "size": 5, "sha256": "0" * 64}).json()["upload_id"]
    for who, upload, code in ((one, half, "upload_incomplete"), (two, whole, "upload_not_found"), (one, "../x", "upload_not_found")):
        with pytest.raises(lending.LendError) as error:
            lending.ready_uploads(who.id, {"bundle": upload})
        assert error.value.code == code


def test_after_a_restart_running_work_is_interrupted_and_results_remain(lender):
    from app.addons import lending
    from app.jobs import service as jobs

    borrower = lender.borrower().approved()
    source, target = grant(), grant()
    done = borrower.finish(borrower.start({"mode": "export", "source": source, "deep": [{"to": target}]},
                                          uploads={source: borrower.send("a.png", b"abc")}, exports=[target]))
    running = borrower.until(borrower.start({"mode": "hold"}, key="k").json(), lambda view: view["phase"] == "generating")
    row = json.loads((lender.data / "runs" / running["run_id"] / "run.json").read_text())
    lending.reset_for_tests()                                        # 記録をディスクから読み直す＝新しいプロセス
    assert row["state"] == "queued"
    after = borrower.call("GET", f"/runs/{running['run_id']}?after={running['revision']}&wait=5").json()
    assert after["state"] == "failed" and after["error"]["code"] == "interrupted" and after["revision"] > running["revision"]
    assert borrower.start({"mode": "hold"}, key="k").json()["run_id"] == running["run_id"]                        # 勝手にやり直さない
    assert borrower.call("GET", f"/runs/{done['run_id']}").json() == done
    assert borrower.call("GET", f"/runs/{done['run_id']}/files/{done['files'][0]['id']}").content == b"cba"
    jobs.cancel(running["job_id"])


def test_a_failure_after_the_stop_signal_is_an_interruption(lender):
    """停止の合図（SIGTERM）の後は、終了の印が立つ前に Add-on が先に失敗することがある。借りる側には、仕事の失敗（upstream_error など）でなく、
    やり直せる中断（interrupted）として伝える。合図の無いときの失敗は、今までどおり。
    根拠: 2026-12-31 2 台の試験（lender_accept.py）の「再起動で止まった物は interrupted」が 2 回に 1 回落ちた。"""
    from app.maintenance import shutdown

    borrower = lender.borrower().approved()
    assert borrower.finish(borrower.start({"mode": "refuse"}, key="a"))["error"]["code"] != "interrupted"
    shutdown.signaled()
    try:
        failed = borrower.finish(borrower.start({"mode": "refuse"}, key="b"))
        assert failed["state"] == "failed" and failed["error"]["code"] == "interrupted"
        assert borrower.finish(borrower.start({}, key="c"))["state"] == "succeeded"                                  # 間に合って終わった物は、そのまま
    finally:
        shutdown.reset()
    assert not shutdown.is_stopping()


def test_three_days_later_nothing_is_left(lender, monkeypatch):
    from app.addons import lending

    borrower = lender.borrower().approved()
    source, target = grant(), grant()
    run = borrower.finish(borrower.start({"mode": "export", "source": source, "deep": [{"to": target}]},
                                         uploads={source: borrower.send("a.png", b"abc")}, exports=[target]))
    asyncio.run(lending.sweep())
    assert lending.awaiting() == 1 and (lender.data / "runs" / run["run_id"]).is_dir()
    now = time.time()
    assert lending.awaiting(now + 6 * 3600 + 1) == 0                 # 6 時間たてば、機械を止めてよい
    only_in(monkeypatch, lending, "time", time=lambda: now + 3 * 86400 + 60)
    asyncio.run(lending.sweep())
    refused(borrower.call("GET", f"/runs/{run['run_id']}"), 404, "run_not_found")
    assert not list(lender.data.glob("runs/*")) and not list(lender.data.glob("uploads/*/*"))
    assert not list((lender.data.parent / "addon-assets").glob("*.json"))
    assert borrower.call("GET", "/borrowers/me").json()["state"] == "approved"                                   # 許可は消さない
