"""ほかの機械の AONEXIS から Add-on を借りる側（登録・起こす・資料を送る・様子・取り消し・受け取り）。

目的: 推論 PC の MediaForge などを、司令塔の会話・Workflow・Project Lab から今までの入口のまま使え、成果物が手元に届くこと。
  寝ている・使用中・取り消された・切れたときは、黙って別の機械へ回さず、理由を出して失敗すること。
評価: 約束（docs/addon-lending.md）どおりに答える偽の貸す側（127.0.0.1 の HTTP）へ、本物の nodes.http_client で頼む。届いた要求（道・見出し・本文）と、
  こちらの答え・Job・登録・書き出し先・受け取りの知らせを見る。起こすパケットは送らない（node_wake._send_udp を差し替え、偽の貸す側を起こす）。
対象: feature:addons, feature:inference-nodes, file:backend/app/addons/remote.py, file:backend/app/addons/remote_run.py,
  file:backend/app/addons/borrow_api.py, file:backend/app/addons/registry.py, api:GET /api/v1/addon-borrow, api:POST /api/v1/addon-borrow/machines/{node_id}/request,
  api:GET /api/v1/addon-borrow/machines/{node_id}, api:DELETE /api/v1/addon-borrow/machines/{node_id}, api:PUT /api/v1/addon-borrow/addons/{addon_id},
  api:GET /api/v1/addon-borrow/addons/{addon_id}
根拠: 2026-12-27 利用者「推論 PC の MediaForge・SonicForge を、司令塔の会話や Workflow・Project Lab から使い、できた物は司令塔で受け取る」。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_addon_execution はこの機械の Add-on、test_node_ops は代理の操作）。
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, quote, urlsplit

import pytest

from tests.conftest import CSRF_HEADERS
from tests.test_addon_contract import addon_manifest
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

GATEWAY_KEY = "gateway-key-1"
WAKE = {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "192.168.1.255"}
ASSETS = "/api/v1/assets/{id}/content"
TOOL_SCHEMA = {"type": "object", "properties": {"prompt": {"type": "string"}, "source": {"type": "string"}, "destination": {"type": "string"}}}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def lent_manifest(addon_id: str = "media-forge", version: str = "1.0.0") -> dict:
    value = json.loads(json.dumps(addon_manifest()).replace("/x/fake-addon", f"/x/{addon_id}"))
    value.update(id=addon_id, name="Media Forge", version=version,
                 host_capabilities=["theme.read", "jobs.write", "resources.acquire", "files.pick", "files.export"])
    return value


class Lender:
    """約束どおりに答える偽の貸す側。寝る（down）・使用中（busy）・要求の前後で切る（cut）・中身を途中で切る（short）を切り替える。"""

    def __init__(self) -> None:
        self.down, self.busy = False, ""
        self.seen: list[dict] = []
        self.cut: list[tuple[str, str, str]] = []       # (before|after, METHOD, 道の正規表現)。合った要求を 1 回だけ切る
        self.short: dict[str, int] = {}                 # 道の終わり → その長さで 1 回だけ切る
        self.packed = ""                                # 頼まれていない圧縮の名前（Content-Encoding）。中身も、その通りに縮めて返す
        self.borrowers: dict[str, dict] = {}
        self.manifests = {"media-forge": lent_manifest()}
        self.health: dict | None = {"status": "healthy", "contract_version": "2.0"}
        self.uploads: dict[str, dict] = {}
        self.runs: dict[str, dict] = {}
        self.steps: list[dict] = []                     # 様子を聞かれるたびに 1 つ進む段
        self.hold = False                               # 取り消されるまで終わらない
        self.bare = False                               # AONEXIS が無く、LLM だけを貸す機械（ノードの代理）。貸し借りの口が無い
        self.output: dict = {"ok": True}
        self.error: dict | None = None
        self.files: list[tuple[str, bytes]] = []        # 最初の書き出し先へ書く物（名前・中身）
        self.assets: dict[str, bytes] = {}
        self.asset_name = "画像.png"
        self.lock = threading.RLock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def _any(self):
                outer.handle(self)

            do_GET = do_POST = do_PUT = _any

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- 見る ----
    def calls(self, method: str, pattern: str) -> list[dict]:
        return [item for item in self.seen if item["method"] == method and re.fullmatch(pattern, item["path"])]

    def body(self, method: str, pattern: str) -> dict:
        return json.loads(self.calls(method, pattern)[-1]["body"])

    def approve(self, *addons: str, teams: bool | None = None, work: bool | None = None) -> None:
        """teams・work を渡すと、チームとコマンドの許可も答える新しい版の貸す側になる。"""
        for row in self.borrowers.values():
            row.update(state="approved", addons=list(addons), **{key: value for key, value in (("teams", teams), ("work", work)) if value is not None})

    # ---- 答える ----
    def handle(self, request: BaseHTTPRequestHandler) -> None:
        size = int(request.headers.get("content-length") or 0)
        content = request.rfile.read(size) if size else b""
        parts = urlsplit(request.path)
        path = parts.path.removeprefix("/v1/lend") if parts.path.startswith("/v1/lend") else parts.path
        if self.down:
            return self._hang_up(request)
        self.seen.append({"method": request.command, "path": path, "query": parse_qs(parts.query), "body": content,
                          "headers": {key.lower(): value for key, value in request.headers.items()}})
        if self.bare and parts.path.startswith("/v1/lend"):
            return self._json(request, 404, {"detail": {"code": "lend_unsupported", "message": "この機械は LLM だけを貸します"}})
        when = next((item for item in self.cut if item[1] == request.command and re.fullmatch(item[2], path)), None)
        if when is not None:
            self.cut.remove(when)
            if when[0] == "before":
                return self._hang_up(request)
        if self.busy == "unnoticed" and path != "/v1/models":       # 代理が、後ろの AONEXIS が止まったとまだ決めていない間の断り方
            return self._json(request, 503, {"error": {"message": "使えません", "type": "node_busy", "code": None}, "status": {"busy": False, "reason": None}})
        if self.busy and path != "/v1/models" and not path.endswith("/cancel"):       # 代理は、ゲーム中でも取り消しだけは通す
            return self._json(request, 503, {"error": {"code": "node_busy", "reason": self.busy}, "busy": True, "reason": self.busy})
        with self.lock:
            answer = self._route(request.command, path, parse_qs(parts.query), content, request)
        if when is not None:
            return self._hang_up(request)
        if len(answer) == 2:
            return self._json(request, *answer)
        self._bytes(request, path, *answer)

    @staticmethod
    def _hang_up(request) -> None:
        request.close_connection = True
        request.connection.shutdown(socket.SHUT_RDWR)

    @staticmethod
    def _json(request, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode()
        request.send_response(code)
        request.send_header("content-type", "application/json")
        request.send_header("content-length", str(len(data)))
        request.end_headers()
        request.wfile.write(data)

    def _bytes(self, request, path: str, name: str, digest: str, data: bytes) -> None:
        start = int(re.match(r"bytes=(\d+)-", request.headers.get("range", "bytes=0-")).group(1))
        for _ in filter(None, self.packed.split(",")):
            data = gzip.compress(data)
        request.send_response(206 if start else 200)
        for key, value in {"content-length": len(data) - start, "content-type": "image/png", "etag": f'"{digest}"', "x-content-sha256": digest,
                           "x-file-name": quote(name), **({"content-range": f"bytes {start}-{len(data) - 1}/{len(data)}"} if start else {}),
                           **({"content-encoding": self.packed} if self.packed else {})}.items():
            request.send_header(key, str(value))
        request.end_headers()
        stop = next((self.short.pop(key) for key in list(self.short) if path.endswith(key)), None)
        request.wfile.write(data[start:stop])
        request.wfile.flush()
        if stop is not None:
            self._hang_up(request)

    @staticmethod
    def _no(code: int, reason: str, **more) -> tuple[int, dict]:
        return code, {"detail": {"code": reason, "message": f"断り: {reason}", **more}}

    def _route(self, method: str, path: str, query: dict, content: bytes, request) -> tuple:
        if path == "/v1/models":
            return 200, {"object": "list", "data": [{"id": "m"}]}
        if path == "/health":
            return 200, {"status": "ok", "busy": bool(self.busy), "reason": self.busy}
        if not path.startswith(("/borrowers", "/addons", "/uploads", "/runs", "/assets", "/teams", "/work")):
            return 404, {"detail": "Not Found"}
        if request.headers.get("authorization") != f"Bearer {GATEWAY_KEY}":
            return 401, {"detail": "鍵が違います"}
        if (method, path) == ("POST", "/borrowers"):
            row = {"id": f"b{len(self.borrowers) + 1}", "secret": uuid.uuid4().hex * 2, "code": f"{100001 + len(self.borrowers)}",
                   "state": "pending", "addons": []}
            self.borrowers[row["secret"]] = row
            return 201, {"borrower_id": row["id"], "secret": row["secret"], "code": row["code"], "state": "pending", "expires_in": 600}
        me = self.borrowers.get(request.headers.get("x-control-deck-lend", ""))
        if me is None:
            return self._no(403, "lend_not_approved")
        if path == "/borrowers/me":
            return 200, {"state": me["state"], "code": me["code"], "addons": me["addons"], "lender": {"name": "推論 PC", "version": "0.467.0"},
                         **{key: me[key] for key in ("teams", "work") if key in me}}
        if me["state"] != "approved":
            return self._no(403, "lend_pending")
        if path == "/teams/choices":
            return (200, {"allowed": True, "ready": True, "choices": []}) if me.get("teams") else self._no(403, "lend_not_allowed")
        if path == "/work/machine":
            return 200, {"os": "linux", "arch": "x86_64", "cores": 8, "load": 0.1, "memory_free_gb": 20, "memory_total_gb": 32,
                         "slots": {"total": 8, "busy": 0}, "tools": {}, "ready": True}
        if path == "/addons":
            return 200, {"revision": 1, "addons": [
                {"id": key, "name": value["name"], "version": value["version"], "state": "healthy", "manifest": value, "health": self.health,
                 "schema_paths": ["/schemas/agent-tool", "/schemas/workflow-input", "/schemas/workflow-output"]}
                for key, value in self.manifests.items() if key in me["addons"]]}
        if re.fullmatch(r"/addons/[^/]+/schema", path):
            if query["path"] == [getattr(self, "bad_schema", "")]:
                return self._no(502, "invalid_schema")
            title = self.manifests[path.split("/")[2]]["version"]
            return 200, {**TOOL_SCHEMA, "title": title} if query["path"] == ["/schemas/agent-tool"] else {"type": "object"}
        if (method, path) == ("POST", "/uploads"):
            want = json.loads(content)
            held = next((key for key, row in self.uploads.items() if row["sha256"] == want["sha256"]), None)
            key = held or f"u{len(self.uploads) + 1}"
            row = self.uploads.setdefault(key, {**want, "data": b""})
            return 201, {"upload_id": key, "received": len(row["data"])}
        if path.startswith("/uploads/"):
            row, offset = self.uploads[path.split("/")[2]], int(query["offset"][0])
            if offset != len(row["data"]):
                return self._no(409, "upload_offset", received=len(row["data"]))
            row["data"] += content
            if len(row["data"]) == row["size"] and _sha(row["data"]) != row["sha256"]:
                row["data"] = b""
                return self._no(422, "upload_checksum")
            return 200, {"received": len(row["data"])}
        if path.startswith("/assets/"):
            data = self.assets.get(path.rsplit("/", 1)[1])
            return (self.asset_name, _sha(data), data) if data is not None else self._no(404, "asset_not_found")
        return self._run(method, path, query, content)

    def _run(self, method: str, path: str, query: dict, content: bytes) -> tuple:
        if path == "/runs":
            body = json.loads(content)
            run = next((row for row in self.runs.values() if row["key"] == body["key"]), None)
            if run is None:
                if body["addon"] not in self.manifests:
                    return self._no(403, "addon_not_lent")
                run_id = f"r{len(self.runs) + 1}"
                run = self.runs[run_id] = {"key": body["key"], "body": body, "contents": {}, "steps": deepcopy(self.steps), "view": {
                    "run_id": run_id, "job_id": f"lend{len(self.runs) + 1}", "revision": 1, "state": "queued", "phase": None,
                    "wait_reason": None, "progress": {}, "output": None, "error": None, "files": [], "assets": []}}
            return 202, run["view"]
        _empty, _runs, run_id, *rest = path.split("/")
        run = self.runs[run_id]
        view = run["view"]
        if rest == ["cancel"]:
            view.update(state="canceled", revision=view["revision"] + 1)
        elif rest == ["received"]:
            run["received"] = json.loads(content)
        elif rest[:1] == ["files"]:
            name, data, digest = run["contents"][rest[1]]
            return name, digest, data
        elif view["state"] in ("queued", "running"):
            if self.hold:
                time.sleep(0.02)
                view["state"] = "running"
            elif run["steps"]:
                view.update({"state": "running", **run["steps"].pop(0)})
            else:
                self._finish(run)
            view["revision"] += 1
        return 200, view

    def _finish(self, run: dict) -> None:
        view = run["view"]
        for index, (name, data) in enumerate(self.files if run["body"]["exports"] else []):
            item = {"id": f"f{index + 1}", "export": run["body"]["exports"][0], "asset_id": f"asset:{uuid.uuid4()}", "name": name,
                    "size": len(data), "sha256": _sha(data), "content_type": "image/png"}
            run["contents"][item["id"]] = (name, data, item["sha256"])
            view["files"].append(item)
        view["assets"] = [{"id": key, "content_type": None} for key in self.assets]
        view.update(state="failed" if self.error else "succeeded", error=self.error,
                    output=None if self.error else {**self.output, "files": [item["asset_id"] for item in view["files"]], "assets": list(self.assets)})


class World:
    """借りる側の一式。約束の相手は 1 台（推論 PC）。"""

    def __init__(self, client, lender: Lender, folder: Path, user_id: int) -> None:
        self.client, self.lender, self.folder, self.user_id = client, lender, folder, user_id

    def call(self, function, *args, **kwargs):
        async def run():
            result = function(*args, **kwargs)
            return await result if asyncio.iscoroutine(result) else result
        return self.client.portal.call(run)

    def register(self, *, power: dict | None = None, trust: str = "home_lan") -> dict:
        from app.models_mgmt import nodes

        node = nodes.create(name="推論 PC", base_url=self.lender.url, api_key=GATEWAY_KEY, trust=trust, trust_ack=trust == "home_lan",
                            power=power, node_id="pc")
        self.call(nodes.probe, node)
        return node

    def request(self) -> dict:
        response = self.client.post("/api/v1/addon-borrow/machines/pc/request", headers=CSRF_HEADERS)
        assert response.status_code == 200, response.text
        return response.json()

    def borrow(self, *, power: dict | None = None, trust: str = "home_lan") -> None:
        self.register(power=power, trust=trust)
        self.request()
        self.lender.approve("media-forge")
        assert self.client.get("/api/v1/addon-borrow/machines/pc").json()["permission"] == "approved"
        self.place("pc")

    def place(self, machine: str) -> dict:
        response = self.client.put("/api/v1/addon-borrow/addons/media-forge", json={"machine": machine}, headers=CSRF_HEADERS)
        assert response.status_code == 200, response.text
        return response.json()

    def sleep(self) -> None:
        from app.models_mgmt import nodes

        self.lender.down = True
        self.call(nodes.probe, nodes.get("pc"))

    def grant(self, kind: str, path: Path, *, owner: int | None = None) -> str:
        from app.addon_runtime import grants

        return grants.create("media-forge", owner or self.user_id, str(path), kind)["grant_id"]

    def tool(self, **arguments) -> dict:
        """会話・エージェントの道具と同じ入口で動かし、終わった Job と答え（か失敗）を返す。"""
        from app.addons import execution

        async def run():
            seen: list[str] = []
            try:
                job = await execution.create_agent_tool_job("media-forge", "fake.generate", arguments, owner_user_id=self.user_id, permissions=None)
            except execution.AddonExecutionError as exc:          # 様子が「使えない」ので、Job を作る前に断られた
                return {"job": None, "seen": seen, "output": None, "error": exc}
            keep = job.set_progress

            def note(status, *rest, **more):
                if seen[-1:] != [status]:
                    seen.append(status)
                keep(status, *rest, **more)

            job.set_progress = note
            try:
                return {"job": job, "seen": seen, "output": (await execution.wait_agent_tool_job(job))["output"], "error": None}
            except execution.AddonExecutionError as exc:
                return {"job": job, "seen": seen, "output": None, "error": exc}
        return self.client.portal.call(run)

    def health(self) -> dict:
        from app.addons import health

        return self.call(health.recheck, "media-forge")["health"]

    def logs(self, job) -> str:
        return "\n".join(str(event.get("message")) for event in job.events)


@pytest.fixture()
def world(admin_client, mocks, monkeypatch, tmp_path):  # noqa: F811
    from app.addon_runtime import grants
    from app.addons import execution, health, inbox, registry, remote, remote_run
    from app.config import get_config
    from app.models_mgmt import node_wake, nodes

    async def quiet(*_args, **_kwargs):
        return None

    for module in (registry, remote, inbox, grants):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")
    (tmp_path / "data").mkdir()
    for module in (execution, health, remote, remote_run):
        module.reset_for_tests()
    registry.reset_runtime_state_for_tests()
    node_wake.reset()
    monkeypatch.setattr(health, "poll_once", quiet)             # 裏の確認は止め、試験が recheck で 1 回ずつ確かめる
    monkeypatch.setattr(nodes, "probe_all", quiet)
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.02)
    monkeypatch.setattr(node_wake, "_send_udp", lambda *_args: pytest.fail("起こすつもりの無い所で、合図を送った"))
    monkeypatch.setattr(remote, "RETRY_S", 0.02)
    monkeypatch.setattr(inbox, "WAIT_MAX_S", 0.02)
    monkeypatch.setattr(remote, "CATALOG_TTL_S", 0.0)
    monkeypatch.setattr(remote_run, "TICK_S", 0.02)
    monkeypatch.setattr(remote_run, "POLL_WAIT_S", 0)
    folder = Path(get_config().files.allowed_roots[0]) / f"borrow-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    lender = Lender()
    yield World(admin_client, lender, folder, admin_client.get("/api/v1/auth/me").json()["id"])
    lender.down = True
    lender.close()
    node_wake.reset()


def _wakes(world, monkeypatch, *, works: bool = True) -> list:
    from app.models_mgmt import node_wake

    sent: list = []

    def send(*args):
        sent.append(args)
        if works:
            world.lender.down = False

    monkeypatch.setattr(node_wake, "_send_udp", send)
    return sent


# ---- 許可と登録 ----

def test_request_approve_and_choose(world, tmp_path):
    """目的: 借りたいと頼み、同じ番号を見くらべて許可されたら、選んだ Add-on だけがこの機械の一覧に載ること。
    評価: 頼むと 6 桁の番号が出て、許可までは何も並ばない。許可の後に選ぶと、機械の印つきで有効になる。秘密の値は平文で残らず 0600。
    対象: remote.request_permission・check_permission・use。根拠: 約束の「許可」。"""
    from app.addons import registry

    world.register()
    asked = world.request()
    assert asked["permission"] == "pending" and re.fullmatch(r"\d{6}", asked["code"])
    assert world.request()["code"] == asked["code"] and len(world.lender.borrowers) == 1      # 押し直しても、番号は変わらない
    waiting = world.client.get("/api/v1/addon-borrow/machines/pc").json()
    assert waiting["permission"] == "pending" and waiting["offered"] == []
    secret = next(iter(world.lender.borrowers))
    stored = tmp_path / "data" / "addon-borrow.json"
    assert secret not in stored.read_text() and stored.stat().st_mode & 0o777 == 0o600

    world.lender.approve("media-forge")
    allowed = world.client.get("/api/v1/addon-borrow/machines/pc").json()
    assert allowed["permission"] == "approved" and [item["id"] for item in allowed["offered"]] == ["media-forge"]
    assert registry.installed_ids() == set() and registry.list_addons() == []                  # 選ぶまで登録しない
    placed = world.place("pc")
    assert (placed["machine"], placed["enabled"], placed["state"]) == ("pc", True, "healthy")
    assert placed["runtime"]["base_url"] == ""                    # 貸す側の loopback の住所は持ち込まない
    assert world.lender.seen[-1]["headers"]["x-control-deck-lend"] == secret
    assert world.lender.seen[-1]["headers"]["authorization"] == f"Bearer {GATEWAY_KEY}"
    listed = world.client.get("/api/v1/addon-borrow").json()
    assert listed["borrowed"] == [{"id": "media-forge", "machine": "pc", "installed_here": False}]
    assert secret not in json.dumps(listed) + json.dumps(allowed)
    world.client.put("/api/v1/addon-borrow/addons/media-forge", json={"machine": ""}, headers=CSRF_HEADERS)
    assert registry.list_addons() == []


def test_local_copy_survives_borrowing_and_updates(world):
    """目的: 同じ Add-on がこの機械にも入っているとき、動かす機械を行き来でき、更新の登録でも選んだ機械が変わらないこと。
    評価: 借りている間の install・無効化・削除（この機械の分）は machine に触れず、戻すと、この機械の設定と新しい版で動く。
    対象: registry.install・borrow・return_home・set_enabled(local)・uninstall(local)。根拠: タスク「registry.install の更新で消えないこと」。"""
    from app.addons import registry
    from app.addons.schema import parse_manifest

    registry.install(parse_manifest(lent_manifest(version="0.1.0")))
    registry.set_enabled("media-forge", True, ["theme.read"])
    world.borrow()
    assert registry.status("media-forge")["version"] == "1.0.0"
    registry.install(parse_manifest(lent_manifest(version="0.2.0")))                            # この機械の方だけの更新
    current = registry.status("media-forge")
    assert (current["machine"], current["version"], current["enabled"]) == ("pc", "1.0.0", True)
    own = registry.status("media-forge", local=True)
    assert (own["machine"], own["version"], own["granted_capabilities"]) == ("", "0.2.0", ["theme.read"])
    assert registry.manifests(local=True)[0][0].runtime.base_url == "http://127.0.0.1:9130"
    registry.set_enabled("media-forge", False)                                                  # 借りている方の無効化
    assert registry.status("media-forge")["machine"] == "pc" and registry.status("media-forge", local=True)["enabled"]

    back = world.place("")
    assert (back["machine"], back["version"], back["enabled"], back["granted_capabilities"]) == ("", "0.2.0", True, ["theme.read"])
    world.place("pc")
    registry.set_enabled("media-forge", False, local=True)
    registry.uninstall("media-forge", local=True)                                               # この機械の分だけ外す
    assert registry.installed_ids() == set() and registry.status("media-forge")["machine"] == "pc"


def test_pending_and_revoked_permission_say_why(world):
    """目的: 許可が無い・取り消されたとき、理由を出して止まり、もう一度許可されれば登録し直さずに続けられること。
    評価: 取り消されると実行も様子も「許可」の理由で失敗し、秘密の値を捨てる。頼み直して許可されると、同じ登録のまま動く。
    対象: remote._refused・_revoked・health。根拠: タスク「許可が取り消されたときの扱い」。"""
    from app.addons import registry, remote
    from app.models_mgmt import nodes

    world.borrow()
    world.lender.borrowers.clear()
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lend_not_approved" and "許可" in str(failed) and world.lender.runs == {}
    assert remote.permission(nodes.get("pc"))["state"] == "revoked" and remote.permission(nodes.get("pc"))["secret"] == ""
    health = world.health()
    assert (health["status"], health["reason_code"]) == ("unavailable", "permission_denied") and "許可" in health["message"]
    assert registry.status("media-forge")["machine"] == "pc"                                    # 黙ってこの機械へ戻さない

    assert world.request()["permission"] == "pending"
    assert "許可を待っています" in world.health()["message"]
    world.lender.approve("media-forge")
    assert world.health()["status"] in ("healthy", "unavailable")                               # 2 回続いて正常と見なす
    world.health()
    assert world.tool(prompt="a")["output"]["ok"] is True


def test_an_approval_takes_effect_without_the_sheet(world, monkeypatch, tmp_path):
    """目的: 頼んだ面を閉じていても、相手が許可すればチームの入口と「仕事の配り方」に出ること。待っていない間・寝ている機械へは聞かないこと。
    評価: 待っている間だけ waiting が立ち、続けて読んでも聞くのは 1 回。許可の後は両方に出て、許可を増やした時も 30 秒の覚えを待たない。
      取り消しは理由に出て、頼み直して許可されると、すぐ使えるに戻る。
    対象: remote.refresh_waiting・note・lacking、team_machines.overview、placement/machines._node、api:GET /api/v1/commander/team-machines。
    根拠: 2026-12-28 の使い勝手の評価（面を閉じてから許可すると、入口が 30 秒待っても出ない。許可し直しても 22 秒「取り消された」のまま）。"""
    from app.addons import remote
    from app.commander import team_machines
    from app.models_mgmt import node_wake, nodes
    from app.placement import machines, store

    for module in (machines, store, team_machines):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(machines, "own", lambda **_more: {"os": "mac", "cores": 8, "ready": True, "reason": ""})
    machines.reset_for_tests()

    def teams() -> tuple[bool, list[str]]:
        body = world.client.get("/api/v1/commander/team-machines").json()
        return body["waiting"], [row["id"] for row in body["machines"]]

    def placed() -> dict:
        return world.call(machines.listing)[1]

    def asks() -> int:
        return len(world.lender.calls("GET", "/borrowers/me"))

    world.register(power=WAKE)
    assert teams() == (False, []) and asks() == 0
    assert (placed()["permission"], placed()["reason"]) == ("none", "まだ許可をもらっていません")
    assert asks() == 1                                                # 許可を頼める機械かの確かめ（placement/machines._lends）。読むたびには聞かない
    world.request()
    assert teams() == (True, []) and placed()["reason"] == "許可を待っています" and asks() == 2
    monkeypatch.setattr(remote, "WAITING_S", 0.0)
    world.lender.approve(teams=True, work=False)
    assert teams() == (False, ["pc"])
    row = placed()
    assert (row["permission"], row["reason"], row["allows"]) == ("approved", "", {"work": False, "teams": True, "addons": []})

    world.lender.approve("media-forge", teams=False, work=True)       # 貸す側で、任せる事を変えた。面を開いて聞けば、配り方の覚えもすぐ替わる
    assert world.client.get("/api/v1/addon-borrow/machines/pc").json()["allows"] == {"teams": False, "work": True}
    assert placed()["allows"] == {"work": True, "teams": False, "addons": ["media-forge"]}

    before = len(world.lender.calls("GET", "/teams/choices"))           # チームだけやめられた間、読むたびに相手へ聞かない
    assert teams() == teams() == (False, []) and len(world.lender.calls("GET", "/teams/choices")) <= before + 1

    world.lender.borrowers.clear()
    view = world.client.get("/api/v1/addon-borrow/machines/pc")
    assert view.status_code == 409 and placed()["reason"] == "許可が取り消されています" and teams() == (False, [])
    world.request()
    world.lender.approve(teams=True, work=True)
    assert teams() == (False, ["pc"]) and (placed()["reason"], placed()["allows"]["work"]) == ("", True)

    world.lender.borrowers.clear()                                    # 頼んだ後に断られた・番号が切れた
    world.client.get("/api/v1/addon-borrow/machines/pc")
    world.request()
    world.lender.borrowers.clear()
    assert teams() == (False, []) and "断られたか、番号の期限が切れました" in placed()["reason"]
    world.request()
    while nodes.view(nodes.get("pc"))["status"] != "asleep":          # 続けて応答が無いと、寝ていると見なす
        world.sleep()
    before = len(world.lender.seen)
    assert teams() == (False, []) and placed()["reason"] == "許可を待っています" and len(world.lender.seen) == before      # 寝ている機械へは聞かない
    assert not node_wake.is_waking("pc")
    remote.update(lambda raw: raw["machines"]["pc"].update(expires_at=time.time() - 1))
    assert (placed()["permission"], placed()["reason"]) == ("lapsed", "番号の期限が切れました")


def test_a_machine_that_only_lends_its_llm_is_not_asked(world, monkeypatch, tmp_path):
    """目的: AONEXIS が無く LLM だけを貸す機械（貸し借りの口が無い）に、必ず断られる「許可を頼む」を出さないこと。
    評価: 「使える機械」の行の permission が llm_only になり、理由が「LLM だけ使えます」。確かめる頼みは何も変えない GET だけで、許可の記録を作らない。
      寝ている間も覚えで同じに出る。AONEXIS が入った（口が出来た）後は、頼める行へ戻る。ふつうの機械（まだ頼んでいない）は none のまま。
    対象: placement/machines._lends・_node・llm_only、remote.machine_view、api:GET /api/v1/addon-borrow。根拠: 2027-01-01 の評価（押しても必ず断られるボタンが出ていた）。"""
    from app.addons import remote
    from app.models_mgmt import nodes
    from app.placement import machines, store

    for module in (machines, store):
        monkeypatch.setattr(module, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(machines, "own", lambda **_more: {"os": "mac", "cores": 8, "ready": True, "reason": ""})
    machines.reset_for_tests()
    monkeypatch.setattr(machines, "LENDS_S", 0.0)
    placed = lambda: world.call(machines.listing, fresh=True)[1]          # noqa: E731
    sheet = lambda: world.client.get("/api/v1/addon-borrow").json()["machines"][0]          # noqa: E731

    world.register()
    assert (placed()["permission"], placed()["reason"], sheet()["llm_only"]) == ("none", "まだ許可をもらっていません", False)
    world.lender.bare = True
    row = placed()
    assert (row["permission"], row["reason"], row["awake"]) == ("llm_only", "LLM だけ使えます（この機械には AONEXIS がありません）", True)
    assert sheet()["llm_only"] is True and sheet()["permission"] == "none"
    assert not world.lender.calls("POST", ".*") and remote.permission(nodes.get("pc")) == {}             # 確かめるだけで、頼んでいない
    world.sleep()
    assert placed()["permission"] == "llm_only"                                                           # 寝ている間は、最後に確かめた覚えで出す
    world.lender.down = False
    world.call(nodes.probe, nodes.get("pc"))
    world.lender.bare = False
    assert (placed()["permission"], sheet()["llm_only"]) == ("none", False)
    monkeypatch.setattr(machines, "LENDS_S", 600.0)
    asked = len(world.lender.calls("GET", "/borrowers/me"))
    assert placed()["permission"] == placed()["permission"] == "none" and len(world.lender.calls("GET", "/borrowers/me")) == asked      # 読むたびには聞かない
    assert world.request()["permission"] == "pending" and placed()["permission"] == "pending"


def test_removed_machine_is_never_replaced_silently(world):
    """目的: 機械の登録を消したら秘密の値を捨て、借りている Add-on は理由つきで使えなくなること。
    評価: 実行は lender_missing、様子は使えない。同じ id で登録し直した機械へ、前の秘密の値を送らない。
    対象: nodes.delete → remote.purge・remote.lender。根拠: タスク「機械の登録を消したときの扱い」。"""
    from app.addons import registry, remote
    from app.models_mgmt import nodes

    world.borrow()
    nodes.delete("pc")
    assert remote.load()["machines"] == {}
    assert world.tool(prompt="a")["error"].code == "lender_missing"
    assert "登録が消えています" in world.health()["message"]
    unavailable = world.tool(prompt="a")["error"]                  # 様子が「使えない」になった後も、理由の文は同じ
    assert unavailable.code == "contribution_unavailable" and "登録が消えています" in str(unavailable)
    world.register()
    before = len(world.lender.seen)
    assert "頼んでください" in world.health()["message"]
    assert not [item for item in world.lender.seen[before:] if "x-control-deck-lend" in item["headers"]]
    assert registry.status("media-forge")["machine"] == "pc"


# ---- 実行 ----

def test_run_shows_the_lenders_steps(world):
    """目的: 借りている Add-on の答えが今までの形で返り、Job に貸す側の段と進み具合が出続けること。
    評価: 段（順番待ち・作っています 1/2・受け取り）が Job に出て、頼んだ中身が約束の形。貸す側で失敗したら、その理由の符号で失敗する。
    対象: execution.invoke・remote_run.invoke。根拠: 約束の「始める」「様子」。"""
    world.borrow()
    world.lender.steps = [{"phase": "waiting_resource"}, {"phase": "generating", "progress": {"status": "generating", "completed": 1, "total": 2}}]
    done = world.tool(prompt="山")
    assert done["error"] is None and done["output"] == {"ok": True, "files": [], "assets": []}
    assert "推論 PC: GPU の順番を待っています" in done["seen"] and "推論 PC: 作っています" in done["seen"]
    sent = world.lender.body("POST", "/runs")
    assert (sent["addon"], sent["kind"], sent["contribution"]) == ("media-forge", "agent_tools", "fake.generate")
    assert sent["payload"]["input"] == {"prompt": "山"} and sent["key"].startswith(f"{done['job'].id}:") and sent["local_only"] is False

    world.lender.error = {"code": "input_too_large", "message": "入力が大きすぎます"}
    failed = world.tool(prompt="山")
    assert failed["error"].code == "input_too_large" and failed["error"].upstream_job_id == "lend2"
    assert "入力が大きすぎます" in world.logs(failed["job"])
    from app.addons import registry
    assert [item["result"] for item in registry.activity("media-forge")][:2] == ["upstream_error", "success"]


def test_workflow_and_delegation_use_the_same_road(world):
    """目的: Workflow・委任・コマンドも、呼ぶ側を変えずに同じ道で借り物を使えること。約束に無い種類と、この機械の物を指す文脈は断ること。
    評価: それぞれの入口から頼み、種類が正しく届く。quick_actions と project の文脈は、貸す側へ頼む前に理由つきで断る。
    対象: execution.execute_workflow_node・invoke_command・invoke_delegated・invoke_context_action。根拠: タスク「分岐を作らない」。"""
    from app.addons import execution, remote, remote_run
    from app.security.permissions import ALL_PERMISSIONS

    world.borrow()
    both = {"owner_user_id": world.user_id, "permissions": set(ALL_PERMISSIONS)}
    assert world.call(execution.invoke, "workflow_executors", "media-forge", "fake.generate", {"input": {}}, subject="workflow:7",
                      actor_user_id=world.user_id)["ok"]
    assert world.call(execution.invoke_command, "media-forge", "generate", kind="commands", input_value={}, **both)["result"]["ok"]
    assert world.call(execution.invoke_delegated, "caller-addon", "media-forge", "agent_tools", "fake.generate", {"prompt": "a"},
                      job_id="none", local_only=True, **both)["ok"]
    assert [json.loads(item["body"])["kind"] for item in world.lender.calls("POST", "/runs")] == ["workflow_executors", "commands", "agent_tools"]
    assert world.lender.body("POST", "/runs")["local_only"] is True
    keys = [row["key"] for row in world.lender.runs.values()]
    assert len(set(keys)) == 3
    with pytest.raises(execution.AddonExecutionError) as quick:
        world.call(execution.invoke_command, "media-forge", "quick-generate", kind="quick_actions", input_value={}, **both)
    assert quick.value.status_code == 404
    with pytest.raises(remote.RemoteError) as project:
        world.call(remote_run.invoke, "pc", "context_actions", "media-forge", "fake.inspect", {"context": {"type": "project"}}, [],
                   subject="context:1", actor_user_id=world.user_id, grant_ids=(), local_only=False)
    assert project.value.code == "invalid_context" and len(world.lender.runs) == 3


def test_sleeping_machine_is_woken_and_used(world, monkeypatch):
    """目的: 寝ている機械は、使ったときだけ起こして、起きたら続けること。
    評価: 様子の確認では合図を送らず「使うと起こします」と出る。使うと合図を 1 本送り、段に「起こしています」が出て成功する。
    対象: remote.ready・health、node_wake.wake。根拠: 約束の「健康」「実行」。"""
    world.borrow(power=WAKE)
    world.sleep()
    health = world.health()                                        # ここで合図を送ると、fixture の pytest.fail に当たる
    assert health["status"] == "healthy" and "使うと起こします" in health["message"]
    sent = _wakes(world, monkeypatch)
    done = world.tool(prompt="a")
    assert done["output"]["ok"] is True and len(sent) == 1 and "起こしています" in done["seen"]


@pytest.mark.parametrize("gone", [True, False])
def test_a_machine_that_fell_asleep_just_now_is_woken(world, monkeypatch, gone):
    """目的: 眠った直後（健康確認がまだ「起きている」と覚えている間）に頼んでも、起こして続けること。機械が動いていて返事だけが悪いなら、起こす合図を送らないこと。
    評価: 健康の覚えを起きているままにして頼み、合図の数を見る。対象: remote.rouse。根拠: 眠った 8 秒後に頼むと、起こさずに約 3 分待って失敗した（2027-01-02 の通しの試し）。"""
    from app.addons import remote
    from app.models_mgmt import nodes

    world.borrow(power=WAKE)
    world.sleep()
    state = nodes.state("pc")
    state.healthy, state.fails = True, 0
    sent = _wakes(world, monkeypatch)
    said = []
    monkeypatch.setattr(nodes, "machine_alive", AsyncMock(return_value=not gone))        # 偽の機械は、寝ていても TCP だけは受ける
    world.call(remote.rouse, nodes.get("pc"), "応答がありません", said.append)
    assert (len(sent), said) == ((1, ["起こしています"]) if gone else (0, []))


def test_machine_that_cannot_wake_gives_the_reason(world, monkeypatch):
    """目的: 起こす設定が無い・起こしても起きないとき、待ち続けずに理由を出すこと。続けて頼まれても、毎回待たせないこと。
    評価: 設定が無ければ合図を送らず lender_unreachable。起きなければ lender_wake_failed で、直後の 2 回目は合図を送らない。
    対象: remote.ready。根拠: タスク「起こす設定が無い・起きないときは理由を出して失敗」。"""
    from app.models_mgmt import node_wake, nodes

    world.borrow()
    world.sleep()
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lender_unreachable" and "起こす設定はありません" in str(failed)
    assert world.health()["status"] == "unavailable"

    nodes.update("pc", {"power": WAKE})
    monkeypatch.setattr(node_wake, "RESEND_INTERVAL_S", 600.0)
    keep = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda *args: {**keep(*args), "wake_timeout_s": 0.2})
    sent = _wakes(world, monkeypatch, works=False)
    world.health()                                                 # 起こせる設定になったので、道具がまた並ぶ
    world.health()
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lender_wake_failed" and "起こせませんでした" in str(failed) and len(sent) == 1
    assert world.tool(prompt="a")["error"].code == "lender_wake_failed" and len(sent) == 1
    assert "起こせませんでした" in world.health()["message"]


def test_busy_machine_answers_at_once(world):
    """目的: ゲーム中などの使用中の機械では、待たずに理由を返すこと。
    評価: 様子は「使用中（ゲーム中）」で道具は残り、頼むと lender_busy。貸す側では何も始まらない。
    対象: remote._refused（nodes.is_busy_error）・health。根拠: タスク「使用中（busy）なら待たずに理由を返す」。"""
    from app.models_mgmt import nodes

    world.borrow()
    world.lender.busy = "gaming"
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lender_busy" and "ゲーム中" in str(failed) and world.lender.runs == {}
    world.call(nodes.probe, nodes.get("pc"))
    health = world.health()
    assert health["status"] == "degraded" and "ゲーム中" in health["message"]


def _game_starts_after_the_run_began(world, monkeypatch) -> None:
    """貸した仕事が始まった直後に、貸す側（pc）でゲームが始まる。"""
    world.lender.hold = True
    route = world.lender._route
    began = []

    def then_a_game(method, path, *rest):
        answer = route(method, path, *rest)
        if (method, path) == ("POST", "/runs") and not began:
            began.append(1)
            world.lender.busy = "gaming"
        return answer

    monkeypatch.setattr(world.lender, "_route", then_a_game)


def test_a_game_on_the_lender_stops_the_lent_run_and_it_is_done_again_after_the_game(world, monkeypatch):
    """目的: 貸した仕事の途中で貸す側のゲームが始まったら、待ち直さずに取り消して GPU を空け、ゲームが終わったら最初からやり直すこと。
      同じ Add-on を貸してくれる機械がほかに無いときの動き。同じ回を 2 度は動かさない（印は回ごとに新しい）。
    評価: ゲーム中になると、待ち直しの上限（ここでは 60 秒）を待たずに貸す側の仕事が取り消され、Job は「ゲームが終わるのを待っています」になる。
      ゲームが終わると、別の印でもう 1 回だけ動いて、答えが返る。
    対象: remote.Link.patiently（PLAYING）・remote_run.invoke（_yielded・_until_free）。
    根拠: 代理 0.8.0 は、ゲーム中は新しい要求を断り、取り消しだけを通す。2026-12-28 利用者「ゲーム開始されたらすぐに明け渡して、できてない仕事に関しては他の PC が受け継ぐ」。"""
    from app.addons import remote, remote_run

    monkeypatch.setattr(remote, "RECONNECT_S", 60)
    monkeypatch.setattr(remote_run, "YIELD_POLL_S", 0.05)
    world.borrow()
    _game_starts_after_the_run_began(world, monkeypatch)

    def the_game_ends():
        _until(lambda: len(world.lender.calls("POST", r"/runs/[^/]+/cancel")) == 1)
        time.sleep(0.3)
        world.lender.hold, world.lender.busy = False, ""

    threading.Thread(target=the_game_ends, daemon=True).start()
    began = time.monotonic()
    done = world.tool(prompt="a")
    assert done["error"] is None and done["output"]["ok"] is True and time.monotonic() - began < 20
    first, second = world.lender.runs.values()
    assert first["view"]["state"] == "canceled" and second["view"]["state"] == "succeeded" and first["key"] != second["key"]
    assert "ゲームが終わるのを待っています" in done["seen"] and "終わるのを待って、最初からやり直します" in world.logs(done["job"])


@pytest.mark.parametrize("changed", ["", "content", "addon"])
def test_the_file_is_still_there_for_the_second_try_after_a_long_game(world, monkeypatch, changed):
    """目的: 貸す側のゲームが長引いて、待っている間に資料の期限（1 時間。委任は 10 分）が切れても、終わった後のやり直しが同じ資料で通ること。
      安全は弱めない: 待っている間に中身が変わったファイル・無効にした拡張機能では、やり直さずに断る。期限の切れた資料を、新しい頼みでは使えない。
    評価: 最初の回が始まった後に資料の期限を過去にし、ゲームを終わらせる。変えなければ 2 回目が同じ中身で成功し、変えたら理由つきで断られる。
    対象: remote_run._Papers・grants.check_holder。根拠: 2026-12-31 の別の組の評価。待ちは最長 6 時間なのに、やり直しのたびに期限から確かめ直していた。"""
    from app.addon_runtime import grants
    from app.addons import registry, remote, remote_run

    monkeypatch.setattr(remote, "RECONNECT_S", 60)
    monkeypatch.setattr(remote_run, "YIELD_POLL_S", 0.05)
    world.borrow()
    file = world.folder / "voice.txt"
    file.write_text("もとの中身")
    grant = world.grant("read", file)
    _game_starts_after_the_run_began(world, monkeypatch)
    status = registry.status

    def a_long_game():
        _until(lambda: len(world.lender.calls("POST", r"/runs/[^/]+/cancel")) == 1)
        meta = grants._root("addon-grants") / f"{grant.removeprefix('grant:')}.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), "expires_at": time.time() - 1}))
        if changed == "content":
            file.write_text("すり替えた中身")
        if changed == "addon":
            monkeypatch.setattr(registry, "status", lambda *a, **k: {**status(*a, **k), "enabled": False})
        time.sleep(0.2)
        world.lender.hold, world.lender.busy = False, ""

    threading.Thread(target=a_long_game, daemon=True).start()
    done = world.tool(prompt="a", source=grant)
    if changed:
        assert done["error"].code == {"content": "grant_unavailable", "addon": "addon_disabled"}[changed] and len(world.lender.runs) == 1
        return
    assert done["error"] is None and [run["view"]["state"] for run in world.lender.runs.values()] == ["canceled", "succeeded"]
    assert {json.loads(call["body"])["sha256"] for call in world.lender.calls("POST", "/uploads")} == {_sha("もとの中身".encode())}
    assert world.tool(prompt="a", source=grant)["error"].code == "grant_unavailable"


def test_work_without_a_job_is_not_left_waiting_in_silence(world, monkeypatch):
    """目的: 様子を出せる Job の無い頼み（ワークフロー・コマンド・委任・CLI）が、貸す側のゲームで止まったとき、何も見せずに何時間も待たせないこと。
    評価: ワークフローの道で頼み、途中でゲームを始める。数秒のうちに lender_busy で終わり、文に理由（ゲーム）と次の手（終わってからもう一度）が入る。
      貸す側の仕事は取り消され、やり直しは始まらない。
    対象: remote_run.invoke（_Watch.shows）。根拠: 2026-12-28 検収「Job の無い頼みが、表示なしで最長 6 時間待つ」。"""
    from app.addons import remote, remote_run

    monkeypatch.setattr(remote, "RECONNECT_S", 60)
    monkeypatch.setattr(remote_run, "YIELD_POLL_S", 0.05)
    world.borrow()
    _game_starts_after_the_run_began(world, monkeypatch)
    began = time.monotonic()
    with pytest.raises(remote.RemoteError) as stopped:
        world.call(remote_run.invoke, "pc", "workflow_executors", "media-forge", "fake.generate", {"input": {}}, [],
                   subject="workflow:7", actor_user_id=world.user_id, grant_ids=(), local_only=False)
    failed = stopped.value
    assert time.monotonic() - began < 20 and failed.code == "lender_busy" and failed.data["retry"] == "after_game"
    assert "ゲームが始まった" in str(failed) and "終わってから、もう一度頼んでください" in str(failed)
    [run] = world.lender.runs.values()
    assert run["view"]["state"] == "canceled"


def test_a_game_hands_the_work_to_another_machine_that_lends_the_same_addon(world, monkeypatch):
    """目的: 貸す側でゲームが始まったとき、同じ Add-on を貸してくれる別の機械があれば、そこで最初からやり直すこと（待たせない）。
      引き継ぐのは 1 回だけで、登録（どの機械の Add-on を使うか）は黙って書き換えない。
    評価: 2 台目の偽の貸す側を足し、1 台目で始まった仕事が取り消され、2 台目で 1 回だけ動いて答えが返ることを見る。
    対象: remote_run.invoke（_other_lender = 仕事の配り方の候補と同じ見方）。
    根拠: 2026-12-28 利用者「ゲーム開始されたらすぐに明け渡して、できてない仕事に関しては他の PC が受け継ぐ」。"""
    from app.addons import registry, remote_run
    from app.models_mgmt import nodes

    monkeypatch.setattr(remote_run, "YIELD_POLL_S", 0.05)
    world.borrow()
    other = Lender()
    try:
        other.output = {"ok": True, "by": "other"}
        world.call(nodes.probe, nodes.create(name="もう 1 台", base_url=other.url, api_key=GATEWAY_KEY, trust="home_lan", trust_ack=True, node_id="pc2"))
        assert world.client.post("/api/v1/addon-borrow/machines/pc2/request", headers=CSRF_HEADERS).status_code == 200
        other.approve("media-forge")
        assert world.client.get("/api/v1/addon-borrow/machines/pc2").json()["permission"] == "approved"
        _game_starts_after_the_run_began(world, monkeypatch)
        began = time.monotonic()
        done = world.tool(prompt="a")
        assert done["error"] is None and done["output"]["by"] == "other" and time.monotonic() - began < 20
        [first], [second] = world.lender.runs.values(), other.runs.values()
        assert first["view"]["state"] == "canceled" and second["view"]["state"] == "succeeded" and first["key"] != second["key"]
        assert "もう 1 台 で最初からやり直します" in world.logs(done["job"]) and registry.machine_of("media-forge") == "pc"
    finally:
        other.down = True
        other.close()


@pytest.mark.parametrize("refusal", ["unnoticed", "server_down"])
def test_lender_restarting_behind_its_relay_is_not_busy(world, monkeypatch, refusal):
    """目的: 代理（ControlDeckNode）だけが答え、後ろの AONEXIS が止まっている間を「使用中」と取り違えないこと。
    評価: 動かしている途中に、代理の断り（止まったと決める前の理由なし・決めた後の server_down）が続いても、戻れば同じ貸し出しのまま成功し「つなぎ直しています」が出る。止まったままなら、
          新しい頼みはすぐ lender_unreachable で「動いていません」。様子は unavailable で、起こす合図は送らない。
    対象: remote.busy_error・Link.patiently・ready・health。根拠: 2 台の通し（2026-12-27）で、再起動の間が「使用中」と出た。"""
    from app.addons import remote
    from app.models_mgmt import nodes

    world.borrow()
    monkeypatch.setattr(remote, "RETRY_S", 0.05)
    world.lender.steps = [{"phase": "generating"}] * 3
    route = world.lender._route

    def stops_once(method, path, *rest):
        answer = route(method, path, *rest)
        if (method, path) == ("POST", "/runs"):
            world.lender.busy = refusal
            threading.Timer(0.4, lambda: setattr(world.lender, "busy", "")).start()
        return answer

    monkeypatch.setattr(world.lender, "_route", stops_once)
    done = world.tool(prompt="a")
    assert done["output"]["ok"] is True and "推論 PC とつながりません（つなぎ直しています）" in done["seen"] and len(world.lender.runs) == 1

    world.lender.busy = "server_down"
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lender_unreachable" and "動いていません" in str(failed) and len(world.lender.runs) == 1
    world.call(nodes.probe, nodes.get("pc"))
    health = world.health()
    assert health["status"] == "unavailable" and "使用中" not in health["message"]


def test_dropped_connection_resumes_and_gives_up_after_the_limit(world, monkeypatch):
    """目的: 途中で通信が切れても待ち直して続け、戻らないまま 3 分（RECONNECT_S）を超えたら失敗にすること。
    評価: 様子を聞く途中で 3 回切れても 1 回の貸し出しのまま成功。ずっと切れていれば lender_lost で、段に「つなぎ直しています」が出る。
      Job の進み具合には、機械の名前と、いま切れているかの印が入る（ホームが出す）。
    対象: remote.Link.patiently, remote_run._Watch。根拠: 約束の「途中で通信が切れても 3 分は待ち直す」。2026-12-28 の評価の指摘 6（機械の名前が無く、切れても「実行中」）。"""
    from app.addons import remote
    from app.jobs import service as jobs

    assert remote.RECONNECT_S == 180.0
    world.borrow()
    world.lender.steps = [{"phase": "generating"}]
    world.lender.cut = [("before", "GET", "/runs/r1"), ("after", "GET", "/runs/r1"), ("before", "GET", "/runs/r1")]
    shown = []
    keep = jobs.Job.set_progress
    monkeypatch.setattr(jobs.Job, "set_progress", lambda self, *row, **more: (shown.append(more), keep(self, *row, **more))[1])
    done = world.tool(prompt="a")
    assert {row["machine"] for row in shown} == {"推論 PC"} and {row["lost"] for row in shown} == {True, False}
    assert done["output"]["ok"] is True and "推論 PC とつながりません（つなぎ直しています）" in done["seen"] and len(world.lender.runs) == 1

    monkeypatch.setattr(remote, "RECONNECT_S", 0.3)
    world.lender.hold = True
    threading.Timer(0.3, lambda: setattr(world.lender, "down", True)).start()
    failed = world.tool(prompt="a")["error"]
    assert failed.code == "lender_lost" and "推論 PC" in str(failed)


def test_lost_reply_does_not_start_twice(world):
    """目的: 始めた返事だけが失われても、2 度始めないこと。
    評価: POST /runs の返事を切る。同じ key でもう一度届き、貸し出しは 1 つ。別の頼みの key は違う。
    対象: remote_run._Run.start・_Watch.key。根拠: 約束の key。"""
    world.borrow()
    world.lender.cut = [("after", "POST", "/runs")]
    assert world.tool(prompt="a")["output"]["ok"] is True
    posts = [json.loads(item["body"])["key"] for item in world.lender.calls("POST", "/runs")]
    assert len(posts) == 2 and len(set(posts)) == 1 and len(world.lender.runs) == 1
    world.tool(prompt="a")
    assert len(world.lender.runs) == 2


def test_the_key_of_a_request_is_not_used_again_after_a_restart():
    """目的: 本体を起動し直して続きから動いた Job が、前の起動と同じ印で頼まない（相手は同じ印なら前の答えを返すので、別の頼みが前の物に化ける）。
    評価: 同じ Job の印を、別のプロセス 2 つと、1 つのプロセスの中で 2 回作り、全部違う。対象: remote_run._Watch.key。根拠: 2027-01-03 の点検（通し番号が起動ごとに 1 へ戻っていた）。"""
    code = "from app.addons import remote_run as r; w = r._Watch('job:j1'); print(w.key(), w.key())"
    made = [subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], env={**os.environ, "CONTROL_DECK_ISOLATED": "1"}, capture_output=True, text=True, timeout=60).stdout.split() for _ in range(2)]
    keys = [key for one in made for key in one]
    assert len(set(keys)) == 4 and all(key.startswith("j1:") and len(key) <= 120 for key in keys)


@pytest.mark.parametrize("lost_reply", [False, True])
def test_cancel_reaches_the_lender(world, monkeypatch, lost_reply):
    """目的: こちらの Job を取り消したら、貸す側の仕事も止まること（始めた返事を受け取る前でも）。
    評価: 走っている間に Job を取り消すと、貸す側の貸し出しが canceled になる。返事が失われていれば、同じ key で id を聞いてから取り消す。
    対象: remote_run._Run.cancel、jobs.cancel。根拠: 約束の「取り消しは貸す側へも伝える」。"""
    from app.addons import execution, remote
    from app.jobs import service as jobs

    world.borrow()
    world.lender.hold = True
    if lost_reply:
        monkeypatch.setattr(remote, "RETRY_S", 5.0)                # 聞き直す前に取り消す
        world.lender.cut = [("after", "POST", "/runs")]

    async def scenario():
        job = await execution.create_agent_tool_job("media-forge", "fake.generate", {"prompt": "a"}, owner_user_id=world.user_id, permissions=None)
        while not world.lender.runs or not (lost_reply or world.lender.calls("GET", "/runs/r1")):
            await asyncio.sleep(0.02)
        assert jobs.cancel(job.id)
        await asyncio.gather(job.task, return_exceptions=True)
        for _ in range(100):
            if world.lender.runs["r1"]["view"]["state"] == "canceled":
                break
            await asyncio.sleep(0.02)
        return job.status
    assert world.client.portal.call(scenario) == "canceled"
    assert world.lender.runs["r1"]["view"]["state"] == "canceled" and len(world.lender.runs) == 1


def _stops() -> list[dict]:
    from app.addons import remote

    return remote.load().get("stops", [])


def _settled(world, check) -> None:
    """裏で伝え終わるまで待つ。"""
    async def wait():
        for _ in range(300):
            if check():
                return
            await asyncio.sleep(0.02)
        raise AssertionError(_stops())
    world.client.portal.call(wait)


@pytest.mark.parametrize("wake", ["auto", "ask"])
@pytest.mark.parametrize("lost_reply", [False, True])
def test_a_cancel_waits_for_a_sleeping_lender_without_waking_it(world, monkeypatch, tmp_path, lost_reply, wake):
    """目的: 取り消しを伝えるためだけには、眠っている機械を起こさず、聞きもしない。控えに残し、本体を起動し直しても、相手が次に起きた時に必ず伝える。
    評価: 走っている間（と、始めた返事を受け取れなかった時）に相手を眠らせてから取り消す。合図と問いが 0、控えに頼んだ中身が無い事、起きた後の健康確認 1 回で相手の仕事が canceled になり、控えが消える事を見る。
    対象: stops.stop・came、Link.patiently。根拠: 2027-01-02 の v0.492 の点検（前は、起こすか、3 分で忘れて、相手が起きた時に続きを動かした）。"""
    from app.addons import execution, remote
    from app.jobs import service as jobs
    from app.models_mgmt import node_ops, node_wake, nodes
    from app.placement import asks, store

    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "data")
    asks.reset_for_tests()
    async def alive(*_):                          # 偽の機械は、落ちていても TCP だけは受ける
        return not world.lender.down

    world.borrow(power=WAKE)
    nodes.remember("pc", "games", False)
    sent = []
    monkeypatch.setattr(node_wake, "_send_udp", lambda *args: sent.append(args))
    monkeypatch.setattr(node_ops, "rests_by_us", lambda _node: world.lender.down)
    monkeypatch.setattr(nodes, "machine_alive", alive)
    world.lender.hold = True
    if lost_reply:
        monkeypatch.setattr(remote, "RETRY_S", 5.0)
        world.lender.cut = [("after", "POST", "/runs")]

    async def cancel():
        job = await execution.create_agent_tool_job("media-forge", "fake.generate", {"prompt": "ひみつの頼み"}, owner_user_id=world.user_id, permissions=None)
        while not world.lender.runs or not (lost_reply or world.lender.calls("GET", "/runs/r1")):
            await asyncio.sleep(0.02)
        world.lender.down = True
        monkeypatch.setattr(remote, "RETRY_S", 0.02)
        monkeypatch.setattr(remote, "RECONNECT_S", 0.3)
        assert jobs.cancel(job.id)
        await asyncio.gather(job.task, return_exceptions=True)
        await asyncio.sleep(0.6)                      # 伝えるのを諦めるまで
        return job.status

    store.put_raw("prefs", {"wake": wake})
    assert world.client.portal.call(cancel) == "canceled"
    world.sleep()                                     # まだ眠っている。健康確認が来ても、起こさない
    [row] = _stops()
    assert sent == [] and asks.listing(0, manager=True) == [] and world.lender.runs["r1"]["view"]["state"] != "canceled"
    assert (row["what"], row["machine"], bool(row["run"])) == ("run", "pc", not lost_reply) and "ひみつ" not in (tmp_path / "data" / "addon-borrow.json").read_text()
    remote.reset_for_tests()
    world.lender.down = False
    world.call(nodes.probe, nodes.get("pc"))
    _settled(world, lambda: not _stops())
    assert world.lender.runs["r1"]["view"]["state"] == "canceled" and len(world.lender.runs) == 1


def test_a_run_the_lender_never_got_is_not_started_by_the_cancel(world, monkeypatch):
    """目的: 届く前にやめた仕事を、取り消しのために始めてしまわない。遅れて届くことがあるので、間を空けてもう 1 回だけ聞き、それで終わりにする。
    評価: 相手の知らない印の取り消しを伝え、相手の仕事の数と聞いた数を見る。2 つ目の印は、1 回目の後に遅れて届いた形にする。対象: stops._deliver・_tell。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node = nodes.get("pc")
    world.call(stops.stop, node, stops.RUN, [("job:1", ""), ("job:2", "")])
    assert world.lender.runs == {} and len(world.lender.calls("POST", "/runs")) == 2 and all(row["missed"] for row in _stops())
    world.call(nodes.probe, node)
    assert len(world.lender.calls("POST", "/runs")) == 2                       # すぐには聞き直さない
    world.lender.runs["late"] = {"key": "job:2", "body": {}, "contents": {}, "steps": [], "view": {"run_id": "late", "state": "running", "revision": 1}}
    remote.update(lambda raw: [row.update(next_at=0) for row in raw["stops"]])
    world.call(nodes.probe, node)
    _settled(world, lambda: not _stops())
    assert list(world.lender.runs) == ["late"] and world.lender.runs["late"]["view"]["state"] == "canceled"
    assert len(world.lender.calls("POST", "/runs")) == 4


