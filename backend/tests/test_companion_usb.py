"""USB でつないだ M5 の機器への設定の書き込み: app/companion/usb.py と /companion/usb*。

目的:
- 家の Wi-Fi は 1 回だけ預かる。パスワードは暗号化してファイルに置き（平文で残さない・0600）、API は返さない。
- 書き込み: 番号なしで鍵を作り、ランチャーへ `prov {json}` で Wi-Fi・住所・鍵を送り、`prov test` の結果を利用者の言葉で返す。
- 予備（2 つめ）の Wi-Fi: 保存・暗号化・API で返さない（有無だけ）。prov に ssid2/pass2 を載せ、空で消す（"ssid2":""）。
  一度も設定していなければキーを送らない（機器は今の値を保つ）。古いランチャー（返事に ssid2 が無い）でも登録は失敗にしない。
- 守り: ランチャーが答えない機器・別のプログラムが開いている口には書かない。書けなかったら作った鍵は取り消す。管理者だけ。
- つながらない理由の言葉: reason 15（鍵の交換の時間切れ）を「パスワードが違います」と言い切らない。ランチャーが返す
  同名の AP の数・最も強い電波・認証方式で、同名の別の AP・弱い電波・WPA3 だけを言い分ける（2026-12-06 の StopWatch は、
  正しいパスワードのまま 15 が続いた）。
- 機器の名前の自動: 名前を入れなければ、ランチャーの `selfupdate status` の board= から stopwatch→StopWatch・cores3→CoreS3・不明（古いランチャー）→M5。
  使える機器に同じ名前があれば " 2"・" 3"。同じ USB の名乗りで登録し直す物と取り消し済みは数えない。決めた名前は prov の name で機器へ送り DB にも入る。
  利用者が入れた名前（古い画面の "StopWatch" も）はそのまま。
- 艦隊ペア試験: 既定で無効。利用者のUSB登録済み機器・機種・接続口を読むだけで、シリアルを開かず登録や資格発行もしない。
評価: 擬似端末（pty）でランチャーの返事をまねて API を通す。実機（StopWatch・CoreS3）は PR に記録。
対象: route:companion-usb-provision, file:backend/app/companion/usb.py
根拠: 2026-12-06 利用者「M5 ランチャーは、わざわざ設定したり Wi-Fi 設定するのめんどい。ControlDeck に登録したら Wi-Fi で
ダウンロードできるのであればそっちをやりたい」。Wi-Fi は ControlDeck に預けてよい（同日の回答）。
2026-12-09 利用者「名前勝手につけてくれない？」（名前の欄を全部の口で共有していて、CoreS3 が「StopWatch」、StopWatch が「M5CoreS3」になった）。
"""
from __future__ import annotations

import json
import os
import stat
import threading

import pytest
from sqlalchemy import select

from app.companion import usb
from app.config import data_dir
from app.database import SessionLocal
from app.models import CompanionDevice
from tests.conftest import CSRF_HEADERS


class FakeLauncher:
    """擬似端末の向こうでランチャーの返事をまねる。"""

    def __init__(self, test_reply: dict | None = None, launcher: bool = True, secondary_aware: bool = True,
                 board: str | None = "stopwatch") -> None:
        self.board = board   # None は古いランチャー（selfupdate status に board= を載せない）
        self.secondary_aware = secondary_aware
        self.master, slave = os.openpty()
        self.path = os.ttyname(slave)
        self._slave = slave
        self.got: list[str] = []
        self.test_reply = test_reply or {"ok": 1, "ip": "10.0.0.9", "rssi": -50, "apps": 3}
        self.launcher = launcher
        self._stop = False
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self) -> None:
        buf = b""
        while not self._stop:
            try:
                chunk = os.read(self.master, 4096)
            except OSError:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                text = line.decode().strip()
                self.got.append(text)
                if not self.launcher:
                    continue
                if text == "ver":
                    reply = "launcher 0.3.1 reset=usb heap=1 psram=2"
                elif text == "selfupdate status":
                    reply = f"launcher 0.5.0 board={self.board} mark=1" if self.board else "launcher 0.3.1 mark=1"
                elif text.startswith("prov {"):
                    body = json.loads(text[5:])
                    reply = {"ok": 1, "ssid": body["ssid"], "url": body["url"], "key": 1, "name": body["name"]}
                    if self.secondary_aware:   # 古いランチャーは ssid2 を返事に入れない
                        reply["ssid2"] = body.get("ssid2", "")
                    reply = json.dumps(reply)
                elif text == "prov test":
                    reply = json.dumps(self.test_reply)
                else:
                    continue
                os.write(self.master, (reply + "\r\n").encode())

    def close(self) -> None:
        self._stop = True
        os.close(self.master)
        os.close(self._slave)


