"""推論ノード（登録した別の機械）への振り分け・健康確認・守る資料の判定・鍵を出さないこと・監査。

目的: ゲートウェイを推論 PC 1 台前提から「登録した複数のノード」へ振れる形にしても、
(1) モデルが載っている・健康・読み込み済み・空き枠・遅延の順で選び、失敗はストリーム開始前だけ次へ回し、開始後は再送しないこと
(2) busy（ゲーム中）の応答・中断を受けたら 30 秒を待たず即座に外し、復帰は健康確認だけが戻すこと
(3) 守る資料は、鍵あり・暗号化した通信・利用者が明示した手元のノードだけに行き、external は不可・全部落ちたらクラウドへ逃がさず失敗すること
(4) 鍵を返さない・ログに出さない・変更が監査に残ること
根拠: 2026-12-03 利用者の決定（Mac mini＋ゲーム用 PC を足した実質 2 台の API サーバ。守る資料は自分の機械なら可）と、
設計案 ~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md の段 1〜2。
対象: feature:ai-gateway, api:POST /api/v1/inference-nodes, file:backend/app/models_mgmt/nodes.py, file:backend/app/models_mgmt/node_router.py
評価: 模擬の OpenAI 互換サーバ（別ポート）を立て、実際の httpx 経由で中継する。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.models_mgmt import node_router, nodes
from tests.conftest import CSRF_HEADERS


class Mock:
    """模擬のノード。振る舞いは属性で切り替える（モデル・busy・中断・落ちる・遅い・読み込み済み）。"""

    def __init__(self, models=("mock-m",), loaded=None, tls_cert=None, port=0):
        self.models = list(models)
        self.loaded = loaded
        self.busy = False
        self.mode = "ok"          # ok / abort_first / abort_mid / busy_503 / fail_500
        self.hits = 0
        self.seen_auth: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # noqa: D401
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                outer.seen_auth.append(self.headers.get("authorization", ""))
                if self.path == "/v1/models":
                    return self._json(200, {"object": "list", "data": [{"id": m} for m in outer.models]})
                if self.path == "/health":
                    if outer.busy:
                        return self._json(503, {"busy": True, "reason": "gaming"})
                    # ノードの代理は /health にも busy を返す（これを見て /status の loaded などを読む）
                    return self._json(200, {"status": "ok", "busy": False} if outer.loaded is not None else {"status": "ok"})
                if self.path == "/status":
                    body = {"busy": outer.busy, "reason": "gaming" if outer.busy else ""}
                    if outer.loaded is not None:
                        body["loaded"] = outer.loaded
                    return self._json(200, body)
                self._json(404, {})

            def do_POST(self):  # noqa: N802
                outer.hits += 1
                length = int(self.headers.get("content-length") or 0)
                payload = json.loads(self.rfile.read(length) or b"{}")
                if outer.mode == "fail_500":
                    return self._json(500, {"error": {"message": "boom"}})
                if outer.mode == "busy_503":
                    return self._json(503, {"error": {"code": "node_busy", "reason": "gaming"}})
                if not payload.get("stream"):
                    return self._json(200, {"choices": [{"message": {"content": "from-mock"}}]})
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.end_headers()
                if outer.mode == "abort_first":
                    self.wfile.write(b'data: {"error": {"code": "node_aborted", "reason": "gaming"}}\n\n')
                    return
                self.wfile.write(b'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n')
                self.wfile.flush()
                if outer.mode == "abort_mid":
                    import time as _t
                    _t.sleep(0.3)             # 最初の 1 塊がクライアントへ渡ってから中断する
                    self.wfile.write(b'data: {"error": {"code": "node_aborted", "reason": "gaming"}}\n\n')
                    return
                self.wfile.write(b"data: [DONE]\n\n")

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        scheme = "http"
        if tls_cert:
            import ssl as _ssl

            ctx = _ssl.SSLContext(_ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(tls_cert[0], tls_cert[1])
            self.server.socket = ctx.wrap_socket(self.server.socket, server_side=True)
            scheme = "https"
        self.url = f"{scheme}://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def mocks():
    made: list[Mock] = []

    def make(**kw):
        m = Mock(**kw)
        made.append(m)
        return m

    nodes.reset()
    node_router.reset()
    for n in nodes.list_nodes():
        nodes.delete(n["id"])
    yield make
    for n in nodes.list_nodes():
        nodes.delete(n["id"])
    nodes.reset()
    node_router.reset()
    for m in made:
        m.close()


def _register(mock, name, *, trust="home_lan", key="secret-key-1", on_demand=False, slots=2):
    node = nodes.create(name=name, base_url=mock.url, api_key=key, trust=trust, trust_ack=trust == "home_lan",
                        on_demand=on_demand, slots=slots)
    asyncio.run(nodes.probe(node))
    return nodes.get(node["id"])


@pytest.fixture(autouse=True)
def no_local(monkeypatch):
    """この機械にはそのモデルが無い（ノードだけが持つ）。ほかの候補を足したい試験は上書きする。"""
    monkeypatch.setattr(node_router, "_local_candidate", lambda model: None)


def _plan(model="mock-m", intent="chat", confidential=False):
    return node_router.plan_sync(model, intent, confidential)


def _run(plan, payload, confidential=False):
    return asyncio.run(node_router.dispatch(None, payload, plan, confidential=confidential))


def test_probe_reads_models_and_key_is_encrypted_and_hidden(mocks):
    m = mocks()
    node = _register(m, "alpha")
    assert node["models"] == ["mock-m"]
    raw = nodes._path().read_text()  # noqa: SLF001
    assert "secret-key-1" not in raw and node["key"] and node["key"] != "secret-key-1"
    view = nodes.view(node)
    assert "key" not in view and view["has_key"] is True and "secret-key-1" not in json.dumps(view)
    assert "Bearer secret-key-1" in m.seen_auth          # 鍵は中継の Authorization にだけ使う


def test_dispatch_relays_non_stream_and_stream(mocks):
    m = mocks()
    _register(m, "alpha")
    response = _run(_plan(), {"model": "mock-m", "messages": []})
    assert json.loads(response.body)["choices"][0]["message"]["content"] == "from-mock"

    async def stream():
        resp = await node_router.dispatch(None, {"model": "mock-m", "stream": True}, _plan(), confidential=False)
        body = b"".join([c async for c in resp.body_iterator])
        await resp.background()
        return body

    assert b"hello" in asyncio.run(stream())
    assert nodes.state("alpha").inflight == 0


def test_order_prefers_loaded_then_free_then_latency(mocks):
    a, b = mocks(loaded=[]), mocks(loaded=["mock-m"])
    _register(a, "a-avail")          # 置いてあるだけ（読み込んでいない）
    _register(b, "b-loaded")
    assert [c.id for c in _plan()][0] == "b-loaded"
    # 読み込み済みが埋まっているとき（空き枠 0）だけ、置いてあるだけのノードも選ぶ（切り替え費用つき）
    nodes.state("b-loaded").inflight = 2
    assert [c.id for c in _plan()][0] == "a-avail"
    nodes.state("b-loaded").inflight = 0
    # 切り替え中は避ける
    nodes.state("b-loaded").switching = True
    assert [c.id for c in _plan()][0] == "a-avail"


def test_sticky_and_intent_and_chat_main(mocks):
    a, b = mocks(), mocks()
    _register(a, "a")
    _register(b, "b")
    node_router._last_node["mock-m"] = "b"  # noqa: SLF001
    assert _plan()[0].id == "b"                       # 同じモデルが続く依頼は同じノードへ
    nodes.set_chat_main("a")
    assert _plan(intent="chat")[0].id == "a"          # チャットは主のノード
    nodes.state("a").inflight = 1                       # 主の最後の 1 枠は会話に残す
    assert _plan(intent="batch")[0].id == "b"


def test_failure_before_stream_goes_to_next_and_cooldown(mocks):
    bad, good = mocks(), mocks()
    _register(bad, "bad", slots=4)
    _register(good, "good", slots=1)
    nodes.state("good").stat.ema = 900.0
    bad.mode = "fail_500"
    response = _run(_plan(), {"model": "mock-m", "messages": []})
    assert json.loads(response.body)["choices"][0]["message"]["content"] == "from-mock"
    assert bad.hits == 1 and good.hits == 1
    assert nodes.state("bad").fails == 1
    nodes.report_failure(nodes.get("bad"), "again")     # 続けて失敗 → 外れる
    assert [c.id for c in _plan()] == ["good"]
    # 戻れば入れる（健康確認が成功すると cooldown を解く）
    bad.mode = "ok"
    asyncio.run(nodes.probe(nodes.get("bad")))
    assert {c.id for c in _plan()} == {"bad", "good"}


def test_all_down_fails_without_fallback(mocks):
    m = mocks()
    node = _register(m, "only")
    m.close()
    for _ in range(3):
        nodes.report_failure(node, "down")
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _plan()
    assert exc.value.status_code == 503


def test_busy_response_removes_node_immediately_and_probe_restores(mocks):
    game, other = mocks(), mocks()
    _register(game, "game", on_demand=True, slots=4)
    _register(other, "other", slots=1)
    nodes.state("other").stat.ema = 500.0
    game.mode = "busy_503"
    response = _run(_plan(), {"model": "mock-m", "messages": []})
    assert response.status_code == 200 and other.hits == 1
    st = nodes.state("game")
    assert st.busy and st.busy_reason == "gaming"
    assert [c.id for c in _plan()] == ["other"]       # 30 秒を待たず外れている
    # ゲームが終わって busy が外れる → 健康確認で戻る
    game.mode = "ok"
    asyncio.run(nodes.probe(nodes.get("game")))
    assert not nodes.state("game").busy and {c.id for c in _plan()} == {"game", "other"}


def test_health_probe_reads_busy_and_slow_game_pc(mocks, monkeypatch):
    game = mocks()
    node = _register(game, "game", on_demand=True)
    game.busy = True
    result = asyncio.run(nodes.probe(node))
    assert result["busy"] and nodes.state("game").busy_reason == "gaming"
    game.busy = False
    asyncio.run(nodes.probe(node))
    assert not nodes.state("game").busy
    monkeypatch.setattr(nodes, "SLOW_PROBE_MS", -1.0)    # 応答が遅すぎる = ゲーム中として外す（使えるときだけのノード）
    asyncio.run(nodes.probe(node))
    assert nodes.state("game").busy and nodes.state("game").busy_reason == "slow"


def test_unreachable_on_demand_node_is_removed_at_once(mocks):
    game = mocks()
    node = _register(game, "game", on_demand=True)
    game.close()
    asyncio.run(nodes.probe(node))
    assert nodes.state("game").healthy is False and not nodes.is_available(nodes.get("game"))


def test_abort_before_first_chunk_is_retried_and_after_is_not(mocks):
    game, other = mocks(), mocks()
    _register(game, "game", on_demand=True, slots=4)
    _register(other, "other", slots=1)
    nodes.state("other").stat.ema = 500.0

    async def stream(plan):
        resp = await node_router.dispatch(None, {"model": "mock-m", "stream": True}, plan, confidential=False)
        body = b"".join([c async for c in resp.body_iterator])
        await resp.background()
        return body

    game.mode = "abort_first"                          # 何も送る前の中断 → 次のノードへ振り直す
    body = asyncio.run(stream(_plan()))
    assert b"hello" in body and b"node_aborted" not in body and other.hits == 1
    assert nodes.state("game").busy

    game.mode = "abort_mid"                            # 送り始めた後の中断 → 再送せず「中断」を返す
    asyncio.run(nodes.probe(nodes.get("game")))
    nodes.state("other").inflight = 0
    node_router._last_node.clear()  # noqa: SLF001 - 寄せの記憶を外して game を先頭にする
    hits = other.hits
    body = asyncio.run(stream(_plan()))
    assert b"hello" in body and "中断".encode() in body and b"[DONE]" in body
    assert other.hits == hits                            # 再送していない
    assert nodes.state("game").busy


def test_hand_trust_conditions(mocks):
    base = {"id": "x", "base_url": "http://192.168.1.5:8080/v1", "trust": "home_lan", "key": "enc",
            "trust_confirmed_at": "2026-12-03T00:00:00"}
    assert nodes.effective_trust(base)[0] == "external"                                    # 平文 HTTP の LAN
    https = {**base, "base_url": "https://mac.lan:8080/v1"}
    assert nodes.effective_trust(https)[0] == "external"                                   # ピンも CA の検証も無い https は暗号化と数えない
    assert nodes.effective_trust({**https, "tls_fingerprint": "ab" * 32})[0] == "home_lan"   # ピン留めあり
    nodes.state("x").ca_verified = True                                                    # CA の検証つきの接続が成功した
    assert nodes.effective_trust(https)[0] == "home_lan"
    nodes.state("x").ca_verified = False
    assert nodes.effective_trust({**base, "base_url": "http://100.101.102.103:8080/v1"})[0] == "home_lan"   # Tailscale
    assert nodes.effective_trust({**base, "tunnel": "wireguard"})[0] == "home_lan"
    pinned = {**base, "base_url": "https://mac.lan/v1", "tls_fingerprint": "ab" * 32}
    assert nodes.effective_trust({**pinned, "key": ""})[0] == "external"      # 鍵なし
    assert nodes.effective_trust({**pinned, "trust_confirmed_at": ""})[0] == "external"
    assert nodes.effective_trust({**pinned, "trust": "external"})[0] == "external"


def test_promotion_needs_explicit_ack_and_changes_reset_it(mocks):
    m = mocks()
    with pytest.raises(nodes.NodeError):
        nodes.create(name="x", base_url=m.url, api_key="k", trust="home_lan", trust_ack=False)
    node = _register(m, "mac")
    assert nodes.effective_trust(node)[0] == "home_lan"
    updated, changed = nodes.update("mac", {"api_key": "new-key"})
    assert "trust_reset" in changed and nodes.effective_trust(updated)[0] == "external"
    with pytest.raises(nodes.NodeError):
        nodes.update("mac", {"trust": "home_lan"})
    updated, _ = nodes.update("mac", {"trust": "home_lan", "trust_ack": True}, username="souten")
    assert nodes.effective_trust(updated)[0] == "home_lan" and updated["trust_confirmed_by"] == "souten"


def test_protected_work_only_goes_to_hand_nodes_and_never_falls_back(mocks):
    hand, ext = mocks(), mocks()
    _register(hand, "hand")
    _register(ext, "ext", trust="external", key="")
    assert {c.id for c in _plan()} == {"hand", "ext"}
    assert [c.id for c in _plan(confidential=True)] == ["hand"]          # external は守る資料に使わない
    response = _run(_plan(confidential=True), {"model": "mock-m"}, confidential=True)
    assert response.status_code == 200 and ext.hits == 0
    for _ in range(3):
        nodes.report_failure(nodes.get("hand"), "down")                   # 手元が全部落ちた
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as exc:
        _plan(confidential=True)
    assert exc.value.status_code == 503 and "クラウド" in exc.value.detail
    assert ext.hits == 0                                                  # external へは回らない


def test_hand_judgement_for_destinations(mocks, monkeypatch):
    from app.models_mgmt import ai_gateway, parallel_slots
    from app.security import caller_tier

    hand, ext = mocks(models=("hand-m",)), mocks(models=("ext-m",))
    _register(hand, "hand")
    _register(ext, "ext", trust="external", key="")
    assert nodes.is_hand_url(hand.url + "/v1") and not nodes.is_hand_url(ext.url + "/v1")
    assert nodes.hand_serves("hand-m") and not nodes.hand_serves("ext-m")
    assert parallel_slots.is_local(hand.url + "/v1") and not parallel_slots.is_local("https://example.com/v1")
    # 登録のある宛先は loopback でも登録の区分で見る（external の登録は手元に数えない）
    assert caller_tier.hand_url(hand.url + "/v1") and not caller_tier.hand_url(ext.url + "/v1")
    assert caller_tier.hand_url("http://127.0.0.1:9/v1")      # 登録の無い loopback は従来どおり
    # 同じ名前が手元でないノードにもあれば、守る資料には通さない（取り違えを断つ）
    twin = mocks(models=("hand-m",))
    _register(twin, "twin", trust="external", key="")
    assert not nodes.hand_serves("hand-m")
    monkeypatch.setattr("app.models_mgmt.local_llm.list_instances", lambda **k: [])
    target = ai_gateway.AITarget(base_url="http://127.0.0.1:18765/api/v1/llm/v1", model="ext-m", gateway_managed=True)
    with pytest.raises(ai_gateway.AITargetUnavailable):
        ai_gateway.require_local_target(target)


def test_capacity_shape(mocks):
    m = mocks()
    _register(m, "alpha", slots=3)
    rows = nodes.capacity_remote()
    assert rows and set(rows[0]) == {"node_id", "trust", "kind", "models", "slots_total", "slots_busy", "latency_ms", "healthy", "provider"}
    row = rows[0]
    assert row["node_id"] == "alpha" and row["trust"] == "home_lan" and row["slots_total"] == 3 and row["healthy"] is True


def test_api_register_audit_and_no_key_leak(admin_client, mocks):
    from app.database import SessionLocal
    from app.models import AuditLog

    m = mocks()
    bad = admin_client.post("/api/v1/inference-nodes", headers=CSRF_HEADERS,
                            json={"name": "x", "base_url": "https://evil.example.com", "api_key": "k"})
    assert bad.status_code == 422
    nohome = admin_client.post("/api/v1/inference-nodes", headers=CSRF_HEADERS,
                               json={"name": "x", "base_url": m.url, "api_key": "k", "trust": "home_lan"})
    assert nohome.status_code == 422                         # 明示（trust_ack）が無い
    ok = admin_client.post("/api/v1/inference-nodes", headers=CSRF_HEADERS,
                           json={"name": "Mac", "base_url": m.url, "api_key": "topsecret", "kind": "mac",
                                 "trust": "home_lan", "trust_ack": True, "id": "mac"})
    assert ok.status_code == 201, ok.text
    assert "topsecret" not in ok.text and ok.json()["models"] == ["mock-m"] and ok.json()["status"] == "up"
    listing = admin_client.get("/api/v1/inference-nodes")
    assert "topsecret" not in listing.text and listing.json()["local"]["id"] == "local"
    assert admin_client.put("/api/v1/inference-nodes/settings", headers=CSRF_HEADERS,
                            json={"chat_main_node": "mac"}).json()["chat_main_node"] == "mac"
    assert admin_client.get("/api/v1/inference-nodes/capacity").json()["nodes"][0]["node_id"] == "local"
    assert admin_client.delete("/api/v1/inference-nodes/mac", headers=CSRF_HEADERS).status_code == 200
    db = SessionLocal()
    try:
        rows = db.query(AuditLog).filter(AuditLog.action.like("inference_node.%")).all()
    finally:
        db.close()
    actions = {r.action for r in rows}
    assert {"inference_node.create", "inference_node.delete", "inference_node.settings"} <= actions
    assert any(r.result == "denied" for r in rows)
    assert all("topsecret" not in (r.metadata_json or "") for r in rows)


def test_gateway_end_to_end_routes_to_node(admin_client, mocks):
    m = mocks()
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    admin_client.post("/api/v1/inference-nodes", headers=CSRF_HEADERS,
                      json={"name": "Mac", "base_url": m.url, "api_key": "k", "trust": "home_lan", "trust_ack": True, "id": "mac"})
    auth = {"Authorization": f"Bearer {key}"}
    models = admin_client.get("/api/v1/llm/v1/models", headers=auth).json()["data"]
    assert any(item["id"] == "mock-m" and item.get("node") == "mac" for item in models)
    reply = admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth,
                              json={"model": "mock-m", "messages": [{"role": "user", "content": "hi"}]})
    assert reply.status_code == 200 and reply.json()["choices"][0]["message"]["content"] == "from-mock"
    assert node_router.answering("other", "mock-m", 0) == "mac"          # 答えた機械の記録（ホームが、動いている作業の機械を描く）
    # 守る資料の要求（機密の印）は手元のノードへ。手元が落ちたらクラウドへ逃がさず 503
    conf = {**auth, "x-control-deck-confidential": "1"}
    assert admin_client.post("/api/v1/llm/v1/chat/completions", headers=conf, json={"model": "mock-m", "messages": []}).status_code == 200
    for _ in range(3):
        nodes.report_failure(nodes.get("mac"), "down")
    down = admin_client.post("/api/v1/llm/v1/chat/completions", headers=conf, json={"model": "mock-m", "messages": []})
    assert down.status_code == 503


def test_power_info_asleep_status_and_wake_hook(mocks):
    import pytest as _pt

    m = mocks()
    with _pt.raises(nodes.NodeError):                       # wol には MAC が要る
        nodes.create(name="x", base_url=m.url, api_key="k", power={"wake": "wol"})
    node = nodes.create(name="pc", base_url=m.url, api_key="k", on_demand=True,
                        power={"wake": "wol", "mac_address": "AA-BB-CC-DD-EE-FF", "can_suspend": True})
    power = nodes.view(node)["power"]
    assert power["mac_address"] == "aa:bb:cc:dd:ee:ff" and power["wake_timeout_s"] == 120 and power["wake_port"] == 9 and power["auto_wake"] is False and power["idle_suspend_min"] == 30
    assert nodes.local_view()["power"]["can_suspend"] is False          # この機械は眠らせない（固定）
    m.close()
    asyncio.run(nodes.probe(nodes.get("pc")))
    assert nodes.view(nodes.get("pc"))["status"] == "asleep"             # 応答なし＋起こせる
    assert [n["id"] for n in nodes.asleep_nodes("mock-m")] == ["pc"] or nodes.get("pc")["models"] == []
    assert asyncio.run(node_router.wake_asleep("mock-m", [node], "assistant")) is False   # auto_wake が切なら起こさない（実際の起こしは test_node_wake.py）


@pytest.fixture()
def selfsigned(tmp_path):
    """自己署名の証明書（ノードの代理が作るものの代わり）。(cert, key, sha256)"""
    import datetime
    import hashlib

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "node")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    cert_path, key_path = tmp_path / "c.pem", tmp_path / "k.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(cert_path), str(key_path), hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def test_requests_to_one_machine_share_connections(monkeypatch, selfsigned):
    """目的: 機械への頼みは、別々の操作でも同じ接続を使い回す（暗号化した通信のつなぎ直しを省く）。検査は弱めない。
    評価: 3 回の操作で、つなぐのは 1 回。証明書のピンか、許した宛先が変われば、前の接続は使わずにつなぎ直して確かめる。
    対象: file:backend/app/models_mgmt/nodes.py
    根拠: 2026-12-28 利用者「ゲートウェイを接続してそこをハブとして経由するように設計し、スループットを高速化すること」。"""
    import ssl

    from app.config import get_config
    from app.security import offline

    cert, key, fingerprint = selfsigned
    made = []

    async def answer(reader, writer):
        asked = 0
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            while await reader.readuntil(b"\r\n\r\n"):
                asked += 1
                made.extend([1] if asked == 1 else [])
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    async def go():
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=context)
        url = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"

        async def ask(pin):
            async with nodes.http_client({"id": "x", "tls_fingerprint": pin}, url) as client:
                return (await client.get(url)).text
        assert [await ask(fingerprint) for _ in range(3)] == ["ok"] * 3 and len(made) == 1
        with pytest.raises(Exception, match=nodes.PIN_MISMATCH):
            await ask("00" * 32)
        monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["192.168.1.0/24"])
        before = len(made)
        assert await ask(fingerprint) == "ok" and len(made) == before + 1
        node = {"id": "x", "tls_fingerprint": fingerprint, "linked": ["127.0.0.1"]}
        async with nodes.http_client(node, url) as client:
            assert (await client.get(url)).text == "ok" and len(made) == before + 2
        await asyncio.sleep(0.05)
        pools = nodes._transports[asyncio.get_running_loop()]
        assert len(pools) == 1                                      # 前の許しで開けた接続は、残さず閉じる
        monkeypatch.setattr(nodes, "_is_loopback", lambda _host: False)
        with offline.confidential_scope(True), pytest.raises(offline.ExternalResearchBlocked):
            await ask(fingerprint)
        server.close()
    asyncio.run(go())


def test_requests_given_up_on_the_way_do_not_fill_the_shared_connections():
    """寝た機械（つなぐのが終わらない）へ、時間切れでやめる頼みが重なっても、起きた後はすぐ通る（束に、空かない接続が残らない）。"""
    import httpcore

    async def answer(reader, writer):
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            while await reader.readuntil(b"\r\n\r\n"):
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")

    class Asleep(httpcore.AnyIOBackend):
        awake = False

        async def connect_tcp(self, *args, **kw):
            if not self.awake:
                await asyncio.sleep(60)
            return await super().connect_tcp(*args, **kw)

    async def go():
        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        url, line = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", Asleep()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(nodes, "_tcp_backend", lambda _node, _url: line)

            async def give_up():
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(0.02), nodes.http_client({"id": "x"}, url) as client:
                        await client.get(url)

            for _ in range(10):
                await asyncio.gather(*[give_up() for _ in range(nodes.MAX_CONNECTIONS + 30)])
            line.awake = True
            got = await asyncio.gather(*[nodes.http_client({"id": "x"}, url, timeout=5).get(url) for _ in range(nodes.MAX_CONNECTIONS)])
        assert {one.text for one in got} == {"ok"}
        server.close()
    asyncio.run(go())


def test_requests_given_up_while_the_answer_is_closing_do_not_fill_the_shared_connections():
    """起きている機械への頼みを、答えを閉じている瞬間に時間切れでやめても、接続も頼みも束に残らない。
    残ると、同時 8 本・8,000 回で 100 本が全部埋まり、その機械へは起動し直すまで 1 本も通らなかった（2026-12-28 の安全の確かめ。寝た機械の形は上の試験）。"""
    import random

    async def answer(reader, writer):
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            while await reader.readuntil(b"\r\n\r\n"):
                await asyncio.sleep(0.004)
                writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                await writer.drain()
        writer.close()

    async def go():
        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        url, dice = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", random.Random(7)

        async def give_up():
            for _ in range(250):                               # 直す前は、この数で 10 本を超えて残った
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(dice.random() * 0.01), nodes.http_client({"id": "x"}, url, timeout=5) as client:
                        await client.get(url)

        await asyncio.gather(*[give_up() for _ in range(8)])
        await asyncio.sleep(0.2)                               # 取り消された後に、後ろで閉じ終えるのを待つ
        [pool] = [transport._pool for transport in nodes._transports[asyncio.get_running_loop()].values()]
        assert pool._requests == [] and all(one.is_idle() or one.is_closed() for one in pool.connections)
        assert (await nodes.http_client({"id": "x"}, url, timeout=5).get(url)).text == "ok"
        server.close()
    asyncio.run(go())


def test_tls_pin_match_mismatch_and_unpinned_self_signed(mocks, selfsigned):
    cert, key, fingerprint = selfsigned
    m = mocks(tls_cert=(cert, key))
    # ピン留めが一致 → 通信できて、手元（home_lan）として扱える（コロン・大文字の表記も受ける）
    node = nodes.create(name="mac", base_url=m.url, api_key="k", trust="home_lan", trust_ack=True,
                        tls_fingerprint=fingerprint.upper())
    assert node["tls_fingerprint"] == fingerprint
    assert asyncio.run(nodes.probe(node))["ok"] and nodes.effective_trust(nodes.get("mac"))[0] == "home_lan"
    assert json.loads(_run(_plan(), {"model": "mock-m"}).body)["choices"]
    # 値を変えたら昇格は取り消され、合わないピンでは接続できず「証明書が違う」が状態に残る
    updated, changed = nodes.update("mac", {"tls_fingerprint": "00" * 32})
    assert "trust_reset" in changed and nodes.effective_trust(updated)[0] == "external"
    result = asyncio.run(nodes.probe(nodes.get("mac")))
    assert not result["ok"] and result["error"] == "証明書が違う" and nodes.state("mac").last_error == "証明書が違う"
    nodes.update("mac", {"trust": "home_lan", "trust_ack": True})
    assert nodes.effective_trust(nodes.get("mac"))[0] == "home_lan"       # ピンがあれば（設定上は）暗号化。実際の接続は毎回照合する
    assert nodes.view(nodes.get("mac"))["status"] in ("down", "cooldown", "unknown")
    for _ in range(3):
        nodes.report_failure(nodes.get("mac"), "x")
    from fastapi import HTTPException

    with pytest.raises(HTTPException):
        _plan(confidential=True)                                            # 合わないノードへ守る資料は行かない


def test_late_answer_of_the_old_address_does_not_touch_the_new_registration(mocks, monkeypatch):
    """目的: 宛先を変えた直後に、前の宛先の健康確認が遅れて成功しても、新しい登録の様子を「使える」にしないこと。
    根拠: 2027-01-02 全部の試験で、裏の健康確認が、証明書を変えた後の失敗を成功で上書きした。
    対象: feature:models, file:backend/app/models_mgmt/nodes.py。評価: 前の登録での確認は結果を捨て、新しい登録の失敗が残る。"""
    m = mocks()
    old = nodes.create(name="late", base_url=m.url, api_key="k")
    nodes.update("late", {"base_url": "http://127.0.0.1:9/v1"})
    nodes.report_failure(nodes.get("late"), "x")
    result = asyncio.run(nodes.probe(old))
    st = nodes.state("late")
    assert not result["ok"] and "登録が変わりました" in result["error"] and st.fails == 1 and st.healthy is not True


def test_unpinned_self_signed_https_is_not_hand(mocks, selfsigned):
    cert, key, _ = selfsigned
    m = mocks(tls_cert=(cert, key))
    node = nodes.create(name="selfsigned", base_url=m.url, api_key="k", trust="home_lan", trust_ack=True)
    result = asyncio.run(nodes.probe(node))
    assert not result["ok"]                                                 # CA で検証できない（検証は切らない）
    assert nodes.effective_trust(nodes.get("selfsigned"))[0] == "external"
    assert not nodes.is_hand_url(m.url + "/v1")


def test_ca_verified_https_is_hand(mocks):
    m = mocks()
    node = nodes.create(name="ca", base_url=m.url.replace("http://", "https://"), api_key="k", trust="home_lan", trust_ack=True)
    del node
    assert nodes.effective_trust({**nodes.get("ca"), "base_url": "https://mac.lan/v1"})[0] == "external"
    nodes.state("ca").ca_verified = True                                    # 健康確認が CA の検証つきで成功した状態
    assert nodes.effective_trust({**nodes.get("ca"), "base_url": "https://mac.lan/v1"})[0] == "home_lan"
