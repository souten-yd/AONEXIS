"""USB でつないだ M5 の機器（ランチャー入りの StopWatch・CoreS3）へ、Wi-Fi・ControlDeck の住所・機器の鍵を書き込む。

利用者の依頼（2026-12-06）: 「機器ごとに Wi-Fi を設定したり組み付けの番号を入れるのは面倒。ControlDeck に登録したら Wi-Fi で
落とせるようにしたい」。家の Wi-Fi は ControlDeck に 1 回だけ預ける（パスワードは security.crypto で暗号化し、data の中・0600）。
画面で機器を選ぶと、番号を使わずに機器の鍵を作り（service.register_direct）、USB シリアルでランチャーへ送る。

ランチャーとの約束（souten-yd/M5BootLoader の src/main.cpp）:
- `ver` → `launcher <版> ...`。ランチャーでなければ書かない（アプリが動いているときは USB から再起動させてランチャーへ戻す）。
- `prov {json}` → 1 行の JSON（ok・ssid・ssid2・url・key の有無。パスワードと鍵は返さない）。
- `prov test` → 保存した Wi-Fi につなぎ、ControlDeck の目録まで取れたかを 1 行の JSON（つながらなければ段と理由）。
- USB から再起動させたとき（reset 理由 usb）は、ランチャーが 10 秒、命令を待って留まる。

注意（実機で確かめたこと）: ESP32-S3 の USB-Serial-JTAG は、起動の途中に書くと口が詰まる。起動の出力が静まってから書く。
口を他のプログラムが開いているときは触らない（開発の中継など）。
"""
from __future__ import annotations

import json
import os
import select as _select
import termios
import time
import fcntl
import struct
import threading
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException

from app.config import data_dir
from app.security.crypto import decrypt_text, encrypt_text

ESPRESSIF_VID = "303a"
_TIOCMGET = getattr(termios, "TIOCMGET", 0x5415)
_TIOCMSET = getattr(termios, "TIOCMSET", 0x5418)
_TIOCM_DTR = getattr(termios, "TIOCM_DTR", 0x002)
_TIOCM_RTS = getattr(termios, "TIOCM_RTS", 0x004)
_busy = threading.Lock()   # 書き込みは 1 台ずつ（2 度押し・2 つの画面から同じ口を開かない）


# ---------------------------------------------------------------- 預かった Wi-Fi


def _wifi_path() -> Path:
    return data_dir() / "companion" / "usb-wifi.json"


def load_wifi() -> dict:
    """{ssid, url, has_pass, ssid2, has_pass2}。パスワードは返さない。ssid2 は予備の接続先（無ければ空）。"""
    try:
        raw = json.loads(_wifi_path().read_text())
    except (OSError, ValueError):
        return {"ssid": "", "url": "", "has_pass": False, "ssid2": "", "has_pass2": False}
    return {"ssid": raw.get("ssid", ""), "url": raw.get("url", ""), "has_pass": bool(raw.get("pass")),
            "ssid2": raw.get("ssid2", ""), "has_pass2": bool(raw.get("pass2"))}


def _wifi_secret() -> tuple[str, str, str]:
    try:
        raw = json.loads(_wifi_path().read_text())
    except (OSError, ValueError):
        return "", "", ""
    password = decrypt_text(raw["pass"]) if raw.get("pass") else ""
    return raw.get("ssid", ""), password, raw.get("url", "")


def _wifi_secondary() -> dict:
    """機器へ送る予備の接続先。一度も設定していない（保存の記録にキーが無い）ときは {}＝prov に入れない
    （機器はキーが無ければ今の値を保つので、ControlDeck 以外で入れた予備を黙って消さない）。
    設定済みは {ssid2, pass2}、消した（空）は {ssid2: "", pass2: ""}＝機器は予備を消す。"""
    try:
        raw = json.loads(_wifi_path().read_text())
    except (OSError, ValueError):
        return {}
    if "ssid2" not in raw:
        return {}
    ssid2 = raw.get("ssid2", "")
    pass2 = decrypt_text(raw["pass2"]) if ssid2 and raw.get("pass2") else ""
    return {"ssid2": ssid2, "pass2": pass2}