@pytest.fixture(autouse=True)
def _clean():
    path = data_dir() / "companion" / "usb-wifi.json"
    known = data_dir() / "companion" / "usb-devices.json"
    path.unlink(missing_ok=True)
    known.unlink(missing_ok=True)
    yield
    path.unlink(missing_ok=True)
    known.unlink(missing_ok=True)
    with SessionLocal() as db:
        for row in db.execute(select(CompanionDevice)).scalars():
            db.delete(row)
        db.commit()


def _save_wifi(admin_client, password="secret-pass-1"):
    r = admin_client.put("/api/v1/companion/usb/wifi", headers=CSRF_HEADERS,
                         json={"ssid": "home", "password": password, "url": "http://10.0.0.2:8765/"})
    assert r.status_code == 200, r.text
    return r.json()


def test_wifi_is_encrypted_and_never_returned(admin_client):
    out = _save_wifi(admin_client)
    assert out == {"ssid": "home", "url": "http://10.0.0.2:8765", "has_pass": True, "ssid2": "", "has_pass2": False}
    path = data_dir() / "companion" / "usb-wifi.json"
    assert "secret-pass-1" not in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    status = admin_client.get("/api/v1/companion/usb").json()
    assert "secret-pass-1" not in json.dumps(status)
    # password を省くと今の値のまま
    admin_client.put("/api/v1/companion/usb/wifi", headers=CSRF_HEADERS, json={"ssid": "home2", "url": "http://10.0.0.2:8765"})
    assert usb._wifi_secret()[:2] == ("home2", "secret-pass-1")


def test_unknown_port_is_refused(admin_client, monkeypatch):
    """一覧（/sys で Espressif と分かった口）に無い口には書かない。"""
    _save_wifi(admin_client)
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM0"})
    assert r.status_code == 404


def test_provision_end_to_end(admin_client, monkeypatch):
    _save_wifi(admin_client)
    fake = FakeLauncher()
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7", "name": "時計"})
    finally:
        fake.close()
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["test"]["ok"] == 1 and "つながりました" in body["message"]
    assert body["device"]["state"] == "active" and body["device"]["name"] == "時計"
    sent = json.loads(next(x for x in fake.got if x.startswith("prov {"))[5:])
    assert sent["ssid"] == "home" and sent["pass"] == "secret-pass-1" and sent["url"] == "http://10.0.0.2:8765"
    assert sent["key"].startswith("cdk_")
    assert "cdk_" not in json.dumps(body) and "secret-pass-1" not in json.dumps(body)


def test_wifi_failure_is_explained(admin_client, monkeypatch):
    _save_wifi(admin_client)
    fake = FakeLauncher(test_reply={"ok": 0, "stage": "wifi", "status": 1})
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    finally:
        fake.close()
    assert r.status_code == 200 and "2.4GHz" in r.json()["message"]


