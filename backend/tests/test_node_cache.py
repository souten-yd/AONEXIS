"""ノードのモデルの取得と保存（models_mgmt/node_cache.py・nodes_api の /agent/cache・node_router の「取得中」の 503）の試験。

目的: ControlDeck が、ノードから見た model-share の住所を決めて送り、保存しているモデル・一覧・取得を中継し、
  使いたいモデルをどのノードも持たないとき（node_only）、利用者が「必要なら取る」を許したノードにだけ取得を頼んで 503 + Retry-After で
  「取得中」と知らせること。許していなければ今までの 503（頼まない）。
評価: 偽の代理（127.0.0.1 の HTTP。/control/cache の約束は tests/fixtures/node_agent_contract.json の cache）へ本物の nodes.http_client で送り、
  届いた要求と結果を見る。実機・本物の共有には触れない。
根拠: 2026-12-20 利用者「モデルはサーバー立てて貸出を行い、容量が一定以内であれば保存しておく…別推論 API PC で実行できるように」
  「推論 PC の LLM フォルダを共有し、自由に読み取りのみできるようにして」。node_router が「持っているノードが無い」で 503 にしていた所。
  同じ観点の試験は無い（test_node_ops は電源・更新・ログ、test_model_node_only は node_only の設定）。
対象: feature:inference-nodes, route:model-share-http, file:backend/app/models_mgmt/node_cache.py, file:backend/app/models_mgmt/node_router.py
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import HTTPException

from app.models_mgmt import node_cache, node_ops, node_router, node_only, nodes
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

KEY = "node-key-123456"


class CacheAgent:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str, dict]] = []
        self.queue: list[dict] = []
        self.job: dict = {}
        self.items: list[dict] = []
        self.units = [{"kind": "gguf", "root": "r", "model": "m", "label": "big-Q4", "size": 10, "paths": ["m/big-Q4.gguf"], "files": 1},
                      {"kind": "folder", "root": "r", "model": "f", "label": "f", "size": 5, "dir": "f", "files": 3}]
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _do(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                p = self.path.split("?")[0]
                outer.seen.append((self.command, p, body))
                if self.headers.get("authorization") != f"Bearer {KEY}":
                    return self._send(401, {})
                if p == "/control/cache":
                    return self._send(200, {"settings": {}, "items": outer.items, "queue": outer.queue, "job": outer.job})
                if p == "/control/cache/remote":
                    return self._send(200, {"share_url": "http://x", "units": outer.units})
                if p == "/control/cache/fetch":
                    outer.queue.append({"id": "q1", **{k: v for k, v in body.items() if k in ("root", "paths", "dir")}})
                    return self._send(202, {"accepted": True})
                if p == "/control/cache/settings":
                    return self._send(200, {"settings": body, "warning": ""})
                return self._send(404, {})

            do_GET = _do
            do_POST = _do

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def posts(self, path):
        return [b for m, p, b in self.seen if m == "POST" and p == path]


@pytest.fixture()
def agent(mocks):  # noqa: F811
    a = CacheAgent()
    node = nodes.create(name="ゲーム PC", base_url=a.url, api_key=KEY, trust="home_lan", trust_ack=True, node_id="pc")
    node_cache.reset()
    yield a, node
    a.close()
    node_cache.reset()


def run(c):
    return asyncio.run(c)


def test_relay_state_remote_and_settings(agent):
    """目的: 代理の保存状態・共有の一覧・設定を中継する（鍵つき・ペア済みの道）。根拠: 2026-12-20 依頼（各ノードに保存モデル・上限・取得の画面）。"""
    a, node = agent
    assert run(node_cache.state(node))["queue"] == []
    assert run(node_cache.remote(node))["units"][0]["label"] == "big-Q4"
    run(node_cache.act(node, "settings", {"max_gb": 100}))
    assert a.posts("/control/cache/settings") == [{"max_gb": 100}]
    with pytest.raises(node_ops.OpsError):
        run(node_cache.act(node, "rm -rf", {}))


def test_push_share_url_uses_address_towards_node(agent, monkeypatch):
    """目的: 共有の住所は「ノードへ出ていくときのこの機械の住所 + model-share の口」で、ノードへ送る。共有が止まっていれば問題として返す。
    根拠: 2026-12-20 依頼 3（住所はペアリングのとき ControlDeck から受け取る）。"""
    a, node = agent
    monkeypatch.setattr(node_cache, "local_address_towards", lambda host: "192.168.68.10")
    url, problems = node_cache.share_url_for(node)
    assert url.startswith("http://192.168.68.10:")
    res = run(node_cache.push_share_url(node))
    assert res["ok"] and a.posts("/control/cache/settings")[0]["share_url"] == url
    monkeypatch.setattr(node_cache, "local_address_towards", lambda host: "127.0.0.1")
    assert node_cache.share_url_for(node)[0] == ""


def test_ensure_requires_auto_fetch_and_requests_once(agent):
    """目的: 「必要なら取る」を許したノードにだけ取得を頼む（既定は頼まない）。共有に無いモデルは頼まない。頼んだ後は「取得中」を返し、二重に頼まない。
    根拠: 2026-12-20 依頼 4（既定は『取らない』= 今の動き）。"""
    a, node = agent
    assert run(node_cache.ensure("big-Q4")) is None
    nodes.update("pc", {"auto_fetch": True})
    assert run(node_cache.ensure("nothing-here")) is None
    r1 = run(node_cache.ensure("big-Q4"))
    assert r1["state"] == "requested" and "取得し始めました" in r1["message"]
    assert a.posts("/control/cache/fetch") == [{"root": "r", "paths": ["m/big-Q4.gguf"], "load": "big-Q4"}]
    a.job = {"state": "running", "bytes_done": 50, "bytes_total": 100, "target": "m/big-Q4.gguf"}
    r2 = run(node_cache.ensure("big-Q4"))
    assert r2["state"] == "fetching" and "50%" in r2["message"]
    assert len(a.posts("/control/cache/fetch")) == 1


def test_router_returns_503_fetching_for_node_only_model(agent, monkeypatch, no_local):  # noqa: F811
    """目的: node_only のモデルをどのノードも持たず、取ってよいノードがあれば、503 + Retry-After + X-Model-Fetch で「取得中」と知らせる。許さなければ従来の 503。
    根拠: 2026-12-20 依頼 4・利用者に取得中と見せる。"""
    a, node = agent
    monkeypatch.setattr(node_only, "is_on", lambda m: m == "big-Q4")
    with pytest.raises(HTTPException) as e0:
        run(node_router.plan_with_wake("big-Q4", "chat", False, ""))
    assert e0.value.status_code == 503 and "X-Model-Fetch" not in (e0.value.headers or {})
    nodes.update("pc", {"auto_fetch": True})
    with pytest.raises(HTTPException) as e1:
        run(node_router.plan_with_wake("big-Q4", "chat", False, ""))
    assert e1.value.status_code == 503
    assert e1.value.headers["Retry-After"] == "30" and e1.value.headers["X-Model-Fetch"] == "requested"
    assert "取得" in e1.value.detail
