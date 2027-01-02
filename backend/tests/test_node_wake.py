"""推論の機械の Wake-on-LAN（パケットの形・宛先の検査・1 本化・起きるまで待つ・上限で諦める・振り分けからの自動の起こし）。

目的: 寝ている推論ノードを、家の LAN の外へ何も出さずに起こせること。
(1) マジックパケットが FF×6＋MAC×16（102 バイト）であること
(2) 送り先が家の LAN（プライベート）だけで、公開 IP・loopback・multicast は登録でも送る直前でも断ること
(3) 同じノードへ同時に何度頼んでも、パケットを送る起こしは 1 本にまとまること
(4) 起きたら（健康確認が通ったら）待ちを終え、上限を過ぎたら理由つきで失敗し、直後の自動の起こしは控えること
(5) ゲートウェイは「寝ているノードにしかないモデル」を auto_wake が入のときだけ起こして振り、切なら起こさず 503、守る資料は手元でないノードを起こさないこと
根拠: 2026-12-04 利用者「推論の機械の設定は、寝ている場合も想定して WoL などの機能もつけて」。設計案 ~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md「第 2 段の状態」。
対象: feature:ai-gateway, api:POST /api/v1/inference-nodes, file:backend/app/models_mgmt/node_wake.py, file:backend/app/models_mgmt/node_router.py
評価: 本物のパケットは送らない（node_wake._send_udp を差し替える）。「起きる」は、同じポートで模擬のノードを立て直して表す。
"""
from __future__ import annotations

import asyncio
import socket
import threading
from types import SimpleNamespace

import httpcore
import pytest

from app.models_mgmt import node_ops, node_router, node_wake, nodes
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import Mock, mocks, no_local  # noqa: F401  (fixture)

BCAST = "192.168.1.255"
POWER = {"wake": "wol", "mac_address": "AA-BB-CC-DD-EE-FF", "broadcast": BCAST, "auto_wake": True}


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.05)
    monkeypatch.setattr(node_wake, "RESEND_INTERVAL_S", 600.0)
    yield
    node_wake.reset()


class Sender:
    """本物の代わりの送り口。記録だけして、wake_on_send が真なら寝ている模擬のノードを起こす（同じポートで立て直す）。"""

    def __init__(self, monkeypatch, revive=None):
        self.sent: list[tuple[bytes, str, int]] = []
        self.revive = revive
        self.revived: Mock | None = None
        monkeypatch.setattr(node_wake, "_send_udp", self)

    def __call__(self, packet, dest, port):
        self.sent.append((packet, dest, port))
        if self.revive and self.revived is None:
            self.revived = self.revive()


def _sleeping(mocks, *, power=None, on_demand=True):  # noqa: F811
    """登録して 1 回確かめ（モデルを覚えさせ）、その後に止めて「寝ている」状態にする。(node, 立て直す関数)"""
    m = mocks()
    node = nodes.create(name="pc", base_url=m.url, api_key="k", on_demand=on_demand, trust="home_lan", trust_ack=True,
                        power=power or POWER, node_id="pc")
    asyncio.run(nodes.probe(node))
    port = m.port
    m.close()
    asyncio.run(nodes.probe(nodes.get("pc")))
    assert nodes.view(nodes.get("pc"))["status"] == "asleep"
    return nodes.get("pc"), lambda: mocks(port=port)


def test_magic_packet_shape():
    packet = node_wake.magic_packet("AA-bb-cc-dd-ee-0f")
    assert len(packet) == 102 and packet[:6] == b"\xff" * 6
    assert packet[6:] == bytes.fromhex("aabbccddee0f") * 16
    for bad in ("", "aa:bb:cc:dd:ee", "gg:bb:cc:dd:ee:ff", "aabbccddeeff"):
        with pytest.raises(node_wake.WakeError):
            node_wake.magic_packet(bad)


@pytest.mark.parametrize("ok", ["192.168.1.255", "10.0.0.255", "172.16.5.255", "169.254.255.255", "255.255.255.255"])
def test_destination_allows_only_lan(ok):
    assert str(node_wake.allowed_endpoint(ok)) == ok


@pytest.mark.parametrize("bad", ["8.8.8.8", "1.1.1.255", "127.0.0.1", "224.0.0.1", "0.0.0.0", "100.64.1.255",
                                 "example.com", "fe80::1", "", "240.0.0.1"])
def test_destination_refuses_outside_lan(bad):
    with pytest.raises(node_wake.WakeError):
        node_wake.allowed_endpoint(bad)