def test_undelivered_cancels_are_bounded_and_die_with_the_machine(world, monkeypatch):
    """目的: 伝わらない控えを、際限なく溜めない。登録し直した別の機械へ、前の機械の取り消しを送らない。評価: 上限・期限・登録し直し・登録の削除の後の控えを見る。対象: stops._keep・_rows・abandon。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node = nodes.get("pc")
    stops._keep([stops._row(node, stops.WORK, f"k{n}", "") for n in range(stops.LIMIT + 5)])  # noqa: SLF001
    assert len(_stops()) == stops.LIMIT and _stops()[-1]["key"] == f"k{stops.LIMIT + 4}"
    assert stops._rows({**node, "created_at": "別の登録"}) == []  # noqa: SLF001
    remote.update(lambda raw: [row.update(at=time.time() - stops.KEEP_S - 1) for row in raw["stops"]])
    assert stops._rows(node) == []  # noqa: SLF001
    stops._keep([stops._row(node, stops.RUN, "one", "r9")])  # noqa: SLF001
    assert [row["key"] for row in _stops()] == ["one"]
    remote.purge("pc")
    assert _stops() == []


def _started(world, key: str = "job:1") -> dict:
    """相手で動いている仕事を 1 つ作る。"""
    return world.lender.runs.setdefault("r1", {"key": key, "body": {}, "contents": {}, "steps": [], "view": {"run_id": "r1", "state": "running", "revision": 1}})["view"]


@pytest.mark.parametrize("answer", [
    (500, {"detail": "壊れています"}), (404, {"detail": "Not Found"}), (429, {"detail": {"code": "too_many_runs", "message": "多すぎます"}}), (413, {}), (408, {}),
    (507, {"detail": {"code": "lender_disk_full", "message": "一杯です"}}), (401, {"detail": "鍵が違います"}), (503, {"detail": {"code": "gateway_key_refused", "message": "鍵が未発行です"}}),
])
def test_a_failure_nobody_knows_does_not_throw_the_cancel_away(world, monkeypatch, answer):
    """目的: 「もう無い」と分かる断りのほかは、知らない失敗でも取り消しの控えを捨てない。相手が直れば止める。断り続ける相手へは、だんだん間を空ける。
    評価: 取り消しの口が失敗を返す間は控えが残り、すぐの健康確認では聞き直さず、間を過ぎて直った後の 1 回で相手の仕事が止まる。対象: stops.GONE・_deliver。根拠: 2027-01-03 の別のチームの点検。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node, view, route = nodes.get("pc"), _started(world), world.lender._route  # noqa: SLF001
    monkeypatch.setattr(remote, "RECONNECT_S", 0.1)
    world.lender._route = lambda method, path, *rest: answer if path.endswith("/cancel") else route(method, path, *rest)
    world.call(stops.stop, node, stops.RUN, [("job:1", "r1")])
    assert len(_stops()) == 1 and view["state"] == "running"
    tried = len(world.lender.calls("POST", "/runs/r1/cancel"))
    world.lender._route = route
    world.call(nodes.probe, node)
    if "next_at" in _stops()[0]:                       # 届いて、断られた
        world.call(asyncio.sleep, 0.2)
        assert len(world.lender.calls("POST", "/runs/r1/cancel")) == tried
        remote.update(lambda raw: raw["stops"][0].update(next_at=0))
        world.call(nodes.probe, node)
    _settled(world, lambda: not _stops())
    assert view["state"] == "canceled"


