"""6 桁で AONEXIS どうしをつなぐ、つなぐ側（docs/connect-machines.md）。

目的: 相手の画面に出た番号を 1 回入れるだけで、機械の登録（自分の機械）・貸し借りの許可・起こし方まで済むこと。前に手で登録した同じ宛先は入れ直しになること。
  途中のどこで失敗しても、こちらの登録と許可が元のままで、相手にもやめると伝わること。番号の見える道へは、送る前に断ること。
評価: 約束どおりに答える偽の相手（127.0.0.1 の HTTP。形は test_link_offer が本物で確かめる物と同じ）へ、本物の通信路で送り、届いた要求・登録・許可の記録・監査を見る。
  実機・tailscale・電源には触れない。2 台の本物どうしは ~/ControlDeck/lend-test/link.py（この機械だけの試し）で確かめる。
対象: feature:inference-nodes, file:backend/app/link/join.py, file:backend/app/models_mgmt/node_pair.py, file:backend/app/models_mgmt/node_ops.py,
  file:backend/app/models_mgmt/nodes_api.py, api:POST /api/v1/inference-nodes/pair/link, api:POST /api/v1/inference-nodes/pair/discover
根拠: 2026-12-28 利用者「2 台を結ぶ最初の一歩が難しい」。同じ観点の試験は無い（test_node_pair は代理との 6 桁、test_addon_borrowing は許可をもらった後）。
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpcore
import pytest

from app.addons import lending, remote
from app.link import join, offer
from app.models_mgmt import node_ops, node_pair, nodes
from app.security.permits import digest
from tests.conftest import CSRF_HEADERS, only_in
from tests.test_addon_lending import audits
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

CODE, KEY, SECRET = "482913", "cdk-only-for-this-machine.link", "secret-value-for-the-lend"
API = "/api/v1/inference-nodes"
NETWORK = {"interfaces": [{"name": "eth0", "mac": "aa:bb:cc:dd:ee:ff", "ipv4": "192.168.1.8", "broadcast": "192.168.1.255", "wired": True, "carrier": True}],
           "preferred_wake": {"interface": "eth0", "mac": "aa:bb:cc:dd:ee:ff", "broadcast": "192.168.1.255"}, "wake_issue": "",
           "power": {"can_suspend": "yes", "can_poweroff": "no"}}


class Lender:
    """約束どおりに答える相手の AONEXIS。answer で、口ごとの答えを差し替える（(状態, 本文) か、切る＝None）。"""

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, dict, dict]] = []
        self.answer: dict[tuple[str, str], list] = {}
        self.moved = ""                # 書けば、何を聞かれても、そこへ移そうとする
        self.knows: list[str] = []     # 前に渡して、相手が確定した秘密の値（のハッシュ）
        self.given = {"schema": "aonexis-link/1", "name": "推論 PC", "os": "linux", "version": "0.468.0", "api_key": KEY, "secret": SECRET,
                      "borrower_id": "b" * 32, "instance_id": "pc-instance-0001", "network": NETWORK}
        self.mark = offer.instance_of(self.given["instance_id"])
        self.node = {"schema": "node-status/1", "node": {"name": "pc", "kind": "controldeck", "version": "0.468.0"}, "busy": False,
                     "server": {"loaded": ["big-model"], "available": ["big-model"], "slots": {"total": 1, "in_use": 0}},
                     "models": [{"id": "big-model", "kind": "chat", "loaded": True}], "power": {"can_suspend": True, "can_poweroff": False}, "in_use": []}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _do(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                path = self.path.replace("/api/v1", "", 1)
                outer.seen.append((self.command, path, json.loads(raw) if raw else {}, dict(self.headers)))
                if outer.moved:
                    self.send_response(307)
                    self.send_header("location", outer.moved)
                    self.send_header("content-length", "0")
                    return self.end_headers()
                said = outer.answer.get((self.command, path))
                answer = said.pop(0) if said else outer.usual(self.command, path)
                if answer is None:
                    return self.connection.close()
                data = json.dumps(answer[1], ensure_ascii=False).encode() if answer[0] != 204 else b""
                self.send_response(answer[0])
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _do

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"
        self.base = f"http://{self.host}/api/v1/llm/v1"

    def usual(self, method: str, path: str):
        known: list[str] = []
        if (method, path) == ("PUT", "/llm/v1/lend/borrowers/me"):
            sent, secret = self.seen[-1][2]["known"], self.given["secret"]
            known = [lending.proof(old, secret, "lender") for old in self.knows if lending.proof(old, secret, "borrower") in sent]
            self.knows.append(digest(secret))
        me = {"known": known, "state": "approved", "code": "", "addons": ["media-forge"], "teams": True, "work": True, "desk": True, "shell": True, "power": True, "lender": {"name": "pc", "version": "0.468.0"}}
        return {("GET", "/link/info"): (200, {"schema": "aonexis-link/1", "name": "推論 PC", "os": "linux", "version": "0.468.0", "instance": self.mark, "open": True}),
                ("POST", "/link/pair"): (200, self.given), ("PUT", "/llm/v1/lend/borrowers/me"): (200, me), ("GET", "/llm/v1/lend/borrowers/me"): (200, me),
                ("DELETE", "/llm/v1/lend/borrowers/me"): (204, None), ("GET", "/llm/v1/models"): (200, {"object": "list", "data": [{"id": "big-model"}]}),
                ("GET", "/llm/v1/node"): (200, self.node), ("POST", "/llm/v1/lend/power"): (202, {"accepted": True})}.get((method, path), (404, {"detail": "無い"}))

    def did(self, method: str) -> list[str]:
        return [path for one, path, _, _ in self.seen if one == method]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture()
def pc(mocks, admin_client, monkeypatch):  # noqa: F811
    async def no_peers():
        return [], "missing"

    monkeypatch.setattr(node_pair, "tailscale_peers", no_peers)
    only_in(monkeypatch, join, "asyncio", sleep=lambda _s, real=asyncio.sleep: real(0))
    node_ops.reset()
    lender = Lender()
    lender.client = admin_client
    yield lender
    lender.close()
    node_ops.reset()


def press(pc, code: str = CODE, **more):
    return pc.client.post(f"{API}/pair/link", json={"host": pc.host, "code": code, "trust_ack": True, **more}, headers=CSRF_HEADERS)


def denied(response, status: int, code: str) -> str:
    assert (response.status_code, response.headers.get("X-Pair-Code")) == (status, code), response.text
    return response.json()["detail"]


def test_one_number_does_everything(pc):
    """番号 1 つで、自分の機械としての登録・許可・起こし方・モデルの一覧まで済む。鍵・番号・秘密の値は、答えにも監査にも出ない。"""
    response = press(pc)
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["name"], body["base_url"], body["kind"], body["effective_trust"], body["status"]) == ("推論 PC", pc.base, "linux", "home_lan", "up")
    assert body["models"] == ["big-model"] and body["homehub_suggest"] == ""
    assert (body["power"]["wake"], body["power"]["mac_address"], body["power"]["broadcast"]) == ("wol", "aa:bb:cc:dd:ee:ff", "192.168.1.255")
    assert body["pair_auto"]["wake"] == "wol" and body["pair_auto"]["wake_interface"] == "eth0"
    assert body["agent_power"]["can_suspend"] is True and body["agent_power"]["can_poweroff"] is False
    [node] = nodes.list_nodes()
    assert nodes.api_key_of(node) == KEY
    row = remote.permission(node)
    assert (row["state"], row["allows"]) == ("approved", {"teams": True, "work": True, "desk": True, "shell": True, "power": True}) and remote.keystore.unseal(row["secret"]) == SECRET

    [(_, _, sent, headers)] = [one for one in pc.seen if one[1] == "/link/pair"]
    assert sent == {"code": CODE, "name": sent["name"], "instance_id": remote._instance_id(), "back": False} and sent["name"]
    assert "authorization" not in {name.lower() for name in headers}
    kept = response.text + json.dumps(audits("inference_node.link"), ensure_ascii=False) + remote._path().read_text() + nodes._path().read_text()
    assert not any(value in kept for value in (CODE, KEY, SECRET))


def test_the_machine_is_shown_with_the_agents(pc):
    """「機械を追加」の一覧に、AONEXIS だけの機械も出る。入れ直しになる物は、それと分かる。"""
    def find(*hosts):
        return pc.client.post(f"{API}/pair/discover", json={"hosts": list(hosts)}, headers=CSRF_HEADERS).json()

    [found] = find(pc.host)["found"]
    assert found == {"via": "aonexis", "host": pc.host, "label": "", "name": "推論 PC", "kind": "linux", "profile": "", "version": "0.468.0",
                     "pairing_open": True, "registered": False, "registered_as": "", "relink": False, "off": False, "instance": pc.mark, "lent": None}
    pc.answer["GET", "/link/info"] = [(200, {"schema": "aonexis-link/1", "name": "推論 PC", "open": False})]
    look = pc.client.post(f"{API}/pair/info", json={"host": pc.host, "via": "aonexis"}, headers=CSRF_HEADERS).json()["found"]
    assert look["pairing_open"] is False
    press(pc)
    assert find(pc.host)["found"][0]["relink"] is True
    pc.answer["GET", "/link/info"] = [(200, "AONEXIS ではない何か")]
    assert find(pc.host)["found"] == []
    pc.answer["GET", "/link/info"] = [(403, {"detail": {"code": "link_insecure", "message": "x"}})]
    told = find(pc.host)
    assert told["found"] == [] and "暗号化されていない" in told["skipped"][0]["reason"] and "Tailscale" in told["skipped"][0]["reason"]


def test_a_peer_is_looked_for_in_every_way_it_can_answer(pc, monkeypatch):
    """Tailscale の相手は、代理（8791）・AONEXIS の番号（8765）・`tailscale serve` の https の名前を見る。両方で答えた 1 台は、1 行にする。
    AONEXIS がこの機械の中だけで待ち、`tailscale serve` で出している機械（利用者の Mac）は、https でしか答えない。"""
    asked, row = [], {"via": "aonexis", "instance": "same"}

    async def peers():
        return [{"ip": "100.64.0.5", "name": "pc", "os": "linux", "dns": "pc.example.ts.net"}], "ok"

    async def agent(host, port, label):
        asked.append((host, port, label))

    async def ours(text, label="", address=""):
        asked.append((text, label, address))
        return ({**row, "host": text}, "") if label else (None, join.INSECURE)

    monkeypatch.setattr(node_pair, "tailscale_peers", peers)
    monkeypatch.setattr(node_pair, "_info", agent)
    monkeypatch.setattr(join, "look", ours)
    told = asyncio.run(node_pair.discover(["https://pc.lan", "100.64.0.5", "192.168.1.8"]))
    assert sorted(map(str, asked)) == sorted(map(str, [("100.64.0.5", 8791, "pc"), ("100.64.0.5", "pc", ""), ("https://pc.example.ts.net", "pc", "100.64.0.5"),
                                                       ("https://pc.lan", "", ""), ("192.168.1.8", "", "")]))
    assert told["found"] == [{**row, "host": "100.64.0.5"}]
    assert {one["host"]: one["reason"] for one in told["skipped"]} == {"https://pc.lan": join.INSECURE, "192.168.1.8": join.INSECURE}      # 同じ宛先の理由は 1 つだけ


class Wire:
    """外への TCP の行き先を記録し、許した住所だけを、この機械の中の偽の相手へつなぐ（検査・方針・HTTP は本物）。"""

    def __init__(self, monkeypatch, **to: str) -> None:
        self.went: list[tuple[str, int]] = []
        self.to = {address.replace("_", "."): host for address, host in to.items()}
        real = httpcore.AnyIOBackend.connect_tcp

        async def connect(backend, host, port, **kw):
            if host != "127.0.0.1":
                self.went.append((host, port))
                if host not in self.to:
                    raise httpcore.ConnectError("届かない")
                port = int(self.to[host].rsplit(":", 1)[1])
            return await real(backend, "127.0.0.1", port, **kw)

        monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)


def names(monkeypatch, answers: dict[str, list[str]]) -> list[str]:
    """名前の向き先を決める。引いた名前を記録する。"""
    looked: list[str] = []

    def look_up(host, *_a, **_kw):
        looked.append(host)
        if host not in answers:
            raise OSError("無い名前")
        return [(2, 1, 6, "", (address, 0)) for address in answers[host]]

    monkeypatch.setattr(nodes.socket, "getaddrinfo", look_up)
    return looked


def to_tailnet(pc, host: str = "100.64.0.5"):
    return pc.client.post(f"{API}/pair/link", json={"host": host, "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS)


def test_no_setting_is_needed_and_only_this_machine_is_allowed(pc, monkeypatch):
    """設定（egress.lan_allowed_hosts）が空でも、Tailscale の住所へつながる。許すのは、その機械との通信だけ。登録を消す・宛先を変えると、許しも消える。
    根拠: 2026-12-28 利用者の Mac の設定にこの行が無く、最初の 1 回で必ず「許可されていない宛先」で止まっていた。"""
    from app.config import get_config
    from app.web_collector import egress

    assert get_config().egress.lan_allowed_hosts == []
    wire = Wire(monkeypatch, **{"100_64_0_5": pc.host})
    body = to_tailnet(pc).json()
    assert (body["name"], body["base_url"], body["effective_trust"], body["status"]) == ("推論 PC", "http://100.64.0.5:8765/api/v1/llm/v1", "home_lan", "up")
    assert set(wire.went) == {("100.64.0.5", 8765)} and get_config().egress.lan_allowed_hosts == []
    [node] = nodes.list_nodes()
    assert node["linked"] == ["100.64.0.5"] and nodes.node_for_url(node["base_url"])["id"] == node["id"]

    def refuses(policy, host, port):
        with pytest.raises(egress.EgressRejected):
            asyncio.run(egress.resolve_public(host, port, policy))

    refuses(egress.configured_lan_policy(), "100.64.0.5", 8765)                              # ワークフロー・通知・Web の読み取りの方針は、そのまま
    for host, port in (("100.64.0.6", 8765), ("100.64.0.5", 22), ("8.8.8.8", 8765), ("127.0.0.1", 8765), ("169.254.169.254", 8765)):
        refuses(nodes._policy(node, node["base_url"]), host, port)                             # この機械との通信も、選んだ住所と番号のほかへは出ない
    with pytest.raises(ValueError):
        nodes.normalize_url("http://100.64.0.5:8765")                                           # 手で登録する口は、今までどおり設定が要る

    changed = pc.client.patch(f"{API}/{node['id']}", json={"base_url": "http://100.64.0.6:8765/api/v1/llm/v1"}, headers=CSRF_HEADERS)
    assert changed.status_code == 422 and nodes.get(node["id"])["linked"] == ["100.64.0.5"]
    assert pc.client.patch(f"{API}/{node['id']}", json={"base_url": node["base_url"], "name": "名前だけ"}, headers=CSRF_HEADERS).status_code == 200
    nodes.update(node["id"], {"base_url": pc.base})
    assert nodes.get(node["id"])["linked"] == []
    nodes.delete(node["id"])
    assert nodes.node_for_url(node["base_url"]) is None


def test_the_name_cannot_lead_somewhere_else_later(pc, monkeypatch):
    """https の名前の向き先は、つなぐ時に 1 回だけ決める。後から DNS を付け替えられても、決めた住所のほかへは行かない。内部の住所が混ざる名前は、初めから受けない。"""
    answers = {"pc.example.com": ["100.64.0.5"], "mixed.example.com": ["100.64.0.5", "127.0.0.1"], "meta.example.com": ["169.254.169.254"],
               "mapped.example.com": ["::ffff:127.0.0.1"]}
    looked = names(monkeypatch, answers)
    root, addresses = asyncio.run(join._place("https://pc.example.com"))
    assert (root, addresses, looked) == ("https://pc.example.com", ["100.64.0.5"], ["pc.example.com"])
    node = nodes.create(name="pc", base_url=root + "/api/v1/llm", api_key=KEY, trust="home_lan", trust_ack=True, linked=addresses, node_id="pc")

    wire = Wire(monkeypatch)
    for moved in ("127.0.0.1", "169.254.169.254", "192.168.1.1", "203.0.113.7"):
        answers["pc.example.com"] = [moved]
        asyncio.run(nodes.probe(node))
        assert asyncio.run(nodes.machine_alive(node, 1)) is False
    assert set(wire.went) == {("100.64.0.5", 443)} and looked == ["pc.example.com"]
    for name in ("mixed", "meta", "mapped", "nowhere"):
        with pytest.raises(node_pair.PairError) as refused:
            asyncio.run(join._place(f"https://{name}.example.com"))
        assert refused.value.code == "bad_address"
    assert asyncio.run(join._place("https://192.168.1.8:8443")) == ("https://192.168.1.8:8443", ["192.168.1.8"])       # 家の LAN でも、https なら番号は見えない


def test_a_redirect_is_not_followed(pc, monkeypatch):
    """つないだ機械が、別の宛先へ移そうとしても、ついて行かない。"""
    wire = Wire(monkeypatch, **{"100_64_0_5": pc.host})
    assert to_tailnet(pc).status_code == 200
    [node] = nodes.list_nodes()
    seen = len(pc.seen)
    pc.moved = "http://192.168.1.1:8765/api/v1/llm/v1/models"
    asyncio.run(nodes.probe(node))
    assert set(wire.went) == {("100.64.0.5", 8765)} and len(pc.seen) > seen and nodes.view(node)["last_error"].endswith("HTTP 307 を返しました")


def test_the_tailscale_name_works_even_if_it_cannot_be_looked_up(pc, monkeypatch):
    """Tailscale の名前は、この機械の DNS で引けなくても、Tailscale が教える住所でつなぐ。"""
    async def peers():
        return [{"ip": "100.64.0.5", "name": "pc", "os": "linux", "dns": "pc.example.ts.net"}], "ok"

    looked = names(monkeypatch, {})
    monkeypatch.setattr(node_pair, "tailscale_peers", peers)
    assert asyncio.run(join._place("https://pc.example.ts.net")) == ("https://pc.example.ts.net", ["100.64.0.5"]) and looked == []


def test_the_same_machine_at_a_new_address_is_not_a_second_one(pc, monkeypatch):
    """住所を変えてつなぎ直しても、2 台目にしない。名前は残り、許す住所は新しい方だけになる。"""
    Wire(monkeypatch, **{"100_64_0_5": pc.host, "100_64_0_6": pc.host})
    first = to_tailnet(pc).json()
    nodes.update(first["id"], {"name": "わたしの PC"})
    assert to_tailnet(pc, "100.64.0.6").status_code == 200
    [node] = nodes.list_nodes()
    assert (node["id"], node["name"], node["base_url"], node["linked"], node["trust"]) == (
        first["id"], "わたしの PC", "http://100.64.0.6:8765/api/v1/llm/v1", ["100.64.0.6"], "home_lan")


def test_a_machine_that_only_claims_to_be_the_same_is_a_second_one(pc, monkeypatch):
    """見分け（instance_id）は、つないだことのある機械ならだれでも言える。前の許可を知らない機械は、前の登録の名前・宛先・鍵を書き換えられない。
    こちらの印をそのまま返しても、知っていることにはならない。"""
    Wire(monkeypatch, **{"100_64_0_5": pc.host, "100_64_0_6": pc.host})
    first = to_tailnet(pc).json()
    kept, lent = nodes.get(first["id"]), remote.permission(nodes.get(first["id"]))
    pc.knows, usual = [], pc.usual

    def echo(method, path):
        status, body = usual(method, path)
        return status, {**body, "known": pc.seen[-1][2]["known"]} if method == "PUT" else body

    pc.usual = echo
    pc.given = {**pc.given, "api_key": "k" * 24, "secret": "s" * 43}
    second = to_tailnet(pc, "100.64.0.6")
    assert second.status_code == 200 and second.json()["id"] != first["id"]
    after = nodes.get(first["id"])
    assert {key: after[key] for key in ("base_url", "linked", "name", "key")} == {key: kept[key] for key in ("base_url", "linked", "name", "key")}
    assert remote.permission(after) == lent and nodes.api_key_of(after) == KEY


def test_a_removed_registration_is_not_revived_by_another_machine_of_the_same_name(pc, monkeypatch):
    """登録を消した機械の許可の控えが残っていても、同じ番号で作り直した別の登録を、その機械の物にしない。"""
    Wire(monkeypatch, **{"100_64_0_5": pc.host, "100_64_0_6": pc.host})
    first = to_tailnet(pc).json()
    nodes.delete(first["id"])
    other = nodes.create(name=first["name"], base_url="http://100.64.0.7:8000/v1", api_key="another-key", node_id=first["id"], linked=["100.64.0.7"])
    again = to_tailnet(pc, "100.64.0.6")
    assert again.status_code == 200 and again.json()["id"] != other["id"]
    assert nodes.get(other["id"])["base_url"] == "http://100.64.0.7:8000/v1"


def test_the_number_is_never_sent_over_a_path_that_can_be_read(pc, monkeypatch):
    """平文の LAN へは、番号を送る前に断る（相手が断っても、送った番号は見えてしまう）。設定で許してあっても同じ。"""
    from app.config import get_config

    wire, _ = Wire(monkeypatch), names(monkeypatch, {"pc": ["192.168.1.8", "100.64.0.5"], "pc.lan": ["192.168.1.8"]})
    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["192.168.1.0/24", "pc.lan"])
    for host in ("192.168.1.8", "pc.lan", "8.8.8.8", "http://192.168.1.8"):
        said = to_tailnet(pc, host)
        assert (said.status_code, said.headers["X-Pair-Code"]) in ((422, "link_insecure"), (422, "bad_host")), host
    denied(to_tailnet(pc, "https://example.com/x"), 422, "bad_address")
    denied(to_tailnet(pc, "https://[broken"), 422, "bad_address")
    assert wire.went == [] and nodes.list_nodes() == []
    assert asyncio.run(join._place("pc")) == ("http://100.64.0.5:8765", ["100.64.0.5"])          # Tailscale の相手の名前なら、住所にしてつなぐ


def test_the_user_must_agree_and_be_an_administrator(pc):
    for body in ({"host": pc.host, "code": CODE}, {"host": pc.host, "code": CODE, "trust_ack": False}, {"host": pc.host, "code": "12345", "trust_ack": True}):
        assert pc.client.post(f"{API}/pair/link", json=body, headers=CSRF_HEADERS).status_code == 422
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_alerts import _ensure_viewer

    _ensure_viewer()
    viewer = TestClient(app)
    viewer.post("/api/v1/auth/login", json={"username": "ro", "password": "viewer-pass-123"}, headers=CSRF_HEADERS)
    assert viewer.post(f"{API}/pair/link", json={"host": pc.host, "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS).status_code == 403
    assert pc.seen == []


def test_the_other_machine_can_refuse(pc):
    """相手の断りは、そのままの理由で出す。こちらには何も残さず、鍵ももらっていないので、やめるとも言わない。"""
    for status, code, words in ((403, "bad_code", "番号が違います"), (409, "window_closed", "「つなぐ」を押して"), (429, "too_many_tries", "続けて試しすぎ")):
        pc.answer["POST", "/link/pair"] = [(status, {"detail": {"code": code, "message": words}})]
        assert words in denied(press(pc), status, code)
    pc.answer["POST", "/link/pair"] = [(404, {"detail": "Not Found"})]
    assert "更新" in denied(press(pc), 409, "link_unsupported")
    pc.answer["POST", "/link/pair"] = [(200, {**pc.given, "api_key": ""})]
    denied(press(pc), 502, "bad_answer")
    pc.answer["POST", "/link/pair"] = [None]
    denied(press(pc), 502, "unreachable")
    assert nodes.list_nodes() == [] and pc.did("DELETE") == [] and audits("inference_node.link")[-1][1] == "denied"


@pytest.mark.parametrize("broken, status, words", [([(500, {})], 502, "終えられません"), ([None, None, None], 502, "切れました"),
                                                   ([(401, {"detail": "鍵が違います"})], 409, "相手の機械で、つなぐのをやめました")])
def test_a_failure_on_the_way_leaves_nothing(pc, broken, status, words):
    """相手が確定できなければ、登録も許可も作らず、相手にもやめると伝える。"""
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = broken
    said = denied(press(pc), status, "confirm_failed")
    assert words in said and "前のまま" in said
    assert nodes.list_nodes() == [] and not (remote.load().get("machines") or {})
    assert pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"]


def test_a_short_cut_is_tried_again(pc):
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = [None]
    assert press(pc).status_code == 200 and pc.did("PUT") == ["/llm/v1/lend/borrowers/me"] * 2 and pc.did("DELETE") == []


def test_a_failure_to_register_is_told_to_the_other_side(pc, monkeypatch):
    """相手が確定した後でも、こちらで登録できなければ、相手の許可を捨ててもらう。"""
    def full(**_kw):
        raise nodes.NodeError("登録できるのは 16 台までです")

    monkeypatch.setattr(nodes, "create", full)
    assert "16 台" in denied(press(pc), 422, "register_failed")
    assert pc.did("PUT") == pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"] and nodes.list_nodes() == []


def test_stopping_on_the_way_leaves_nothing(pc, monkeypatch):
    """待っている途中で取り消されても（本体の停止など）、半端な登録を残さない。"""
    async def go():
        started = asyncio.Event()

        async def forever(*_a):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(join, "_settle", forever)
        task = asyncio.create_task(join.link(pc.host, CODE))
        async with asyncio.timeout(20):
            await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert nodes.list_nodes() == [] and pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"]


def test_stopping_while_it_is_written_leaves_a_whole_connection(pc, monkeypatch):
    """書いている途中で取り消されても、登録と許可の片方だけにはならない。相手は確定しているので、つながった形で終える。"""
    adopt, writing, go_on = remote.adopt, threading.Event(), threading.Event()

    def slow(*args):
        writing.set()
        assert go_on.wait(20)
        return adopt(*args)

    async def go():
        monkeypatch.setattr(remote, "adopt", slow)
        task = asyncio.create_task(join.link(pc.host, CODE))
        assert await asyncio.to_thread(writing.wait, 20)
        task.cancel()
        await asyncio.sleep(0)
        go_on.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        [node] = nodes.list_nodes()                             # 頼みが終わった時には、もう書き終えている
        assert nodes.api_key_of(node) == KEY and remote.permission(node)["state"] == "approved"

    asyncio.run(go())
    assert pc.did("DELETE") == []


def test_being_revoked_on_the_other_side_is_told_with_the_way_back(pc):
    """相手の画面で取り消されると、鍵も効かない（401）。許可は無くなったことにし、つなぎ直し方を言う。"""
    node = nodes.get(press(pc).json()["id"])
    pc.answer[("GET", "/llm/v1/lend/borrowers/me")] = [(401, {"detail": {"code": "gateway_key_refused", "message": "この鍵のつながりは取り消されています"}})]

    async def ask():
        async with remote.Link(node) as line:
            await line.call("GET", "/borrowers/me")

    with pytest.raises(remote.RemoteError, match="「機械を追加」から、もう一度つないで"):
        asyncio.run(ask())
    assert remote.permission(node)["state"] == "revoked" and not remote.permission(node)["secret"]
    assert press(pc).status_code == 200 and remote.permission(nodes.get(node["id"]))["state"] == "approved"            # つなぎ直せば、元どおり


def by_hand(pc, **more) -> dict:
    node = nodes.create(name="わたしの PC", base_url=pc.base, api_key="typed-by-hand", trust="external", slots=3, node_id="mine", **more)
    remote._set_permission(node, state="approved", secret="old", borrower_id="old", node_created_at=node["created_at"], allows={"teams": True}, code="")
    return nodes.get("mine")


def test_a_machine_typed_in_by_hand_is_connected_again(pc):
    """手で登録した同じ宛先は、名前・枠・家のハブの設定を残して、鍵・区分・許可を入れ直す。2 つ目の登録は作らない。"""
    by_hand(pc, power={"wake": "homehub", "homehub_device": "button-1", "idle_action": "suspend"})
    assert press(pc).status_code == 200
    [node] = nodes.list_nodes()
    assert (node["id"], node["name"], node["slots"], node["trust"], nodes.api_key_of(node)) == ("mine", "わたしの PC", 3, "home_lan", KEY)
    assert (node["power"]["wake"], node["power"]["homehub_device"], node["power"]["mac_address"], node["power"]["idle_action"]) == (
        "homehub", "button-1", "aa:bb:cc:dd:ee:ff", "suspend")
    assert remote.permission(node)["borrower_id"] == "b" * 32


def test_a_failed_reconnection_restores_the_old_registration(pc):
    before = by_hand(pc)
    lent = remote.permission(before)
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = [(500, {})]
    denied(press(pc), 502, "confirm_failed")
    assert nodes.list_nodes() == [before] and remote.permission(before) == lent and nodes.api_key_of(before) == "typed-by-hand"


@pytest.mark.parametrize("again", [False, True])
def test_going_down_before_the_other_side_confirms_changes_nothing_here(pc, again):
    """相手が確定するまで、こちらには何も書かない。途中で電源が落ちても、起こし直した後に、使えない登録が残らず、前からのつながりも元のまま。"""
    if again:
        by_hand(pc)
    at_confirm, usual = [], pc.usual

    def answer(method, path):
        if method == "PUT":
            at_confirm.append((nodes._path().read_text() if nodes._path().exists() else "", remote.load()))
        return usual(method, path)

    pc.usual = answer
    before = (nodes._path().read_text() if nodes._path().exists() else "", remote.load())
    assert press(pc).status_code == 200
    assert at_confirm == [before] and len(nodes.list_nodes()) == 1


def test_two_connections_to_the_same_machine_at_once(pc, monkeypatch):
    """両方の機械から同時につなぐと、同じ相手の登録が 2 つ重なる。片方の失敗が、成功した方の登録・許可を消さない。どちらも成功したら、鍵と許可は同じ組になる。"""
    root, lose = f"http://{pc.host}", {**pc.given, "api_key": "cdk-first-one-loses.link", "secret": "secret-of-the-first-one"}
    settle, done = join._settle, asyncio.Event()

    async def slow(node, given, known):
        if given is not lose:
            result = await settle(node, given, known)
            done.set()
            return result
        try:                                                    # 先に始めた方が、もう片方が終わる頃に失敗する
            async with asyncio.timeout(1):
                await done.wait()
        except TimeoutError:
            pass
        raise node_pair.PairError(502, "confirm_failed", "切れました")

    async def go(*both):
        return await asyncio.gather(*[join.enter(root, [], given, "admin") for given in both], return_exceptions=True)

    with monkeypatch.context() as patch:
        patch.setattr(join, "_settle", slow)
        first, second = asyncio.run(go(lose, pc.given))
    assert isinstance(first, node_pair.PairError) and not isinstance(second, BaseException), (first, second)
    [node] = nodes.list_nodes()
    assert nodes.api_key_of(node) == KEY and remote.keystore.unseal(remote.permission(node)["secret"]) == SECRET

    pc.seen.clear()
    join._turns.clear()                                         # 錠は asyncio.run ごとに作り直す
    assert not [one for one in asyncio.run(go(lose, pc.given)) if isinstance(one, BaseException)]
    [node] = nodes.list_nodes()
    asked = [(method, headers["X-Control-Deck-Lend"]) for method, path, _, headers in pc.seen if path.endswith("/borrowers/me")]
    assert [secret for _, secret in asked] == [asked[0][1]] * 2 + [asked[-1][1]] * 2 and [method for method, _ in asked] == ["PUT", "GET"] * 2      # 1 つずつ
    held = {lose["secret"]: lose["api_key"], SECRET: KEY}
    assert held[asked[-1][1]] == nodes.api_key_of(node) and remote.keystore.unseal(remote.permission(node)["secret"]) == asked[-1][1]


def test_a_machine_chosen_not_to_wake_stays_so_when_linked_again(pc):
    """「起こさない」と決めた機械は、つなぎ直しても Wake-on-LAN にしない。自動で入っていた MAC は、これからも相手の知らせで直す。"""
    assert press(pc).status_code == 200
    [node] = nodes.list_nodes()
    assert node["power"]["wake"] == "wol" and not {"mac_address", "broadcast"} & nodes.by_hand(node)
    nodes.update(node["id"], {"power": {"wake": "none"}})
    assert press(pc).status_code == 200
    [node] = nodes.list_nodes()
    assert node["power"]["wake"] == "none" and nodes.by_hand(node) == {"wake"}


def test_the_port_chosen_by_hand_to_wake_it_stays(pc):
    """つなぎ直しても、手で決めた Wake-on-LAN の番号（ポート）は変えない。相手の機械は、番号を知らせてこない。"""
    by_hand(pc, power={"wake": "wol", "mac_address": "11:22:33:44:55:66", "broadcast": "192.168.1.255", "wake_port": 7})
    assert press(pc).status_code == 200
    [node] = nodes.list_nodes()
    assert (node["power"]["wake"], node["power"]["wake_port"], node["power"]["mac_address"]) == ("wol", 7, "aa:bb:cc:dd:ee:ff")


def test_connecting_again_turns_a_disabled_machine_back_on(pc):
    """「無効」にしてある機械も、つなぎ直せば使える。前もって、そうなると分かる（一覧の off）。"""
    nodes.update(by_hand(pc)["id"], {"enabled": False})
    [found] = pc.client.post(f"{API}/pair/discover", json={"hosts": [pc.host]}, headers=CSRF_HEADERS).json()["found"]
    assert (found["relink"], found["off"]) == (True, True)
    assert press(pc).status_code == 200 and nodes.list_nodes()[0]["enabled"] is True


def test_a_machine_connected_through_an_agent_is_not_added_twice(pc, monkeypatch):
    nodes.create(name="ゲーム PC", base_url="https://100.64.0.5:8791/v1", api_key="agent-key", tls_fingerprint="ab" * 32, pair_client_id="c-1", linked=["100.64.0.5"])
    said = denied(pc.client.post(f"{API}/pair/link", json={"host": "100.64.0.5", "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS), 409, "already_registered")
    assert "ゲーム PC" in said and pc.seen == []


# ---------------------------------------------------------------- 電源（代理の無い相手に頼む）
def power(pc, action: str):
    return pc.client.post(f"{API}/{nodes.list_nodes()[0]['id']}/power", json={"action": action}, headers=CSRF_HEADERS)


def test_the_power_of_a_connected_machine_can_be_asked_for(pc):
    """代理が無くても、電源を任せてくれた相手には頼める。断りは相手の理由のまま、相手の名前で出す。再起動は頼めない。"""
    body = press(pc).json()
    assert body["remote"]["lent_power"] is True and body["remote"]["agent"] is False and body["remote"]["reports_use"] is True
    assert power(pc, "suspend").status_code == 202
    assert [one[2] for one in pc.seen if one[1] == "/llm/v1/lend/power"] == [{"action": "suspend"}]
    assert power(pc, "reboot").status_code == 400
    pc.answer["POST", "/llm/v1/lend/power"] = [(409, {"detail": {"code": "power_not_allowed", "message": "この機械の OS が許していません"}})]
    refused = power(pc, "poweroff")
    assert (refused.status_code, refused.json()["detail"]) == (409, "推論 PCの OS が許していません")
    assert "/control/power" not in str(pc.seen)


def test_the_abilities_follow_the_other_machine(pc):
    """相手の機械で OS の許可を足したら、つなぎ直さずに使えるようになる。"""
    assert press(pc).json()["agent_power"]["can_poweroff"] is False
    pc.node["power"]["can_poweroff"] = True
    asyncio.run(nodes.probe(nodes.list_nodes()[0]))
    assert nodes.list_nodes()[0]["agent_power"] == {"can_suspend": True, "can_poweroff": True, "can_reboot": False}


def test_without_the_permission_the_power_is_not_offered(pc):
    allowed = pc.usual("GET", "/llm/v1/lend/borrowers/me")[1]
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = [(200, {**allowed, "power": False})]
    assert press(pc).json()["remote"]["lent_power"] is False
    assert power(pc, "suspend").status_code == 404                       # 代理でも、任せてくれた相手でもない
    assert "/llm/v1/lend/power" not in str(pc.seen)


@pytest.mark.parametrize("told", ["a1", "", "older"])
def test_a_machine_that_changed_its_mind_about_sleeping_is_said_so(pc, told):
    """目的: 眠る頼みを受けた機械が、使い始めたのでやめたと知らせてきたら、次の健康確認でその 1 文を出す。「動いたまま」と出すのを 3 分待たず、眠った回数にも数えない。
    評価: 受けた答えの番号と、機械の状態の stayed を比べる。知らせが無い（古い版）・別の頼みの番号なら、今までどおり待つ。
    対象: file:backend/app/models_mgmt/node_ops.py（_still_up・power）, file:backend/app/models_mgmt/nodes.py（parse_status）。根拠: 2027-01-02 の通しの試し。"""
    press(pc)
    node = nodes.list_nodes()[0]
    pc.answer["POST", "/llm/v1/lend/power"] = [(202, {"accepted": True, "ask": "a1"})]
    asyncio.run(node_ops.power(node, "suspend", by="auto"))
    pc.node["stayed"] = told
    asyncio.run(nodes.probe(node))
    node_ops._note_up()
    kept = nodes.get(node["id"])
    assert node_ops.idle_wait(node["id"]) == (["使い始めたので、休むのをやめました"] if told == "a1" else [])
    assert bool(kept.get("sleep_asked")) is (told != "a1") and "sleep" not in {row["what"] for row in kept.get("power_log") or []}
    node_ops.reset()


def test_an_unused_machine_is_put_to_sleep_and_a_used_one_is_not(pc, monkeypatch):
    """自動で眠らせる: 使われている間は理由を出して待ち、空いて決めた時間がたったら頼む。任されていない機械・外の機械は見張らない。"""
    press(pc)
    node_id = nodes.list_nodes()[0]["id"]
    nodes.update(node_id, {"power": {"idle_action": "suspend", "idle_suspend_min": 1}})
    assert [n["id"] for n in node_ops.idle_watched()] == [node_id]
    clock = [5000.0]
    only_in(monkeypatch, node_ops, "time", monotonic=lambda: clock[0])
    nodes.state(node_id).last_used = 0.0
    node_ops._up_since[node_id] = 0.0                                    # 起きて 20 分は止めない決まりの外（ずっと起きていた機械）

    def tick(seconds: float) -> int:
        clock[0] += seconds
        asyncio.run(node_ops.idle_tick())
        return len([one for one in pc.seen if one[1] == "/llm/v1/lend/power"])

    pc.node["in_use"] = ["Job を実行中 1 件"]
    assert tick(120) == 0 and node_ops.idle_wait(node_id) == ["Job を実行中 1 件"]
    pc.node["in_use"] = []
    assert tick(30) == 0 and tick(29) == 0 and tick(32) == 1
    nodes.update(node_id, {"trust": "external"})
    assert node_ops.idle_watched() == []