def test_registration_validates_mac_ip_port(mocks):  # noqa: F811
    m = mocks()
    for power in ({"wake": "wol", "mac_address": "zz"}, {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "8.8.8.8"},
                  {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "not-an-ip"},
                  {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "wake_port": 0},
                  {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "wake_port": 70000}):
        with pytest.raises(nodes.NodeError):
            nodes.create(name="x", base_url=m.url, api_key="k", power=power)
    node = nodes.create(name="x", base_url=m.url, api_key="k", power={"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"})
    assert node["power"]["wake_port"] == 9 and node["power"]["wake_timeout_s"] == 120 and node["power"]["broadcast"] == ""


def test_default_broadcast_is_node_subnet(monkeypatch):
    """2026-12-27 実測: 家の LAN が /22 のとき、/24 とみなした送り先（x.x.4.255）へは 1 本も届かず、自分の口の broadcast（x.x.7.255）へは全部届いた。"""
    row = lambda ip, mask: SimpleNamespace(family=socket.AF_INET, address=ip, netmask=mask)  # noqa: E731
    monkeypatch.setattr(node_wake.psutil, "net_if_addrs", lambda: {
        "lan": [SimpleNamespace(family=socket.AF_INET6, address="fe80::1", netmask=None), row("192.168.4.10", "255.255.252.0")], "vpn": [row("100.64.0.2", "255.255.255.255")]})
    assert node_wake.default_broadcast("http://192.168.5.200:8791/v1") == "192.168.7.255"
    assert node_wake.default_broadcast("https://100.64.0.5:8791/v1") == "255.255.255.255"      # Tailscale で登録した機械も LAN の中へ送る
    assert node_wake.default_broadcast("http://192.168.7.42:8080/v1") == "192.168.7.255"
    assert node_wake.default_broadcast("http://127.0.0.1:8080/v1") == ""        # loopback・名前は決められない
    assert node_wake.default_broadcast("https://mac-mini.tailnet:8080/v1") == ""
    node = {"base_url": "http://192.168.7.42:8080/v1", "power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"}}
    assert node_wake.target_of(node)[2:] == ("192.168.7.255", 9)
    with pytest.raises(node_wake.WakeError):                                      # 送る直前にも検査する（保存の値が改ざんされても外へ出ない）
        node_wake.target_of({**node, "power": {**node["power"], "broadcast": "8.8.8.8"}})


def test_default_broadcast_prefers_the_narrowest_network(monkeypatch):
    """VPN の広い範囲（10.0.0.0/8）と家の LAN の両方に合う住所は、家の LAN の broadcast へ送る。"""
    row = lambda ip, mask: SimpleNamespace(family=socket.AF_INET, address=ip, netmask=mask)  # noqa: E731
    monkeypatch.setattr(node_wake.psutil, "net_if_addrs", lambda: {"vpn": [row("10.200.0.2", "255.0.0.0")], "lan": [row("10.0.4.10", "255.255.252.0")]})
    assert node_wake.default_broadcast("http://10.0.5.20:8791/v1") == "10.0.7.255"


def _on_lan(monkeypatch):
    """LAN の住所のノードを、本物の egress の検査の口で通し、行き先だけこの機械にする。"""
    from app.config import get_config
    from app.web_collector import egress

    async def here(host, port, policy=None):
        return ["127.0.0.1"]

    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["10.77.0.0/24"])
    monkeypatch.setattr(egress, "resolve_public", here)


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("host", ["127.0.0.1", "10.77.0.5"])
def test_machine_is_alive_when_its_port_answers_or_refuses(monkeypatch, host, scheme):
    """電源ボタンを押してよいかの判断。接続を断る（代理がまだ）・つながるが TLS が返らない（代理が固まっている）は動いている。LAN の住所でも同じに読めること
    （検査の口が元の例外をつながず、LAN の機械だけ「寝ている」と読んで押していた。2026-12-27 の評価で発見）。"""
    _on_lan(monkeypatch)
    sock = socket.create_server(("127.0.0.1", 0))                                 # つながるが何も返さない
    node = {"id": "x", "base_url": f"{scheme}://{host}:{sock.getsockname()[1]}/v1", "tls_fingerprint": "a" * 64 if scheme == "https" else ""}
    assert asyncio.run(node_wake._alive(node)) is True                            # noqa: SLF001
    sock.close()                                                                  # 閉じた口は接続を断る
    assert asyncio.run(node_wake._alive(node)) is True                            # noqa: SLF001