def test_the_wait_between_refusals_grows_but_stays_within_an_hour(world):
    """目的: 断り続ける相手へ、30 秒ごとに 30 日も聞き続けない。評価: 断りを重ね、次に聞くまでの長さを見る。対象: stops._later。"""
    from app.addons import stops
    from app.models_mgmt import nodes

    world.borrow()
    stops._keep([stops._row(nodes.get("pc"), stops.RUN, "job:1", "r1")])  # noqa: SLF001
    gaps = []
    for _ in range(12):
        stops._later("run:job:1")  # noqa: SLF001
        gaps.append(_stops()[0]["next_at"] - time.time())
    assert gaps[0] < 16 and gaps[1] > 25 and [round(gap) for gap in gaps] == sorted(round(gap) for gap in gaps) and 3500 < gaps[-1] <= 3600


@pytest.mark.parametrize("known", [True, False])
def test_a_full_disk_does_not_keep_the_cancel_from_a_lender_that_is_up(world, monkeypatch, known):
    """目的: 控えを書けない時も、起きている相手へは、その場で直接伝える。呼んだ側へは投げない。評価: 記録の書き込みを失敗させて取り消す。対象: stops.stop。根拠: 2027-01-03 の点検（控えを足した版で、伝わらなくなっていた）。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    view = _started(world)

    def full(_change):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(remote, "update", full)
    world.call(stops.stop, nodes.get("pc"), stops.RUN, [("job:1", "r1" if known else "")])
    assert view["state"] == "canceled" and _stops() == []


@pytest.mark.parametrize("broken", [None, [1, None, "x", []], "文字", {"a": 1}, [{"id": "run:k"}], [{"at": "きのう"}], [{"run": 5}], [{"key": None}], [{"what": "知らない種類"}], [{"next_at": "あす"}]])
def test_a_broken_note_does_not_stop_the_health_check(world, broken):
    """目的: 控えの形が壊れていても、その機械の健康確認を落とさず、次の取り消しも伝えられる。壊れていない行は生かす。
    評価: 壊した控えと正しい 1 行を置き、健康確認の答えと、正しい行が伝わる事を見る。対象: stops._all・came。根拠: 2027-01-03 の点検（健康確認が毎回落ちた）。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node, view = nodes.get("pc"), _started(world)
    good = stops._row(node, stops.RUN, "job:1", "r1")  # noqa: SLF001
    rows = [{**good, "id": f"run:bad{n}", **one} if isinstance(one, dict) and len(one) == 1 and "id" not in one else one for n, one in enumerate(broken)] if isinstance(broken, list) else broken
    remote.update(lambda raw: raw.update(stops=[*rows, good] if isinstance(rows, list) else rows))
    assert world.call(nodes.probe, node)["ok"] is True
    if not isinstance(rows, list):
        world.call(stops.stop, node, stops.RUN, [("job:1", "r1")])
    _settled(world, lambda: view["state"] == "canceled" and not stops._rows(node))  # noqa: SLF001


