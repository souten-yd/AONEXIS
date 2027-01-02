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

from app.models_mgmt import homehub, node_ops, node_wake, nodes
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
    assert asyncio.run(node_router.wake_asleep("mock-m", [node], "assistant")) is False
    assert len(h.posts()) == 1
    # 失敗後にハブの設定を保存した行は、操作が power だけ
    assert all(r[1].endswith("/power") for r in h.posts()) and not any("forceOff" in r[1] for r in h.requests)
    assert nodes.view(nodes.get("pc"))["wake_last"]["ok"] is False


def test_a_late_reply_from_the_hub_is_not_a_failure(mocks, hub, monkeypatch):  # noqa: F811
    """目的: ハブの返事が遅れても（Bluetooth のつなぎ直し）、ボタンが押せていれば起きるまで待ち、起きたら成功にする。押し直さない。
    評価: 頼みを受けて機械を起こすが、返事は待ち時間より遅らせる偽のハブ。起きない場合は、いつもの失敗になる。
    根拠: 2027-01-01 の実機。8 秒で「失敗」と出たが、ゲーム PC は 1 分ほどで起きてきた。"""
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h = hub(on_power=lambda: (revive(), time.sleep(0.8)))
    _connect(h)
    monkeypatch.setattr(homehub, "PRESS_TIMEOUT_S", 0.3)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is True and result["method"] == "homehub" and len(h.posts()) == 1


def test_no_reply_and_no_wake_is_still_a_failure(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 返事が来ず、機械も起きないときは失敗と伝え、押し直さない。評価: 起こさずに返事だけ遅らせる偽のハブ。根拠: 上の試験と同じ。"""
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub(on_power=lambda: time.sleep(0.8))
    _connect(h)
    monkeypatch.setattr(homehub, "PRESS_TIMEOUT_S", 0.3)
    _short_timeout(monkeypatch, 1.0)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is False and "押し直しません" in result["error"] and len(h.posts()) == 1


@pytest.mark.parametrize("cut", ["before", "inside", "504"])
@pytest.mark.parametrize("wakes", [True, False])
def test_a_broken_reply_after_the_press_is_not_a_failure(mocks, hub, monkeypatch, cut, wakes):  # noqa: F811
    """目的: 頼みが届いた後に返事が切れても・ハブが 504 を返しても、押せたかもしれないので、押し直さず次の方法へも進まずに起きるのを待つ。
    評価: 押す頼みを受けて、返事の前・途中で切る・504 を返す偽のハブ（機械が起きる・起きない）。対象: homehub._request・press_power。
    根拠: 2027-01-01 の別の組の評価（返事が来ないのは時間切れだけではない）。"""
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)

    def answer(self):
        h.requests.append(("POST", self.path, ""))
        if wakes:
            revive()
        self.close_connection = True
        if cut == "504":
            self._send(504, {"error": "x"})
        elif cut == "inside":
            self.send_response(200)
            self.send_header("content-length", "100")
            self.end_headers()
            self.wfile.write(b"{")

    monkeypatch.setattr(h.server.RequestHandlerClass, "do_POST", answer)
    _short_timeout(monkeypatch, 1.0)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is wakes and len(h.posts()) == 1
    assert wakes or "押し直しません" in result["error"]


def test_only_the_reply_is_waited_for_longer(monkeypatch):
    """目的: 長く待つのは押した後の返事だけ。つながらないハブは 8 秒で見切り、次の方法へ進む。
    評価: 通信の口に渡した待ち時間を、一覧と押す頼みで見る。対象: homehub._request。根拠: 2027-01-01 の別の組の評価。"""
    import httpx

    seen = []

    def client(_node, _url, *, timeout):
        seen.append(timeout)
        return httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"devices": []})))

    monkeypatch.setattr(nodes, "http_client", client)

    async def both():
        await homehub.connect("http://127.0.0.1:1", KEY)
        return await homehub.press_power("SteamMachine")

    assert asyncio.run(both()) is True
    assert [(one.connect, one.read) for one in seen] == [(8.0, 8.0), (8.0, 30.0)]


def test_the_wait_for_the_machine_starts_after_the_hub_has_answered(mocks, hub, monkeypatch):  # noqa: F811
    """目的: ハブの返事が遅いぶん、機械が起きるのを待つ時間を短くしない。
    評価: 返事に、待つ上限（0.6 秒）より長くかかるハブと、その 0.3 秒後に起きる機械。対象: node_wake._run。根拠: 2027-01-01 の別の組の評価。"""
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h = hub(on_power=lambda: (time.sleep(0.9), threading.Timer(0.3, revive).start()))
    _connect(h)
    _short_timeout(monkeypatch, 0.6)
    result = asyncio.run(node_wake.wake(node))
    assert result["ok"] is True and result["waited_s"] >= 1.1 and len(h.posts()) == 1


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


def test_the_button_is_not_pressed_again_after_a_restart(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 電源ボタンを押した直後にこの AONEXIS が再起動しても、起きかけの機械をもう一度押さない（2 回押すと切れる）。
    評価: 押して起きなかった後、メモリの状態を捨てて（再起動と同じ）もう一度起こす。ハブへ届いた回数と、控える時間が残っているかを見る。
    対象: file:backend/app/models_mgmt/node_wake.py（hub_pressed_at・wake_fails）。
    根拠: 2026-12-28 の設計の棚卸し。押した印も失敗の印もメモリだけで、再起動で消えていた（docs/design-power-and-handover.md 3 節）。"""
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)
    _short_timeout(monkeypatch)
    assert asyncio.run(node_wake.wake(node))["ok"] is False and len(h.posts()) == 1
    node_wake.reset()                                                # 再起動
    assert node_wake.backing_off("pc")                               # 自動の起こしは、覚えから読んで控え続ける
    result = asyncio.run(node_wake.wake(nodes.get("pc")))            # 手で起こす
    assert result["ok"] is False and "押し直しません" in result["error"] and len(h.posts()) == 1
    monkeypatch.setattr(node_wake, "PRESS_LOCK_S", 0.0)              # 時間がたてば、また 1 回だけ押せる
    asyncio.run(node_wake.wake(nodes.get("pc")))
    assert len(h.posts()) == 2


