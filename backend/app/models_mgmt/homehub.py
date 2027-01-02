"""家のハブ（QnapHomeHub）への接続: SwitchBot が機械の電源ボタンを押して起こす（2026-12-19 利用者）。

- ゲーム用 PC のように Wi-Fi だけの機械は、電源を切った状態から Wake-on-LAN では起こせない。ハブの SwitchBot が電源ボタンを物理的に押せば、
  切った状態・眠った状態のどちらからも起こせる。起こす処理の流れは node_wake.py（ここは「ハブへの 1 本の通信」だけを持つ）。
- 設定は 1 つ（宛先 = LAN の http の住所・鍵 hh_…）。data/nodes.json の settings.homehub へ、鍵は暗号化して保存する（画面・API・監査・ログへ出さない）。
  後で複数にできるよう、設定は id（今は "home" 固定）を持つ。
- 鍵は「機器と操作を絞った物」（QnapHomeHub の管理画面で作る）。使う API は 3 つだけ:
  GET /api/devices（保存時に鍵と機器の一覧を確かめる）・POST /api/devices/{id}/power（電源ボタンの短押し）。
  **forceOff・長押し・on・off・press はどこからも送らない**（電源の操作は power だけ。眠らせる・切るは代理の機能）。
- 通信は nodes.http_client（loopback 以外は egress の guarded_client＝設定 egress.lan_allowed_hosts に書いた LAN の宛先だけ・リダイレクトは辿らない）。
  宛先は保存の前に nodes.validate_base_url で検査する。
  LAN の宛先へ届かないときは、同じ機械の Tailscale の住所でつなぐ。両方の道を持ち、つながる方を使う（_reach）。
- 失敗は日本語で返す: 401 鍵が違う・403 許していない操作・429 誤りが続いて一時停止・つながらない・時間切れ。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.models_mgmt import nodes
from app.security import keystore

logger = logging.getLogger("control_deck.models.homehub")

HUB_ID = "home"                      # 今は 1 つだけ（設定は id を持つので、後で増やせる）
SETTING = "homehub"
KEY_RE = re.compile(r"^hh_[A-Za-z0-9_\-]{8,200}$")
TIMEOUT_S = 8.0
PRESS_TIMEOUT_S = 30.0               # ハブは押し終わってから返事をする（機器を探す・Bluetooth のつなぎ直しで 10 秒を超えることがある）
POWER_ACTION = "power"               # 送ってよい操作はこれだけ（forceOff・on・off・press は使わない）


class HubError(ValueError):
    """ハブとの通信の失敗（message は利用者向けの日本語。鍵の値は入れない）。"""

    def __init__(self, message: str, *, code: str = "error", status: int = 502, unsent: bool = False) -> None:
        super().__init__(message)
        self.message, self.code, self.status = message, code, status
        self.unsent = unsent                 # つなぐ前に失敗した（頼みは届いていないので、別の道で送ってよい）


def _stored() -> dict:
    return nodes.raw_setting(SETTING)


def configured() -> bool:
    cfg = _stored()
    return bool(cfg.get("base_url") and cfg.get("key"))


def _key(cfg: dict) -> str:
    return keystore.unseal(cfg.get("key"))       # 復号できなければ鍵なし


def normalize_devices(raw: Any) -> list[dict]:
    """GET /api/devices の応答から、使う項目だけを取り出す（id・name・deviceType・mode・controlProfile・actions）。"""
    items = raw.get("devices") if isinstance(raw, dict) else raw
    out: list[dict] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        device_id = str(item.get("id") or "").strip()
        if not nodes._DEVICE_ID_RE.match(device_id):  # noqa: SLF001 - 機器の id の形の検査は 1 か所（normalize_power と同じ）
            continue
        actions = item.get("actions")
        out.append({
            "id": device_id, "name": str(item.get("name") or device_id)[:80],
            "deviceType": str(item.get("deviceType") or "")[:40], "mode": str(item.get("mode") or "")[:40],
            "controlProfile": str(item.get("controlProfile") or "")[:40],
            "actions": [str(a)[:20] for a in actions][:12] if isinstance(actions, list) else [],
        })
    return out


def view() -> dict:
    """画面・API へ返す形。鍵の値は返さない（has_key だけ）。"""
    cfg = _stored()
    devices = cfg.get("devices") if isinstance(cfg.get("devices"), list) else []
    return {"id": HUB_ID, "connected": configured(), "base_url": str(cfg.get("base_url") or ""), "has_key": bool(cfg.get("key")),
            "devices": devices, "checked_at": str(cfg.get("checked_at") or "")}


def _explain(status: int) -> HubError:
    if status == 401:
        return HubError("ハブの鍵が違います。QnapHomeHub の管理画面で作った鍵（hh_…）を確かめてください", code="unauthorized", status=422)
    if status == 403:
        return HubError("この鍵では許されていない操作です。QnapHomeHub の管理画面で、その機器の電源（power）の操作を許した鍵を作ってください",
                        code="forbidden", status=422)
    if status == 429:
        return HubError("鍵の誤りが続いたため、QnapHomeHub が一時的に受け付けません（10 分ほど待ってからやり直してください）",
                        code="rate_limited", status=429)
    if status == 404:
        return HubError("ハブにその機器がありません（機器の選び直しが要ります）", code="not_found", status=422)
    return HubError(f"ハブがエラーを返しました（HTTP {status}）", code="no_reply" if status == 504 else "hub_error")      # 504 は、ハブが機器の返事を待ち切れなかった


async def _request(method: str, base_url: str, key: str, path: str, reply_s: float = TIMEOUT_S, *, linked: list[str] | None = None) -> Any:
    """ハブへ 1 本だけ送る（再送しない）。応答の JSON（なければ None）を返す。失敗は HubError。reply_s は返事を待つ秒（つなぐのを待つのは、いつも TIMEOUT_S）。
    linked は、設定に書いていなくても出てよい、このハブの Tailscale の住所（道 routes が持つ）。"""
    url = base_url.rstrip("/") + path
    try:
        async with nodes.http_client({"linked": linked or []}, base_url, timeout=httpx.Timeout(TIMEOUT_S, read=reply_s)) as client:
            response = await client.request(method, url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    except httpx.ReadTimeout as exc:         # 頼みは届いた。返事だけが来ない
        raise HubError("ハブの応答がありません（時間切れ）", code="no_reply") from exc
    except (httpx.ReadError, httpx.RemoteProtocolError) as exc:      # 頼みは届いた。返事の前か途中で切れた
        raise HubError("ハブの返事が途中で切れました", code="no_reply") from exc
    except httpx.TimeoutException as exc:
        raise HubError("ハブの応答がありません（時間切れ）", code="timeout", unsent=isinstance(exc, httpx.ConnectTimeout)) from exc
    except httpx.HTTPError as exc:
        # 例外の文には宛先が入ることがあるが、鍵は入らない（ヘッダーは出さない）。種類だけ記録する
        logger.info("ハブへつながりません: %s", exc.__class__.__name__)
        raise HubError("ハブへつながりません（宛先・LAN・egress.lan_allowed_hosts を確かめてください。ハブの機械に Tailscale が入っていれば、100. で始まる住所でもつなげます）",
                       code="unreachable", unsent=isinstance(exc, httpx.ConnectError)) from exc
    if response.status_code >= 400:
        raise _explain(response.status_code)
    try:
        return response.json()
    except ValueError:
        return None


def _routes(cfg: dict) -> list[dict]:
    """保存したハブへの道（[{url, linked}]。先頭が、前につながった道）。1 本だけ持つ前の版の設定も読む。"""
    return [dict(route) for route in cfg.get("routes") or []] or [{"url": str(cfg.get("base_url") or ""), "linked": []}]


async def _reach(routes: list[dict], key: str, method: str, path: str, reply_s: float = TIMEOUT_S) -> tuple[Any, list[dict]]:
    """道を順に試し、答えと、つながった道を先頭にした道の並びを返す。次の道へ進むのは、つなぐ前に失敗したときだけ（ボタンを 2 度押さない）。
    知っている道が全部だめなら、LAN の住所と同じ機械の Tailscale の住所を探す。macOS は、常駐のプログラムが家の LAN へ出るのを断る
    （Tailscale の住所へは出られる）ので、利用者が LAN の住所を入れてもつながるようにする。"""
    from app.models_mgmt import node_pair

    failed: HubError | None = None
    waiting, looked = list(routes), False
    while waiting or not looked:
        if not waiting:
            looked = True
            for route in [route for route in routes if not route["linked"]]:
                parts = urlsplit(route["url"])
                twin = await node_pair.tailnet_twin(parts.hostname or "")
                other = {"url": f"{parts.scheme}://{twin}" + (f":{parts.port}" if parts.port else ""), "linked": [twin]}
                if twin and other["url"] not in [known["url"] for known in routes]:
                    waiting.append(other)
                    routes = [*routes, other]
            continue
        route = waiting.pop(0)
        try:
            answer = await _request(method, route["url"], key, path, reply_s, linked=route["linked"])
        except HubError as exc:
            if not exc.unsent:
                raise
            failed = failed or exc
            continue
        return answer, [route, *(one for one in routes if one["url"] != route["url"])]
    assert failed is not None
    raise failed


def _save(cfg: dict, routes: list[dict], **more: Any) -> None:
    nodes.put_raw_setting(SETTING, {**cfg, **more, "base_url": routes[0]["url"], "routes": routes})


def _keep(cfg: dict, routes: list[dict], **more: Any) -> None:
    """ハブと話した後の保存。話している間に、切った・鍵を入れ直した・つなぎ先を替えたなら、そちらを残す（cfg は話す前の設定）。"""
    now = _stored()
    if (now.get("key"), now.get("base_url")) == (cfg.get("key"), cfg.get("base_url")):
        _save(now, routes, **more)


async def _own_address(root: str) -> list[str]:
    """利用者が入れた宛先が、いまオンラインの、自分の Tailscale の相手の住所ならその住所（設定に書かなくても出てよい）。"""
    from app.models_mgmt import node_pair

    host = urlsplit(root).hostname or ""
    return [host] if nodes.in_tailnet(host) and host in {peer["ip"] for peer in (await node_pair.tailscale_peers())[0]} else []


async def connect(base_url: str, key: str) -> dict:
    """宛先と鍵を確かめて（GET /api/devices）保存する。確かめに通らなければ保存しない。"""
    text = str(base_url or "").strip().rstrip("/")
    if "://" not in text:
        text = "http://" + text
    linked: list[str] = []
    try:
        try:
            root = nodes.validate_base_url(text)
        except ValueError:
            if not (linked := await _own_address(text)):
                raise
            root = nodes.validate_base_url(text, linked)
    except ValueError as exc:
        raise HubError(str(exc), code="bad_url", status=422) from exc
    token = str(key or "").strip()
    if not KEY_RE.match(token):
        raise HubError("鍵は hh_ で始まる文字列です（QnapHomeHub の管理画面で作った鍵を貼ってください）", code="bad_key", status=422)
    answer, routes = await _reach([{"url": root, "linked": linked}], token, "GET", "/api/devices")
    from app.security.crypto import encrypt_text

    _save({"id": HUB_ID, "key": encrypt_text(token)}, routes, devices=normalize_devices(answer), checked_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    return view()


async def refresh() -> dict:
    """保存した鍵で機器の一覧を読み直す（画面の「確かめる」）。"""
    cfg = _stored()
    if not configured():
        raise HubError("家のハブがつながっていません", code="not_configured", status=422)
    answer, routes = await _reach(_routes(cfg), _key(cfg), "GET", "/api/devices")
    _keep(cfg, routes, devices=normalize_devices(answer), checked_at=time.strftime("%Y-%m-%dT%H:%M:%S"))
    return view()


def disconnect() -> None:
    nodes.put_raw_setting(SETTING, None)


async def press_power(device_id: str) -> bool:
    """機器の電源ボタンを短押しする（POST /api/devices/{id}/power を 1 本だけ。再送しない）。失敗は HubError。
    戻り値は、押せたとハブが答えたか。頼みは届いたのに返事が来ないときは False（**押せているかもしれない**ので、呼ぶ側は押し直さずに起きるのを待つ）。"""
    cfg = _stored()
    if not configured():
        raise HubError("家のハブがつながっていません（設定の「別の機械」でハブをつないでください）", code="not_configured", status=422)
    if not nodes._DEVICE_ID_RE.match(str(device_id or "")):  # noqa: SLF001
        raise HubError("ハブの機器の指定が正しくありません", code="bad_device", status=422)
    try:
        _, routes = await _reach(_routes(cfg), _key(cfg), "POST", f"/api/devices/{quote(device_id, safe='')}/{POWER_ACTION}", PRESS_TIMEOUT_S)
    except HubError as exc:
        if exc.code != "no_reply":
            raise
        return False
    if routes != _routes(cfg):
        _keep(cfg, routes)                   # 次からは、つながった道を先に使う
    return True


def suggest(machine_name: str, devices: list[dict]) -> str:
    """機械の名前に似た機器の id（無ければ空）。電源の操作（power）を持つ機器だけ。名前の一致 → 名前を含む、の順。"""
    def norm(text: str) -> str:
        return re.sub(r"[\s_\-]+", "", str(text or "").lower())

    want = norm(machine_name)
    if not want:
        return ""
    cands = [d for d in devices if "power" in (d.get("actions") or [])]
    for d in cands:
        if norm(d["name"]) == want or norm(d["id"]) == want:
            return d["id"]
    for d in cands:
        name = norm(d["name"])
        if name and (name in want or want in name):
            return d["id"]
    return ""