@pytest.mark.parametrize("error", [httpcore.ConnectTimeout("時間切れ"), httpcore.ConnectError("No route to host")])
def test_machine_is_not_alive_when_nothing_answers(monkeypatch, error):
    class Silent:
        async def connect_tcp(self, *a, **kw):
            raise error

    monkeypatch.setattr(nodes, "_tcp_backend", lambda node, url: Silent())
    assert asyncio.run(node_wake._alive({"id": "x", "base_url": "http://127.0.0.1:9/v1"})) is False      # noqa: SLF001


def test_a_name_that_vanished_means_asleep_but_a_forbidden_address_is_unknown(monkeypatch):
    """目的: 寝ると名前（.local など）ごと消える機械を起こせること。許していない宛先は確かめようが無いので、押さない側へ倒すこと。
    評価: 名前を引けない → 寝ている。許可の外 → EgressRejected。健康確認は例外にせず、理由を残す。
    対象: nodes.machine_alive・nodes.probe。根拠: 2026-12-27 の評価（起こす処理が例外で終わり、ボタンが押されなかった）。"""
    from app.web_collector import egress

    class Failing:
        def __init__(self, error):
            self.error = error

        async def connect_tcp(self, *a, **kw):
            raise self.error

    node = {"id": "x", "base_url": "http://127.0.0.1:9/v1"}
    monkeypatch.setattr(nodes, "_tcp_backend", lambda node, url: Failing(egress.NameNotFound("名前を解決できません: pc.local")))
    assert asyncio.run(node_wake._alive(node)) is False                           # noqa: SLF001
    monkeypatch.setattr(nodes, "_tcp_backend", lambda node, url: Failing(egress.EgressRejected("内部のアドレスへは接続しません")))
    with pytest.raises(egress.EgressRejected):
        asyncio.run(node_wake._alive(node))                                       # noqa: SLF001

    class Client:
        def stream(self, *a, **kw):
            raise egress.NameNotFound("名前を解決できません: pc.local")

    status, body, _ = asyncio.run(nodes._get(Client(), "http://pc.local/v1/models", {}, 1.0))       # noqa: SLF001
    assert status == 0 and body == "つなげません: 名前を解決できません: pc.local"


@pytest.mark.parametrize("order", [("refused", "silent"), ("silent", "refused")])
def test_one_refusing_address_is_enough_to_be_alive(monkeypatch, order):
    """目的: 住所が 2 つある機械で、片方が接続を断ったら（OS は動いている）電源ボタンを押さないこと。評価: 断る住所が先でも後でも「動いている」。
    対象: egress.GuardedBackend.connect_tcp・nodes.machine_alive。根拠: 2026-12-27 の評価（最後に失敗した住所の理由だけを見ていた）。"""
    from app.web_collector import egress

    class Inner:
        async def connect_tcp(self, host, *a, **kw):
            await asyncio.sleep(0.01 if host == "192.168.1.10" else 0.05)
            if order[0 if host == "192.168.1.10" else 1] == "refused":
                raise httpcore.ConnectError("refused") from ConnectionRefusedError()
            raise httpcore.ConnectTimeout("時間切れ")

    backend = egress.GuardedBackend(egress.lan_policy(["192.168.1.0/24"]))
    backend._inner = Inner()                                                      # noqa: SLF001

    async def two(*a, **kw):
        return ["192.168.1.10", "192.168.1.11"]

    monkeypatch.setattr(egress, "resolve_public", two)
    monkeypatch.setattr(nodes, "_tcp_backend", lambda node, url: backend)
    assert asyncio.run(node_wake._alive({"id": "x", "base_url": "http://127.0.0.1:9/v1"})) is True  # noqa: SLF001


def test_wake_sends_once_and_waits_until_up(mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    sender = Sender(monkeypatch, revive)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is True and len(sender.sent) == 1
    packet, dest, port = sender.sent[0]
    assert packet == node_wake.magic_packet("aa:bb:cc:dd:ee:ff") and dest == BCAST and port == 9
    assert nodes.view(nodes.get("pc"))["status"] == "up"


@pytest.mark.parametrize(("checks", "remembered"), [(0, None), (2, 3)])
def test_the_usual_wake_time_is_not_learned_from_a_machine_already_up(mocks, monkeypatch, checks, remembered):  # noqa: F811
    """目的: 最初の確認でもう起きていた機械の秒を「起きるまでの秒」として覚えない（短い秒を覚えると WoL を早く見切り、起きかけの機械の電源ボタンを押す）。
    評価: 合図の後の 1 回目・3 回目の確認で答える機械で、覚えた秒を見る。どちらも成功で、起こした記録は残る。対象: node_wake._wait_up・_finish。
    根拠: 2027-01-01 の別の組の評価。"""
    node, _ = _sleeping(mocks)
    Sender(monkeypatch)
    left, here = {"n": checks}, threading.get_ident()

    async def probe(_node):
        if threading.get_ident() != here:            # 本体の 30 秒ごとの確認（probe_all）が間に入っても、起こす側の回数に数えない
            return {"ok": False}
        left["n"] -= 1
        return {"ok": left["n"] < 0}

    monkeypatch.setattr(nodes, "probe", probe)
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 1.0 if checks else 0.05)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is True and set(result) == {"ok", "error", "waited_s", "method"}
    assert nodes.get("pc").get("wake_seconds") == remembered and nodes.get("pc")["power_log"][-1]["what"] == "wake"


