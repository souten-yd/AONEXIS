"""別の機械を「家のハブ（QnapHomeHub）の SwitchBot が電源ボタンを押して」起こす（wake=homehub）の試験。

目的: Wi-Fi だけで Wake-on-LAN が効かない機械を、電源を切った状態からも起こせること。同時に、動いている機械を押して切らないこと。
(1) 鍵と宛先を保存する前に GET /api/devices で確かめ、機器の一覧を得る。鍵は暗号化して保存し、応答・監査・ログへ出さない
(2) 401・403・429・つながらない を分かる日本語で返す。宛先は LAN（lan_allowed_hosts）か loopback だけ
(3) 機械が応答しているときは押さない（押すと眠る・切れる）
(4) 押すのは 1 回だけ。起きたら成功。起きなければ失敗で、押し直さない
(5) 送る操作は power だけ（forceOff・長押し・on・off・press は送らない）
(6) WoL と両方あるときは order の順（既定は homehub を先）。先が起こせれば後は試さない
(7) ペアの直後に、機械の名前に似た機器を初期値として返す
根拠: 2026-12-19 利用者「ゲーム用 PC は Wi-Fi だけで WoL では切った状態から起こせない。SwitchBot で電源ボタンを押して起こす」。
対象: feature:inference-nodes, route:llm-node-homehub, file:backend/app/models_mgmt/homehub.py, file:backend/app/models_mgmt/node_wake.py
評価: 偽のハブ（127.0.0.1 の小さな HTTP サーバー）と模擬のノード。本物のハブ・SwitchBot・パケットへは何も送らない。
"""
from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.models_mgmt import homehub, node_wake, nodes
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)
from tests.test_node_wake import Sender

KEY = "hh_abcdef0123456789SECRET"
DEVICES = [
    {"id": "SteamMachine", "name": "SteamMachine", "deviceType": "Bot", "mode": "press", "controlProfile": "pc-power", "actions": ["power", "press"]},
    {"id": "lamp", "name": "照明", "deviceType": "Plug", "mode": "", "controlProfile": "", "actions": ["on", "off"]},
]


class FakeHub:
    def __init__(self, on_power=None):
        self.requests: list[tuple[str, str, str]] = []          # (method, path, authorization)
        self.status = 200                                      # /api/devices の応答
        self.power_status = 200
        self.on_power = on_power
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                outer.requests.append(("GET", self.path, self.headers.get("authorization", "")))
                if outer.status != 200:
                    return self._send(outer.status, {"error": "x"})
                self._send(200, {"devices": DEVICES})

            def do_POST(self):  # noqa: N802
                outer.requests.append(("POST", self.path, self.headers.get("authorization", "")))
                if outer.power_status != 200:
                    return self._send(outer.power_status, {"error": "x"})
                if outer.on_power:
                    outer.on_power()
                self._send(200, {"ok": True})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def posts(self):
        return [r for r in self.requests if r[0] == "POST"]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


ALIVE = node_wake._alive  # noqa: SLF001


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def asleep(_node):                                  # 試験の「寝ている機械」は同じ機械の閉じた口なので、接続を断って返してしまう
        return False

    monkeypatch.setattr(node_wake, "_alive", asleep)
    monkeypatch.setattr(node_wake, "POLL_INTERVAL_S", 0.05)
    monkeypatch.setattr(node_wake, "RESEND_INTERVAL_S", 600.0)
    homehub.disconnect()
    yield
    node_wake.reset()
    homehub.disconnect()


@pytest.fixture()
def hub():
    made = []

    def make(**kw):
        h = FakeHub(**kw)
        made.append(h)
        return h

    yield make
    for h in made:
        h.close()


def _connect(h: FakeHub):
    return asyncio.run(homehub.connect(h.url, KEY))


def _short_timeout(monkeypatch, seconds=0.4):
    real = nodes.normalize_power
    monkeypatch.setattr(nodes, "normalize_power", lambda v, c=None: {**real(v, c), "wake_timeout_s": seconds})


def _sleeping(mocks, power):  # noqa: F811
    m = mocks()
    node = nodes.create(name="SteamMachine", base_url=m.url, api_key="k", on_demand=True, trust="home_lan", trust_ack=True,
                        power=power, node_id="pc")
    asyncio.run(nodes.probe(node))
    port = m.port
    m.close()
    asyncio.run(nodes.probe(nodes.get("pc")))
    assert nodes.view(nodes.get("pc"))["status"] == "asleep"
    return nodes.get("pc"), lambda: mocks(port=port), port


HUBPOWER = {"wake": "homehub", "homehub_device": "SteamMachine"}


def test_connect_checks_devices_and_stores_key_encrypted(hub):
    h = hub()
    out = _connect(h)
    assert out["connected"] and [d["id"] for d in out["devices"]] == ["SteamMachine", "lamp"]
    assert h.requests == [("GET", "/api/devices", f"Bearer {KEY}")]
    assert "key" not in out and KEY not in json.dumps(out) and out["has_key"] is True
    assert KEY not in nodes._path().read_text()  # noqa: SLF001  暗号化して保存