def test_a_clock_that_went_back_does_not_lock_the_button_for_days(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 時計が進んでいた間に押した・失敗した記録のせいで、時計が追いつくまで起こせなくならない。
    評価: 1 日先の「押した時刻」「失敗した時刻」を残し、控えずに 1 回押す事を見る。対象: node_wake._pressed_ago・backing_off。
    根拠: 2026-12-31 の別の組の評価。未来の記録は「たった今」と見え、丸 1 日ボタンを押せなかった。"""
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    nodes.remember("pc", "hub_pressed_at", time.time() + 86400)
    nodes.remember("pc", "wake_failed_at", time.time() + 86400)
    nodes.remember("pc", "wake_fails", 3)
    h = hub(on_power=lambda: revive())
    _connect(h)
    assert not node_wake.backing_off("pc")
    assert asyncio.run(node_wake.wake(nodes.get("pc")))["ok"] is True and len(h.posts()) == 1


def test_stopping_aonexis_while_waking_is_not_a_failure_of_the_machine(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 起こしている途中で AONEXIS を止めた（更新・再起動）のを、起こせなかった回に数えない。知らせも、自動の起こしの控えも出さない。
    評価: 電源ボタンを押した後の待ちで取り消し、失敗の回数・知らせ・控えが無い事と、押した印は残る（押し直さない）事を見る。対象: node_wake._run。
    根拠: 2026-12-31 の別の組の評価。止めるたびに「起こせませんでした」が出て、次の 5 分は起こさなかった。"""
    from app.models_mgmt import node_board

    told = []
    monkeypatch.setattr(node_ops, "_alert", lambda *a, **k: told.append(a[1]))
    monkeypatch.setattr(node_board, "emit", lambda node, event, detail=None, **kw: told.append(event) or True)
    node, _, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)
    _short_timeout(monkeypatch, 5)

    async def stopped_midway():
        task = node_wake.start(node)
        while not h.posts():
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(stopped_midway())
    node_wake.reset()                                                # 再起動
    assert not nodes.get("pc").get("wake_fails") and told == [] and not node_wake.backing_off("pc")
    assert nodes.get("pc")["hub_pressed_at"] > 0