def save_wifi(ssid: str, password: str | None, url: str, ssid2: str | None = None, password2: str | None = None) -> dict:
    """password が None なら今の値のまま（画面に値を戻さないため）。
    予備: ssid2 が None なら予備は触らない（password2 だけは変えられる）。ssid2 が空なら予備を消す（password2 も消える）。
    password2 が None なら今の値のまま。"""
    path = _wifi_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    old = {}
    try:
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    data = {"ssid": ssid, "url": url.rstrip("/"),
            "pass": old.get("pass", "") if password is None else (encrypt_text(password) if password else "")}
    if ssid2 is not None or "ssid2" in old:
        new2 = old.get("ssid2", "") if ssid2 is None else ssid2
        data["ssid2"] = new2
        if not new2:
            data["pass2"] = ""
        else:
            # 名前を変えてパスワードを渡さないときは、前の接続先の鍵を新しい名前へ持ち越さない（空にする）
            keep = old.get("pass2", "") if new2 == old.get("ssid2", "") else ""
            data["pass2"] = keep if password2 is None else (encrypt_text(password2) if password2 else "")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    return load_wifi()


# ---------------------------------------------------------------- USB の名乗りと登録した機器の対応


def _known_path() -> Path:
    return data_dir() / "companion" / "usb-devices.json"


def known_devices() -> dict[str, str]:
    """USB の名乗り（Espressif の USB-Serial-JTAG は MAC）→ 登録した機器の id。USB で登録したときだけ記録する。"""
    try:
        data = json.loads(_known_path().read_text())
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def remember(serial: str, device_id: str) -> str | None:
    """この名乗りの機器を device_id として覚える。前に覚えていた id を返す（登録し直しの古い鍵を取り消すため）。"""
    if not serial:
        return None
    data = known_devices()
    old = data.get(serial)
    data[serial] = device_id
    path = _known_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)
    return old if old != device_id else None


# ---------------------------------------------------------------- 機器を探す


@dataclass
class Port:
    path: str
    serial: str     # Espressif の USB-Serial-JTAG は MAC を名乗る
    busy: bool

    def out(self) -> dict:
        return {"port": self.path, "serial": self.serial, "busy": self.busy}


def _usb_attr(tty: str, name: str) -> str:
    node = Path("/sys/class/tty") / tty / "device"
    try:
        node = node.resolve()
    except OSError:
        return ""
    for parent in [node, *node.parents][:4]:
        f = parent / name
        if f.exists():
            try:
                return f.read_text().strip()
            except OSError:
                return ""
    return ""


def _open_by_others(dev: str) -> bool:
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            for fd in os.listdir(f"/proc/{pid}/fd"):
                if os.readlink(f"/proc/{pid}/fd/{fd}") == dev:
                    return True
        except OSError:
            continue
    return False


def list_ports() -> list[Port]:
    ports = []
    for tty in sorted(os.listdir("/sys/class/tty")) if Path("/sys/class/tty").exists() else []:
        if not tty.startswith("ttyACM"):
            continue
        if _usb_attr(tty, "idVendor").lower() != ESPRESSIF_VID:
            continue
        dev = f"/dev/{tty}"
        ports.append(Port(dev, _usb_attr(tty, "serial"), _open_by_others(dev)))
    return ports


# ---------------------------------------------------------------- シリアル


class Serial:
    def __init__(self, path: str) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = 0                                   # iflag
        attrs[1] = 0                                   # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0                                   # lflag
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        self.buf = b""

    def close(self) -> None:
        os.close(self.fd)

    def _lines(self, dtr: bool, rts: bool) -> None:
        bits = struct.unpack("I", fcntl.ioctl(self.fd, _TIOCMGET, struct.pack("I", 0)))[0]
        bits = (bits | _TIOCM_DTR) if dtr else (bits & ~_TIOCM_DTR)
        bits = (bits | _TIOCM_RTS) if rts else (bits & ~_TIOCM_RTS)
        fcntl.ioctl(self.fd, _TIOCMSET, struct.pack("I", bits))

    def hard_reset(self) -> None:
        """esptool の hard reset と同じ（RTS で EN を引く）。USB-Serial-JTAG はこれでチップを再起動する。"""
        self._lines(False, True)
        time.sleep(0.1)
        self._lines(False, False)

    def read(self, seconds: float) -> bytes:
        out = b""
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            ready, _, _ = _select.select([self.fd], [], [], min(left, 0.2))
            if ready:
                try:
                    chunk = os.read(self.fd, 4096)
                except OSError:
                    chunk = b""
                if not chunk:   # 口が消えた（再列挙）
                    time.sleep(0.1)
                    continue
                out += chunk
        return out

    def quiet(self, idle: float, limit: float) -> bytes:
        """出力が idle 秒止まるまで読む（最長 limit 秒）。"""
        out = b""
        end = time.monotonic() + limit
        while time.monotonic() < end:
            chunk = self.read(idle)
            if not chunk:
                break
            out += chunk
        return out

    def write(self, data: bytes) -> None:
        end = time.monotonic() + 3
        while data:
            if time.monotonic() > end:
                raise HTTPException(status_code=504, detail="機器が受け取りません（USB の口が詰まっています。抜き差ししてください）")
            _, ready, _ = _select.select([], [self.fd], [], 0.2)
            if ready:
                n = os.write(self.fd, data)
                data = data[n:]

    def command(self, line: str, want: str, seconds: float) -> str:
        """1 行を送り、want で始まる行が来るまで待つ。"""
        self.write((line + "\n").encode())
        got = b""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got += self.read(0.3)
            for raw in got.split(b"\n"):
                text = raw.decode("utf-8", "replace").strip()
                if text.startswith(want):
                    return text
        return ""