def test_the_health_check_survives_a_failure_in_the_cancels(world, monkeypatch):
    """目的: 取り消しの後始末が落ちても、健康確認は続ける。評価: 控えを読む所で投げる。対象: nodes.probe・stops.came。"""
    from app.addons import stops
    from app.models_mgmt import nodes

    world.borrow()
    monkeypatch.setattr(stops, "_rows", lambda _node: 1 / 0)
    assert world.call(nodes.probe, nodes.get("pc"))["ok"] is True


@pytest.mark.parametrize("code", ["lender_busy", "lender_address", "lender_certificate", "lender_key"])
def test_a_lender_that_is_busy_or_unreadable_for_now_keeps_the_cancel(world, monkeypatch, code):
    """目的: 使用中・住所や証明書や鍵の食い違いは、後で直る。取り消しを捨てない。使用中（ゲーム中など）だけは間を延ばさず、次の健康確認で伝える。
    評価: 1 度断らせ、控えが残る事と、次に聞くまでの間の有無を見て、直った後に伝わる事を見る。対象: stops._deliver。根拠: 2027-01-03 の点検（ここを壊しても試験が落ちなかった）。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node, view, tell = nodes.get("pc"), _started(world), stops._tell  # noqa: SLF001

    async def refuse(*_):
        raise remote.RemoteError(code, "いまは受けられません", 409)

    monkeypatch.setattr(stops, "_tell", refuse)
    world.call(stops.stop, node, stops.RUN, [("job:1", "r1")])
    [row] = _stops()
    assert ("next_at" in row) == (code != "lender_busy") and view["state"] == "running"
    monkeypatch.setattr(stops, "_tell", tell)
    remote.update(lambda raw: raw["stops"][0].update(next_at=0))
    world.call(nodes.probe, node)
    _settled(world, lambda: not _stops())
    assert view["state"] == "canceled"


def test_starting_again_stops_the_cancel_that_is_on_its_way(world, monkeypatch):
    """目的: 同じ印の物をもう一度始める時、いま伝えている最中の取り消しも止める。ほかの印の取り消しは、そのまま伝える。
    評価: 1 件目を伝えている途中で forget を呼び、1 件目は届かず、2 件目は届く事を見る。対象: stops.forget・_deliver。根拠: 2027-01-03 の点検（試験が無かった）。"""
    from app.addons import stops
    from app.models_mgmt import nodes

    world.borrow()
    node, began, told = nodes.get("pc"), [], []

    async def tell(_node, row):
        began.append(row["key"])
        await asyncio.sleep(0.5 if row["key"] == "one" else 0)
        told.append(row["key"])

    async def scenario():
        telling = asyncio.create_task(stops.stop(node, stops.COPY, [("one", ""), ("two", "")]))
        while not began:
            await asyncio.sleep(0.01)
        assert await stops.forget(node, stops.COPY, "one") is True
        await telling

    monkeypatch.setattr(stops, "_tell", tell)
    world.client.portal.call(scenario)
    assert began == ["one", "two"] and told == ["two"] and _stops() == [] and world.call(stops.forget, node, stops.COPY, "one") is False


def test_cancels_waiting_in_line_do_not_each_wait_for_a_lost_lender(world, monkeypatch):
    """目的: 届かないと分かった機械へ、順番を待っていた取り消しが 1 つずつ待ち直さない（10 件なら 10 倍かかる）。控えは全部残り、次に相手が答えた時に伝わる。
    評価: 届かない相手へ 3 件を同時に伝え、試した数を見る。その後の健康確認で 3 件とも伝わる。対象: stops._Line.lost。根拠: 2027-01-03 の点検（試験が無かった）。"""
    from app.addons import remote, stops
    from app.models_mgmt import nodes

    world.borrow()
    node, tried, lost = nodes.get("pc"), [], [True]

    async def tell(_node, row):
        tried.append(row["key"])
        await asyncio.sleep(0.05)
        if lost:
            raise remote.RemoteError("lender_lost", "通信が切れたまま戻りません")

    async def scenario():
        await asyncio.gather(*[stops.stop(node, stops.COPY, [(name, "")]) for name in ("a", "b", "c")])

    monkeypatch.setattr(stops, "_tell", tell)
    world.client.portal.call(scenario)
    assert len(tried) == 1 and len(_stops()) == 3
    lost.clear()
    world.call(nodes.probe, node)
    _settled(world, lambda: not _stops())
    assert sorted(tried[1:]) == ["a", "b", "c"]


WRITER = """
import sys
from pathlib import Path
from app.addons import remote, stops
remote.data_dir = lambda: Path(sys.argv[-1])
node = {"id": "pc", "created_at": 1}
print("ready", flush=True)
sys.stdin.readline()
for n in range(40):
    stops._keep([stops._row(node, stops.WORK, f"{sys.argv[1]}:{n}", "")])
    remote.update(lambda raw: raw.setdefault("machines", {}).update({f"{sys.argv[1]}:{n}": {"state": "approved"}}))