def test_the_time_spent_falling_asleep_does_not_shorten_the_time_to_wake(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 眠りきるのを待った時間（最大 75 秒）が、起こす締め切りを食わない。
    評価: 締め切り（1 秒）より長く眠りきるのを待たせ、電源ボタンを押した 0.5 秒後に起きてくる機械を、起きたと見る。対象: node_wake._run（_settle の後から数える）。
    根拠: 2026-12-31 の別の組の評価。押した直後に「起きなかった」と決め、起きてくる機械を失敗に数えた。"""
    import threading

    node, revive, _ = _sleeping(mocks, HUBPOWER)
    nodes.remember("pc", "sleep_asked", {"at": time.time(), "by": "auto"})
    h = hub(on_power=lambda: threading.Timer(0.5, revive).start())
    _connect(h)
    _short_timeout(monkeypatch, 2.0)
    monkeypatch.setattr(node_wake, "SETTLE_S", 2.2)
    result = asyncio.run(node_wake.wake(nodes.get("pc")))
    assert result["ok"] is True and result["waited_s"] < 2.0 and len(h.posts()) == 1
    assert [row["what"] for row in nodes.get("pc")["power_log"]] == ["sleep", "wake"]        # 応答が切れたのを、ここで確かめた


def test_repeated_failures_back_off_longer_and_tell_people_once(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 起こせない機械へ、頼まれるたびに知らせを出さない・試し続けない。続けて失敗するほど長く控え、1 回起きれば元に戻る。
    評価: 3 回続けて失敗させ、控える秒・通知と掲示板の件数を見る。そのあと起こして、回数が消えることを見る。対象: node_wake._run・_backoff。
    根拠: 2026-12-28 利用者「不要になったら落とす…頻繁なオンオフはやめてほしい」と、設計 3 節（失敗したときの待ち方と、人への知らせ方）。"""
    from app.alerts import events
    from app.models_mgmt import node_board

    sent, posts = [], []
    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: sent.append(kw["title"]) or {"users": 1})
    monkeypatch.setattr(node_board, "emit", lambda node, event, detail=None, **kw: posts.append(event) or True)
    monkeypatch.setattr(node_wake, "PRESS_LOCK_S", 0.0)
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    h = hub()
    _connect(h)
    _short_timeout(monkeypatch)
    waits = []
    for _ in range(3):
        asyncio.run(node_wake.wake(nodes.get("pc")))
        waits.append(round(node_wake._failed_until["pc"] - time.monotonic(), -1))  # noqa: SLF001
    assert waits == [300, 900, 3600] and nodes.get("pc")["wake_fails"] == 3
    assert posts == ["wake_failed"] and len(sent) == 1 and "起こせませんでした" in sent[0]
    h.on_power = lambda: revive()
    assert asyncio.run(node_wake.wake(nodes.get("pc")))["ok"] is True
    assert nodes.get("pc")["wake_fails"] == 0 and not node_wake.backing_off("pc") and posts[-1] == "woke"
    assert nodes.get("pc")["power_log"][-1]["what"] == "wake"        # この機械が起こした回として残る（使い終わったら、この機械が眠らせる）


def test_wol_gives_way_to_the_hub_after_twice_the_usual_wake_time(mocks, hub, monkeypatch):  # noqa: F811
    """目的: WoL が効かない日に、上限（120 秒）いっぱい待たずにハブへ進む。待つのは、前に起きた秒数の 2 倍（下限つき）。
    評価: 上限 30 秒・前に 1 秒で起きた機械で、ハブが押されるまでの秒。対象: node_wake._run。根拠: 設計 3 節の 2。"""
    power = {**HUBPOWER, "mac_address": "aa:bb:cc:dd:ee:ff", "broadcast": "192.168.1.255"}
    node, revive, _ = _sleeping(mocks, power)
    nodes.remember("pc", "wake_seconds", 1)
    monkeypatch.setattr(node_wake, "WOL_FIRST_MIN_S", 0.3)
    h = hub(on_power=lambda: revive())
    _connect(h)
    sender = Sender(monkeypatch)
    _short_timeout(monkeypatch, 30.0)
    result = asyncio.run(node_wake.wake(nodes.get("pc")))
    assert result["ok"] and result["method"] == "homehub" and len(sender.sent) >= 1 and 2.0 <= result["waited_s"] < 6.0


def test_a_machine_that_is_going_to_sleep_is_woken_only_after_it_is_down(mocks, hub, monkeypatch):  # noqa: F811
    """目的: 眠らせた直後に頼まれたとき、眠る途中の機械へ合図を送らない（取りこぼす。電源ボタンなら切れる）。
    評価: 眠らせた記録の直後に起こし、機械が応答しなくなるまでハブへ何も届かないことを見る。対象: node_wake._settle。根拠: 設計 2.2「眠りかけに頼まれた」。"""
    node, revive, _ = _sleeping(mocks, HUBPOWER)
    node_ops.log_power("pc", "sleep", "auto")
    h = hub(on_power=lambda: revive())
    _connect(h)
    seen = []

    async def still_up(_node):
        seen.append(len(h.posts()))
        return len(seen) < 4

    monkeypatch.setattr(node_wake, "_alive", still_up)
    monkeypatch.setattr(node_wake, "SETTLE_S", 0.1)
    assert asyncio.run(node_wake.wake(nodes.get("pc")))["ok"] is True
    assert seen[:4] == [0, 0, 0, 0] and len(h.posts()) == 1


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