def test_handshake_timeout_is_not_called_a_wrong_password(admin_client, monkeypatch):
    """実機の StopWatch（2026-12-06）: status 6・reason 15 は、正しいパスワード（前日につながっていた値と、入れ直した値が同じ）でも続いた。
    15 は鍵の交換の時間切れで、同じ名前の別の AP・弱い電波でも出る。「パスワードが違います」と言い切らず、確かめることを並べる。"""
    _save_wifi(admin_client)
    fake = FakeLauncher(test_reply={"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 2, "rssi": -80, "channel": 6, "auth": 3})
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    finally:
        fake.close()
    msg = r.json()["message"]
    assert "パスワードが違います" not in msg
    assert "鍵の交換に失敗" in msg and "電波" in msg and "同じ名前" in msg


@pytest.mark.parametrize("test, must, must_not", [
    # ランチャー（M5BootLoader #8 から）が返す同名の AP の数・最も強い電波で言葉を選ぶ
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 3, "rssi": -55, "channel": 6, "auth": 3},
     ["同じ名前の Wi-Fi が 3 個", "-55 dBm", "チャンネル 6"], ["パスワードが違います"]),
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 1, "rssi": -86, "channel": 11, "auth": 3},
     ["電波が弱く", "-86 dBm"], ["パスワードが違います"]),
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 1, "rssi": -60, "channel": 1, "auth": 6},
     ["WPA3 だけ"], []),
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 1, "rssi": -60, "channel": 1, "auth": 3},
     ["鍵の交換に失敗", "-60 dBm"], ["パスワードが違います"]),
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 202, "aps": 1, "rssi": -50, "channel": 1, "auth": 3},
     ["パスワードが違います"], []),
    ({"ok": 0, "stage": "wifi", "status": 1, "reason": 201, "aps": 0, "rssi": 0, "channel": 0, "auth": -1},
     ["見つかりません", "2.4GHz"], []),
    ({"ok": 0, "stage": "wifi", "status": 6, "reason": 15, "aps": 0, "rssi": 0, "channel": 0, "auth": -1},
     ["見つかりません"], ["パスワード"]),
])
def test_wifi_failure_words_use_the_scan(test, must, must_not):
    msg = usb._explain(test)
    for w in must:
        assert w in msg
    for w in must_not:
        assert w not in msg


def test_busy_port_and_non_launcher_are_refused_and_key_revoked(admin_client, monkeypatch):
    _save_wifi(admin_client)
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", True)])
    r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    assert r.status_code == 409

    fake = FakeLauncher(launcher=False)
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    monkeypatch.setattr(real_serial, "hard_reset", lambda self: None)
    monkeypatch.setattr(real_serial, "quiet", lambda self, idle, limit: b"")
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    finally:
        fake.close()
    assert r.status_code == 422
    with SessionLocal() as db:
        states = [d.revoked_at is not None for d in db.execute(select(CompanionDevice)).scalars()]
    assert states and all(states)   # 作った鍵は 2 つとも取り消し済み


def test_provision_requires_saved_wifi_and_admin(admin_client, client, monkeypatch):
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    assert r.status_code == 409
    r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/etc/passwd"})
    assert r.status_code == 422


def _provision_once(admin_client, monkeypatch, name):
    fake = FakeLauncher()
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "B8:1F:00:00:00:01", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7", "name": name})
    finally:
        fake.close()
        monkeypatch.setattr(usb, "Serial", real_serial)
    assert r.status_code == 200, r.text
    return r.json()["device"]


def test_registered_device_is_recognised_and_reregistering_revokes_the_old_key(admin_client, monkeypatch):
    """利用者（2026-12-06）「登録済みの機器は判別可能？可能なら登録名を表示して」。USB の名乗り（MAC）で覚え、一覧に名前を出す。
    登録し直したら前の鍵（機器にはもう無い）を取り消し、使えない行を残さない。"""
    _save_wifi(admin_client)
    status = admin_client.get("/api/v1/companion/usb").json()
    assert "device" not in status["ports"][0]
    first = _provision_once(admin_client, monkeypatch, "うでどけい")
    port = admin_client.get("/api/v1/companion/usb").json()["ports"][0]
    assert port["device"]["id"] == first["id"] and port["device"]["name"] == "うでどけい"
    second = _provision_once(admin_client, monkeypatch, "うでどけい2")
    port = admin_client.get("/api/v1/companion/usb").json()["ports"][0]
    assert port["device"]["id"] == second["id"]
    listed = [d["id"] for d in admin_client.get("/api/v1/companion/devices").json()["devices"]]
    assert first["id"] not in listed and second["id"] in listed
    # 一覧から取り消したら、USB の行も「未登録」に戻る
    admin_client.delete(f"/api/v1/companion/devices/{second['id']}", headers=CSRF_HEADERS)
    assert "device" not in admin_client.get("/api/v1/companion/usb").json()["ports"][0]