@pytest.mark.parametrize("status,word,code", [(401, "鍵が違います", "unauthorized"), (403, "許されていない操作", "forbidden"),
                                              (429, "10 分ほど待って", "rate_limited")])
def test_connect_explains_hub_errors_and_does_not_save(hub, status, word, code):
    h = hub()
    h.status = status
    with pytest.raises(homehub.HubError) as exc:
        _connect(h)
    assert word in exc.value.message and exc.value.code == code and KEY not in exc.value.message
    assert not homehub.configured()


def test_connect_refuses_outside_lan_and_bad_key():
    with pytest.raises(homehub.HubError) as exc:
        asyncio.run(homehub.connect("http://8.8.8.8:8787", KEY))
    assert exc.value.code == "bad_url"
    with pytest.raises(homehub.HubError) as exc:
        asyncio.run(homehub.connect("http://127.0.0.1:1", "not-a-hub-key"))
    assert exc.value.code == "bad_key"


def test_unreachable_hub_message(hub):
    h = hub()
    url = h.url
    h.close()
    with pytest.raises(homehub.HubError) as exc:
        asyncio.run(homehub.connect(url, KEY))
    assert exc.value.code == "unreachable"


def test_does_not_press_when_machine_already_responds(mocks, hub):  # noqa: F811
    h = hub()
    _connect(h)
    m = mocks()
    nodes.create(name="SteamMachine", base_url=m.url, api_key="k", trust="home_lan", trust_ack=True, power=HUBPOWER, node_id="pc")
    result = asyncio.run(node_wake.wake(nodes.get("pc")))
    assert result["ok"] is True and result["method"] == "none"
    assert h.posts() == []


def test_presses_once_and_waits_until_up(mocks, hub):  # noqa: F811
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h = hub(on_power=lambda: revive())
    _connect(h)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is True and result["method"] == "homehub"
    assert h.posts() == [("POST", "/api/devices/SteamMachine/power", f"Bearer {KEY}")]
    assert nodes.view(nodes.get("pc"))["status"] == "up"


def test_failure_does_not_press_again(mocks, hub, monkeypatch):  # noqa: F811
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub()                                         # 押しても起きない
    _connect(h)
    _short_timeout(monkeypatch)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is False and "押し直しません" in result["error"]
    assert len(h.posts()) == 1
    assert node_wake.backing_off("pc")
    # 失敗の直後の自動の起こしは控える（押し直さない）
    from app.models_mgmt import node_router
    assert asyncio.run(node_router.wake_asleep("mock-m", [node])) is False
    assert len(h.posts()) == 1
    # 失敗後にハブの設定を保存した行は、操作が power だけ
    assert all(r[1].endswith("/power") for r in h.posts()) and not any("forceOff" in r[1] for r in h.requests)
    assert nodes.view(nodes.get("pc"))["wake_last"]["ok"] is False


def test_hub_errors_during_press_are_failures_in_japanese(mocks, hub):  # noqa: F811
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)
    h.power_status = 403
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is False and "許されていない操作" in result["error"] and len(h.posts()) == 1
    assert KEY not in json.dumps(result)


def test_homehub_first_does_not_send_wol_when_the_button_works(mocks, hub, monkeypatch):  # noqa: F811
    power = {**HUBPOWER, "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "192.168.1.255", "wake_order": "homehub_first"}
    node, revive, _ = _sleeping(mocks, power)
    h = hub(on_power=lambda: revive())
    _connect(h)
    sender = Sender(monkeypatch)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] and result["method"] == "homehub" and len(h.posts()) == 1 and sender.sent == []   # 先が起こせれば後は試さない


def test_wol_first_is_the_default_then_hub_pressed_once(mocks, hub, monkeypatch):  # noqa: F811
    """2026-12-27 利用者「WOLが使えればそれが優先で、次に…switchbot」。WoL は上限いっぱい待つ（起動の途中で電源ボタンを押すと切れるため）。"""
    power = {**HUBPOWER, "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "192.168.1.255"}
    node, revive, _ = _sleeping(mocks, power)
    h = hub(on_power=lambda: revive())
    _connect(h)
    sender = Sender(monkeypatch)              # WoL は届かない
    _short_timeout(monkeypatch, 1.0)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] and result["method"] == "homehub" and len(sender.sent) >= 1 and len(h.posts()) == 1
    assert result["waited_s"] >= 1.0