"""


def _process(tmp_path, code: str, *args: str) -> subprocess.Popen:
    """同じ置き場を使う、本体とは別のプロセス（./deck.sh work run と同じ立場）。"""
    found = subprocess.Popen([sys.executable, "-c", code, *args, str(tmp_path / "shared")], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                             cwd=Path(__file__).parents[1], env={**os.environ, "CONTROL_DECK_ISOLATED": "1"})
    assert found.stdout.readline().strip() == "ready"
    return found


def test_two_processes_writing_at_once_lose_nothing(tmp_path):
    """目的: 本体と、コマンドを配る別のプロセスが同時に書いても、取り消しの控えも許可の記録も消えない。錠のファイルは 0600。評価: 2 つのプロセスで 40 件ずつ交互に書き、全部残る。
    対象: remote.update・jsonfile.locked。根拠: 2027-01-03 の点検（120 件中 66 件しか残らなかった）。"""
    (tmp_path / "shared").mkdir()
    both = [_process(tmp_path, WRITER, name) for name in ("a", "b")]
    for one in both:
        one.stdin.write("go\n")
        one.stdin.flush()
    assert [one.wait(60) for one in both] == [0, 0]
    raw = json.loads((tmp_path / "shared" / "addon-borrow.json").read_text())
    assert len(raw["stops"]) == 80 and len(raw["machines"]) == 80
    assert (tmp_path / "shared" / "addon-borrow.json.lock").stat().st_mode & 0o777 == 0o600


HOLDER = """
import sys
from pathlib import Path
from app import jsonfile
from app.addons import remote
remote.data_dir = lambda: Path(sys.argv[-1])
with jsonfile.locked(remote._path()):
    print("ready", flush=True)
    sys.stdin.readline()
