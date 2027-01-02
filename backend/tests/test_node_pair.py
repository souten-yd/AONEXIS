"""別の機械（ノードの代理）の 6 桁のペアリング（探す → 選ぶ → 6 桁 → 指紋 → つなぐ）の試験。

目的: 約束 controldeck-node-pair/1 の ControlDeck 側が、(1) 握手の証明書と応答の cert_sha256 が違えば中止する (2) 403・404・429 を分かる日本語で返す
  (3) 新しい鍵は保留（メモリ 10 分）に置き画面・応答・監査へ出さない (4) 「同じ」で登録（steamos は on_demand・ピン留めつき）→ confirm、confirm の失敗では登録を消す
  (5) 「違う」・期限切れでは登録しない (6) tailscale が無い・宛先が許可されていないときは探さず空で返す。
評価: 偽の代理（127.0.0.1 の自己署名 TLS の小さなサーバー。/pair/info・/pair・/pair/confirm）へ本物の通信路（検証なし TLS＋証明書の取得）で送り、
  届いた要求・登録の結果・監査を見る。実機・tailscale・本番の data には触れない。
根拠: 2026-12-19 利用者「登録を簡単に。6 桁の数字を入れるだけ」。同じ観点の試験は無い（test_node_ops は登録済みの代理の操作）。
対象: feature:inference-nodes, route:node-pair, file:backend/app/models_mgmt/node_pair.py, file:backend/app/models_mgmt/nodes_api.py
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import shutil
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.models_mgmt import node_pair, nodes
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

NEW_KEY = "new-agent-key-abcdef123456"


def _cert(tmp_path):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "node")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1)).not_valid_after(now + datetime.timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]), critical=False)
            .sign(key, hashes.SHA256()))
    cf, kf = tmp_path / "c.pem", tmp_path / "k.pem"
    cf.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    kf.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cf, kf, hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


class FakeAgent:
    def __init__(self, tmp_path) -> None:
        cf, kf, self.sha = _cert(tmp_path)
        self.seen: list[dict] = []
        self.pair_status = 200           # /pair の応答（200 / 403 / 404 / 429）
        self.confirm_status = 204
        self.reported_sha = self.sha     # 応答に入れる cert_sha256（違う値にすると割り込みを表す）
        self.profile = "steamos"
        self.role = "primary"
        self.network: dict | None = None   # 応答の network（None = 古い代理 0.4.x で、何も足さない）
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body=None):
                data = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                outer.seen.append({"m": "GET", "p": self.path})
                if self.path == "/pair/info":
                    return self._send(200, {"schema": "controldeck-node-pair/1", "name": "ゲーム PC", "kind": "linux", "profile": outer.profile,
                                            "version": "0.3.0", "pairing_open": True})
                self._send(404, {"error": "not_found"})

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}") if n else {}
                outer.seen.append({"m": "POST", "p": self.path, "body": body, "auth": self.headers.get("authorization")})
                if self.path == "/pair":
                    if outer.pair_status != 200:
                        return self._send(outer.pair_status, {"error": "bad_code"})
                    resp = {"api_key": NEW_KEY, "cert_sha256": outer.reported_sha, "node_id": "n1", "name": "ゲーム PC",
                            "kind": "linux", "profile": outer.profile, "version": "0.3.0", "client_id": "c-1", "role": outer.role}
                    if outer.network is not None:
                        resp["network"] = outer.network
                    return self._send(200, resp)
                if self.path == "/pair/confirm":
                    if self.headers.get("authorization") != f"Bearer {NEW_KEY}":
                        return self._send(401, {"error": "unauthorized"})
                    return self._send(outer.confirm_status, None if outer.confirm_status == 204 else {"error": "x"})
                self._send(404, {})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cf, kf)
        self.httpd.socket = ctx.wrap_socket(self.httpd.socket, server_side=True)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.host = f"127.0.0.1:{self.port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def paths(self):
        return [(s["m"], s["p"]) for s in self.seen]


@pytest.fixture()
def agent(mocks, tmp_path):  # noqa: F811
    node_pair.reset()
    a = FakeAgent(tmp_path)
    yield a
    a.close()
    node_pair.reset()


sanitize = node_pair.sanitize_network


def run(coro):
    return asyncio.run(coro)


def test_short_fingerprint_is_first_8_bytes():
    assert node_pair.short_fingerprint("ab" * 32) == ":".join(["AB"] * 8)


def test_discover_finds_agent_and_skips_disallowed(agent, monkeypatch):
    async def no_ts():
        return [], "missing"

    monkeypatch.setattr(node_pair, "tailscale_peers", no_ts)
    out = run(node_pair.discover([agent.host, "8.8.8.8", "bad host/x"]))
    assert out["tailscale"] == "missing" and out["tried"] == 1
    assert out["found"][0]["name"] == "ゲーム PC" and out["found"][0]["pairing_open"] is True and out["found"][0]["profile"] == "steamos"
    reasons = {s["host"] for s in out["skipped"]}
    assert "8.8.8.8" in reasons and len(out["skipped"]) == 2
    assert agent.paths() == [("GET", "/pair/info")]


def test_a_mac_finds_the_command_inside_the_app(monkeypatch, tmp_path):
    """Mac のアプリ版は、命令を PATH に置かない。それでも相手を探せる（2026-12-28 この Mac で見つからなかった）。"""
    from app.platforms import macos

    app = tmp_path / "Tailscale"
    app.write_text("#!/bin/sh\n")
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setitem(macos.APP_TOOLS, "tailscale", str(app))
    assert macos.MacPlatform().tool("tailscale") is None                # 動かせない物は使わない
    app.chmod(0o755)
    assert macos.MacPlatform().tool("tailscale") == str(app)
    assert macos.MacPlatform().tool("git") is None


def test_tailscale_missing_returns_empty(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert run(node_pair.tailscale_peers()) == ([], "missing")


def test_tailscale_reads_online_ipv4_only(monkeypatch, tmp_path):
    fake = tmp_path / "tailscale"
    fake.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps({"Peer": {
        "a": {"HostName": "pc", "Online": True, "TailscaleIPs": ["fd7a::1", "100.64.0.5"], "OS": "linux", "DNSName": "PC.example.ts.net."},
        "b": {"HostName": "off", "Online": False, "TailscaleIPs": ["100.64.0.6"]}}}) + "\nEOF\n")
    fake.chmod(0o755)
    monkeypatch.setattr(shutil, "which", lambda name: str(fake))
    peers, state = run(node_pair.tailscale_peers())
    assert state == "ok" and peers == [{"ip": "100.64.0.5", "name": "pc", "os": "linux", "dns": "pc.example.ts.net", "direct": ""}]


def test_pair_success_registers_pinned_node_and_confirms(agent):
    out = run(node_pair.start(agent.host, "123456"))
    assert out["fingerprint"] == node_pair.short_fingerprint(agent.sha) and NEW_KEY not in json.dumps(out)
    assert agent.seen[-1]["body"]["code"] == "123456" and nodes.list_nodes() == []      # 「同じ」までは登録しない
    node = run(node_pair.confirm(out["pending_id"], username="admin"))
    assert agent.paths() == [("POST", "/pair"), ("POST", "/pair/confirm")]
    assert agent.seen[-1]["auth"] == f"Bearer {NEW_KEY}"
    saved = nodes.get(node["id"])
    assert saved["tls_fingerprint"] == agent.sha and saved["on_demand"] is True and saved["kind"] == "linux"
    assert nodes.api_key_of(saved) == NEW_KEY and NEW_KEY not in json.dumps(nodes.view(saved))
    with pytest.raises(node_pair.PairError) as e:                   # 保留は 1 回きり
        run(node_pair.confirm(out["pending_id"]))
    assert e.value.status == 410


def test_role_and_client_id_are_saved_and_non_primary_cannot_manage(agent, admin_client):
    from tests.conftest import CSRF_HEADERS

    agent.role = "user"
    out = run(node_pair.start(agent.host, "123456"))
    assert out["role"] == "user"
    node = run(node_pair.confirm(out["pending_id"]))
    saved = nodes.get(node["id"])
    assert saved["pair_client_id"] == "c-1" and saved["pair_role"] == "user"
    remote = nodes.view(saved)["remote"]
    assert remote["role"] == "user" and remote["client_id"] == "c-1" and remote["can_manage"] is False and remote["manage_reason"]
    res = admin_client.post(f"/api/v1/inference-nodes/{node['id']}/power", headers=CSRF_HEADERS, json={"action": "reboot"})
    assert res.status_code == 403 and res.headers["X-Node-Op-Code"] == "not_primary"
    assert not any(p == "/control/power" for _, p in agent.paths())
    nodes.update(node["id"], {"name": "x"})
    assert nodes.get(node["id"])["pair_role"] == "user"          # 更新で役割は消えない


def test_primary_role_can_manage(agent):
    out = run(node_pair.start(agent.host, "123456"))
    node = run(node_pair.confirm(out["pending_id"]))
    assert nodes.view(nodes.get(node["id"]))["remote"]["can_manage"] is True


def test_non_steamos_is_not_on_demand(agent):
    agent.profile = "generic"
    out = run(node_pair.start(agent.host, "123456"))
    node = run(node_pair.confirm(out["pending_id"]))
    assert nodes.get(node["id"])["on_demand"] is False


def test_cert_mismatch_aborts_and_holds_nothing(agent):
    agent.reported_sha = "0" * 64
    with pytest.raises(node_pair.PairError) as e:
        run(node_pair.start(agent.host, "123456"))
    assert e.value.code == "cert_mismatch" and node_pair.pending_count() == 0 and nodes.list_nodes() == []


@pytest.mark.parametrize("status,code,word", [(403, "bad_code", "番号が違"), (404, "window_closed", "窓が開いていません"), (429, "rate_limited", "待って")])
def _net(*, wired=True, tailscale="100.64.0.5", wake=True, reason="", can_suspend=True):
    ifaces = [{"name": "wlan0", "mac": "11:22:33:44:55:66", "ipv4": "192.168.1.60/24", "broadcast": "192.168.1.255", "carrier": True, "wired": False, "speed": None}]
    if wired:
        ifaces.insert(0, {"name": "enp5s0", "mac": "AA:BB:CC:DD:EE:FF", "ipv4": "192.168.1.50/24", "broadcast": "192.168.1.255", "carrier": True, "wired": True, "speed": 1000})
    pw = {"interface": "enp5s0", "mac": "AA:BB:CC:DD:EE:FF", "broadcast": "192.168.1.255"} if wired and wake else None
    return {"interfaces": ifaces, "tailscale_ipv4": tailscale, "wol": [], "preferred_wake": pw, "preferred_wake_reason": reason,
            "power": {"can_suspend": can_suspend, "can_poweroff": True, "can_reboot": True, "mem_sleep": "deep"}}


def _register(agent, network):
    agent.network = network
    out = run(node_pair.start(agent.host, "123456"))
    assert out["network_reported"] is (network is not None) and "AA:BB" not in json.dumps(out)
    return nodes.get(run(node_pair.confirm(out["pending_id"]))["id"])


def test_old_agent_without_network_registers_with_empty_power(agent):
    node = _register(agent, None)
    assert node["power"]["wake"] == "none" and node["power"]["mac_address"] == "" and node["agent_power"] is None
    assert node["pair_auto"]["wake_reason"] == "network_not_reported" and node["pair_auto"]["network_reported"] is False
    assert node["base_url"].startswith(f"https://127.0.0.1:{agent.port}")


def test_wired_with_wake_fills_wol_from_network(agent):
    node = _register(agent, _net(tailscale=""))
    p = node["power"]
    assert (p["wake"], p["mac_address"], p["broadcast"], p["wake_port"], p["can_suspend"]) == ("wol", "aa:bb:cc:dd:ee:ff", "192.168.1.255", 9, False)
    assert node["agent_power"] == {"can_suspend": True, "can_poweroff": True, "can_reboot": True, "mem_sleep": "deep"}
    assert "power.mac_address" in node["pair_auto"]["fields"] and "aa:bb" not in json.dumps(node["pair_auto"]) and node["pair_auto"]["wake_interface"] == "enp5s0"


def test_wifi_only_gives_none_with_reason(agent):
    node = _register(agent, _net(wired=False, reason="wifi_only"))
    assert node["power"]["wake"] == "none" and node["pair_auto"]["wake_reason"] == "wifi_only" and "Wi-Fi" in node["pair_auto"]["wake_reason_text"]


def test_wakeup_disabled_and_unknown_reasons(agent):
    node = _register(agent, _net(wake=False, reason="wakeup_disabled"))
    assert node["power"]["wake"] == "none" and node["pair_auto"]["wake_reason"] == "wakeup_disabled"
    nodes.delete(node["id"])
    node_pair.reset()
    node = _register(agent, _net(wake=False, reason="something_new"))
    assert node["pair_auto"]["wake_reason"] == "unknown"


def test_address_prefers_tailscale_then_lan_and_respects_egress(agent, monkeypatch):
    item = {"host": ("127.0.0.1", 8791), "url": "https://127.0.0.1:8791", "name": "x", "kind": "linux", "profile": "", "network": sanitize(_net())}
    allowed = []

    def fake_check(host, port, *, chosen):
        assert chosen is False                             # 代理が知らせてきた住所は、管理者が選んだ物ではない
        allowed.append(host)
        if host != "100.64.0.5":
            raise node_pair.PairError(422, "destination_not_allowed", "x")
        return f"https://{host}:{port}"
    monkeypatch.setattr(node_pair, "check_destination", fake_check)
    assert node_pair.plan_registration(item)["base_url"] == "https://100.64.0.5:8791"
    item["network"] = sanitize(_net(tailscale=""))          # tailscale 無し: LAN の ipv4（検査に落ちれば、つないだ宛先のまま）
    assert node_pair.plan_registration(item)["base_url"] == "https://127.0.0.1:8791" and "192.168.1.50" in allowed


def test_lan_ipv4_used_when_no_tailscale(agent, monkeypatch):
    monkeypatch.setattr(node_pair, "check_destination", lambda h, p, *, chosen: f"https://{h}:{p}")
    item = {"host": ("127.0.0.1", 8791), "url": "https://127.0.0.1:8791", "name": "x", "kind": "linux", "profile": "", "network": sanitize(_net(tailscale=""))}
    assert node_pair.plan_registration(item)["base_url"] == "https://192.168.1.50:8791"
    item["network"] = sanitize(_net(wired=False, tailscale=""))
    assert node_pair.plan_registration(item)["base_url"] == "https://192.168.1.60:8791"


def test_bad_broadcast_falls_back_to_none_and_name_is_unique(agent):
    net = _net()
    net["preferred_wake"]["broadcast"] = "8.8.8.8"          # 外の宛先は WoL の検査（nodes.normalize_power）で断られる
    node = _register(agent, net)
    assert node["power"]["wake"] == "none" and node["pair_auto"]["wake_reason"] == "invalid"
    assert node_pair._unique_name("ゲーム PC") == "ゲーム PC-2"          # 同じ名前は -2


def test_api_confirm_audit_lists_field_names_without_mac(admin_client, agent):
    from tests.conftest import CSRF_HEADERS
    from sqlalchemy import select

    from app.database import SessionLocal
    from app.models import AuditLog

    agent.network = _net(tailscale="")
    url = "/api/v1/inference-nodes/pair"
    assert admin_client.post(f"{url}/info", headers=CSRF_HEADERS, json={"host": agent.host}).json()["found"]["pairing_open"] is True
    started = admin_client.post(f"{url}/start", headers=CSRF_HEADERS, json={"host": agent.host, "code": "654321"}).json()
    done = admin_client.post(f"{url}/confirm", headers=CSRF_HEADERS, json={"pending_id": started["pending_id"], "match": True})
    assert done.status_code == 200 and done.json()["pair_auto"]["wake"] == "wol" and done.json()["power"]["mac_address"] == "aa:bb:cc:dd:ee:ff"
    with SessionLocal() as db:
        meta = db.execute(select(AuditLog.metadata_json).where(AuditLog.action == "inference_node.pair_confirm")).scalars().all()[-1]
    assert "power.mac_address" in meta and "aa:bb:cc" not in meta.lower() and NEW_KEY not in meta


@pytest.mark.parametrize("status,code,word", [(403, "bad_code", "番号が違"), (404, "window_closed", "窓が開いていません"), (429, "rate_limited", "待って")])
def test_agent_refusals_become_japanese(agent, status, code, word):
    agent.pair_status = status
    with pytest.raises(node_pair.PairError) as e:
        run(node_pair.start(agent.host, "123456"))
    assert e.value.code == code and word in e.value.message and node_pair.pending_count() == 0


def test_confirm_failure_removes_registration(agent):
    agent.confirm_status = 500
    out = run(node_pair.start(agent.host, "123456"))
    with pytest.raises(node_pair.PairError) as e:
        run(node_pair.confirm(out["pending_id"]))
    assert e.value.code == "confirm_failed" and nodes.list_nodes() == []


def test_pending_expires_and_discard(agent, monkeypatch):
    out = run(node_pair.start(agent.host, "123456"))
    assert node_pair.discard(out["pending_id"]) and nodes.list_nodes() == []
    out = run(node_pair.start(agent.host, "123456"))
    real = node_pair.time.monotonic
    monkeypatch.setattr(node_pair, "time", SimpleNamespace(**{**vars(node_pair.time), "monotonic": lambda: real() + node_pair.PENDING_TTL + 1}))
    with pytest.raises(node_pair.PairError) as e:
        run(node_pair.confirm(out["pending_id"]))
    assert e.value.status == 410 and nodes.list_nodes() == []


def test_bad_inputs_and_disallowed_destination(agent):
    with pytest.raises(node_pair.PairError):
        run(node_pair.start(agent.host, "12345"))
    with pytest.raises(node_pair.PairError) as e:
        run(node_pair.start("8.8.8.8", "123456"))
    assert e.value.code == "destination_not_allowed"


def test_only_the_chosen_tailscale_address_needs_no_setting(agent):
    """Tailscale の住所は、設定に書いてなくてもつなげる。許すのは選んだ 1 つだけで、代理が知らせてきた別の住所・家の LAN は、設定で許した物だけ。
    根拠: 2026-12-28 利用者の Mac の設定に egress.lan_allowed_hosts が無く、最初の 1 回で必ず止まっていた。"""
    assert node_pair.check_destination("100.64.0.5", 8791) == "https://100.64.0.5:8791"
    for host, chosen in (("192.168.1.50", True), ("pc.local", True), ("100.64.0.5", False)):
        with pytest.raises(node_pair.PairError, match="Tailscale の住所"):
            node_pair.check_destination(host, 8791, chosen=chosen)
    item = {"host": ("100.64.0.7", 8791), "url": "https://100.64.0.7:8791", "name": "x", "kind": "linux", "profile": "", "network": sanitize(_net())}
    plan = node_pair.plan_registration(item)
    assert (plan["base_url"], plan["linked"]) == ("https://100.64.0.7:8791", ["100.64.0.7"])


def test_api_flow_and_audit_has_no_secrets(admin_client, agent):
    from tests.conftest import CSRF_HEADERS

    url = "/api/v1/inference-nodes/pair"
    found = admin_client.post(f"{url}/discover", headers=CSRF_HEADERS, json={"hosts": [agent.host]})
    assert found.status_code == 200 and found.json()["found"]
    bad = admin_client.post(f"{url}/start", headers=CSRF_HEADERS, json={"host": agent.host, "code": "12ab56"})
    assert bad.status_code == 422
    agent.pair_status = 403
    res = admin_client.post(f"{url}/start", headers=CSRF_HEADERS, json={"host": agent.host, "code": "654321"})
    assert res.status_code == 422 and res.headers["X-Pair-Code"] == "bad_code"
    agent.pair_status = 200
    started = admin_client.post(f"{url}/start", headers=CSRF_HEADERS, json={"host": agent.host, "code": "654321"}).json()
    assert NEW_KEY not in json.dumps(started)
    done = admin_client.post(f"{url}/confirm", headers=CSRF_HEADERS, json={"pending_id": started["pending_id"], "match": True})
    assert done.status_code == 200 and done.json()["has_key"] is True and NEW_KEY not in done.text
    again = admin_client.post(f"{url}/start", headers=CSRF_HEADERS, json={"host": agent.host, "code": "111111"})
    assert again.status_code == 409
    from app.models import AuditLog  # noqa: PLC0415
    from app.database import SessionLocal  # noqa: PLC0415

    with SessionLocal() as db:
        text = " ".join(f"{r.action} {r.metadata_json}" for r in db.query(AuditLog).filter(AuditLog.action.like("inference_node.pair%")).all())
    assert "pair_start" in text and "pair_confirm" in text and NEW_KEY not in text and "654321" not in text


# 代理の約束の見本（ControlDeckNode の tests/contract_examples.json の写し）の network を、そのまま読めること。
# 根拠: 2026-12-19 に代理 0.5.0 の実際の名前（wake_issue・sleep_type・logind の yes/no）と、ControlDeck 側の読み方が食い違っていた。
def test_sanitize_network_reads_agent_contract_example():
    import json
    from pathlib import Path
    from app.models_mgmt import node_pair
    ex = json.loads((Path(__file__).parent / "fixtures" / "node_agent_contract.json").read_text(encoding="utf-8"))
    net = node_pair.sanitize_network(ex["pair_ok"]["network"])
    assert net["preferred_wake"]["mac"] == ex["pair_ok"]["network"]["preferred_wake"]["mac"]
    assert net["power"]["can_suspend"] is True and net["power"]["can_poweroff"] is True
    assert net["power"]["mem_sleep"] == "deep"
    for code in ex["network_wake_issues"]:
        assert code in node_pair.WAKE_REASONS, f"代理の wake_issue の符号 {code} に、画面の説明がありません"
    raw = dict(ex["pair_ok"]["network"], preferred_wake=None, wake_issue="no_carrier", power={"can_suspend": "challenge"})
    net2 = node_pair.sanitize_network(raw)
    assert net2["wake_reason"] == "no_carrier" and net2["power"]["can_suspend"] is False