def _launcher(ser: Serial) -> str:
    # 機器が起動の途中なら、書くと口が詰まる。出力が静まるのを待ってから最初の 1 行を書く
    ser.quiet(idle=1.5, limit=8.0)
    reply = ser.command("ver", "launcher ", 2.0)
    if reply:
        return reply
    # アプリが動いている（またはランチャーが起動の途中）: USB から再起動させ、起動が静まってから聞く。
    # 再起動の理由が usb のとき、ランチャーは 10 秒命令を待って留まる。
    ser.hard_reset()
    ser.quiet(idle=1.5, limit=8.0)
    return ser.command("ver", "launcher ", 3.0)


_BOARD_NAMES = {"stopwatch": "StopWatch", "cores3": "CoreS3"}
_UNKNOWN_BOARD_NAME = "M5"


def parse_board(reply: str) -> str:
    """`selfupdate status` の返事（`launcher 0.5.0 board=cores3 mark=...`）から機種を読む。読めなければ空（古いランチャー）。"""
    for token in reply.split():
        if token.startswith("board="):
            return token[len("board="):].strip().lower()
    return ""


def auto_name(board: str, taken: list[str] | tuple[str, ...] | set[str]) -> str:
    """機器の名前を機種から決める（利用者が名前を入れなかったとき）。
    stopwatch → StopWatch・cores3 → CoreS3・不明 → M5。taken（その利用者の使える機器の名前）に同じ名前があれば " 2"・" 3" … を足す。"""
    base = _BOARD_NAMES.get(board, _UNKNOWN_BOARD_NAME)
    used = {t.strip().casefold() for t in taken}
    name, n = base, 1
    while name.casefold() in used:
        n += 1
        name = f"{base} {n}"
    return name


def _board(ser: Serial) -> str:
    """ランチャー 0.4.1 以上は `selfupdate status` に board= を載せる。答えない・載せない（古い）なら空。"""
    return parse_board(ser.command("selfupdate status", "launcher ", 1.5))


def provision(port: str, name: str | None, key: str, taken: list[str] | None = None, *, capture_board: bool = False) -> dict:
    """預かった Wi-Fi・住所と鍵を書き込み、機器から Wi-Fi と ControlDeck に届くかを試す。
    name が空（None）なら機種から自動で決める（taken は使える機器の名前。決めた名前は返事の name）。"""
    ssid, password, url = _wifi_secret()
    if not ssid or not url:
        raise HTTPException(status_code=409, detail="先に家の Wi-Fi と ControlDeck の住所を保存してください")
    found = {p.path: p for p in list_ports()}
    if port not in found:
        raise HTTPException(status_code=404, detail="その USB の機器が見つかりません")
    if found[port].busy:
        raise HTTPException(status_code=409, detail="その USB の口は別のプログラムが使っています")
    if not _busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="ほかの機器へ書き込み中です。終わってから押してください")
    try:
        return {**_provision(port, name, key, ssid, password, url, _wifi_secondary(), taken or [], capture_board=capture_board), "serial": found[port].serial}
    finally:
        _busy.release()