# ---- LAN の住所へ届かないとき（2027-01-02 利用者「Mac から QnapHomeHub に接続できない」。macOS は、常駐のプログラムが家の LAN へ出るのを断る） ----

LAN, TAIL = "http://192.168.1.57:8787", "http://100.64.0.7:8787"


@pytest.fixture()
def far(monkeypatch):
    """ハブは LAN の 192.168.1.57 と、Tailscale の 100.64.0.7。closed の宛先へは出られない。sent に、送った宛先が残る。"""
    import errno
    from types import SimpleNamespace

    import httpx

    from app.config import get_config
    from app.models_mgmt import node_pair

    world = SimpleNamespace(sent=[], closed={"192.168.1.57"}, lost=httpx.ConnectError,
                            peers=[{"ip": "100.64.0.9", "direct": "192.168.1.9"}, {"ip": "100.64.0.7", "direct": "192.168.1.57"}])

    def answer(request: httpx.Request) -> httpx.Response:
        world.sent.append(str(request.url).split("/api")[0])
        if request.url.host in world.closed:
            raise world.lost("No route to host") from OSError(errno.EHOSTUNREACH, "No route to host")
        return httpx.Response(200, json={"devices": DEVICES})

    def client(node, base_url, **kw):
        host = base_url.split("//")[1].split(":")[0]
        assert host == "192.168.1.57" or node["linked"] == [host]                   # 設定に無い住所は、このハブの分だけ許す
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    async def tailscale_peers():
        return [dict(peer) for peer in world.peers], "ok"

    monkeypatch.setattr(get_config().egress, "lan_allowed_hosts", ["192.168.1.57"])
    monkeypatch.setattr(nodes, "http_client", client)
    monkeypatch.setattr(node_pair, "tailscale_peers", tailscale_peers)
    yield world
    homehub.disconnect()


def test_a_hub_out_of_reach_on_the_lan_is_reached_over_tailscale(far):
    out = asyncio.run(homehub.connect(LAN, KEY))
    assert out["connected"] and out["base_url"] == TAIL and len(out["devices"]) == 2
    asyncio.run(homehub.refresh())
    assert asyncio.run(homehub.press_power("SteamMachine"))
    assert far.sent == [LAN] + [TAIL] * 3
    assert asyncio.run(homehub.connect(TAIL, KEY))["base_url"] == TAIL       # 画面に出ている宛先のまま、鍵を入れ直せる


def test_a_hub_saved_with_the_lan_address_recovers_by_itself(far):
    """LAN の住所で保存済みの物（前の版・Linux から写した設定）も、電源ボタンを押すときに別の道でつながる。元の道が戻れば、そちらも使える。"""
    far.closed.clear()
    assert asyncio.run(homehub.connect(LAN, KEY))["base_url"] == LAN and far.sent == [LAN]      # LAN で届くなら、今までどおり
    nodes.put_raw_setting(homehub.SETTING, {k: v for k, v in nodes.raw_setting(homehub.SETTING).items() if k != "routes"})
    far.closed.add("192.168.1.57")
    far.sent.clear()
    assert asyncio.run(homehub.press_power("SteamMachine")) and far.sent == [LAN, TAIL]
    assert asyncio.run(homehub.press_power("SteamMachine")) and far.sent == [LAN, TAIL, TAIL]    # 次からは、つながった道が先
    far.closed.clear(), far.closed.add("100.64.0.7")
    far.peers.clear()                                                                           # Tailscale が止まった
    assert asyncio.run(homehub.press_power("SteamMachine")) and homehub.view()["base_url"] == LAN


def test_the_button_is_not_pressed_twice_over_two_routes(far):
    """つながった後の失敗（書いている途中で切れた・返事が来ない）では、もう一方の道へ送り直さない。"""
    import httpx

    far.closed.clear()
    asyncio.run(homehub.connect(LAN, KEY))
    far.closed.add("192.168.1.57")
    for lost in (httpx.WriteError, httpx.ReadTimeout, httpx.ReadError, httpx.WriteTimeout):
        far.lost = lost
        far.sent.clear()
        try:
            assert asyncio.run(homehub.press_power("SteamMachine")) is False
        except homehub.HubError:
            pass
        assert far.sent == [LAN], lost