def test_concurrent_wakes_become_one(mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    sender = Sender(monkeypatch, revive)

    async def go():
        results = await asyncio.gather(*[node_wake.wake(node) for _ in range(5)])
        return results

    results = asyncio.run(go())
    assert all(r["ok"] for r in results) and len(sender.sent) == 1


def test_gives_up_at_timeout_with_reason_and_backs_off(mocks, monkeypatch):  # noqa: F811
    node, _ = _sleeping(mocks)
    sender = Sender(monkeypatch)                      # 送っても起きない
    real = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda v, c=None: {**real(v, c), "wake_timeout_s": 0.3})
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is False and "応答しませんでした" in result["error"] and len(sender.sent) == 1
    assert node_wake.backing_off("pc")
    assert asyncio.run(node_router.wake_asleep("mock-m", [node], "assistant")) is False          # 直後の自動の起こしは控える
    assert len(sender.sent) == 1
    assert nodes.view(nodes.get("pc"))["wake_last"]["ok"] is False


def test_a_machine_seen_awake_is_woken_again_after_an_earlier_failure(mocks, monkeypatch):  # noqa: F811
    """目的: 1 回起こせなかった機械でも、その後に人が起こして使えていたなら、次に眠ったときはまた起こす。
    評価: 起こすのに失敗させ、起きているのを見張り（node_ops.idle_tick）に見せてから眠らせ、頼みで起こす合図が出るかを見る。見るまでは、今までどおり控える。
      再起動の後（覚えから読み直す）でも同じ。対象: file:backend/app/models_mgmt/node_ops.py, file:backend/app/models_mgmt/node_wake.py
    根拠: 2027-01-02 の通しの試し。起きて健康に戻っても失敗の覚えが消えず、次に眠った後の頼みが、合図も送らずに断られた。"""
    node, _ = _sleeping(mocks)
    sender = Sender(monkeypatch)
    real = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda v, c=None: {**real(v, c), "wake_timeout_s": 0.3})
    asyncio.run(node_wake.wake(node))
    state = nodes.state("pc")
    asyncio.run(node_ops.idle_tick())
    assert node_wake.backing_off("pc") and nodes.get("pc")["wake_fails"] == 1 and len(sender.sent) == 1
    state.healthy = True                                    # 人が起こした
    asyncio.run(node_ops.idle_tick())
    state.healthy = False                                   # また眠った
    assert not node_wake.backing_off("pc") and not nodes.get("pc").get("wake_fails")
    node_wake.reset()
    assert not node_wake.backing_off("pc")
    asyncio.run(node_router.wake_asleep("mock-m", [nodes.get("pc")], "assistant"))
    assert len(sender.sent) == 2


def test_resends_while_waiting(mocks, monkeypatch):  # noqa: F811
    node, _ = _sleeping(mocks)
    sender = Sender(monkeypatch)
    monkeypatch.setattr(node_wake, "RESEND_INTERVAL_S", 0.1)
    real = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda v, c=None: {**real(v, c), "wake_timeout_s": 0.4})
    asyncio.run(node_wake.wake(node))
    assert len(sender.sent) >= 2


def test_status_shows_waking_while_waiting(mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    Sender(monkeypatch, revive)
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.3)

    async def go():
        task = node_wake.start(node)
        await asyncio.sleep(0.05)
        during = nodes.view(nodes.get("pc"))
        await task
        return during

    during = asyncio.run(go())
    assert during["status"] == "waking" and during["warming"] is True
    assert nodes.view(nodes.get("pc"))["status"] == "up"


def test_auto_wake_off_does_not_wake(mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks, power={**POWER, "auto_wake": False})
    sender = Sender(monkeypatch, revive)
    assert asyncio.run(node_router.wake_asleep("mock-m", [node], "assistant")) is False
    assert sender.sent == []