"""


def test_a_process_stuck_with_the_lock_does_not_stop_the_screen_or_the_health_check(world, monkeypatch, tmp_path):
    """目的: 錠を持ったまま固まったプロセスがいても、画面の読み込みと健康確認は待たず、書く側も上限だけ待って先へ進む。落ちたプロセスの錠は残らない。
    評価: 別のプロセスに錠を持たせ、画面の口・健康確認・書き込みの時間を見る。そのプロセスを止めると、すぐ書ける。対象: jsonfile.locked・stops.came。"""
    from app import jsonfile
    from app.addons import remote
    from app.models_mgmt import nodes

    world.borrow()
    (tmp_path / "shared").mkdir()
    monkeypatch.setattr(remote, "data_dir", lambda: tmp_path / "shared")
    (tmp_path / "shared" / "addon-borrow.json").write_bytes((tmp_path / "data" / "addon-borrow.json").read_bytes())
    holder = _process(tmp_path, HOLDER)
    try:
        def seconds(work) -> float:
            began = time.monotonic()
            work()
            return time.monotonic() - began

        assert seconds(lambda: world.client.get("/api/v1/addon-borrow/machines/pc").raise_for_status()) < 1
        assert seconds(lambda: world.call(nodes.probe, nodes.get("pc"))) < 1
        assert jsonfile.LOCK_WAIT_S <= seconds(lambda: remote.update(lambda raw: raw.update(mark=1))) < jsonfile.LOCK_WAIT_S + 1
        assert remote.load()["mark"] == 1 and "pc" in remote.load()["machines"]
    finally:
        holder.kill()
        holder.wait(10)
    assert seconds(lambda: remote.update(lambda raw: raw.update(mark=2))) < 0.5


# ---- 資料を渡す ----

def test_files_are_sent_in_pieces_and_only_once(world, monkeypatch):
    """目的: 入力の中の grant（この機械の id）は中身を送って渡し、切れたら続きから、同じ中身は送り直さないこと。
    評価: 1,000 バイトずつ送る。返事が失われた 1 つは 409 の長さから続け、貸す側の中身が一致する。2 回目の同じ資料は PUT が 0 回。
    対象: remote_run._send。根拠: 約束の `/lend/uploads`。"""
    from app.addons import remote_run

    monkeypatch.setattr(remote_run, "CHUNK", 1000)
    world.borrow()
    data = bytes(range(256)) * 14
    (world.folder / "元の絵.png").write_bytes(data)
    grant = world.grant("read", world.folder / "元の絵.png")
    world.lender.cut = [("after", "PUT", "/uploads/u1")]
    done = world.tool(prompt="a", source=grant)
    assert done["output"]["ok"] is True and "資料を送っています" in done["seen"]
    assert world.lender.uploads["u1"]["data"] == data and world.lender.uploads["u1"]["name"] == "元の絵.png"
    assert world.lender.body("POST", "/runs")["uploads"] == {grant: "u1"} and world.lender.body("POST", "/runs")["exports"] == []
    offsets = [int(item["query"]["offset"][0]) for item in world.lender.calls("PUT", "/uploads/u1")]
    assert offsets == [0, 0, 1000, 2000, 3000]
    world.tool(prompt="b", source=world.grant("read", world.folder / "元の絵.png"))
    assert len(world.lender.calls("PUT", "/uploads/u1")) == 5 and len(world.lender.runs) == 2


def test_pieces_are_sent_ahead_only_when_the_lender_allows(world, monkeypatch):
    """目的: 貸す側が受けると言った数だけ、返事を待たずに続きを送る。途中が抜けたら、貸す側の長さから 1 つずつ送り直す。
    評価: 3 つまで受ける貸す側では、同時に 3 つ飛ぶ。追い越されて断られても、中身は一致する。何も言わない古い貸す側へは、いつも 1 つずつ。
    対象: file:backend/app/addons/remote_run.py
    根拠: 2026-12-28 利用者「スループットを高速化すること」。"""
    import asyncio

    from app.addons import remote_run

    data, size = bytes(range(250)) * 40, 1000
    monkeypatch.setattr(remote_run, "CHUNK", size)

    class Lender:
        name = "推論 PC"

        def __init__(self, ahead, lose=None):
            self.held, self.ahead, self.lose, self.flying, self.most, self.puts = b"", ahead, lose, 0, 0, 0

        async def patiently(self, method, _path, *, params=None, content=b"", **_request):
            if method == "POST":
                return {"upload_id": "u1", "received": 0, **({"ahead": self.ahead} if self.ahead else {})}
            self.flying, self.puts = self.flying + 1, self.puts + 1
            self.most = max(self.most, self.flying)
            await asyncio.sleep(0.001)
            self.flying -= 1
            if params["offset"] != len(self.held) or params["offset"] == self.lose:
                self.lose = None if params["offset"] == self.lose else self.lose
                raise remote_run.RemoteError("upload_offset", "続きの位置が違います", data={"received": len(self.held)})
            self.held += content
            return {"received": len(self.held)}

    for lender, most in ((Lender(3), 3), (Lender(None), 1), (Lender(3, lose=4 * size), 3)):
        read = lambda length, offset: data[offset:offset + length]  # noqa: E731
        assert asyncio.run(remote_run.upload(lender, read, "a", len(data), "0" * 64, lambda *_a: None)) == "u1"
        assert lender.held == data and lender.most == most and lender.flying == 0


def test_someone_elses_or_expired_file_is_never_sent(world, monkeypatch):
    """目的: 別の人の grant・期限切れ・選んだ後に差し替えられたファイルは、1 バイトも送らないこと。
    評価: それぞれ grant_unavailable で失敗し、貸す側には資料も貸し出しも届かない。
    対象: remote_run._Papers.check（grants.load の決まり）。根拠: タスク「grant の持ち主・期限・Add-on の確かめは grants.py の決まりのまま」。"""
    from app.addon_runtime import grants

    world.borrow()
    file = world.folder / "a.txt"
    file.write_text("secret")
    others = world.grant("read", file, owner=world.user_id + 999)
    changed = world.grant("read", file)
    file.write_text("replaced!")
    with monkeypatch.context() as patch:
        patch.setattr(grants, "GRANT_TTL_SECONDS", -1)
        expired = world.grant("read", file)
    for grant in (others, changed, expired):
        failed = world.tool(prompt="a", source=grant)["error"]
        assert failed.code == "grant_unavailable", grant
    assert world.lender.calls("POST", "/uploads") == [] and world.lender.runs == {}


def test_protected_material_goes_only_to_machines_at_hand(world):
    """目的: 守る資料を扱う実行は、手元とみなす機械にだけ頼むこと。
    評価: 手元でない機械へは、local_only・鍵の会話から起こした Job・ファイルつきのどれも送らずに断る。手元の機械へは local_only の印つきで頼む。
    対象: remote_run._guard（nodes.is_hand）。根拠: 約束の「守る資料」。"""
    from app.addons import execution
    from app.models_mgmt import nodes
    from app.security import offline

    world.borrow(trust="external")
    assert not nodes.is_hand(nodes.get("pc"))

    def direct(local_only):
        return world.call(execution.invoke, "agent_tools", "media-forge", "fake.generate", {"input": {}}, subject="workflow:1",
                          actor_user_id=world.user_id, local_only=local_only)

    with pytest.raises(execution.AddonExecutionError) as refused:
        direct(True)
    assert refused.value.code == "lender_not_hand" and "手元" in str(refused.value)

    async def in_locked_chat():
        with offline.confidential_scope():
            job = await execution.create_agent_tool_job("media-forge", "fake.generate", {}, owner_user_id=world.user_id, permissions=None)
        with pytest.raises(execution.AddonExecutionError) as locked:
            await execution.wait_agent_tool_job(job)
        return locked.value.code
    assert world.client.portal.call(in_locked_chat) == "lender_not_hand"
    (world.folder / "a.txt").write_text("x")
    assert world.tool(prompt="a", source=world.grant("read", world.folder / "a.txt"))["error"].code == "lender_not_hand"
    assert world.lender.runs == {} and world.lender.uploads == {}

    nodes.update("pc", {"trust": "home_lan", "trust_ack": True})
    assert direct(True)["ok"] and world.lender.body("POST", "/runs")["local_only"] is True


# ---- 受け取り ----

def test_outputs_arrive_at_the_chosen_folder(world):
    """目的: 書き出した物が、頼んだ書き出し先へ、途中で切れても続きから届き、答えの中の asset の id のまま使えること。
    評価: 2 回途中で切っても中身が一致し、続きは Range で取る。この機械の記録が commit_output と同じ形で残り、受け取りを知らせる。.part は残らない。
    対象: remote_run._receive_file・grants.publish。根拠: 約束の「受け取り」1・2・6。"""
    from app.addon_runtime import grants

    world.borrow()
    data = bytes(range(251)) * 9000
    world.lender.files = [("山.png", data)]
    world.lender.short = {"/files/f1": 1_500_000}
    done = world.tool(prompt="a", destination=world.grant("export", world.folder))
    assert done["error"] is None and "受け取っています" in done["seen"], world.logs(done["job"])
    assert (world.folder / "山.png").read_bytes() == data
    assert [item["headers"].get("range") for item in world.lender.calls("GET", "/runs/r1/files/f1")][0] is None
    assert any(item["headers"].get("range", "").startswith("bytes=") for item in world.lender.calls("GET", "/runs/r1/files/f1"))
    asset_id = done["output"]["files"][0]
    record = grants.asset_record(asset_id)
    assert (record["addon_id"], record["owner_user_id"], record["job_id"], record["path"], record["content_type"]) == (
        "media-forge", world.user_id, done["job"].id, str((world.folder / "山.png").resolve()), "image/png")
    assert grants.committed_image_receipt(asset_id, addon_id="media-forge", owner_user_id=world.user_id, job_id=done["job"].id)["name"] == "山.png"
    assert world.lender.runs["r1"]["received"] == {"files": ["f1"], "assets": []}
    assert list(world.folder.glob(".*")) == [] and list(grants._root("addon-outputs").iterdir()) == []


def test_failed_delivery_keeps_the_work_and_is_retried(world, monkeypatch):
    """目的: 受け取りに失敗しても、できた仕事は失敗にせず、理由を Job に残し、後で取り直すこと。壊れた物・同名のある物は置かないこと。
    評価: SHA-256 の違う物と同名のある物は置かれず、受け取れた 1 つだけを知らせる。直った後の様子の確認で、残りが届いて控えが空になる。
    対象: remote_run._collect・resume_waiting。根拠: 約束の「受け取り」1・2、タスク「受け取れた物だけを貸す側へ知らせる」。"""
    from app.addon_runtime import grants
    from app.addons import remote, remote_run

    monkeypatch.setattr(remote_run, "RETRY_EVERY_S", 0.0)
    world.borrow()
    (world.folder / "同名.png").write_bytes(b"mine")
    world.lender.files = [("同名.png", b"theirs"), ("壊れ.png", b"good"), ("届く.png", b"ok")]
    keep = world.lender._finish

    def spoil(run):
        keep(run)
        run["contents"]["f2"] = ("壊れ.png", b"evil", run["contents"]["f2"][2])

    world.lender._finish = spoil
    done = world.tool(prompt="a", destination=world.grant("export", world.folder))
    assert done["error"] is None and len(done["output"]["files"]) == 3
    assert (world.folder / "同名.png").read_bytes() == b"mine" and not (world.folder / "壊れ.png").exists()
    assert (world.folder / "届く.png").read_bytes() == b"ok"
    assert "同名" in world.logs(done["job"]) and "SHA-256" in world.logs(done["job"])
    assert world.lender.runs["r1"]["received"]["files"] == ["f3"]
    assert [item["id"] for item in remote.load()["waiting"][0]["files"]] == ["f1", "f2"]

    (world.folder / "同名.png").unlink()
    world.lender.runs["r1"]["contents"]["f2"] = ("壊れ.png", b"good", _sha(b"good"))
    world.health()
    _until(lambda: not remote.load().get("waiting"))
    assert (world.folder / "同名.png").read_bytes() == b"theirs" and (world.folder / "壊れ.png").read_bytes() == b"good"
    assert world.lender.runs["r1"]["received"]["files"] == ["f1", "f2"] and grants.asset_record(done["output"]["files"][1])


@pytest.mark.parametrize("packed", ["gzip", "gzip, gzip", "deflate"])
def test_a_packed_delivery_is_never_opened(world, monkeypatch, packed):
    """目的: 貸す側が、頼んでいない圧縮で成果物を返しても、手元で開かないこと（数 KB の答えが、開くと数 GB になり、手元のメモリを使い切る）。
    評価: 開けば元の中身になる圧縮（1 重・2 重）で返す。書き出し先にも受け取り箱にも置かれず、仕事は失敗にならず、理由が Job に残る。圧縮をやめれば、取り直して届く。
    対象: remote.Link.fetch・remote_run.download・inbox._head。根拠: 2026-12-28 の安全の確かめ 止-1（Content-Encoding: gzip, gzip の 1,792 バイトで RSS 238 → 4,202 MB）。"""
    from app.addons import inbox, remote, remote_run

    monkeypatch.setattr(remote_run, "RETRY_EVERY_S", 0.0)
    world.borrow()
    data = bytes(4 * 1024 * 1024)                                 # 4 MiB が、2 重で数百バイトになる
    world.lender.files, world.lender.assets, world.lender.packed = [("爆.png", data)], {"asset_packed": data}, packed
    done = world.tool(prompt="a", destination=world.grant("export", world.folder))
    assert done["error"] is None and "頼んでいない圧縮" in world.logs(done["job"])
    assert list(world.folder.iterdir()) == [] and inbox.find("media-forge", "asset_packed") is None
    assert "received" not in world.lender.runs["r1"] and [item["id"] for item in remote.load()["waiting"][0]["files"]] == ["f1"]
    assert {item["headers"]["accept-encoding"] for item in world.lender.calls("GET", "/(runs|assets)/.*/(f1|asset_packed)")} == {"identity"}

    world.lender.packed = ""
    world.health()
    _until(lambda: not remote.load().get("waiting"))
    assert (world.folder / "爆.png").read_bytes() == data


def test_names_stay_out_of_the_server_log(world, caplog):
    """目的: 書ける Job が無い呼び方（Workflow）で受け取りや実行に失敗しても、ファイルの名前と Add-on の文をサーバーのログへ書かないこと。
    評価: 同名で置けない書き出しと、文つきの失敗を Workflow の subject で起こす。ログには符号だけが出る。
    対象: remote_run._Watch.log。根拠: AGENTS.md「秘密をログに出さない」。2 台の通し（2026-12-28）で、同名の失敗が名前ごと出た。"""
    from app.addons import execution

    world.borrow()
    (world.folder / "患者の絵.png").write_bytes(b"mine")
    world.lender.files = [("患者の絵.png", b"theirs")]
    caplog.set_level(logging.INFO)

    def run(**payload):
        return world.call(execution.invoke, "workflow_executors", "media-forge", "fake.generate", {"input": payload}, subject="workflow:7",
                          actor_user_id=world.user_id)

    assert run(output_grant=world.grant("export", world.folder))["files"]
    world.lender.files, world.lender.error = [], {"code": "source_image_missing", "message": "患者の絵.png がありません"}
    with pytest.raises(execution.AddonExecutionError) as failed:
        run()
    assert failed.value.code == "source_image_missing" and "code=source_image_missing" in caplog.text and "患者の絵" not in caplog.text
    assert caplog.text.count("実行か受け取りに失敗がありました") == 2 and (world.folder / "患者の絵.png").read_bytes() == b"mine"


def _until(done, seconds: float = 5.0) -> None:
    limit = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < limit, "時間内に終わりませんでした"
        time.sleep(0.02)


def test_assets_open_while_the_lender_sleeps(world, monkeypatch):
    """目的: Add-on 自身の asset は受け取り箱に届き、貸す側が寝ていても、借りるのをやめた後でも開けること。届いていない物は起こして取りに行くこと。
    評価: 途中で切れても続きから届き、寝かせた後の fetch_asset は通信なしで中身を返す。届いていない物を開くと、合図を送って取り直し、知らせる。
    対象: execution.fetch_asset・remote_run.asset・inbox。根拠: 約束の「受け取り」3。"""
    from app.addons import execution

    world.borrow(power=WAKE)
    picture = b"\x89PNG" + bytes(2_500_000)
    world.lender.assets = {"asset_1": picture}
    world.lender.short = {"/asset_1": 1_200_000}
    done = world.tool(prompt="a")
    assert done["output"]["assets"] == ["asset_1"] and world.lender.runs["r1"]["received"] == {"files": [], "assets": ["asset_1"]}
    assert any(item["headers"].get("range") for item in world.lender.calls("GET", "/assets/media-forge/asset_1"))

    def fetch(asset_id, **more):                                    # 会話の画像と同じく、もう終わった Job の名前で開く
        return world.call(execution.fetch_asset, "media-forge", ASSETS, asset_id, subject=f"job:{done['job'].id}", actor_user_id=world.user_id, **more)

    world.lender.assets = {"asset_2": b"later"}
    world.lender.cut = [("before", "GET", "/assets/media-forge/asset_2")] * 20
    late = world.tool(prompt="b")
    assert late["error"] is None and "受け取れませんでした（asset_2）" in world.logs(late["job"])
    world.sleep()
    count = len(world.lender.seen)
    assert fetch("asset_1") == picture and len(world.lender.seen) == count
    with pytest.raises(execution.AddonExecutionError) as others:   # ほかの人が頼んだ物は、受け取り箱にあっても渡さず、取りにも行かない
        world.call(execution.fetch_asset, "media-forge", ASSETS, "asset_1", subject="test", actor_user_id=world.user_id + 999)
    assert others.value.status_code == 404 and len(world.lender.seen) == count
    with pytest.raises(execution.AddonExecutionError) as large:
        fetch("asset_1", limit=10)
    assert large.value.code == "asset_too_large"

    world.lender.cut = []
    sent = _wakes(world, monkeypatch)
    assert fetch("asset_2") == b"later" and len(sent) == 1
    assert world.lender.runs["r2"]["received"]["assets"] == ["asset_2"]
    world.place("")                                                # 借りるのをやめても、受け取った物は開ける
    assert fetch("asset_1") == picture


def test_received_assets_have_names_people_can_read(world):
    """目的: 相手がファイル名を付けていない物（id のまま）は、答えの中の題名、それも無ければ道具の題名と日時で届き、一覧には Add-on の名前が出ること。
    評価: 受け取り箱の名前と addon_name。拡張子は中身の種類から付く。 対象: remote_run._names・_tool_title、inbox._file_name・view。
    根拠: 2026-12-28 の使い勝手の評価（受け取った物が asset_…・media-forge のまま並ぶ）。"""
    world.borrow()
    world.lender.asset_name, world.lender.assets = "asset_1.png", {"asset_1": b"one"}
    world.lender.output = {"results": [{"title": "夕焼けの海 v1.5", "image": {"id": "asset_1"}}]}
    assert world.tool(prompt="a")["error"] is None
    world.lender.asset_name, world.lender.assets, world.lender.output = "asset_2.png", {"asset_2": b"two"}, {"ok": True}
    assert world.tool(prompt="b")["error"] is None
    world.lender.asset_name, world.lender.assets = "港の朝.png", {"asset_3": b"three"}
    assert world.tool(prompt="c")["error"] is None
    items = world.client.get("/api/v1/addon-inbox").json()["items"]
    names = [item["name"] for item in items]
    assert names[0] == "港の朝.png" and names[2] == "夕焼けの海 v1.5.png", names
    assert re.fullmatch(r"\S.* \d{4}-\d\d-\d\d \d\d時\d\d分\.png", names[1]) and "asset" not in names[1], names
    assert {item["addon_name"] for item in items} == {"Media Forge"}


def test_an_asset_named_like_an_exported_file_arrives_too(world):
    """目的: id が asset:… の Add-on（SonicForge）の物も、受け取り箱へ届いて、後から開けること。
    評価: 届いて貸す側へ知らせ、通信なしで中身を返す。ほかの人には見せない。控えの無い id は貸す側へ尋ねて、無ければ断る。
    対象: remote_run.kept・asset。根拠: 2027-01-01 に推論 PC で作った音が、Mac に届かなかった。"""
    from app.addons import execution

    world.borrow()
    sound = f"asset:{uuid.uuid4()}"
    world.lender.asset_name, world.lender.assets = "speech.wav", {sound: b"RIFF"}
    assert world.tool(prompt="a")["error"] is None
    assert world.lender.runs["r1"]["received"] == {"files": [], "assets": [sound]}
    count = len(world.lender.seen)

    def fetch(asset_id, user=world.user_id):
        return world.call(execution.fetch_asset, "media-forge", ASSETS, asset_id, subject="test", actor_user_id=user)

    assert fetch(sound) == b"RIFF" and len(world.lender.seen) == count
    for asset_id, user in ((sound, world.user_id + 999), (f"asset:{uuid.uuid4()}", world.user_id)):
        with pytest.raises(execution.AddonExecutionError):
            fetch(asset_id, user)


def test_one_wrong_schema_does_not_stop_the_other_tools(world):
    """目的: 入力の形が誤った道具が 1 つあっても、Add-on を借りられて、ほかの道具は使えること。
    評価: 1 つだけ invalid_schema で断られても登録が済み、ほかの schema は読めて、道具が動く。誤った物だけ schema_unavailable。
    対象: remote._adopt。根拠: 2027-01-01 に MediaForge を Mac へ登録できなかった。"""
    from app.addons import execution

    world.lender.bad_schema = "/schemas/workflow-input"
    world.borrow()
    assert world.call(execution.schema, "media-forge", "/schemas/agent-tool")["title"] == "1.0.0"
    assert world.tool(prompt="a")["error"] is None
    with pytest.raises(execution.AddonExecutionError) as bad:
        world.call(execution.schema, "media-forge", "/schemas/workflow-input")
    assert bad.value.code == "schema_unavailable"


def test_asset_failures_and_cancel_follow_the_inbox(world, monkeypatch, tmp_path):
    """目的: 受け取り箱が断った理由がそのまま利用者へ届き、Job を取り消したら受け取りも止まり、頼んだ Project の物はそのプロジェクトへ行くこと。
    評価: 中身の違う物は Job に理由が残り、開くと asset_checksum。受け取りの途中で取り消すと、届いた後の知らせも置く物も無い。
      Job の project_id のプロジェクトの assets へ置かれる。応答は圧縮なし（Accept-Encoding: identity）で頼む。
    対象: remote_run._receive・asset・_ticking、execution._borrowed_asset（InboxError の読み替え）。根拠: 受け取り箱（addons/inbox.py）の約束。"""
    from app.addons import execution, inbox
    from app.jobs import service as jobs
    from app.project_lab import service as project_lab

    world.borrow()
    world.lender.assets = {"asset_bad": b"evil"}
    route = world.lender._route
    world.lender._route = lambda *args: ("a.png", "0" * 64, b"evil") if args[1].endswith("asset_bad") else route(*args)
    done = world.tool(prompt="a")
    assert done["error"] is None and "元と違います" in world.logs(done["job"]) and "received" not in world.lender.runs["r1"]
    assert world.lender.calls("GET", "/assets/.*")[0]["headers"]["accept-encoding"] == "identity"
    with pytest.raises(execution.AddonExecutionError) as broken:
        world.call(execution.fetch_asset, "media-forge", ASSETS, "asset_bad", subject="test", actor_user_id=world.user_id)
    assert broken.value.code == "asset_checksum" and "元と違います" in str(broken.value)

    monkeypatch.setattr(project_lab, "project_root", (tmp_path / "projects").resolve)
    (tmp_path / "projects" / "demo").mkdir(parents=True)
    world.lender.assets = {"asset_lab": b"for-the-project"}

    async def from_project():
        job = await execution.create_agent_tool_job("media-forge", "fake.generate", {"prompt": "a"}, owner_user_id=world.user_id, permissions=None)
        job.project_id = "demo"                                    # agent_mcp が、Project Lab から頼まれた Job に付ける印
        await execution.wait_agent_tool_job(job)
    world.client.portal.call(from_project)
    assert [item.read_bytes() for item in (tmp_path / "projects" / "demo" / "assets").iterdir()] == [b"for-the-project"]

    world.lender.assets = {"asset_slow": b"slow"}
    world.lender.cut = [("before", "GET", "/assets/media-forge/asset_slow")] * 1000

    async def scenario():
        job = await execution.create_agent_tool_job("media-forge", "fake.generate", {"prompt": "a"}, owner_user_id=world.user_id, permissions=None)
        while not world.lender.calls("GET", "/assets/media-forge/asset_slow"):
            await asyncio.sleep(0.01)
        assert jobs.cancel(job.id)
        await asyncio.gather(job.task, return_exceptions=True)
        count = len(world.lender.seen)
        await asyncio.sleep(0.3)
        return job.status, len(world.lender.seen) - count
    assert world.client.portal.call(scenario) == ("canceled", 0)
    assert inbox.find("media-forge", "asset_slow") is None and "received" not in world.lender.runs["r3"]


# ---- 目録と様子 ----

def test_schema_and_tools_are_readable_while_asleep_and_follow_updates(world, monkeypatch):
    """目的: 貸す側が寝ていても道具の一覧と入力の形が読め、起きて版が変わっていれば読み直すこと。
    評価: 寝かせた後も通信なしで schema と道具が出る。貸す側の版が上がった後の様子の確認で、manifest と schema が新しくなる。
    対象: execution.schema・registry.borrowed_schema・remote.catalog。根拠: 約束の「登録」。"""
    from app.addons import execution, registry
    from app.security.permissions import ALL_PERMISSIONS

    world.borrow(power=WAKE)
    world.sleep()
    world.health()
    count = len(world.lender.seen)
    assert world.call(execution.schema, "media-forge", "/schemas/agent-tool")["title"] == "1.0.0"
    assert [item["function"]["name"] for item in world.call(execution.agent_tool_definitions, set(ALL_PERMISSIONS))]
    assert len(world.lender.seen) == count
    with pytest.raises(execution.AddonExecutionError) as unknown:
        world.call(execution.schema, "media-forge", "/schemas/none")
    assert unknown.value.code == "schema_unavailable"

    world.lender.manifests["media-forge"] = lent_manifest(version="2.0.0")
    _wakes(world, monkeypatch)
    assert world.tool(prompt="a")["output"]["ok"] is True
    assert registry.status("media-forge")["version"] == "2.0.0" and registry.status("media-forge")["enabled"]
    assert world.call(execution.schema, "media-forge", "/schemas/agent-tool")["title"] == "2.0.0"


def test_capabilities_the_lender_adds_later_wait_for_approval_here(world):
    """目的: 貸す側（乗っ取られた相手でも）が manifest に権限を足しても、この機械の管理者が承認するまで渡さないこと。
    評価: 読み直しの後、足された audio.capture は granted に入らず承認待ちに出て、録音の口は開かない。消えた権限は外れ、前から有る権限は残る。
    今ある「有効化」の承認で渡り、借りている先はそのまま。
    対象: registry.borrow・effective_for_permissions・POST /addons/{id}/enable。根拠: 借りた画面はこの機械に出るので、権限の相手はこの機械のマイクとファイル。"""
    from app.addons import bridge, registry
    from app.security.permissions import ALL_PERMISSIONS

    world.borrow()
    first = registry.status("media-forge")["granted_capabilities"]
    assert "files.export" in first and "audio.capture" not in first
    grown = lent_manifest(version="1.1.0")
    grown["host_capabilities"] = [item for item in grown["host_capabilities"] if item != "files.export"] + ["audio.capture"]
    world.lender.manifests["media-forge"] = grown
    world.health()

    now = registry.status("media-forge")
    assert now["version"] == "1.1.0" and now["enabled"] and now["machine"] == "pc"
    assert now["granted_capabilities"] == [item for item in first if item != "files.export"]
    shown = next(item for item in registry.effective_for_permissions(set(ALL_PERMISSIONS))["addons"] if item["id"] == "media-forge")
    assert shown["pending_capabilities"] == ["audio.capture"]
    handshake = world.client.post("/api/v1/addons/media-forge/bridge/handshake", json={"bridge_version": "1.0", "view_id": "workspace"}, headers=CSRF_HEADERS)
    assert handshake.status_code == 200, handshake.text
    assert bridge.METHOD_CAPABILITY["host.audio.record.start"] == "audio.capture"
    assert not [name for name in handshake.json()["allowed_methods"] if "audio" in name]
    assert "host.file.pick" in handshake.json()["allowed_methods"]

    world.health()                                                   # 何度読み直しても、ひとりでには増えない
    assert "audio.capture" not in registry.status("media-forge")["granted_capabilities"]
    too_much = world.client.post("/api/v1/addons/media-forge/enable", json={"granted_capabilities": [*grown["host_capabilities"], "files.export"]}, headers=CSRF_HEADERS)
    assert too_much.status_code == 422, too_much.text              # 宣言に無い物は、承認でも渡せない
    approved = world.client.post("/api/v1/addons/media-forge/enable", json={"granted_capabilities": grown["host_capabilities"]}, headers=CSRF_HEADERS)
    assert approved.status_code == 200, approved.text
    after = registry.status("media-forge")
    assert "audio.capture" in after["granted_capabilities"] and after["machine"] == "pc" and after["enabled"]
    world.health()                                                   # 承認した分は、読み直しで失わない
    assert "audio.capture" in registry.status("media-forge")["granted_capabilities"]


def test_health_follows_the_lender_without_alarms(world):
    """目的: 起きている間は貸す側の本当の様子を出し、貸すのをやめた・無効にしたときは理由を出すこと。異常の知らせは貸す側に任せること。
    評価: 貸す側の degraded がそのまま出て、この機械の「異常が続いている」には数えない。貸すのをやめると permission_denied。
    対象: remote.health・health.recheck。根拠: 約束の「健康」。"""
    from app.addons import health

    world.borrow()
    world.lender.health = {"status": "degraded", "contract_version": "2.0", "reason_code": "service_unreachable", "message": "止まっています",
                           "action": {"kind": "retry"}}
    seen = world.health()
    assert (seen["status"], seen["message"]) == ("degraded", "止まっています") and health._trouble == {}
    assert world.call(health.fetch_health, "media-forge").status.value == "degraded"
    world.lender.approve()
    seen = world.health()
    assert (seen["status"], seen["reason_code"]) == ("unavailable", "permission_denied") and "貸すのをやめています" in seen["message"]


def test_polling_does_not_count_as_use(world):
    """目的: 様子の確認は、寝ている機械を起こさず、起きている機械を「使っている」と数えないこと（使わなければ自動で眠れる）。
    評価: 様子を何度確かめても、自動の眠りの起点（last_used）は動かない。実行すると動く。
    対象: remote.health・remote_run.invoke（nodes.state().last_used）。根拠: タスク「起きている機械を眠らせない」を避ける。"""
    from app.models_mgmt import nodes

    world.borrow()
    before = nodes.state("pc").last_used
    world.health()
    world.health()
    assert nodes.state("pc").last_used == before
    world.tool(prompt="a")
    assert nodes.state("pc").last_used > before


def test_a_borrowed_addon_is_not_lent_on(world):
    """目的: 借りている Add-on を、この機械からさらに貸さないこと（又貸しになり、持ち主の許可を越える）。
    評価: 借りると、貸せる物の一覧・相手に見せる目録・貸せる物の許可から外れ、頼まれても断る。この機械へ戻すと、前の許可のまま貸せる。
    対象: addons/lending.py の _session・_chosen・overview。根拠: リーダーの指示「借りた Add-on は、貸せる一覧と GET /lend/addons から外す」。"""
    from app.addons import lending, registry
    from app.addons.schema import parse_manifest

    registry.install(parse_manifest(lent_manifest(version="0.1.0")))
    lending.reset_for_tests()
    asked = lending.ask("ゲーム PC", "c" * 32)
    world.call(lending.approve, asked["borrower_id"], ["media-forge"], world.user_id)

    def offered():
        session = world.call(lending.open_session, asked["secret"])
        return [item["id"] for item in lending.catalog(session)["addons"]], [item["id"] for item in lending.overview()["addons"]]

    assert offered() == (["media-forge"], ["media-forge"])
    world.borrow()
    assert offered() == ([], [])
    with pytest.raises(lending.LendError) as again:
        world.call(lending.change, asked["borrower_id"], ["media-forge"])
    assert again.value.code == "addon_not_found"
    body = lending.RunRequest(addon="media-forge", kind="agent_tools", contribution="fake.generate", payload={"input": {}}, key="k")
    with pytest.raises(lending.LendError) as run:
        world.call(lending.start, world.call(lending.open_session, asked["secret"]), body)
    assert run.value.code == "addon_not_lent" and world.lender.runs == {}
    world.place("")
    assert offered() == (["media-forge"], ["media-forge"])
    lending.reset_for_tests()


# ---- 画面と口 ----

def test_screens_point_to_the_machine(world):
    """目的: 借り物の機器の中継は、この機械では開かず「〈機械〉の画面で開きます」と断ること。画面は、相手が画面を出せる版でなければ理由を返し、様子の口に機械の名前と様子が出ること。
    評価: 古い版の相手（desk を知らない）には、画面の中継が 409（版が違う）で、様子は old_version。機器の組み合わせは RelayElsewhere。予備の道の住所は、AONEXIS をじかに登録したときだけ作る。
    対象: addons/proxy.py・screen.py・device_sessions.py・remote.where。根拠: タスク 5・6 と docs/one-desk.md「借りた Add-on の画面」（出せる相手との通しは test_addon_screen.py）。"""
    from app.addon_runtime import device_sessions
    from app.addons import remote
    from app.models_mgmt import nodes

    world.borrow()
    page = world.client.get("/addon-frame/media-forge/")
    assert page.status_code == 409 and page.json()["detail"]["code"] == "desk_version"
    with pytest.raises(PermissionError, match="推論 PC の画面で開きます"):
        device_sessions._resolve_relay("media-forge", "mic", set())
    guide = world.client.get("/api/v1/addon-borrow/addons/media-forge").json()
    assert "版" in guide.pop("message")
    assert [guide.pop(key) for key in ("rest", "rest_text", "wake_s")] == ["", "", None] and guide.pop("seen_at")
    assert guide == {"machine": "pc", "name": "推論 PC", "status": "up", "can_wake": False, "screen_url": "", "screen": "old_version", "delivered": []}
    nodes.state("pc").info = {"kind": "controldeck"}
    root = world.lender.url.removesuffix("/v1")
    assert world.client.get("/api/v1/addon-borrow/addons/media-forge").json()["screen_url"] == f"{root}/x/media-forge"
    # 「機械を追加」で登録した住所はゲートウェイの口そのもの。その後ろに足すと Not Found になる（2027-01-01、利用者の iPhone で）
    for base in (f"{root}/api/v1/llm/v1", f"{root}/v1", root):
        assert remote.screen_url({**nodes.get("pc"), "base_url": base}, "media-forge") == f"{root}/x/media-forge", base
    nodes.state("pc").info = {"kind": "controldeck", "agent_version": "0.9.0"}
    assert world.client.get("/api/v1/addon-borrow/addons/media-forge").json()["screen_url"] == ""
    here = world.client.get("/api/v1/addon-borrow/addons/other").json()
    assert here["status"] == "here" and here["screen"] == "missing"


def test_borrow_api_needs_settings_permission_and_is_audited(world):
    """目的: 借りる設定は settings.manage だけが変えられ、監査に残り、秘密の値は出ないこと。
    評価: 未ログインは 401。頼む・選ぶ・やめるが監査に残る。貸していない Add-on は 404、許可の記録を消すと「頼んでください」。
    対象: addons/borrow_api.py。根拠: AGENTS.md「API ごとに認証と権限」。"""
    world.borrow()
    actions = {item["action"] for item in world.client.get("/api/v1/audit").json()}
    assert {"addon.borrow.request", "addon.borrow.place"} <= actions
    missing = world.client.put("/api/v1/addon-borrow/addons/sonic-forge", json={"machine": "pc"}, headers=CSRF_HEADERS)
    assert missing.status_code == 404 and missing.json()["detail"]["code"] == "lend_not_offered"
    assert world.client.delete("/api/v1/addon-borrow/machines/pc", headers=CSRF_HEADERS).status_code == 204
    asked = world.client.get("/api/v1/addon-borrow/machines/pc")
    assert asked.status_code == 409 and asked.json()["detail"]["code"] == "lend_not_requested"
    world.client.cookies.clear()
    for method, path in (("GET", ""), ("POST", "/machines/pc/request"), ("GET", "/machines/pc"), ("DELETE", "/machines/pc"),
                         ("PUT", "/addons/media-forge"), ("GET", "/addons/media-forge")):
        assert world.client.request(method, f"/api/v1/addon-borrow{path}", headers=CSRF_HEADERS).status_code == 401, path


def test_this_machines_addon_is_untouched(world, monkeypatch):
    """目的: 借りていない Add-on は、今までどおりこの機械の runtime へ頼み、貸す側へは何も送らないこと。
    評価: この機械の口（偽の transport）へ届き、機械の登録があっても貸す側の要求は増えない。
    対象: execution.invoke・schema・fetch_asset。根拠: タスク「この機械の Add-on の動きが今までと同じ」。"""
    import httpx

    from app.addons import execution, registry
    from app.addons.schema import AddonHealthReport, parse_manifest

    world.register()
    registry.install(parse_manifest(lent_manifest()))
    registry.set_enabled("media-forge", True)
    registry.update_health("media-forge", AddonHealthReport.model_validate({"status": "healthy", "contract_version": "2.0"}))
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=b"raw") if "/assets/" in request.url.path else httpx.Response(200, json={"type": "object"})

    monkeypatch.setattr(execution, "_client", lambda timeout: httpx.AsyncClient(transport=httpx.MockTransport(answer), timeout=timeout))
    count = len(world.lender.seen)
    assert world.tool(prompt="a")["output"] == {"type": "object"}
    assert world.call(execution.fetch_asset, "media-forge", ASSETS, "asset_9", subject="test") == b"raw"
    assert seen == [f"http://127.0.0.1:9130{path}" for path in ("/schemas/agent-tool", "/agent/execute", "/api/v1/assets/asset_9/content")]
    assert len(world.lender.seen) == count and registry.status("media-forge")["machine"] == ""
