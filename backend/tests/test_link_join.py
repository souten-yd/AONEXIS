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

import pytest

from app.addons import remote
from app.link import join
from app.models_mgmt import node_ops, node_pair, nodes
from tests.conftest import CSRF_HEADERS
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
        self.given = {"schema": "aonexis-link/1", "name": "推論 PC", "os": "linux", "version": "0.468.0", "api_key": KEY, "secret": SECRET,
                      "borrower_id": "b" * 32, "network": NETWORK}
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
        me = {"state": "approved", "code": "", "addons": ["media-forge"], "teams": True, "work": True, "desk": True, "power": True, "lender": {"name": "pc", "version": "0.468.0"}}
        return {("GET", "/link/info"): (200, {"schema": "aonexis-link/1", "name": "推論 PC", "os": "linux", "version": "0.468.0", "open": True}),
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
    monkeypatch.setattr(join.asyncio, "sleep", lambda _s, real=asyncio.sleep: real(0))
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
    assert (row["state"], row["allows"]) == ("approved", {"teams": True, "work": True, "desk": True, "power": True}) and remote.keystore.unseal(row["secret"]) == SECRET

    [(_, _, sent, headers)] = [one for one in pc.seen if one[1] == "/link/pair"]
    assert sent == {"code": CODE, "name": sent["name"], "instance_id": remote._instance_id()} and sent["name"]
    assert "authorization" not in {name.lower() for name in headers}
    kept = response.text + json.dumps(audits("inference_node.link"), ensure_ascii=False) + remote._path().read_text() + nodes._path().read_text()
    assert not any(value in kept for value in (CODE, KEY, SECRET))


def test_the_machine_is_shown_with_the_agents(pc):
    """「機械を追加」の一覧に、AONEXIS だけの機械も出る。入れ直しになる物は、それと分かる。"""
    def find(*hosts):
        return pc.client.post(f"{API}/pair/discover", json={"hosts": list(hosts)}, headers=CSRF_HEADERS).json()

    [found] = find(pc.host)["found"]
    assert found == {"via": "aonexis", "host": pc.host, "label": "", "name": "推論 PC", "kind": "linux", "profile": "", "version": "0.468.0",
                     "pairing_open": True, "registered": False, "registered_as": "", "relink": False}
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


def test_a_peer_is_looked_for_on_both_ports(pc, monkeypatch):
    """Tailscale の相手は、代理（8791）と AONEXIS（8765）の両方を見る。名前で足した宛先は、Tailscale の住所にしてつなぐ。"""
    from app.config import get_config

    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["100.64.0.0/10", "192.168.1.0/24", "pc.lan"])
    asked = []

    async def peers():
        return [{"ip": "100.64.0.5", "name": "pc", "os": "linux"}], "ok"

    async def agent(host, port, label):
        asked.append((host, port, label))

    async def ours(text, label=""):
        asked.append((text, label))
        return None, ""

    monkeypatch.setattr(node_pair, "tailscale_peers", peers)
    monkeypatch.setattr(node_pair, "_info", agent)
    with monkeypatch.context() as looking:
        looking.setattr(join, "look", ours)
        asyncio.run(node_pair.discover(["https://pc.lan", "100.64.0.5"]))
    assert sorted(map(str, asked)) == sorted(map(str, [("100.64.0.5", 8791, "pc"), ("100.64.0.5", "pc"), ("https://pc.lan", "")]))

    monkeypatch.setattr(join, "_lookup", lambda name: ["192.168.1.8", "100.64.0.5"] if name == "pc" else ["192.168.1.8"])
    assert asyncio.run(join._root("pc")) == ("http://100.64.0.5:8765", True)
    assert asyncio.run(join._root("https://pc.lan")) == ("https://pc.lan", True)
    assert asyncio.run(join._root("192.168.1.8")) == ("http://192.168.1.8:8765", False)
    assert asyncio.run(join._root("pc.lan")) == ("http://pc.lan:8765", False)


def test_the_number_is_never_sent_over_a_path_that_can_be_read(pc, monkeypatch):
    """平文の LAN へは、番号を送る前に断る（相手が断っても、送った番号は見えてしまう）。許していない宛先へも送らない。"""
    from app.config import get_config

    sent = []
    monkeypatch.setattr(join, "_pair", lambda *a: sent.append(a))
    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["192.168.1.0/24"])
    denied(pc.client.post(f"{API}/pair/link", json={"host": "192.168.1.8", "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS), 422, "link_insecure")
    denied(pc.client.post(f"{API}/pair/link", json={"host": "100.64.0.5", "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS), 422, "destination_not_allowed")
    denied(pc.client.post(f"{API}/pair/link", json={"host": "https://example.com/x", "code": CODE, "trust_ack": True}, headers=CSRF_HEADERS), 422, "destination_not_allowed")
    assert sent == [] and nodes.list_nodes() == []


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


@pytest.mark.parametrize("broken", [[(500, {})], [None, None, None], [(401, {"detail": "鍵が違います"})]])
def test_a_failure_on_the_way_leaves_nothing(pc, broken):
    """登録した後の確かめで失敗したら、登録も許可も消し、相手にもやめると伝える。"""
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = broken
    assert "取り消しました" in denied(press(pc), 502, "confirm_failed")
    assert nodes.list_nodes() == [] and not (remote.load().get("machines") or {})
    assert pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"]


def test_a_short_cut_is_tried_again(pc):
    pc.answer["PUT", "/llm/v1/lend/borrowers/me"] = [None]
    assert press(pc).status_code == 200 and pc.did("PUT") == ["/llm/v1/lend/borrowers/me"] * 2 and pc.did("DELETE") == []


def test_a_failure_to_register_is_told_to_the_other_side(pc, monkeypatch):
    def full(**_kw):
        raise nodes.NodeError("登録できるのは 16 台までです")

    monkeypatch.setattr(nodes, "create", full)
    assert "16 台" in denied(press(pc), 422, "register_failed")
    assert pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"] and pc.did("PUT") == []


def test_stopping_on_the_way_leaves_nothing(pc, monkeypatch):
    """待っている途中で取り消されても（本体の停止など）、半端な登録を残さない。"""
    async def go():
        started = asyncio.Event()

        async def forever(*_a):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(join, "_settle", forever)
        task = asyncio.create_task(join.link(pc.host, CODE))
        await started.wait()
        assert len(nodes.list_nodes()) == 1
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert nodes.list_nodes() == [] and pc.did("DELETE") == ["/llm/v1/lend/borrowers/me"]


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


def test_a_machine_connected_through_an_agent_is_not_added_twice(pc, monkeypatch):
    from app.config import get_config

    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["100.64.0.0/10"])
    nodes.create(name="ゲーム PC", base_url="https://100.64.0.5:8791/v1", api_key="agent-key", tls_fingerprint="ab" * 32, pair_client_id="c-1")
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


def test_an_unused_machine_is_put_to_sleep_and_a_used_one_is_not(pc, monkeypatch):
    """自動で眠らせる: 使われている間は理由を出して待ち、空いて決めた時間がたったら頼む。任されていない機械・外の機械は見張らない。"""
    press(pc)
    node_id = nodes.list_nodes()[0]["id"]
    nodes.update(node_id, {"power": {"idle_action": "suspend", "idle_suspend_min": 1}})
    assert [n["id"] for n in node_ops.idle_watched()] == [node_id]
    clock = [1000.0]
    monkeypatch.setattr(node_ops.time, "monotonic", lambda: clock[0])
    nodes.state(node_id).last_used = 0.0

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