def _prov_sent(admin_client, monkeypatch, secondary_aware=True):
    fake = FakeLauncher(secondary_aware=secondary_aware)
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json={"port": "/dev/ttyACM7"})
    finally:
        fake.close()
    assert r.status_code == 200, r.text
    return r.json(), json.loads(next(x for x in fake.got if x.startswith("prov {"))[5:])


def _put(admin_client, **extra):
    r = admin_client.put("/api/v1/companion/usb/wifi", headers=CSRF_HEADERS,
                         json={"ssid": "home", "url": "http://10.0.0.2:8765", **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_secondary_wifi_saved_encrypted_and_password_not_returned(admin_client):
    _put(admin_client, password="p1", ssid2="phone", password2="secret-pass-2")
    out = _put(admin_client)   # 予備を触らない保存では保たれる
    assert out["ssid2"] == "phone" and out["has_pass2"] is True
    assert "secret-pass-2" not in (data_dir() / "companion" / "usb-wifi.json").read_text()
    assert "secret-pass-2" not in json.dumps(admin_client.get("/api/v1/companion/usb").json())
    assert usb._wifi_secondary() == {"ssid2": "phone", "pass2": "secret-pass-2"}
    _put(admin_client, ssid2="phone", password2="new-pass-2")   # password2 を省くと今のまま・指定すれば変わる
    assert usb._wifi_secondary()["pass2"] == "new-pass-2"
    _put(admin_client, ssid2="phone")
    assert usb._wifi_secondary()["pass2"] == "new-pass-2"
    _put(admin_client, ssid2="car-hotspot")   # 名前を変えてパスワードを渡さないと、前の鍵を持ち越さない
    assert usb._wifi_secondary() == {"ssid2": "car-hotspot", "pass2": ""}
    assert admin_client.put("/api/v1/companion/usb/wifi", headers=CSRF_HEADERS,
                            json={"ssid": "h", "url": "http://x.example", "ssid2": "x" * 33}).status_code == 422


def test_prov_carries_secondary_and_clearing_sends_empty(admin_client, monkeypatch):
    _put(admin_client, password="p1", ssid2="phone", password2="secret-pass-2")
    body, sent = _prov_sent(admin_client, monkeypatch)
    assert sent["ssid2"] == "phone" and sent["pass2"] == "secret-pass-2"
    assert body["secondary_supported"] is True
    _put(admin_client, ssid2="")   # 消す
    assert load_after_clear(admin_client) == {"ssid2": "", "has_pass2": False}
    body, sent = _prov_sent(admin_client, monkeypatch)
    assert sent["ssid2"] == "" and sent["pass2"] == ""
    assert "secondary_supported" not in body


def load_after_clear(admin_client):
    w = admin_client.get("/api/v1/companion/usb").json()["wifi"]
    return {"ssid2": w["ssid2"], "has_pass2": w["has_pass2"]}


def test_prov_omits_secondary_when_never_set(admin_client, monkeypatch):
    """一度も設定していなければキーを送らない（機器は今の値を保つ）。"""
    _put(admin_client, password="p1")
    _, sent = _prov_sent(admin_client, monkeypatch)
    assert "ssid2" not in sent and "pass2" not in sent


def test_old_launcher_without_ssid2_reply_does_not_fail(admin_client, monkeypatch):
    _put(admin_client, password="p1", ssid2="phone", password2="secret-pass-2")
    body, _ = _prov_sent(admin_client, monkeypatch, secondary_aware=False)
    assert body["secondary_supported"] is False and body["test"]["ok"] == 1


# ---- 機器の名前の自動（2026-12-09 利用者「名前勝手につけてくれない？」。画面の名前の欄が全部の口で共有で、
#      CoreS3 が「StopWatch」・StopWatch が「M5CoreS3」になっていた）


def test_parse_board_reads_the_status_line():
    assert usb.parse_board("launcher 0.5.0 board=cores3 mark=abc") == "cores3"
    assert usb.parse_board("launcher 0.3.1 mark=abc") == ""   # 古いランチャー


@pytest.mark.parametrize("board,expected", [("stopwatch", "StopWatch"), ("cores3", "CoreS3"), ("", "M5"), ("mystery", "M5")])
def test_auto_name_by_board(board, expected):
    assert usb.auto_name(board, []) == expected


def test_auto_name_numbers_duplicates():
    assert usb.auto_name("cores3", ["CoreS3"]) == "CoreS3 2"
    assert usb.auto_name("cores3", ["CoreS3", "CoreS3 2", "StopWatch"]) == "CoreS3 3"
    assert usb.auto_name("stopwatch", ["CoreS3"]) == "StopWatch"
    assert usb.auto_name("cores3", [" coreS3 "]) == "CoreS3 2"   # 大文字小文字・前後の空白は同じ名前とみなす


def _auto_once(admin_client, monkeypatch, serial, board, name=None):
    fake = FakeLauncher(board=board)
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", serial, False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda path: real_serial(fake.path))
    try:
        payload = {"port": "/dev/ttyACM7", **({"name": name} if name is not None else {})}
        r = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS, json=payload)
    finally:
        fake.close()
        monkeypatch.setattr(usb, "Serial", real_serial)
    assert r.status_code == 200, r.text
    sent = json.loads(next(x for x in fake.got if x.startswith("prov {"))[5:])
    return r.json(), sent


def _names(admin_client):
    return sorted(d["name"] for d in admin_client.get("/api/v1/companion/devices").json()["devices"])


def test_provision_names_by_board_and_sends_it_to_the_device(admin_client, monkeypatch):
    _save_wifi(admin_client)
    body, sent = _auto_once(admin_client, monkeypatch, "AA:01", "cores3")
    assert body["device"]["name"] == "CoreS3" and sent["name"] == "CoreS3"
    body, sent = _auto_once(admin_client, monkeypatch, "AA:02", "stopwatch")
    assert body["device"]["name"] == "StopWatch" and sent["name"] == "StopWatch"
    assert _names(admin_client) == ["CoreS3", "StopWatch"]   # DB の名前も変わっている


def test_old_launcher_without_board_is_named_m5(admin_client, monkeypatch):
    _save_wifi(admin_client)
    body, sent = _auto_once(admin_client, monkeypatch, "AA:03", None)
    assert body["device"]["name"] == "M5" and sent["name"] == "M5"


def test_same_board_twice_is_numbered_but_reregistering_is_not(admin_client, monkeypatch):
    _save_wifi(admin_client)
    _auto_once(admin_client, monkeypatch, "AA:01", "cores3")
    body, _ = _auto_once(admin_client, monkeypatch, "AA:02", "cores3")
    assert body["device"]["name"] == "CoreS3 2"
    # 同じ名乗りで登録し直すと、前の物は取り消されるので数えない（名前は引き継がず、機種から付け直す）
    body, _ = _auto_once(admin_client, monkeypatch, "AA:02", "cores3")
    assert body["device"]["name"] == "CoreS3 2"
    body, _ = _auto_once(admin_client, monkeypatch, "AA:01", "stopwatch")   # 機種を取り違えていた機器の名前を直せる
    assert body["device"]["name"] == "StopWatch"
    assert _names(admin_client) == ["CoreS3 2", "StopWatch"]


def test_revoked_device_names_are_not_counted(admin_client, monkeypatch):
    _save_wifi(admin_client)
    first, _ = _auto_once(admin_client, monkeypatch, "AA:01", "cores3")
    admin_client.delete(f"/api/v1/companion/devices/{first['device']['id']}", headers=CSRF_HEADERS)
    body, _ = _auto_once(admin_client, monkeypatch, "AA:02", "cores3")
    assert body["device"]["name"] == "CoreS3"


def test_user_given_name_is_used_as_is(admin_client, monkeypatch):
    _save_wifi(admin_client)
    _auto_once(admin_client, monkeypatch, "AA:01", "cores3", name="机")
    body, sent = _auto_once(admin_client, monkeypatch, "AA:02", "cores3", name="机")   # 入れた名前は番号を付けない
    assert body["device"]["name"] == "机" and sent["name"] == "机"
    body, sent = _auto_once(admin_client, monkeypatch, "AA:03", "cores3", name="StopWatch")   # 古い画面の既定値もそのまま
    assert body["device"]["name"] == "StopWatch" and sent["name"] == "StopWatch"
    body, sent = _auto_once(admin_client, monkeypatch, "AA:04", "stopwatch", name="   ")   # 空白だけは自動
    assert body["device"]["name"] == "StopWatch 2"


def _fleet_select(admin_client, display, watch, port="/dev/ttyACM7", role="display", **extra):
    return admin_client.post("/api/v1/companion/usb/fleet-preview", headers=CSRF_HEADERS, json={
        "display_id": display, "watch_id": watch, "port": port, "usb_role": role, **extra,
    })


def test_fleet_preview_is_off_by_default_and_requires_csrf(admin_client, monkeypatch):
    from app.companion import fleet

    monkeypatch.delenv("CONTROL_DECK_FLEET_USB_PREVIEW", raising=False)
    monkeypatch.setattr(usb, "list_ports", lambda: [])
    assert "fleet_preview" not in admin_client.get("/api/v1/companion/usb").json()
    assert _fleet_select(admin_client, "a"*32, "b"*32).status_code == 404
    monkeypatch.setenv("CONTROL_DECK_FLEET_USB_PREVIEW", "1")
    assert fleet.enabled()
    body = {"display_id": "a"*32, "watch_id": "b"*32, "usb_role": "display", "port": "/dev/ttyACM7"}
    assert admin_client.post("/api/v1/companion/usb/fleet-preview", json=body).status_code == 403


def test_fleet_dry_run_binding_is_owner_role_and_exact_tty_scoped(admin_client, monkeypatch, tmp_path):
    from datetime import timedelta
    from app.companion import fleet, service
    from app.models import User, utcnow

    monkeypatch.setenv("CONTROL_DECK_FLEET_USB_PREVIEW", "1")
    records = tmp_path / "known-boards.json"
    monkeypatch.setattr(fleet, "_path", lambda: records)
    with SessionLocal() as db:
        admin = db.execute(select(User).where(User.username == "admin")).scalar_one()
        outsider = User(username="fleet-test-2", role_id=admin.role_id, password_hash="not-a-login")
        db.add(outsider)
        db.flush()
        d, w, foreign, free, expired = [
            service.register_direct(db, owner, name, "")[1] for owner, name in
            [(admin, "表示"), (admin, "操作"), (outsider, "別人"), (admin, "未USB登録"), (admin, "期限切れ")]]
        expired.expires_at = utcnow() - timedelta(days=1)
        db.commit()
        display, watch, outside, unregistered, stale = d.id, w.id, foreign.id, free.id, expired.id
    known = {"DS": display, "WS": watch, "OUT": outside, "OLD": stale}
    ports = [usb.Port("/dev/ttyACM7", "DS", False), usb.Port("/dev/ttyACM8", "WS", False),
             usb.Port("/dev/ttyACM9", "OUT", False), usb.Port("/dev/ttyACM10", "OTHER", False)]
    monkeypatch.setattr(usb, "known_devices", lambda: known)
    monkeypatch.setattr(usb, "list_ports", lambda: ports)

    def forbidden(*args, **kwargs):
        raise AssertionError("Preview must never open, modify or register hardware")

    for method in ("Serial", "provision", "remember", "save_wifi"):
        monkeypatch.setattr(usb, method, forbidden)
    monkeypatch.setattr(service, "register_direct", forbidden)
    monkeypatch.setattr(service, "revoke", forbidden)
    assert _fleet_select(admin_client, display, watch).json()["eligible"] is False
    fleet.record_board("DS", display, "cores3")
    fleet.record_board("WS", watch, "stopwatch")
    fleet.record_board("OUT", outside, "cores3")
    snapshot = records.read_bytes()
    response = _fleet_select(admin_client, display, watch)
    assert response.status_code == 200, response.text
    assert response.json() == {"dry_run": True, "can_write": False, "eligible": True, "usb_role": "display", "devices": {
        "display": {"id": display, "name": "表示", "board": "cores3", "registered": True},
        "watch": {"id": watch, "name": "操作", "board": "stopwatch", "registered": True},
    }}
    options = admin_client.get("/api/v1/companion/usb").json()["fleet_preview"]["devices"]
    assert {d["id"] for d in options} == {display, watch}
    assert _fleet_select(admin_client, display, watch, "/dev/ttyACM8", role="watch").status_code == 200
    assert _fleet_select(admin_client, outside, watch).status_code == 404
    assert _fleet_select(admin_client, stale, watch).status_code == 404
    assert _fleet_select(admin_client, display, unregistered).status_code == 409
    assert _fleet_select(admin_client, watch, display).status_code == 409  # verified roles reversed
    assert _fleet_select(admin_client, display, display).status_code == 422
    assert _fleet_select(admin_client, display, watch, "/dev/ttyACM8").status_code == 409  # wrong tty (own peer)
    assert _fleet_select(admin_client, display, watch, "/dev/ttyACM9").status_code == 409  # wrong owner tty
    assert _fleet_select(admin_client, display, watch, "/dev/ttyACM10").status_code == 409  # unregistered tty
    assert _fleet_select(admin_client, display, watch, "/dev/ttyACM11").status_code == 404
    assert _fleet_select(admin_client, display, watch, "/dev/ttyUSB0").status_code == 422
    assert _fleet_select(admin_client, display, watch, secret="never accepted").status_code == 422
    ports[0] = usb.Port("/dev/ttyACM7", "DS", True)
    assert _fleet_select(admin_client, display, watch).status_code == 409
    ports[0] = usb.Port("/dev/ttyACM7", "DS", False)
    ports.append(usb.Port("/dev/ttyACM11", "DS", False))
    assert _fleet_select(admin_client, display, watch).status_code == 409
    assert records.read_bytes() == snapshot
    # Name/old cached board cannot be treated as board evidence for a replacement device.
    assert fleet._board(fleet._records(), "DS", unregistered) is None


def test_fleet_optional_board_observation_comes_from_existing_enrollment(admin_client, monkeypatch, tmp_path):
    from app.companion import fleet

    monkeypatch.setenv("CONTROL_DECK_FLEET_USB_PREVIEW", "1")
    monkeypatch.setattr(fleet, "_path", lambda: tmp_path / "boards.json")
    _save_wifi(admin_client)
    device = FakeLauncher(board="cores3")
    monkeypatch.setattr(usb, "list_ports", lambda: [usb.Port("/dev/ttyACM7", "AA:BB", False)])
    real_serial = usb.Serial
    monkeypatch.setattr(usb, "Serial", lambda _: real_serial(device.path))
    try:
        enrolled = admin_client.post("/api/v1/companion/usb/provision", headers=CSRF_HEADERS,
                                     json={"port": "/dev/ttyACM7", "name": "表示用"})
    finally:
        device.close()
    assert enrolled.status_code == 200, enrolled.text
    d = enrolled.json()["device"]
    assert d["name"] == "表示用" and "observed_board" not in enrolled.json()
    assert "selfupdate status" in device.got
    status = admin_client.get("/api/v1/companion/usb").json()
    assert status["fleet_preview"]["devices"] == [{"id": d["id"], "name": "表示用", "board": "cores3", "registered": True}]
    assert "secret-pass-1" not in json.dumps(status) and "cdk_" not in json.dumps(status)