BOTH = {**HUBPOWER, "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "10.0.0.255"}


@pytest.mark.parametrize("power", [BOTH, HUBPOWER, {**BOTH, "wake_order": "homehub_first"}], ids=["wol_first", "hub_only", "hub_first"])
def test_button_is_not_pressed_while_the_machine_is_running(mocks, hub, monkeypatch, power):  # noqa: F811
    """OS は起きているが代理が応答しない間（起きかけ・代理だけが止まっている）は、順番の設定によらず押さない（押すと切れる）。"""
    node, _, _ = _sleeping(mocks, power)
    h = hub()
    _connect(h)
    Sender(monkeypatch)
    _short_timeout(monkeypatch, 0.5)
    monkeypatch.setattr(node_wake, "_alive", ALIVE)          # 本物で確かめる（閉じた口は接続を断る = OS は動いている）
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is False and "電源ボタンは押していません" in result["error"] and h.posts() == []


def test_button_is_not_pressed_while_someone_is_playing(mocks, hub, monkeypatch):  # noqa: F811
    """代理が「ゲーム中」と答える機械は動いている。待たずに理由を返す。"""
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)

    async def playing(_node):
        return {"ok": False, "busy": True, "reason": "ゲーム中"}

    monkeypatch.setattr(nodes, "probe", playing)
    result = asyncio.run(node_wake.wake(node))
    assert "ゲーム中" in result["error"] and result["waited_s"] < 5 and h.posts() == []


def test_the_other_way_is_tried_when_one_cannot_be_sent(mocks, hub, monkeypatch):  # noqa: F811
    """Wake-on-LAN を送れない（経路が無い・OS が断る）なら家のハブへ、ハブに届かないなら Wake-on-LAN へ進む。"""
    node, revive, _ = _sleeping(mocks, BOTH)
    h = hub(on_power=lambda: revive())
    _connect(h)

    def no_route(*_a):
        raise OSError(65, "No route to host")

    monkeypatch.setattr(node_wake, "_send_udp", no_route)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] and result["method"] == "homehub" and len(h.posts()) == 1


def test_wol_is_tried_when_the_hub_does_not_answer(mocks, hub, monkeypatch):  # noqa: F811
    node, revive, _ = _sleeping(mocks, {**BOTH, "wake_order": "homehub_first"})
    h = hub()
    _connect(h)
    h.power_status = 500
    sender = Sender(monkeypatch, revive)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] and result["method"] == "wol" and len(sender.sent) == 1


def test_homehub_without_connection_is_refused(mocks):  # noqa: F811
    node, _, _ = _sleeping(mocks, HUBPOWER)
    with pytest.raises(node_wake.WakeError) as exc:
        node_wake.validate(node)
    assert "ハブ" in str(exc.value)


def test_power_validation():
    with pytest.raises(nodes.NodeError):
        nodes.normalize_power({"wake": "homehub"})                               # 機器が要る
    with pytest.raises(nodes.NodeError):
        nodes.normalize_power({"wake": "homehub", "homehub_device": "../x"})
    assert nodes.normalize_power({"wake": "homehub", "homehub_device": "SteamMachine"})["wake_order"] == "wol_first"
    assert nodes.normalize_power(None)["auto_wake"] is False                      # 自動の起こしの既定は切のまま


def test_suggest_prefers_name_match_and_power_devices():
    devs = homehub.normalize_devices(DEVICES)
    assert homehub.suggest("steam machine", devs) == "SteamMachine"
    assert homehub.suggest("照明", devs) == ""                                     # power の無い機器は出さない
    assert homehub.suggest("", devs) == ""


def test_api_connect_audit_and_secret_never_leaks(admin_client, hub, mocks, caplog):  # noqa: F811
    h = hub()
    caplog.set_level(logging.DEBUG)
    res = admin_client.put("/api/v1/inference-nodes/homehub", headers=CSRF_HEADERS, json={"base_url": h.url, "api_key": KEY})
    assert res.status_code == 200 and res.json()["connected"] and KEY not in res.text
    assert KEY not in admin_client.get("/api/v1/inference-nodes").text
    h.status = 401
    bad = admin_client.post("/api/v1/inference-nodes/homehub/refresh", headers=CSRF_HEADERS)
    assert bad.status_code == 422 and "鍵が違います" in bad.json()["detail"] and KEY not in bad.text
    # 宛先の検査
    ng = admin_client.put("/api/v1/inference-nodes/homehub", headers=CSRF_HEADERS, json={"base_url": "http://8.8.8.8", "api_key": KEY})
    assert ng.status_code == 422
    # 起こす API（ハブの機器つき）
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h.status = 200
    h.on_power = revive
    assert admin_client.post("/api/v1/inference-nodes/pc/wake", headers=CSRF_HEADERS).status_code == 202
    for _ in range(100):
        if nodes.view(nodes.get("pc"))["status"] == "up":
            break
        time.sleep(0.1)
    assert nodes.view(nodes.get("pc"))["status"] == "up" and len(h.posts()) == 1
    assert KEY not in caplog.text
    from app.database import SessionLocal
    from app.models import AuditLog

    db = SessionLocal()
    try:
        rows = db.query(AuditLog).filter(AuditLog.action.like("home_hub.%") | (AuditLog.action == "inference_node.wake")).all()
        assert {r.action for r in rows} >= {"home_hub.connect", "home_hub.refresh"}
        assert KEY not in json.dumps([str(r.__dict__) for r in rows], default=str)
    finally:
        db.close()
    assert admin_client.delete("/api/v1/inference-nodes/homehub", headers=CSRF_HEADERS).json()["connected"] is False