def test_gateway_wakes_sleeping_node_then_routes(admin_client, mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    sender = Sender(monkeypatch, revive)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    reply = admin_client.post("/api/v1/llm/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                              json={"model": "mock-m", "messages": [{"role": "user", "content": "hi"}]})
    assert reply.status_code == 200 and reply.json()["choices"][0]["message"]["content"] == "from-mock"
    assert len(sender.sent) == 1


def test_background_work_never_wakes_a_sleeping_machine(admin_client, mocks, monkeypatch):  # noqa: F811
    """目的: 人が待っていない背景の仕事（X-LLM-Priority: background の印・ニュースや自動の更新の用途）のためだけには、眠っている機械を起こさないこと。
      人が頼んだ仕事は、今までどおり起こす。背景の印は、その依頼の間だけ効く（次の依頼へ残らない）。
    評価: 寝ている機械にしか無いモデルへ、背景の印つき・背景の用途・印なしの順で頼む。前の 2 つは 503 で合図を 1 本も送らず、印なしは起こして答える。
    対象: feature:inference-nodes, file:backend/app/models_mgmt/node_router.py（mark_background・wake_asleep）。
    根拠: 2026-12-28 利用者「頻繁につけたり落としたりするんではなくて」「パソコンの寿命を縮めるような操作はあんまりしたくない」。"""
    node, revive = _sleeping(mocks)
    sender = Sender(monkeypatch, revive)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    auth, body = {"Authorization": f"Bearer {key}"}, {"model": "mock-m", "messages": [{"role": "user", "content": "hi"}]}
    for mark in ({"X-LLM-Priority": "background"}, {"X-LLM-Usage": "news"}):
        assert admin_client.post("/api/v1/llm/v1/chat/completions", headers={**auth, **mark}, json=body).status_code == 503
    assert sender.sent == []
    assert any("背景の仕事" in str(row.get("skipped")) for row in node_router.decisions())
    assert admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth, json=body).status_code == 200 and len(sender.sent) == 1


def test_gateway_503_when_auto_wake_off_or_wake_fails(admin_client, mocks, monkeypatch):  # noqa: F811
    node, _ = _sleeping(mocks, power={**POWER, "auto_wake": False})
    sender = Sender(monkeypatch)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    auth = {"Authorization": f"Bearer {key}"}
    body = {"model": "mock-m", "messages": [{"role": "user", "content": "hi"}]}
    assert admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth, json=body).status_code == 503
    assert sender.sent == []
    admin_client.patch("/api/v1/inference-nodes/pc", headers=CSRF_HEADERS, json={"power": {"auto_wake": True}})
    real = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda v, c=None: {**real(v, c), "wake_timeout_s": 0.3})
    assert admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth, json=body).status_code == 503   # 起きなければ断る
    assert len(sender.sent) == 1


def test_confidential_does_not_wake_external_node(admin_client, mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    nodes.update("pc", {"trust": "external"})
    sender = Sender(monkeypatch, revive)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    reply = admin_client.post("/api/v1/llm/v1/chat/completions",
                              headers={"Authorization": f"Bearer {key}", "x-control-deck-confidential": "1"},
                              json={"model": "mock-m", "messages": []})
    assert reply.status_code == 503 and sender.sent == []


def test_wake_api(admin_client, mocks, monkeypatch):  # noqa: F811
    node, revive = _sleeping(mocks)
    sender = Sender(monkeypatch, revive)
    assert admin_client.post("/api/v1/inference-nodes/nope/wake", headers=CSRF_HEADERS).status_code == 404
    res = admin_client.post("/api/v1/inference-nodes/pc/wake", headers=CSRF_HEADERS)
    assert res.status_code == 202
    import time
    for _ in range(100):
        if nodes.view(nodes.get("pc"))["status"] == "up":
            break
        time.sleep(0.1)
    assert nodes.view(nodes.get("pc"))["status"] == "up" and len(sender.sent) == 1
    assert admin_client.post("/api/v1/inference-nodes/pc/wake", headers=CSRF_HEADERS).status_code == 409   # すでに起きている
    plain = admin_client.post("/api/v1/inference-nodes", headers=CSRF_HEADERS,
                              json={"name": "n", "base_url": "http://127.0.0.1:59123/v1", "api_key": "k", "id": "plain"})
    assert plain.status_code == 201
    assert admin_client.post("/api/v1/inference-nodes/plain/wake", headers=CSRF_HEADERS).status_code == 422   # WoL が無効