@pytest.mark.parametrize("peers", [[], [{"ip": "100.64.0.9", "direct": "192.168.1.58"}],
                                   [{"ip": "100.64.0.66", "direct": "192.168.1.57"}, {"ip": "100.64.0.7", "direct": "192.168.1.57"}]],
                         ids=["Tailscale なし", "別の機械だけ", "同じ住所に見える機械が 2 つ"])
def test_the_key_goes_only_to_the_same_machine(far, peers):
    """どの機械か決められなければ、鍵をほかの住所へ送らず、分かる理由を返す。"""
    far.peers[:] = peers
    with pytest.raises(homehub.HubError, match="100. で始まる住所"):
        asyncio.run(homehub.connect(LAN, KEY))
    assert far.sent == [LAN] and not homehub.configured()
    with pytest.raises(homehub.HubError, match="lan_allowed_hosts"):                            # 自分の Tailscale の相手でない住所は、今までどおり断る
        asyncio.run(homehub.connect("http://100.64.0.50:8787", KEY))
    assert far.sent == [LAN]


@pytest.mark.parametrize("use", [lambda: homehub.press_power("SteamMachine"), homehub.refresh], ids=["電源ボタン", "確かめる"])
def test_a_change_made_while_talking_to_the_hub_stays(far, monkeypatch, use):
    """道が切り替わる途中で、切った・鍵を入れ直したら、古い設定へ戻さない。"""
    other, real = KEY[:-1] + ("1" if KEY[-1] != "1" else "2"), homehub._request
    for during in ("切った", "入れ直した"):
        far.closed.clear()
        asyncio.run(homehub.connect(LAN, KEY))
        far.closed.add("192.168.1.57")

        async def talk(*args, **kw):
            answer = await real(*args, **kw)
            monkeypatch.setattr(homehub, "_request", real)
            homehub.disconnect()
            if during == "入れ直した":
                await homehub.connect(TAIL, other)
            return answer

        monkeypatch.setattr(homehub, "_request", talk)
        asyncio.run(use())
        assert homehub.configured() is (during == "入れ直した")
        assert during == "切った" or homehub._key(homehub._stored()) == other


def test_a_second_machine_at_rest_behind_the_same_address_is_noticed(monkeypatch):
    """同じ住所に見える 2 台のうち、片方が休んでいる間も、もう片方へ鍵を送らない。呼びかけて、住所が分かってから決める。"""
    from app.models_mgmt import node_pair

    called: list[str] = []

    async def tailscale(*args):
        called.extend(args[-1:] if args[0] == "ping" else [])
        return {"Peer": {ip: {"Online": True, "HostName": ip, "TailscaleIPs": [ip], "CurAddr": "192.168.1.57:41641" if ip in {"100.64.0.66", *called} else ""}
                         for ip in ("100.64.0.66", "100.64.0.7")}}, "ok"

    monkeypatch.setattr(node_pair, "tailscale", tailscale)
    assert asyncio.run(node_pair.tailnet_twin("192.168.1.57")) == "" and called == ["100.64.0.7"]


def test_a_resting_machine_is_called_once_before_giving_up(monkeypatch, tmp_path):
    """休んでいる相手の LAN の住所は、status に出ない。本物の命令の形（ping は --json を受けない）の偽物で通す。"""
    from app.models_mgmt import node_pair

    log, tool = tmp_path / "called", tmp_path / "tailscale"
    tool.write_text(f"""#!/bin/sh
echo "$@" >> {log}
case "$1 $*" in
  "ping "*--json*) exit 1;;
  "ping "*) touch {tmp_path}/awake;;
  *) [ -e {tmp_path}/awake ] && at=192.168.1.57:41641
     echo '{{"Peer":{{"a":{{"Online":true,"HostName":"nas","TailscaleIPs":["100.64.0.7"],"CurAddr":"'$at'"}}}}}}';;
esac
""")
    tool.chmod(0o755)
    monkeypatch.setattr(node_pair.platform, "tool", lambda name: str(tool))
    assert asyncio.run(node_pair.tailnet_twin("192.168.1.57")) == "100.64.0.7"
    assert [line.split()[0] for line in log.read_text().splitlines()] == ["status", "ping", "status"]
    assert asyncio.run(node_pair.tailnet_twin("192.168.1.99")) == ""