def _provision(port: str, name: str | None, key: str, ssid: str, password: str, url: str, secondary: dict | None = None,
               taken: list[str] | None = None, *, capture_board: bool = False) -> dict:
    ser = Serial(port)
    try:
        ver = _launcher(ser)
        if not ver:
            raise HTTPException(status_code=422, detail="ランチャーが応答しません（ランチャーの入った M5 の機器だけに書き込めます）")
        board = _board(ser) if capture_board or not name else ""
        if not name:
            name = auto_name(board, taken or [])
        body = json.dumps({"ssid": ssid, "pass": password, "url": url, "key": key, "name": name, **(secondary or {})},
                          ensure_ascii=False)
        saved = ser.command("prov " + body, "{", 5.0)
        try:
            saved_json = json.loads(saved)
        except ValueError:
            saved_json = {}
        if not saved_json.get("ok"):
            raise HTTPException(status_code=422, detail="ランチャーが設定を受け取りませんでした（ランチャーが古いかもしれません）")
        test = ser.command("prov test", "{", 45.0)
        try:
            test_json = json.loads(test)
        except ValueError:
            test_json = {"ok": 0, "stage": "timeout"}
    finally:
        ser.close()
    out = {"name": name, "launcher": ver.split()[1] if len(ver.split()) > 1 else "", "saved": saved_json, "test": test_json,
           "message": _explain(test_json)}
    if capture_board and board:
        out["observed_board"] = board
    # 古いランチャーは返事に ssid2 を入れない＝予備に未対応（登録そのものは失敗にしない）。予備を送ったときだけ言う。
    if secondary and secondary.get("ssid2"):
        out["secondary_supported"] = "ssid2" in saved_json
    return out


_WEAK_RSSI = -80   # これより弱いと鍵の交換が落ちやすい（dBm）
_AUTH_WPA3_ONLY = 6   # wifi_auth_mode_t の WPA3_PSK（WPA2 との混在は 7）


def _explain(test: dict) -> str:
    if test.get("ok"):
        return f"Wi-Fi と ControlDeck につながりました（アプリ {test.get('apps', 0)} 件）"
    stage = test.get("stage")
    if stage == "wifi":
        return _explain_wifi(test)
    if stage == "controldeck":
        return f"Wi-Fi にはつながりましたが、ControlDeck に届きません: {test.get('error', '')}（住所を確かめてください）"
    return "機器から結果が返りませんでした"


def _explain_wifi(test: dict) -> str:
    """Wi-Fi でつまずいた理由の言葉。

    reason（esp-idf の wifi_err_reason_t）15・204 は鍵の交換の時間切れで、パスワード違いと決めつけない
    （2026-12-06 の StopWatch: 前日につながっていた値と、利用者が入れ直した値が同じパスワードのまま 15 が続いた）。
    同じ名前の別の AP（近所の初期名の機器・中継器）や弱い電波でも出る。ランチャーの prov test が返す
    aps（同じ名前の AP の数）・rssi（最も強い電波）・channel・auth（M5BootLoader #8 から）があれば、それで言葉を選ぶ。
    """
    status = test.get("status")
    reason = test.get("reason")
    aps = test.get("aps")          # 無い（古いランチャー）は None
    rssi = test.get("rssi")
    channel = test.get("channel")
    auth = test.get("auth")
    where = f"（いちばん強い電波 {rssi} dBm・チャンネル {channel}）" if aps and rssi is not None else ""
    if aps == 0 or reason == 201 or status == 1:
        return "Wi-Fi が見つかりません（名前の誤りか、5GHz だけの Wi-Fi。機器は 2.4GHz だけ）"
    if reason in (2, 15, 202, 204) or status in (4, 6):
        if aps is not None and aps >= 2:
            return (f"同じ名前の Wi-Fi が {aps} 個見えます{where}。メッシュ・中継器なら正常ですが、近所に同じ名前（初期名）の機器があると"
                    "そちらへつなぎに行って鍵の交換に失敗します。パスワードが正しければ、ルーターの Wi-Fi の名前を他と重ならない名前に変えてください")
        if aps == 1 and rssi is not None and rssi < _WEAK_RSSI:
            return f"Wi-Fi の電波が弱く、鍵の交換が間に合いません{where}。機器を Wi-Fi の親機の近くに置いて、もう一度登録してください"
        if auth == _AUTH_WPA3_ONLY:
            return f"Wi-Fi が WPA3 だけの設定です{where}。ルーターを WPA2/WPA3 の混在にしてください"
        if reason == 202:
            return f"Wi-Fi のパスワードが違います{where}"
        return (f"Wi-Fi の鍵の交換に失敗しました{where}。パスワードの誤り・電波の弱さ・同じ名前の別の Wi-Fi のどれかです。"
                "パスワードを確かめ、機器を親機の近くに置いて、もう一度登録してください")
    return f"Wi-Fi につながりませんでした（status {status}）"
