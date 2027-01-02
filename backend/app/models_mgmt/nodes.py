"""推論の機械（ノード）の登録・信頼の区分・健康確認・空き枠。

設計: ~/ControlDeck-評価/2026-12-03-複数の機械の構成の設計案.md の段 1〜2。利用者の決定（2026-12-03）:
今後は Mac mini（チャットの主）とゲーム用 PC（使えるときだけ）を足して実質 2 台の API サーバにする。
**守る資料は、家の LAN・鍵あり・暗号化した通信で、利用者が手元と明示して登録した自分の機械なら扱ってよい**
（クラウドは不可のまま）。trust の昇格は利用者の明示だけ。

## 区分（trust）
- `local`: この機械（node_id="local"。今の 127.0.0.1 のランタイム群。登録は要らず、いつもある）。
- `home_lan`: 利用者が手元と明示した自分の機械。**次の全部を満たすときだけ手元として扱う**（満たさないものは external に落とす）:
  鍵がある・暗号化した通信（https、loopback、Tailscale のアドレス帯、または利用者が wireguard と申告）・利用者が明示して昇格した。
- `external`: 既定。クラウドと同じ扱い（守る資料は不可）。

## 手元の判定は 1 か所
`hand_serves(base_url, model)` / `is_hand_url(base_url)`。runtime_provider（check_destination）・ai_gateway（require_local_target）・
parallel_slots（is_local）・ゲートウェイの振り分けはここを読む。判定シート（policy_sheet）の local_llm の意味は変えない。

## 健康確認
30 秒ごとに `/v1/models`（モデルの一覧・遅延）と軽い `/health`（サーバのルート。ノードの代理は busy・reason を返す）を読む。
失敗が続けば cooldown で外し、戻れば入れる。「使えるときだけ」（on_demand）のノードは、応答が無い・busy・遅すぎるとき即座に外す。
busy（ゲーム中）の応答や中断の応答を要求の途中で受けたときも、30 秒を待たず即座に外す（report_busy）。復帰は健康確認だけが戻す。

経路ごとの時間（EMA・p95）は Noesis の hub_route と同じ部品（app/latency_stats.Stat）。
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import socket
import ssl
import threading
import time
import uuid
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx

from app.config import data_dir
from app.jsonfile import write_json
from app.latency_stats import Stat
from app.platforms import host as this_machine
from app.security import keystore

logger = logging.getLogger("control_deck.models.nodes")
_audit_log = logging.getLogger("control_deck.audit")

LOCAL_ID = "local"
KINDS = ("linux", "mac")
TRUSTS = ("home_lan", "external")          # 登録できる区分（local はこの機械だけ）
PROBE_INTERVAL_SECONDS = 30.0
PROBE_TIMEOUT = 5.0
HEALTH_TIMEOUT = 3.0
PROBE_LIMIT = 8 * 1024 * 1024           # 確認の答えの大きさの上限。30 秒ごとに読むので、終わらない答えを溜めない
ALLOWED_FAILS = 2                           # 続けて失敗したら外す回数（使えるときだけのノードは 1）
COOLDOWN_SECONDS = 30.0
SLOW_PROBE_MS = 3000.0                      # 使えるときだけのノードで、これを超える応答は「遅すぎる」（ゲーム中）として外す
MAX_NODES = 16
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,30}$")
_TAILSCALE_V4 = ipaddress.ip_network("100.64.0.0/10")
_TAILSCALE_V6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
INFER_ROLES = ("embedding", "reranker", "asr", "tts")
BUSY_CODES = ("node_busy", "node_aborted", "busy", "gaming")

_lock = threading.RLock()


class NodeError(ValueError):
    pass


# ---- 保存（data/nodes.json・原子的に書く・鍵は暗号化） ----

def _path():
    return data_dir() / "nodes.json"


_cache: tuple[str, int, dict] | None = None


def _load() -> dict:
    """nodes.json を読む（要求ごとに引かれるので、更新時刻が同じなら使い回す。返すのは複製）。"""
    import copy
    import json

    global _cache
    path = _path()
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        mtime = -1
    if _cache is not None and _cache[0] == str(path) and _cache[1] == mtime:
        return copy.deepcopy(_cache[2])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    nodes = data.get("nodes")
    data["nodes"] = [_shaped(n) for n in nodes if isinstance(n, dict) and isinstance(n.get("id"), str) and n["id"]] if isinstance(nodes, list) else []
    settings = data.get("settings")
    data["settings"] = settings if isinstance(settings, dict) else {}
    _cache = (str(path), mtime, copy.deepcopy(data))
    return data


def _shaped(node: dict) -> dict:
    """手で直した・途中で切れた登録でも、読む側が落ちない形にする（欠けた欄は、いちばん控えめな値）。"""
    texts = {"name": node["id"], "base_url": "", "kind": "linux", "trust": "external"}
    return {**node, **{key: node[key] if isinstance(node.get(key), str) and node[key] else value for key, value in texts.items()},
            **({} if isinstance(node.get("models"), list) else {"models": []})}


def _save(data: dict) -> None:
    global _cache
    write_json(_path(), data, make_parents=True)
    _cache = None


def list_nodes() -> list[dict]:
    """登録のあるノード（鍵は暗号化したまま。画面・API へは view() を通す）。"""
    with _lock:
        return [dict(n) for n in _load()["nodes"]]


def get(node_id: str) -> dict | None:
    return next((n for n in list_nodes() if n["id"] == node_id), None)


def settings() -> dict:
    with _lock:
        stored = _load()["settings"]
    return {"chat_main_node": str(stored.get("chat_main_node") or "")}


def raw_setting(name: str) -> dict:
    """nodes.json の settings の 1 項目（辞書。無ければ空）。家のハブなど、ノードに属さない設定の置き場（鍵は暗号化したまま）。"""
    with _lock:
        value = _load()["settings"].get(name)
    return dict(value) if isinstance(value, dict) else {}


def put_raw_setting(name: str, value: dict | None) -> None:
    """settings の 1 項目を書く（None で消す）。ほかの項目・ノードは変えない。"""
    with _lock:
        data = _load()
        if value is None:
            data["settings"].pop(name, None)
        else:
            data["settings"][name] = dict(value)
        _save(data)


def set_chat_main(node_id: str) -> dict:
    """チャットの主のノード（空なら指定なし＝この機械）。将来 Mac。"""
    node_id = str(node_id or "").strip()
    if node_id and node_id != LOCAL_ID and get(node_id) is None:
        raise NodeError("登録されていないノードです")
    with _lock:
        data = _load()
        data["settings"]["chat_main_node"] = node_id
        _save(data)
    return settings()


# ---- 宛先の検査（loopback か、egress.lan_allowed_hosts の宛先か、6 桁でつないだ機械だけ） ----

def validate_base_url(value: str, linked: Iterable[str] = ()) -> str:
    """ローカル LLM ランタイムの宛先として受けてよい URL を返す。受けられなければ ValueError。

    受けるのは loopback（127.0.0.1・::1・localhost）か、管理者が設定 egress.lan_allowed_hosts に書いた LAN の宛先だけ。
    もう 1 つは、6 桁でつないだ機械（linked = link_addresses で決めた、その機械だけの住所。登録が持つ）。
    ローカルとみなされた宛先へ、守るデータの LLM 呼び出しが向かう。外部の URL を設定できると、守るデータが
    外へ出る（2026-11-29 安全の監査 4）。
    """
    import ipaddress
    from urllib.parse import urlsplit

    from app.config import get_config
    from app.web_collector.egress import _is_lan

    text = str(value or "").strip().rstrip("/")
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError as exc:
        raise ValueError("URL の形が正しくありません") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("http:// か https:// で始まる URL にしてください")
    if parts.username or parts.password or parts.query or parts.fragment or parts.path not in ("", "/"):
        raise ValueError("認証情報・パス・クエリは付けられません（ホストとポートだけ）")
    host = parts.hostname.lower().rstrip(".")
    if host == "localhost":
        return text
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and ip.is_loopback:
        return text
    if linked and (ip is None or str(ip) in linked):
        return text
    allowed = [str(item).strip().lower() for item in get_config().egress.lan_allowed_hosts]
    if ip is None:
        if host in allowed:
            return text
    elif _is_lan(host):
        for entry in allowed:
            try:
                if ip in ipaddress.ip_network(entry, strict=False):
                    return text
            except ValueError:
                continue
    del port
    raise ValueError("宛先は loopback か、設定 egress.lan_allowed_hosts に書いた LAN の宛先だけです")


def link_addresses(root: str, known: str = "") -> list[str]:
    """管理者が 6 桁でつなぐと選んだ宛先の住所を決める。登録と一緒に持ち、この機械との通信だけがそこへ出る（_policy）。
    受けるのは Tailscale の住所か https だけ。名前を引くのはここで 1 回だけ（known は、Tailscale が教えた住所。あれば引かない）。
    この機械自身・メタデータの住所などが 1 つでも混ざれば受けない。受けられなければ ValueError。"""
    from app.web_collector.egress import _is_lan, is_public

    parts = urlsplit(root)
    host = (parts.hostname or "").lower().rstrip(".")
    try:
        ips = [ipaddress.ip_address(known or host)]
    except ValueError:
        try:
            ips = [ipaddress.ip_address(row[4][0]) for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)]
        except (OSError, UnicodeError) as exc:
            raise ValueError(f"名前を引けません: {host}") from exc
    found = list(dict.fromkeys(str(getattr(ip, "ipv4_mapped", None) or ip) for ip in ips))[:8]
    if not found or not all(in_tailnet(one) or (parts.scheme == "https" and (_is_lan(one) or is_public(one))) for one in found):
        raise ValueError("つなげるのは、Tailscale の住所か https:// の住所だけです")
    return found


AONEXIS_LLM = "/api/v1/llm"        # 別の機械の AONEXIS のゲートウェイを直に登録するときの道。道が付いた宛先はこれだけ受ける


def normalize_url(value: str, linked: Iterable[str] = ()) -> str:
    """OpenAI 互換の `/v1` の URL に揃えて返す。宛先は validate_base_url で検査する。"""
    text = str(value or "").strip().rstrip("/")
    if text.endswith("/v1"):
        text = text[:-3].rstrip("/")
    prefix = AONEXIS_LLM if text.endswith(AONEXIS_LLM) else ""
    root = validate_base_url(text.removesuffix(prefix), linked)        # 受けられなければ ValueError（宛先の規則はここ 1 か所）
    return root.rstrip("/") + prefix + "/v1"


def _spelled(value: str) -> str:
    """normalize_url と同じ形（宛先は確かめない。登録と見くらべるだけに使う）。"""
    text = str(value or "").strip().rstrip("/").removesuffix("/v1").rstrip("/")
    return text + "/v1"


def base_of(node: dict) -> str:
    """登録のある機械の宛先。使うたびに検査する（保存した後に設定が変わっても、許可の外へは出ない）。許していなければ ValueError。"""
    return normalize_url(node["base_url"], node.get("linked") or ())


def _root(base_url: str) -> str:
    return base_url[:-3] if base_url.endswith("/v1") else base_url


def _check_port_collision(base_url: str) -> None:
    """loopback の宛先が、この機械のランタイム・本体のポートと重なると「ポートで引く」系が取り違えるので断る。"""
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    if not (host == "localhost" or _is_loopback(host)):
        return
    from app.config import get_config
    from app.models_mgmt import local_llm

    port = parts.port or (443 if parts.scheme == "https" else 80)
    taken = set(local_llm.endpoint_ports()) | {int(get_config().server.port)}
    if port in taken:
        raise NodeError("この機械のモデル・本体と同じポートです（別の機械を登録してください）")


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def normalize_fingerprint(value: Any) -> str:
    """証明書の sha256（16 進 64 桁。コロン・空白・大文字は許す）。空は「ピン留めなし」。"""
    text = re.sub(r"[\s:]", "", str(value or "")).lower()
    if text.startswith("sha256"):
        text = text[6:].lstrip("=")
    if text and not re.fullmatch(r"[0-9a-f]{64}", text):
        raise NodeError("tls_fingerprint は証明書の sha256（16 進 64 桁）です")
    return text


def secure_transport(node: dict) -> bool:
    """暗号化した通信か。https は「CA で検証できた」か「証明書のピン留め（sha256）が一致する設定」のときだけ
    （検証を切った https は暗号化と数えない）。ほかは loopback・Tailscale のアドレス帯・利用者が wireguard と申告した宛先。"""
    parts = urlsplit(str(node.get("base_url") or ""))
    host = (parts.hostname or "").lower()
    if parts.scheme == "https":      # loopback の https も同じ（自己署名はピンか CA の検証が要る）
        return bool(node.get("tls_fingerprint")) or state(str(node.get("id") or "")).ca_verified
    if _is_loopback(host):
        return True
    return str(node.get("tunnel") or "") == "wireguard" or in_tailnet(host)


def in_tailnet(host: str) -> bool:
    """Tailscale の住所か（名前は、引いてから聞く）。"""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip in _TAILSCALE_V4 or ip in _TAILSCALE_V6


def effective_trust(node: dict) -> tuple[str, str]:
    """(実際に扱う区分, 理由)。手元（home_lan）は条件が全部そろうときだけ。1 つでも欠ければ external。"""
    if node.get("id") == LOCAL_ID:
        return "local", ""
    if node.get("provider"):
        return "external", "外部の GPU（RunPod）です。守る資料・秘密は渡しません"     # 昇格させない（登録の trust に関わらず）
    if node.get("trust") != "home_lan":
        return "external", "手元として登録されていません"
    if not node.get("trust_confirmed_at"):
        return "external", "利用者が手元と明示していません"
    if not node.get("key"):
        return "external", "鍵がありません"
    if not secure_transport(node):
        return "external", "暗号化した通信ではありません（https は CA で検証できるか証明書のピン留めが要ります。ほかは Tailscale・WireGuard）"
    return "home_lan", ""


def is_hand(node: dict) -> bool:
    return effective_trust(node)[0] in ("local", "home_lan")


# ---- 登録・更新・削除 ----

def _clean_name(value: Any, fallback: str) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()[:60]
    return text or fallback


def _bounded_int(value: Any, low: int, high: int, default: int = 0) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _fp(value: Any) -> str:
    try:
        return normalize_fingerprint(value)
    except NodeError:
        raise


_MAC_RE = re.compile(r"^([0-9a-f]{2}[:-]){5}[0-9a-f]{2}$", re.I)


WAKE_METHODS = ("none", "wol", "homehub")
WAKE_ORDERS = ("homehub_first", "wol_first")
IDLE_ACTIONS = ("none", "suspend", "poweroff")      # 使わないとき: そのまま・眠らせる・電源を切る
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


def by_hand(node: dict) -> set[str]:
    """起こし方のうち、人が決めた欄（wake・mac_address・broadcast）。ここに無い欄は、機械が知らせてきた値で直してよい（node_pair.learn）。
    自動で入れた値を wake_auto に覚えておき、今の値がそれと違えば人の値とみなす（前の版へ戻して打ち直した値も分かる）。まだ覚えていない登録の値は、人の値とみなす。"""
    power, auto = node.get("power") or {}, node.get("wake_auto")
    hand = {key for key in ("mac_address", "broadcast") if power.get(key) and power[key] != (auto or {}).get(key)}
    wake = power.get("wake") or "none"
    if auto is None:
        chosen = wake != "none" or (node.get("pair_auto") or {}).get("wake") != "none"          # つないだとき「起こせない」と入れたまま
    else:
        chosen = wake != auto.get("wake")
    if wake == "none" and (hand or power.get("homehub_device") or power.get("auto_wake") or (power.get("idle_action") or "none") != "none"):
        chosen = True                        # 人が別の起こし方を決めた跡がある
    return hand | {"wake"} if chosen else hand


def _after_hand(node: dict, patch: Any, before: dict, emptied: set[str]) -> None:
    """人の保存の後の wake_auto。起こし方を送ってきたら、人が決めた物。空にした（emptied。patch では知らせの値で埋めてある）・知らせてきた値を選んだ欄は、自動へ戻る。"""
    sent, seen, power = patch if isinstance(patch, dict) else {}, node.get("wake_seen") or {}, node["power"]
    if not {"wake", "mac_address", "broadcast"} & set(sent):
        return
    auto = dict(node.get("wake_auto") or {})
    if "wake" in sent:
        auto.pop("wake", None)
    for key, name in (("mac_address", "mac"), ("broadcast", "broadcast")):
        if key in emptied or (key in sent and power[key] != (before.get(key) or "")):
            auto.pop(key, None)
            if key in emptied or power[key] == seen.get(name):
                auto[key] = power[key]
    node["wake_auto"] = auto


def _fill_address(node: dict, patch: Any) -> Any:
    """Wake-on-LAN の MAC・送り先を空にして保存したら、その機械が知らせてきた値（node_pair.learn）を入れる。"""
    seen, want = node.get("wake_seen") or {}, {**(node.get("power") or {}), **(patch if isinstance(patch, dict) else {})}
    if want.get("wake") != "wol" or not seen.get("mac"):
        return patch
    mac = want.get("mac_address") or seen["mac"]
    return {**patch, "mac_address": mac, "broadcast": want.get("broadcast") or (seen["broadcast"] if mac == seen["mac"] else "")}


def can_wake(power: dict) -> bool:
    """起こせる設定か（Wake-on-LAN か、家のハブ＝SwitchBot の電源ボタン）。"""
    return str((power or {}).get("wake") or "none") in ("wol", "homehub")


def normalize_power(value: Any, current: dict | None = None) -> dict:
    """電源の情報。wake=none/wol/homehub（起こす処理は node_wake.py）。
    wol = Wake-on-LAN（mac_address・broadcast（空 = ノードの /24 の broadcast）・wake_port（既定 9））。
    homehub = 家のハブ（QnapHomeHub）経由で SwitchBot が電源ボタンを押す（homehub_device = ハブの機器の id）。電源を切った状態からも起こせる。
    homehub で mac_address もあれば、wake_order（wol_first = 既定 / homehub_first）の順で両方を試す。
    wake_timeout_s（起きるまで待つ上限。既定 120 秒）・auto_wake（寝ていたら振り分けから自動で起こす。既定 切）・
    keep_asleep（この機械は、自動では起こさない。「まかせ方」を選んだ後だけに効く例外 = placement/wake.py）・
    idle_action（使われていないとき none / suspend / poweroff。既定 none。処理は node_ops.idle_tick・代理の /control/power）・idle_suspend_min（既定 30。回数で延びる = power/policy.py）。
    can_suspend は idle_action が none でない印（idle_action が無い頃の設定と版のため。true だけ来たら suspend と読む）。broadcast は家の LAN（プライベートの範囲）だけ受ける。"""
    base = {"wake": "none", "mac_address": "", "broadcast": "", "wake_port": 9, "wake_timeout_s": 120, "auto_wake": False, "keep_asleep": False,
            "can_suspend": False, "idle_action": None, "idle_suspend_min": 30, "homehub_device": "", "wake_order": "wol_first"}
    base.update(current or {})
    if isinstance(value, dict):
        base.update({k: v for k, v in value.items() if k in base})
        if "can_suspend" in value and value.get("idle_action") is None:        # 古い画面・道具は can_suspend だけを送る
            base["idle_action"] = (base["idle_action"] if base["idle_action"] == "poweroff" else "suspend") if value["can_suspend"] else "none"
    if base["idle_action"] is None:
        base["idle_action"] = "suspend" if base["can_suspend"] else "none"
    if base["idle_action"] not in IDLE_ACTIONS and not (isinstance(value, dict) and value.get("idle_action")):
        base["idle_action"] = "none"           # 保存済みの知らない値（新しい版から戻したとき）。止めない側へ倒す
    if base["idle_action"] not in IDLE_ACTIONS:
        raise NodeError("power.idle_action は none・suspend・poweroff のどれかです")
    if base["wake"] not in WAKE_METHODS:
        raise NodeError("power.wake は none・wol・homehub のどれかです")
    mac = str(base["mac_address"] or "").strip()
    if mac and not _MAC_RE.match(mac):
        raise NodeError("power.mac_address は aa:bb:cc:dd:ee:ff の形です")
    if base["wake"] == "wol" and not mac:
        raise NodeError("Wake-on-LAN には power.mac_address が要ります")
    device = str(base["homehub_device"] or "").strip()
    if device and not _DEVICE_ID_RE.match(device):
        raise NodeError("power.homehub_device はハブの機器の id の形ではありません")
    if base["wake"] == "homehub" and not device:
        raise NodeError("家のハブで起こすには power.homehub_device（ハブの機器）が要ります")
    if base["wake_order"] not in WAKE_ORDERS:
        raise NodeError("power.wake_order は homehub_first か wol_first です")
    broadcast = str(base["broadcast"] or "").strip()
    if broadcast:
        from app.models_mgmt import node_wake

        try:
            node_wake.allowed_endpoint(broadcast)
        except node_wake.WakeError as exc:
            raise NodeError(f"power.broadcast: {exc}") from exc
    try:
        port = int(base["wake_port"])
    except (TypeError, ValueError):
        raise NodeError("power.wake_port は 1〜65535 の数です") from None
    if not 1 <= port <= 65535:
        raise NodeError("power.wake_port は 1〜65535 の数です")
    return {"wake": base["wake"], "mac_address": mac.lower().replace("-", ":"), "broadcast": broadcast, "wake_port": port,
            "wake_timeout_s": _bounded_int(base["wake_timeout_s"], 10, 900, 120), "auto_wake": bool(base["auto_wake"]), "keep_asleep": bool(base["keep_asleep"]),
            "can_suspend": base["idle_action"] != "none", "idle_action": base["idle_action"], "idle_suspend_min": _bounded_int(base["idle_suspend_min"] or 30, 1, 1440, 30),
            "homehub_device": device, "wake_order": base["wake_order"]}


PAIR_ROLES = ("primary", "controller", "user")     # 代理の機器ごとの鍵の役割（約束 controldeck-node-pair/1 の追記）
MANAGE_DENIED_REASON = "この AONEXIS は、相手の機械の司令塔（primary）ではないので、設定・モデル・電源・更新はできません（相手の機械の画面で司令塔を切り替えます）"


def can_manage(node: dict) -> bool:
    """設定・モデル・電源・更新をしてよい鍵か。役割が分からない（手で登録・古い代理）か primary のときだけ。"""
    return str(node.get("pair_role") or "primary") == "primary"


def create(*, name: str, base_url: str, api_key: str = "", kind: str = "linux", trust: str = "external",
           trust_ack: bool = False, slots: int = 0, on_demand: bool = False, tunnel: str = "",
           node_id: str = "", username: str = "", power: dict | None = None, tls_fingerprint: str = "",
           pair_client_id: str = "", pair_role: str = "", agent_power: dict | None = None, pair_auto: dict | None = None,
           linked: list[str] | None = None, instance: str = "") -> dict:
    from app.security.crypto import encrypt_text

    if kind not in KINDS:
        raise NodeError("kind は linux か mac です")
    if trust not in TRUSTS:
        raise NodeError("trust は home_lan か external です（local はこの機械だけ）")
    if trust == "home_lan" and not trust_ack:
        raise NodeError("手元（home_lan）にするには、自分の機械であることを明示（trust_ack）してください")
    try:
        url = normalize_url(base_url, linked or ())
    except ValueError as exc:
        raise NodeError(str(exc)) from exc
    _check_port_collision(url)
    node_id = (node_id or re.sub(r"[^a-z0-9_-]+", "-", str(name or "").lower()).strip("-")[:24] or f"node-{uuid.uuid4().hex[:6]}")
    if not _ID_RE.match(node_id) or node_id == LOCAL_ID:
        raise NodeError("id は英小文字・数字・- _ の 31 文字までです（local は使えません）")
    entry = {
        "id": node_id, "name": _clean_name(name, node_id), "base_url": url,
        "key": encrypt_text(api_key) if api_key else "", "kind": kind, "trust": trust,
        "trust_confirmed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z") if trust == "home_lan" else "",
        "trust_confirmed_by": username if trust == "home_lan" else "",
        "tunnel": "wireguard" if tunnel == "wireguard" else "", "slots": _bounded_int(slots, 0, 64),
        "on_demand": bool(on_demand), "models": [], "enabled": True, "power": normalize_power(power),
        "tls_fingerprint": _fp(tls_fingerprint),
        "pair_client_id": str(pair_client_id or "")[:64], "pair_role": pair_role if pair_role in PAIR_ROLES else "",
        "agent_power": dict(agent_power) if isinstance(agent_power, dict) else None,      # 代理が申告した電源の能力（true/false/"unknown"）。電源メニューの表示の判断用
        "pair_auto": dict(pair_auto) if isinstance(pair_auto, dict) else None,           # 6 桁でつないだとき自動で入れた項目の記録（値は持たない）
        "linked": list(linked or []),                                                    # 6 桁でつなぐと選んだ住所（link_addresses）。登録を消す・宛先を変えると、許しも消える
        "instance": instance,                                                            # 6 桁でつないだ AONEXIS の見分け（link/offer.about）
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    with _lock:
        data = _load()
        if any(n["id"] == node_id for n in data["nodes"]):
            raise NodeError("同じ id のノードが登録されています")
        if len(data["nodes"]) >= MAX_NODES:
            raise NodeError(f"登録できるのは {MAX_NODES} 台までです")
        if any(n["base_url"] == url for n in data["nodes"]):
            raise NodeError("同じ URL のノードが登録されています")
        data["nodes"].append(entry)
        _save(data)
    return entry


def update(node_id: str, patch: dict, *, username: str = "") -> tuple[dict, list[str]]:
    """更新する。変えた項目の名前を返す（鍵の値は返さない）。宛先か鍵を変えると手元の昇格は取り消す（もう一度明示が要る）。"""
    from app.security.crypto import encrypt_text

    changed: list[str] = []
    with _lock:
        data = _load()
        node = next((n for n in data["nodes"] if n["id"] == node_id), None)
        if node is None:
            raise NodeError("登録されていないノードです")
        if node.get("provider") and set(k for k, v in patch.items() if v not in (None, False)) - {"name", "enabled", "slots"}:
            raise NodeError("RunPod のノードは RunPod の画面で管理します（変えられるのは名前・有効・枠だけ。信頼の区分は external 固定です）")
        demote = False
        if "name" in patch and patch["name"] is not None:
            node["name"] = _clean_name(patch["name"], node["id"])
            changed.append("name")
        if patch.get("base_url") is not None:
            same = _spelled(patch["base_url"]) == node["base_url"]
            try:
                url = normalize_url(patch["base_url"], patch.get("linked") or (node.get("linked") if same else None) or ())
            except ValueError as exc:
                raise NodeError(str(exc)) from exc
            if not same:
                _check_port_collision(url)
                if any(n["base_url"] == url and n["id"] != node_id for n in data["nodes"]):
                    raise NodeError("同じ URL のノードが登録されています")
                node["base_url"], node["models"], demote = url, [], True
                node.pop("model_facts", None)
                same_machine = bool(patch.get("instance")) and patch["instance"] == node.get("instance")       # つなぎ直し（link/join.py）
                if node.pop("wake_seen", None) and not same_machine:
                    node["wake_moved"] = True             # 別の機械かもしれない。次の知らせで確かめる（node_pair.learn）
                node["linked"] = []                       # 前の宛先への許しは、持ち越さない
                changed.append("base_url")
        if patch.get("linked") is not None:               # 画面の編集からは来ない（nodes_api の NodePatch に無い）
            node["linked"], node["instance"] = list(patch["linked"]), str(patch.get("instance") or "")
        if patch.get("clear_key"):
            node["key"], demote = "", True
            changed.append("key")
        elif patch.get("api_key"):
            node["key"], demote = encrypt_text(str(patch["api_key"])), True
            changed.append("key")
        if patch.get("kind") is not None:
            if patch["kind"] not in KINDS:
                raise NodeError("kind は linux か mac です")
            node["kind"] = patch["kind"]
            changed.append("kind")
        if patch.get("slots") is not None:
            node["slots"] = _bounded_int(patch["slots"], 0, 64)
            changed.append("slots")
        if patch.get("on_demand") is not None:
            node["on_demand"] = bool(patch["on_demand"])
            changed.append("on_demand")
        if patch.get("tls_fingerprint") is not None:
            fingerprint = normalize_fingerprint(patch["tls_fingerprint"])
            if fingerprint != node.get("tls_fingerprint", ""):
                node["tls_fingerprint"], demote = fingerprint, True       # ピン留めを変えたら昇格は取り消す
                state(node_id).ca_verified = False
                changed.append("tls_fingerprint")
        if patch.get("power") is not None:
            before, sent = node.get("power") or {}, _fill_address(node, patch["power"])
            node["power"] = normalize_power(sent, before)
            if before.get("auto_wake") and not node["power"]["auto_wake"]:
                node["auto_wake_off"] = True             # 人が入から切に変えた（はじめから切の機械と見分ける）。自動では起こさない
            elif node["power"]["auto_wake"]:
                node.pop("auto_wake_off", None)
            _after_hand(node, sent, before, {key for key, value in patch["power"].items() if not value} if isinstance(patch["power"], dict) else set())
            changed.append("power")
        if patch.get("enabled") is not None:
            node["enabled"] = bool(patch["enabled"])
            changed.append("enabled")
        if patch.get("auto_fetch") is not None:      # 使いたいモデルが無いとき、このノードへ共有から取らせてよいか（既定は取らない）
            node["auto_fetch"] = bool(patch["auto_fetch"])
            changed.append("auto_fetch")
        if patch.get("tunnel") is not None:
            tunnel = "wireguard" if patch["tunnel"] == "wireguard" else ""
            if tunnel != node.get("tunnel"):
                node["tunnel"], demote = tunnel, True
                changed.append("tunnel")
        if demote and node["trust"] == "home_lan":
            node["trust"], node["trust_confirmed_at"], node["trust_confirmed_by"] = "external", "", ""
            changed.append("trust_reset")
        if patch.get("trust") is not None:
            if patch["trust"] not in TRUSTS:
                raise NodeError("trust は home_lan か external です（local はこの機械だけ）")
            if patch["trust"] == "home_lan":
                if not patch.get("trust_ack"):
                    raise NodeError("手元（home_lan）にするには、自分の機械であることを明示（trust_ack）してください")
                node["trust"] = "home_lan"
                node["trust_confirmed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
                node["trust_confirmed_by"] = username
            else:
                node["trust"], node["trust_confirmed_at"], node["trust_confirmed_by"] = "external", "", ""
            changed.append("trust")
        _save(data)
        out = dict(node)
    _states.pop(node_id, None) if "base_url" in changed else None
    return out, changed


def put_back(entry: dict) -> None:
    """変える前の記録へ、丸ごと戻す（つなぎ直しが途中で失敗したとき）。"""
    with _lock:
        data = _load()
        data["nodes"] = [dict(entry) if n["id"] == entry["id"] else n for n in data["nodes"]]
        _save(data)


def delete(node_id: str) -> None:
    with _lock:
        data = _load()
        before = len(data["nodes"])
        data["nodes"] = [n for n in data["nodes"] if n["id"] != node_id]
        if len(data["nodes"]) == before:
            raise NodeError("登録されていないノードです")
        if data["settings"].get("chat_main_node") == node_id:
            data["settings"]["chat_main_node"] = ""
        placed = data["settings"].get("usage_placement")
        if isinstance(placed, dict) and isinstance(placed.get("usages"), dict):
            # 消した機械を指す用途の割り当ては auto（今の動き）へ戻す
            kept = {}
            for key, row in placed["usages"].items():
                if not isinstance(row, dict) or row.get("node") == node_id:
                    continue
                if isinstance(row.get("chain"), list):
                    row = {**row, "chain": [c for c in row["chain"] if not (isinstance(c, dict) and c.get("node") == node_id)]}
                kept[key] = row
            placed["usages"] = kept
            if not placed["usages"]:
                data["settings"].pop("usage_placement", None)
        _save(data)
    _states.pop(node_id, None)
    from app.addons import remote

    remote.purge(node_id)          # Add-on を借りる許可（秘密の値）も捨てる


def api_key_of(node: dict) -> str:
    if node.get("provider"):
        from app.models_mgmt import runpod

        if node.get("pod_id"):
            return runpod.pod_key(str(node["pod_id"]))     # Pod ごとの推論の鍵（RunPod の管理用の鍵・AONEXIS の鍵は Pod へ送らない）
        return runpod.api_key()        # 鍵は RunPod の設定の 1 か所だけ（ノードごとには持たない）

    return keystore.unseal(node.get("key"))       # 復号できなければ鍵なし（手元の判定にも通さない）


def auth_headers(node: dict) -> dict[str, str]:
    key = api_key_of(node)
    return {"Authorization": f"Bearer {key}"} if key else {}


# ---- 状態（メモリ。健康確認と要求の結果で更新する） ----

class State:
    __slots__ = ("stat", "fetch", "healthy", "fails", "cooldown_until", "busy", "busy_reason", "inflight", "last_checked",
                 "last_error", "slots_auto", "slots_busy_remote", "gpu", "vram", "info", "model_info", "chosen", "loaded", "switching", "switch_cost_ms", "ca_verified", "last_used",
                 "in_use", "answered_at", "stood", "turned_at", "system", "game", "busy_since", "stayed")

    def __init__(self) -> None:
        self.stat = Stat()
        self.fetch: dict | None = None          # 代理の /status の fetch（モデルの取得中の進み具合。無ければ None）
        self.healthy: bool | None = None      # None = まだ確かめていない（最初の確認までは使ってよい）
        self.fails = 0
        self.cooldown_until = 0.0
        self.busy = False
        self.busy_reason = ""
        self.inflight = 0
        self.last_checked = 0.0
        self.last_error = ""
        self.slots_auto = 0
        self.slots_busy_remote = 0
        self.gpu: Any = None
        self.vram: Any = None
        self.info: Any = None                   # ノードの自己紹介（node: name・os・version・roles）。口が無い古い代理は None
        self.model_info: list | None = None     # モデルごとの詳細（kind・loaded・context_length・embedding_dim）
        self.chosen = 0
        self.loaded: list[str] | None = None   # ノードの代理が /status で返す「読み込み済み」のモデル（None = 代理でない・不明）
        self.switching = False                  # busy_switching: モデルを切り替え中（避ける）
        self.switch_cost_ms = 0.0               # 切り替えの費用の見積り（ms。遅延に足して比べる）
        self.ca_verified = False                # ピン留めなしの https で、CA の検証つきの接続が成功した（健康確認）
        self.last_used = 0.0                    # 最後に要求を振った時刻（monotonic。使われていないときの自動の眠りの起点。node_ops.idle_tick）
        self.in_use: list[str] = []             # 相手の AONEXIS が言った「いま使われている理由」（/node の in_use。ホームに出す）
        self.answered_at = 0.0                  # 最後に答えた時刻（last_checked は、答えが無かった確認でも進む）
        self.system: dict | None = None         # 相手の AONEXIS が言った CPU・メモリ（古い版と代理は言わない）
        self.game: str | None = None            # 代理が言った、動いているゲームの名前（分からなければ None）
        self.busy_since = 0.0                   # 代理が言った、ゲーム・配信が始まった時刻（言わなければ 0）
        self.stayed = ""                        # 相手の AONEXIS が、使い始めたので止まるのをやめた頼みの番号
        self.stood = ""                         # いまの様子（答える・答えない・使えない理由）。turned_at が変わり目を知るのに使う
        self.turned_at = 0.0                    # その様子になった時刻（0 = この AONEXIS が始まる前からなので、分からない）

    def turn(self) -> None:
        """様子が変わったら、その時刻を覚える（ホームの「いつから」）。busy・healthy を変えた所で呼ぶ。"""
        now = self.busy_reason or "busy" if self.busy else "down" if self.healthy is False else "up"
        if now != self.stood:
            self.stood, self.turned_at = now, time.time() if self.stood else 0.0


_states: dict[str, State] = {}


def state(node_id: str) -> State:
    with _lock:
        return _states.setdefault(node_id, State())


def is_available(node: dict) -> bool:
    """いま振ってよいか: 有効・busy でない・外されていない（cooldown の外）。"""
    if not node.get("enabled", True):
        return False
    if node.get("provider"):
        from app.models_mgmt import runpod

        if not runpod.allowed():          # 上限が未設定・上限に達した間は振らない
            return False
        if node.get("pending"):           # Pod の準備中（推論サーバーが応答するまで）は振らない
            return False
    st = state(node["id"])
    return not st.busy and st.healthy is not False and time.monotonic() >= st.cooldown_until


def refused(node: dict) -> bool:
    """直前の依頼に、起きているが失敗を返した（HTTP 5xx）ので外している間か。機械が落ちているのとは分けて伝えるため。"""
    st = state(node["id"])
    return bool(node.get("enabled", True)) and time.monotonic() < st.cooldown_until and st.last_error.startswith("HTTP ")


def _fail_threshold(node: dict) -> int:
    return 1 if node.get("on_demand") else ALLOWED_FAILS


def report_failure(node: dict, error: str = "") -> None:
    """要求・確認の失敗。続けて閾値に達したら外す（cooldown）。"""
    st = state(node["id"])
    with _lock:
        st.fails += 1
        st.last_error = error[:200]
        st.cooldown_until = time.monotonic() + COOLDOWN_SECONDS
        if st.fails >= _fail_threshold(node):
            st.healthy = False
            st.turn()
    logger.warning("推論ノード %s の失敗を記録しました（%d 回目）: %s", node["id"], st.fails, error[:120])


def games(node: dict) -> bool | None:
    """ゲームをする機械か（相手の AONEXIS が名乗る。まだ確かめていなければ None）。人が名指ししていない起こし方
    （Add-on の印 addons/wants・重い仕事の裏起こし auto_spread）は、True の機械を起こさない。"""
    value = node.get("games")
    return None if value is None else bool(value)


def report_busy(node: dict, reason: str = "gaming") -> None:
    """busy（ゲーム中）の応答・中断を受けた。健康確認の 30 秒を待たず、すぐ外す。戻すのは健康確認だけ。"""
    st = state(node["id"])
    with _lock:
        st.busy, st.busy_reason = True, str(reason or "busy")[:40]
        st.turn()
    logger.warning("推論ノード %s は busy（%s）なので外しました", node["id"], st.busy_reason)


def report_success(node: dict, ms: float, status: int = 200) -> None:
    st = state(node["id"])
    with _lock:
        st.stat.observe(ms, status, count_slow=False)
        st.fails, st.healthy, st.cooldown_until = 0, True, 0.0
        st.turn()


def _merge_v1_context(model_info: list | None, v1_data: list) -> list | None:
    """/v1/models の各項目の ctx（代理の約束の名前。素の llama-server なら meta.n_ctx）を model_info の context_length へ読み替える（読み替えはここだけ）。
    /status の models が context_length を持てばそれが先。0・欠けは「分からない」のまま入れない。"""
    ctx_by_id: dict[str, int] = {}
    for item in v1_data:
        if not isinstance(item, dict):
            continue
        ctx = item.get("ctx") or (item["meta"].get("n_ctx") if isinstance(item.get("meta"), dict) else None)          # meta.n_ctx は llama-server の答え（枠 1 つの長さ）
        if item.get("id") and isinstance(ctx, (int, float)) and not isinstance(ctx, bool) and ctx > 0:
            ctx_by_id[str(item["id"])] = int(ctx)
    if not ctx_by_id:
        return model_info
    rows = [dict(r) for r in model_info if isinstance(r, dict)] if model_info else []
    known = {r.get("id"): r for r in rows}
    for mid, ctx in ctx_by_id.items():
        row = known.get(mid)
        if row is None:
            rows.append({"id": mid, "context_length": ctx})
        elif not isinstance(row.get("context_length"), (int, float)):
            row["context_length"] = ctx
    return rows


def parse_status(body: Any) -> dict:
    """ノードの代理の /health・/status の本文（busy・reason・gpu・vram・models・slots）を読む。形が違えば空。"""
    if not isinstance(body, dict):
        return {}
    if isinstance(body.get("error"), dict):       # {"error": {"code": "node_busy", "reason": "gaming"}}
        err = body["error"]
        code = str(err.get("code") or err.get("type") or "")
        if code in BUSY_CODES:
            return {"busy": True, "reason": str(err.get("reason") or code)}
    out: dict = {}
    server = body.get("server")
    if isinstance(server, dict):             # node-agent の /status と ControlDeck の /node は server{loaded・available・slots} に入れて返す。平らな形へ直す
        body = {**{k: v for k, v in server.items() if k not in body}, **body}
        slots = body.get("slots")
        if isinstance(slots, dict):
            total, in_use = slots.get("total"), slots.get("in_use")
            if isinstance(total, int) and not isinstance(total, bool):
                body["slots"] = total
            if isinstance(in_use, int) and not isinstance(in_use, bool):
                out["slots_in_use"] = in_use
            if body["slots"] is slots:
                body.pop("slots")
    if isinstance(body.get("node"), dict):
        out["info"] = {k: body["node"][k] for k in ("id", "name", "kind", "os", "version", "agent_version", "roles", "games") if k in body["node"]}
        if isinstance(body.get("upstream"), dict):
            out["info"]["upstream"] = str(body["upstream"].get("mode") or "")      # controldeck = 後ろに AONEXIS がいる
    if "busy" in body:
        out["busy"] = bool(body.get("busy"))
        out["reason"] = str(body.get("reason") or "")
        out.update(_playing(body))
    if "loaded" in body and isinstance(body["loaded"], list):
        out["loaded"] = [str(m) for m in body["loaded"]]
    if "available" in body and isinstance(body["available"], list):
        out["available"] = [str(m) for m in body["available"]]
    if "busy_switching" in body:
        out["busy_switching"] = bool(body.get("busy_switching"))
    if isinstance(body.get("switch_cost"), (int, float)) and not isinstance(body.get("switch_cost"), bool):
        out["switch_cost"] = float(body["switch_cost"])        # 秒
    for key in ("gpu", "vram", "models", "slots"):
        if key in body:
            out[key] = body[key]
    if isinstance(body.get("system"), dict):
        out["system"] = {key: value for key in ("cpu_percent", "memory_used_mb", "memory_total_mb")
                         if isinstance(value := body["system"].get(key), (int, float)) and not isinstance(value, bool) and 0 <= value < 1e9}
    if isinstance(body.get("in_use"), list):
        out["in_use"] = [str(one)[:200] for one in body["in_use"][:20]]
    if isinstance(body.get("stayed"), str):
        out["stayed"] = body["stayed"][:64]
    if "fetch" in body:
        f = body["fetch"]
        out["fetch"] = ({k: f.get(k) for k in ("queued", "running", "state", "target", "bytes_done", "bytes_total", "speed_bps", "eta_s", "paused_reason", "message")}
                        if isinstance(f, dict) else None)
    return out


def _playing(body: dict) -> dict:
    """ゲーム中の代理が言う、ゲームの名前と始まった時刻。配信（steamshine）の名前は、ゲームの名前ではない。"""
    from datetime import datetime

    game, out = body.get("game"), {}
    if isinstance(game, dict) and isinstance(game.get("name"), str) and game.get("source") != "steamshine" and game["name"].strip():
        out["game"] = game["name"].strip()[:80]
    try:
        at = body.get("since")
        began = float(at) if isinstance(at, (int, float)) and not isinstance(at, bool) else datetime.fromisoformat(at).timestamp() if isinstance(at, str) else 0.0
    except (ValueError, OverflowError):
        began = 0.0
    if 0 < began <= time.time() + 60:
        out["busy_since"] = began
    return out


def is_busy_error(status: int, body: Any, headers: Any = None) -> str:
    """要求の応答が「busy・中断」か。そうなら理由（gaming など）を、違えば空。503/409/429 の本文か X-Node-Busy ヘッダで判定する。"""
    if headers is not None:
        value = headers.get("x-node-busy") if hasattr(headers, "get") else None
        if value:
            return str(value)[:40] or "busy"
    if status in (409, 429, 503):
        parsed = parse_status(body)
        if parsed.get("busy"):
            return str(parsed.get("reason") or "busy")
    return ""


PIN_MISMATCH = "証明書のピン留めが一致しません"


class _PinnedStream(httpcore.AsyncNetworkStream):
    """TLS の確立のたびに、相手の証明書（DER）の sha256 をピンと照らす。合わなければ接続を閉じて失敗させる。"""

    def __init__(self, inner: Any, fingerprint: str) -> None:
        self._inner, self._fp = inner, fingerprint

    async def read(self, max_bytes, timeout=None):
        return await self._inner.read(max_bytes, timeout=timeout)

    async def write(self, buffer, timeout=None):
        await self._inner.write(buffer, timeout=timeout)

    async def aclose(self):
        await self._inner.aclose()

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        tls = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        ssl_object = tls.get_extra_info("ssl_object")
        der = ssl_object.getpeercert(binary_form=True) if ssl_object is not None else None
        if not der or hashlib.sha256(der).hexdigest() != self._fp:
            await tls.aclose()
            raise httpcore.ConnectError(PIN_MISMATCH)
        return tls

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: Any, fingerprint: str) -> None:
        self._inner, self._fp = inner, fingerprint

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        stream = await self._inner.connect_tcp(host, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
        return _PinnedStream(stream, self._fp)

    async def connect_unix_socket(self, *args, **kwargs):
        raise httpcore.ConnectError("UNIX ソケットへは接続しません")

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


def _policy(node: dict, url: str):
    """ノードへの通信が出てよい所。6 桁でつないだ機械は、選んだ住所と番号だけ。ほかは、設定 egress.lan_allowed_hosts の宛先。"""
    from app.web_collector import egress

    parts = urlsplit(url)
    return egress.only_policy((parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80), node["linked"]) \
        if node.get("linked") else egress.configured_lan_policy()


def _tcp_backend(node: dict, url: str) -> httpcore.AsyncNetworkBackend:
    """ノードへの TCP の口。この機械の loopback はそのまま、ほかは egress の検査つき（_policy の宛先だけ）。"""
    from app.web_collector import egress

    return httpcore.AnyIOBackend() if _is_loopback((urlsplit(url).hostname or "").lower()) else egress.GuardedBackend(_policy(node, url))


async def machine_alive(node: dict, timeout: float) -> bool:
    """機械そのものが動いているか。TCP だけを見る（つながった・接続を断られた（RST）なら OS は動いている。TLS・鍵・代理の様子は問わない）。
    宛先が許されていないときは確かめようが無いので、EgressRejected をそのまま上げる（電源ボタンを押さない側へ倒す）。"""
    try:
        base = base_of(node)
    except ValueError:
        return False
    return await _tcp_answers(node, base, timeout)


async def _tcp_answers(node: dict, url: str, timeout: float) -> bool:
    from app.web_collector import egress

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    try:
        stream = await _tcp_backend(node, url).connect_tcp(host, parts.port or (443 if parts.scheme == "https" else 80), timeout=timeout)
    except egress.NameNotFound:                             # 寝ると名前（.local など）ごと消える機械
        return False
    except (httpcore.NetworkError, httpcore.TimeoutException, OSError) as exc:
        return egress.refused(exc)
    await stream.aclose()
    return True


# 機械ごとの接続の束。貸し借り・モデル・ファイル・画面のどれで頼んでも、続けて使う間は同じ接続を通る（つなぎ直しは、暗号化した
# 通信ほど遅い）。残すのは 4 秒だけ: 相手が先に閉じる（uvicorn は 5 秒）前に手放す。その間に寝た機械へ頼んだ分は、_Watch が気づく。
KEEP_CONNECTION_S = 4.0
# 返事を待つ間の見張り（_Watch）。無音が SILENT_S 続いたら機械へ TCP でつないでみて、つながらないまま次の秒がたてば、待つのをやめる
SILENT_S = 5.0
LOOK_MAX_S = 30.0                # 動いている機械が無音のときの、見に行く間（倍々に延ばす上限）
LOOK_TIMEOUT_S, LOOK_AGAIN_S = 2.0, 1.0
GONE_FIRST_S = 5.0               # 頼んだ直後から返事が無い（寝た機械へ、使い回しの接続で頼んだ）
GONE_S = 25.0                    # 途中から。短い回線切れでは、作りかけの答えを捨てない
MAX_CONNECTIONS = 100
_transports: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple, httpx.AsyncBaseTransport]] = weakref.WeakKeyDictionary()


class _Shared(httpx.AsyncBaseTransport):
    """束を借りる。閉じても束は残る（使い終わった接続は、上の時間で束が閉じる）。
    宛先の検査はつなぐときに済んでいるが、秘密の会話の中から外へ出ない決まりは頼む側で変わるので、使い回す接続でも 1 回ごとに見る。"""

    def __init__(self, transport: httpx.AsyncBaseTransport, node: dict, *, outside: bool) -> None:
        self._transport, self._node, self._outside = transport, node, outside

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._outside:
            from app.security.offline import ensure_external_allowed

            ensure_external_allowed(f"接続 {request.url.host}")
        await _drop_lost(self._transport._pool)  # noqa: SLF001
        watch = _Watch(self._node, str(request.url))
        try:
            response = await watch.wait(self._transport.handle_async_request(request))
        except BaseException:
            watch.stop()
            raise
        watch.answered()
        response.stream = _Closed(response.stream, watch)
        return response


class MachineGone(httpx.ReadTimeout):
    """返事を待っている間に、機械そのものが応答しなくなった（眠った・電源が切れた・回線が切れた）。頼みは届いていたかもしれない。"""


class _Watch:
    """1 つの頼みの、返事を待つ間の見張り。寝た機械は接続を閉じないので、待つ側からは「長く考えている」と見分けが付かない。
    無音だけでは切らない（長く考えるモデル・長い読み込みは、何分も何も流さない）。無音の間だけ機械へ TCP でつないでみて、動いていれば
    いくらでも待つ。返事がすぐ来る頼みには、通信も task も足さない。"""

    def __init__(self, node: dict, url: str) -> None:
        self._node, self._url, self._loop = node, url, asyncio.get_running_loop()
        self._limit: asyncio.Timeout | None = None          # いま待っている読み取り（待っていなければ None）
        self._since, self._pause, self._first, self._gone = self._loop.time(), SILENT_S, True, False      # _pause は、次に見に行くまでの間
        self._looking: asyncio.Task | None = None
        self._timer = self._loop.call_later(SILENT_S, self._tick)

    async def wait(self, work: Awaitable[Any]) -> Any:
        self._since = self._loop.time()
        try:
            async with asyncio.timeout(None) as self._limit:
                return await work
        except TimeoutError:
            if self._gone:
                raise MachineGone(f"{self._node.get('name') or '相手の機械'} が応答しなくなりました") from None
            raise
        finally:
            self._limit = None

    def answered(self) -> None:
        self._first = False

    def stop(self) -> None:
        self._timer.cancel()
        if self._looking is not None:
            self._looking.cancel()

    def _tick(self) -> None:
        quiet = self._loop.time() - self._since if self._limit is not None else 0.0
        if quiet < SILENT_S:
            self._pause = SILENT_S
            self._timer = self._loop.call_later(SILENT_S - quiet, self._tick)
        else:
            self._looking = self._loop.create_task(self._look())

    async def _look(self) -> None:
        since, lost_at = self._since, self._loop.time()
        while self._since == since and self._limit is not None:            # 返事が来た・待つのをやめたら、数え直す
            if await self._alive():
                self._first = False
                break
            if self._loop.time() - lost_at >= (GONE_FIRST_S if self._first else GONE_S):
                if self._since == since and self._limit is not None:
                    self._gone = True
                    _went_silent(self._node)
                    self._limit.reschedule(self._loop.time())
                return
            await asyncio.sleep(LOOK_AGAIN_S)
        self._timer = self._loop.call_later(self._pause, self._tick)
        self._pause = min(LOOK_MAX_S, 2 * self._pause)

    async def _alive(self) -> bool:
        from app.web_collector import egress

        try:
            return await _tcp_answers(self._node, self._url, LOOK_TIMEOUT_S)
        except egress.EgressRejected:                       # 確かめようが無い。待ち続ける側へ倒す
            return True


def _went_silent(node: dict) -> None:
    """機械が応答しないと、続けて確かめた。健康確認が 2 回失敗するのを待たずに外す（起こす・ほかの機械へ回す道が、すぐ進めるように）。"""
    if not node.get("id"):
        return
    report_failure(node, "応答しなくなりました")
    with _lock:
        st = state(node["id"])
        st.healthy = False
        st.turn()


_closing: set[asyncio.Future] = set()


class _Closed(httpx.AsyncByteStream):
    """答えを閉じる途中で、頼みが取り消されても、閉じ終える。httpcore 1.0.9 の閉じる処理は、asyncio の取り消し（asyncio.timeout・画面が閉じた）を
    防げず、途中でやめると、接続が「使用中」のまま、頼みごと束に残る（だれの物でもあるので _drop_lost でも外せない）。"""

    def __init__(self, stream: Any, watch: _Watch) -> None:
        self._stream, self._watch = stream, watch

    async def __aiter__(self) -> AsyncIterator[bytes]:
        chunks = self._stream.__aiter__()
        while (chunk := await self._watch.wait(anext(chunks, None))) is not None:
            self._watch.answered()
            yield chunk

    async def aclose(self) -> None:
        self._watch.stop()
        closing = asyncio.ensure_future(self._stream.aclose())
        _closing.add(closing)
        closing.add_done_callback(_closing.discard)
        await asyncio.shield(closing)


async def _drop_lost(pool: Any) -> None:
    """だれも使っていないのに、空きにも終わりにもならない接続を束から外す。頼みを時間切れでやめる瞬間によって残り（httpcore 1.0.9）、
    溜まると、その機械へは起動し直すまで 1 本も通らなくなる。"""
    used = {id(asked.connection) for asked in pool._requests}  # noqa: SLF001
    lost = [one for one in pool._connections if id(one) not in used and not one.is_idle() and not one.is_closed()]  # noqa: SLF001
    for one in lost:
        pool._connections.remove(one)  # noqa: SLF001
    for one in lost:
        await one.aclose()


async def _retire(transport: httpx.AsyncBaseTransport) -> None:
    """要らなくなった束を、使っている途中の通信が終わってから閉じる。"""
    while transport._pool._requests:  # noqa: SLF001
        await asyncio.sleep(KEEP_CONNECTION_S)
    await transport.aclose()


def http_client(node: dict, base_url: str, *, timeout: Any = PROBE_TIMEOUT) -> httpx.AsyncClient:
    """ノードへの通信に使うクライアント。接続は機械ごとの束から借りる。この機械の loopback はそのまま、ほかは egress の検査つきで、
    6 桁でつないだ機械の住所か、管理者が設定 egress.lan_allowed_hosts に書いた LAN の宛先だけに出る（リダイレクトは辿らない）。
    https でピン留め（tls_fingerprint）があるノードは、CA の検証の代わりに接続のたびに相手の証明書の sha256 を照らす（自己署名の代理用）。
    ピン留めが無い https は CA の検証（従来どおり）。"""
    from app.config import get_config
    from app.http_tls import shared_ssl_context
    from app.web_collector import egress

    if node.get("provider"):
        from app.models_mgmt import runpod

        return runpod.node_client(timeout)
    parts = urlsplit(base_url)
    host = (parts.hostname or "").lower()
    pinned = str(node.get("tls_fingerprint") or "") if parts.scheme == "https" else ""
    # 住所・証明書のピン・許した宛先のどれかが変われば、別の束になる（前の検査で通った接続を使い回さない）
    key = (parts.scheme, host, parts.port, pinned, tuple(node.get("linked") or ()), tuple(get_config().egress.lan_allowed_hosts))
    held = _transports.setdefault(asyncio.get_running_loop(), {})
    if key not in held:
        context, network = shared_ssl_context(), _tcp_backend(node, base_url)
        if pinned:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)           # CA を読まない
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE      # 検証の代わりにピンで照らす（_PinnedStream）
            network = _PinnedBackend(network, pinned)
        for old in [old for old in held if old[:3] == key[:3]]:         # 同じ機械への、前の許しやピンの束
            asyncio.get_running_loop().create_task(_retire(held.pop(old)), name="node-connections-retire")
        held[key] = egress.guarded_transport(ssl_context=context, backend=network, connections=MAX_CONNECTIONS, keep_s=KEEP_CONNECTION_S)
    return httpx.AsyncClient(transport=_Shared(held[key], node, outside=not _is_loopback(host)), timeout=timeout, follow_redirects=False, trust_env=False)


def note_connect_error(node: dict, exc: Exception) -> str:
    """接続の失敗を記録する。証明書のピンが合わないときは状態に「証明書が違う」を残し、監査へ書く。失敗の文を返す。"""
    if PIN_MISMATCH in str(exc):
        _audit_log.warning("audit action=inference_node.tls_mismatch node=%s result=denied", node["id"])
        report_failure(node, "証明書が違う")
        return "証明書が違う"
    report_failure(node, exc.__class__.__name__)
    return exc.__class__.__name__


NOT_SENT = "つなげません: "


async def _get(client: httpx.AsyncClient, url: str, headers: dict, timeout: float) -> tuple[int, Any, float]:
    from app import http_body
    from app.web_collector import egress

    started = time.monotonic()
    try:
        async with client.stream("GET", url, headers={**headers, "Accept-Encoding": "gzip"}, timeout=timeout) as answer:
            response = await http_body.whole(answer, PROBE_LIMIT)
    except http_body.TooLarge:
        return 0, f"答えが大きすぎます（{PROBE_LIMIT // 1024 ** 2} MiB まで）", (time.monotonic() - started) * 1000
    except egress.EgressRejected as exc:                    # 名前を引けない・許していない宛先。理由を健康確認の結果に残す
        return 0, f"{NOT_SENT}{exc}", (time.monotonic() - started) * 1000
    except httpx.HTTPError as exc:
        return 0, PIN_MISMATCH if PIN_MISMATCH in str(exc) else str(exc.__class__.__name__), (time.monotonic() - started) * 1000
    return response.status_code, http_body.json_of(response.content), (time.monotonic() - started) * 1000


def _replaced(node: dict) -> bool:
    """確かめている間に、登録の宛先か証明書が変わったか。前の宛先の答えで、新しい登録の様子を上書きしないために見る。"""
    now = get(node["id"])
    return now is not None and any((now.get(key) or "") != (node.get(key) or "") for key in ("base_url", "tls_fingerprint"))


async def probe(node: dict) -> dict:
    """1 台の健康確認（/v1/models と /health を並べて読む）。結果を状態へ反映し、読んだ内容を返す。"""
    st = state(node["id"])
    if node.get("provider"):
        from app.models_mgmt import runpod

        return await runpod.probe_node(node)       # health だけ（/v1/models は worker を起こして課金されるので叩かない）
    try:
        base = base_of(node)
    except ValueError as exc:
        report_failure(node, f"宛先が許可されていません: {exc}")
        st.last_checked = time.time()
        return {"ok": False, "error": str(exc)}
    headers = auth_headers(node)
    async with http_client(node, base) as client:
        (m_status, m_body, m_ms), (h_status, h_body, _) = await asyncio.gather(
            _get(client, base + "/models", headers, PROBE_TIMEOUT),
            _get(client, _root(base) + "/health", headers, HEALTH_TIMEOUT))
        parsed = parse_status(h_body) or parse_status(m_body)
        kept: list[str] | None = None
        if (parsed.get("busy") is not None) and h_status:
            # ノードの代理は /status にも同じ形を返す（gpu・vram・slots を足すため）
            s_status, s_body, _ = await _get(client, _root(base) + "/status", headers, HEALTH_TIMEOUT)
            if s_status == 200:
                parsed = {**parsed, **parse_status(s_body)}
        if m_status == 200 and not parsed.get("busy") and (parsed.get("busy") is None or (parsed.get("info") or {}).get("upstream") == "controldeck"):
            # 代理の後ろが AONEXIS のとき（代理の一覧は、外部・ほかの機械の印を落として返す）もここで読む。
            # フルの ControlDeck のノードには /health が無い。ゲートウェイの自己紹介と状態の口（GET <base>/node）を読む（node-agent と同じ語）
            n_status, n_body, _ = await _get(client, base + "/node", headers, HEALTH_TIMEOUT)
            if n_status == 200 and isinstance(n_body, dict) and n_body.get("schema"):
                own = parse_status(n_body)
                parsed = {**parsed, **own, "info": {**(own.get("info") or {}), **(parsed.get("info") or {})}}
                from app.models_mgmt import node_pair

                await asyncio.to_thread(node_pair.learn, node["id"], n_body.get("network"), node["base_url"])
                able = n_body.get("power")
                if isinstance(able, dict) and "can_poweroff" in able and not parsed["info"].get("agent_version"):       # 相手の OS の設定は、あとで変わる
                    remember(node["id"], "agent_power", {"can_reboot": False, **{key: able.get(key) is True for key in ("can_suspend", "can_poweroff")}})
            elif (parsed.get("info") or {}).get("upstream") == "controldeck":
                # 代理だけが応えている（後ろが重い・止まった直後）。代理の一覧には外部の印が無いので、前に確かめたモデルのままにする
                kept = [str(m) for m in (get(node["id"]) or node).get("models") or []]
        slots_total = 0
        if not parsed.get("busy") and m_status == 200 and not node.get("slots") and not parsed.get("slots") and parsed.get("slots_in_use") is None:
            sl_status, sl_body, _ = await _get(client, _root(base) + "/slots", headers, HEALTH_TIMEOUT)
            if sl_status == 200 and isinstance(sl_body, list):
                slots_total = len(sl_body)
                st.slots_busy_remote = sum(1 for s in sl_body if isinstance(s, dict) and s.get("is_processing"))
    result: dict = {"ok": False, "ms": round(m_ms, 1), "busy": False}
    if await asyncio.to_thread(_replaced, node):
        return {**result, "error": "確かめている間に登録が変わりました"}
    st.last_checked = time.time()
    if (parsed.get("info") or {}).get("agent_version"):
        st.info = parsed.get("info")
        from app.models_mgmt import node_ops

        await node_ops.after_probe(node, parsed)       # 代理の出来事（ゲーム・配信・異常・戻し）を拾い、板と通知へ。失敗しても健康確認は続ける
    if m_status == 200 or parsed.get("busy"):
        from app.addons import stops

        try:
            stops.came(node)           # 眠っている間に伝えられなかった取り消しを、裏で伝える
        except Exception:  # noqa: BLE001 - 取り消しの後始末の失敗で、健康確認を落とさない
            logger.exception("伝えていない取り消しを見られません node=%s", node["id"])
    if parsed.get("busy"):
        st.answered_at, st.game, st.busy_since = time.time(), parsed.get("game"), parsed.get("busy_since") or 0.0
        report_busy(node, parsed.get("reason") or "busy")
        result.update(busy=True, reason=st.busy_reason)
        return result
    if m_status == 200 and isinstance(m_body, dict) and isinstance(m_body.get("data"), list):
        ids = _own_models(m_body["data"], parsed) if kept is None else kept
        if node.get("on_demand") and m_ms > SLOW_PROBE_MS:
            report_busy(node, "slow")          # 応答が遅すぎる（ゲーム中で GPU・CPU を取られている）ときは外す
            result.update(busy=True, reason="slow")
            return result
        with _lock:
            st.busy, st.busy_reason = False, ""
            st.fails, st.healthy, st.cooldown_until, st.last_error = 0, True, 0.0, ""
            if base.startswith("https://") and not node.get("tls_fingerprint"):
                st.ca_verified = True          # ピン留めなしの https の接続が成功 = CA の検証を通った
            st.stat.observe(m_ms, 200, count_slow=False)
            if slots_total:
                st.slots_auto = slots_total
            elif isinstance(parsed.get("slots"), int):
                st.slots_auto = int(parsed["slots"])
            if parsed.get("slots_in_use") is not None:
                st.slots_busy_remote = int(parsed["slots_in_use"])
            st.gpu, st.vram = parsed.get("gpu"), parsed.get("vram")
            st.info = parsed.get("info")
            st.model_info = _merge_v1_context(parsed["models"] if isinstance(parsed.get("models"), list) else None, m_body["data"])
            st.loaded = parsed.get("loaded")
            st.fetch = parsed.get("fetch")
            st.in_use, st.answered_at = parsed.get("in_use") or [], time.time()
            st.system, st.game, st.busy_since, st.stayed = parsed.get("system"), None, 0.0, parsed.get("stayed") or ""
            st.turn()
            st.switching = bool(parsed.get("busy_switching"))
            st.switch_cost_ms = float(parsed.get("switch_cost") or 0.0) * 1000.0
        infer = await _probe_infer(node, base, headers)
        ids = [m for m in ids if m not in infer]            # 埋め込み・音声の役は会話のモデルに数えない
        _remember_models(node["id"], sorted(set(ids)))
        _remember_infer(node["id"], infer)
        if kept is None:
            remember(node["id"], "model_facts", _facts(ids, m_body["data"], st.model_info))
        if (games := _games(st.info or {})) is not None:        # 寝ている間も使うので、覚えておく
            remember(node["id"], "games", games)
        result.update(ok=True, models=ids)
        return result
    if m_status == 0 and m_body == PIN_MISMATCH:
        _audit_log.warning("audit action=inference_node.tls_mismatch node=%s result=denied", node["id"])
    error = "証明書が違う" if m_body == PIN_MISMATCH and m_status == 0 else "鍵が受け付けられません" if m_status in (401, 403) else (
        m_body if m_status == 0 and str(m_body).startswith(NOT_SENT) else "応答がありません" if m_status == 0 else f"/v1/models が HTTP {m_status} を返しました")
    st.stat.observe(m_ms, 0, count_slow=False)
    report_failure(node, error)
    result["error"] = error
    return result


def _games(info: dict) -> bool | None:
    """ゲームをする機械か。本人の申告（番人が入）か、後ろに AONEXIS のいない代理（ゲーム用 PC の形）。分からなければ None（申告しない古い版）。"""
    if info.get("agent_version") and info.get("upstream") != "controldeck":
        return True
    return info["games"] is True if "games" in info else None


def _own_models(rows: list, parsed: dict) -> list[str]:
    """ノードが自分で動かす会話のモデルの名前（置いてあるだけの物も含む）。
    AONEXIS のゲートウェイの一覧には「自動」・外部（cloud:・RunPod）・ほかの機械の物が混ざる。手元と取り違えると、守る資料が相手の先の外部へ出るので除く。
    相手が自分のモデルを役つきで申告していれば（AONEXIS の /node の models）、それだけを正とする。"""
    declared = [m for m in parsed.get("models") or [] if isinstance(m, dict) and m.get("id") and m.get("kind")] if isinstance(parsed.get("models"), list) else []
    if declared or (parsed.get("info") or {}).get("upstream") == "controldeck":        # 代理の一覧には印が無いので、申告が空でも一覧へは落とさない
        return [str(m["id"]) for m in declared if m["kind"] in ("chat", "vlm")]
    out = [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id") and not (r.get("external") or r.get("provider") or (r.get("node") and not r.get("here")))]
    out += [m for m in parsed.get("available") or [] if m not in out]               # 置いてある（まだ読み込んでいない）モデルも「持っている」
    return [m for m in out if m != "auto" and not m.startswith("cloud:")]


def _facts(ids: list[str], rows: list, info: list | None) -> dict[str, dict]:
    """モデルごとの文脈の長さと、画像を読めるか・会話で道具を渡してよいか（ノードの記録に残す。眠っている間・この機械の再起動の後も、会話の圧縮と上限が決まるように）。"""
    out: dict[str, dict] = {m: {} for m in ids}
    for row in [*(info or []), *rows]:
        fact = out.get(str(row.get("id"))) if isinstance(row, dict) else None
        if fact is None:
            continue
        if isinstance(row.get("context_length"), (int, float)) and row["context_length"] > 0:
            fact.setdefault("ctx", int(row["context_length"]))
        if row.get("kind") == "vlm" or isinstance(row.get("vision"), bool):
            fact["vision"] = bool(fact.get("vision") or row.get("kind") == "vlm" or row.get("vision"))
        if isinstance(row.get("tools"), bool):
            fact["tools"] = row["tools"]
    return {m: fact for m, fact in out.items() if fact}


async def _probe_infer(node: dict, base: str, headers: dict) -> dict[str, dict]:
    """ノードの埋め込み・reranker・音声認識・音声合成（/v1/models?kind=infer。ControlDeck のゲートウェイが返す）。
    返さないノード（llama-server など）は空。失敗してもチャットの健康確認には影響させない。"""
    try:
        async with http_client(node, base) as client:
            status, body, _ = await _get(client, base + "/models?kind=infer", headers, PROBE_TIMEOUT)
    except Exception:  # noqa: BLE001
        return {}
    if status != 200 or not isinstance(body, dict) or not isinstance(body.get("data"), list):
        return {}
    out: dict[str, dict] = {}
    for item in body["data"]:
        if isinstance(item, dict) and item.get("id") and item.get("role") in INFER_ROLES:
            out[str(item["id"])] = {"role": item["role"], "dim": int(item.get("dim") or 0)}
    return out


def _remember_infer(node_id: str, models: dict[str, dict]) -> None:
    with _lock:
        data = _load()
        for node in data["nodes"]:
            if node["id"] == node_id:
                if (node.get("infer_models") or {}) != models:
                    node["infer_models"] = models
                    _save(data)
                return


def nodes_serving_role(model: str, role: str) -> list[dict]:
    """埋め込み・reranker・音声認識・音声合成（role）としてそのモデルを持つ有効なノード。"""
    return [n for n in list_nodes() if n.get("enabled", True)
            and (n.get("infer_models") or {}).get(model, {}).get("role") == role]


def node_dim(node: dict, model: str) -> int:
    """ノードが申告する埋め込みの次元（0 = 不明）。"""
    return int((node.get("infer_models") or {}).get(model, {}).get("dim") or 0)


def first_serving_role(role: str, *, hand_only: bool) -> tuple[str, dict] | None:
    """その役の最初のモデル名とノード（使える手元のノード優先。守る資料は hand_only）。"""
    for node in list_nodes():
        if not node.get("enabled", True) or not is_available(node) or (hand_only and not is_hand(node)):
            continue
        for mid, info in sorted((node.get("infer_models") or {}).items()):
            if info.get("role") == role:
                return mid, node
    return None


def remember(node_id: str, key: str, value: Any) -> None:
    """ノードの記録の 1 項目を保存する（代理の出来事の取り込みの位置など。鍵・宛先・信頼には使わない）。"""
    if key in ("key", "base_url", "trust", "trust_confirmed_at", "trust_confirmed_by", "tls_fingerprint", "id", "provider"):
        raise NodeError("この項目は remember で変えられません")
    with _lock:
        data = _load()
        for node in data["nodes"]:
            if node["id"] == node_id:
                if node.get(key) != value:
                    node[key] = value
                    _save(data)
                return


def amend(node_id: str, change: Callable[[dict], None]) -> None:
    """登録の 1 件を、読んでから書くまで他の変更を挟まずに変える（変わったときだけ保存する）。"""
    with _lock:
        data = _load()
        node = next((n for n in data["nodes"] if n["id"] == node_id), None)
        if node is None:
            return
        before = json.dumps(node, sort_keys=True)
        change(node)
        if json.dumps(node, sort_keys=True) != before:
            _save(data)


def _remember_models(node_id: str, models: list[str]) -> None:
    with _lock:
        data = _load()
        for node in data["nodes"]:
            if node["id"] == node_id and node.get("models") != models:
                node["models"] = models
                _save(data)
                return


async def probe_all() -> None:
    nodes = [n for n in await asyncio.to_thread(list_nodes) if n.get("enabled", True)]
    await asyncio.gather(*(probe(n) for n in nodes), return_exceptions=True)


async def health_loop() -> None:
    """30 秒ごとに全ノードを確かめる（常駐。登録が無ければ何もしない）。"""
    while True:
        try:
            await probe_all()          # 起動の直後にも 1 回（CA の検証済みの印はメモリだけなので）
            from app.addons import desk_seen
            from app.models_mgmt import node_ops

            await desk_seen.tick()     # 起きている機械の、作業の一覧を覚える（休んだ後も、ホームに残すため）
            await node_ops.idle_tick()  # 使われていないノードを止める（power.idle_action のノードだけ。既定はそのまま）
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 確認の不調で本体を落とさない
            logger.exception("推論ノードの健康確認に失敗しました")
        await asyncio.sleep(PROBE_INTERVAL_SECONDS)        # 失敗しても必ず待つ（待たずに回り続けない）


# ---- 手元の判定（守る資料）。登録のあるノードだけを見る ----

def _node_for_url(base_url: str) -> dict | None:
    registered = list_nodes()
    if not registered:
        return None                   # 登録が無ければ（ほとんどの環境）宛先の検査もしない
    target = _spelled(base_url)
    node = next((n for n in registered if n["base_url"] == target), None)
    try:
        return node if node and base_of(node) else None
    except ValueError:                # 登録した後に、設定で許さなくなった
        return None


def node_for_url(base_url: str) -> dict | None:
    """この宛先に登録のあるノード（無ければ None）。"""
    return _node_for_url(base_url)


def is_hand_url(base_url: str) -> bool:
    """この宛先が、登録済みで手元の条件を満たすノードか（loopback のこの機械は含めない。それは従来の判定）。"""
    node = _node_for_url(base_url)
    return bool(node and is_hand(node))


def nodes_serving(model: str) -> list[dict]:
    return [n for n in list_nodes() if n.get("enabled", True) and model in (n.get("models") or [])]


def holder(model: str) -> dict | None:
    """このモデル名を持つ登録（切の物も）。"""
    return next((n for n in list_nodes() if model in (n.get("models") or [])), None)


def is_wakeable(node: dict) -> bool:
    """応答が無いが起こせる（Wake-on-LAN・家のハブ）機械か。応答が途切れた直後（眠ったと決まる前の cooldown）と、起こしている最中も含める。"""
    row = view(node)
    return row["status"] in ("asleep", "waking", "cooldown") and can_wake(row["power"])


def asleep_nodes(model: str) -> list[dict]:
    """そのモデルを持つノードのうち、応答が無いが起こせるもの。起こしている最中も含める（同時の要求が合流できるように）。"""
    return [n for n in nodes_serving(model) if is_wakeable(n)]


def on_this_machine(node: dict) -> bool:
    """この機械の中で動く実行環境（loopback に登録したもの）か。トンネルの先の機械は含めない。"""
    return not node.get("tunnel") and not node.get("provider") and _is_loopback((urlsplit(str(node.get("base_url") or "")).hostname or "").lower())


def fact_of(node: dict, model: str) -> dict:
    """ノードのモデルの {ctx, vision, tools}（分からない物は欠ける）。"""
    return dict((node.get("model_facts") or {}).get(model) or {})


def has_loaded(node: dict, model: str) -> bool:
    """そのモデルを読み込み済みか。代理でないノード（loaded を返さない）は、持っているモデルは読み込み済みとみなす。"""
    st = state(node["id"])
    return model in st.loaded if st.loaded is not None else model in (node.get("models") or [])


def has_remote_alias(model: str) -> bool:
    return bool(model) and bool(nodes_serving(model))


def hand_serves(model: str) -> bool:
    """このモデル名が手元のノードにあり、手元でないノードには無いとき True（取り違えを断つ: 同じ名前が外のノードにもあれば False）。"""
    serving = nodes_serving(model)
    return bool(serving) and all(is_hand(n) for n in serving)


def hand_models(*, asleep: bool = False) -> list[str]:
    """いま使える手元のノードだけが持つモデル（登録順・重なりなし）。「自動」の最後の候補に使う。
    asleep なら、眠っていて起こせるノードの物も足す（選ぶための一覧用。「自動」は眠っている機械を起こさない）。"""
    names = (str(m) for n in list_nodes() if n.get("enabled", True) and is_hand(n) and (is_available(n) or (asleep and is_wakeable(n))) for m in n.get("models") or [])
    return [m for m in dict.fromkeys(names) if hand_serves(m)]


# ---- 画面・API 向けの形と空き枠 ----

def slots_total(node: dict) -> int:
    return max(1, int(node.get("slots") or state(node["id"]).slots_auto or 1))


def slots_busy(node: dict) -> int:
    st = state(node["id"])
    return min(slots_total(node), max(st.inflight, st.slots_busy_remote))


def mood(view: dict) -> dict[str, Any]:
    """応答しない機械の様子（言葉の表は node_words.py）。機械の様子を出す口は、どれもこの値を足す。"""
    return {key: view[key] for key in ("rest", "rest_text", "seen_at", "wake_s")}


def view(node: dict) -> dict:
    """画面・API へ返す形。鍵の値は出さない（has_key だけ）。"""
    st = state(node["id"])
    trust, reason = effective_trust(node)
    now = time.monotonic()
    status = ("busy" if st.busy else "down" if (st.healthy is False or (st.healthy is None and st.fails > 0)) else "cooldown" if now < st.cooldown_until
              else "unknown" if st.healthy is None else "up")
    power = normalize_power(None, node.get("power"))
    from app.models_mgmt import node_wake

    waking = node_wake.is_waking(node["id"])
    if status == "down" and can_wake(power):
        status = "asleep"        # 応答が無いが、起こせる（Wake-on-LAN）印
    provider = str(node.get("provider") or "")
    warming = False
    if provider:
        from app.models_mgmt import runpod

        warming = runpod.is_warming(node["id"]) or bool(node.get("pending"))      # Pod の準備中も「起動中」と見せる
        if not runpod.allowed() and status in ("up", "unknown"):
            status = "blocked"
        elif warming:
            status = "warming"
    if waking and status != "up":
        warming, status = True, "waking"       # 起こして待っている間は、RunPod の「起動中」と同じ見せ方
    if not node.get("enabled", True):
        status = "disabled"
    from app.models_mgmt import node_words
    from app.placement import wake

    rest = node_words.rest(node, st.answered_at) if status in ("asleep", "down") and not provider else ""
    return {"provider": provider, "rest": rest, "rest_text": node_words.REST.get(rest, ""), "seen_at": max(st.answered_at, float(node.get("seen_at") or 0)) or None,
        "warming": warming, "wake_last": node_wake.last_result(node["id"]), "wake_s": node.get("wake_seconds") or None, "wake_on": wake.on(node), "wake_why": str(((node.get("wake_tries") or [{}])[-1] or {}).get("why") or ""), "block_reason": (runpod.block_reason() if provider else ""),
        "id": node["id"], "name": node["name"], "base_url": node["base_url"], "kind": node["kind"],
        "trust": node["trust"], "effective_trust": trust, "trust_reason": reason,
        "trust_confirmed_at": node.get("trust_confirmed_at", ""), "trust_confirmed_by": node.get("trust_confirmed_by", ""),
        "tls_fingerprint": node.get("tls_fingerprint", ""), "tls_pinned": bool(node.get("tls_fingerprint")),
        "has_key": bool(node.get("key")) or (bool(provider) and (bool(node.get("pod_id")) or runpod.settings()["key_set"])), "tunnel": node.get("tunnel", ""), "secure_transport": secure_transport(node),
        "models": list(node.get("models") or []), "slots": int(node.get("slots") or 0), "slots_total": slots_total(node),
        "slots_busy": slots_busy(node), "on_demand": bool(node.get("on_demand")), "enabled": bool(node.get("enabled", True)),
        "status": status, "busy_reason": st.busy_reason, "last_error": st.last_error,
        "last_checked": st.last_checked, "latency_ms": round(st.stat.ema, 1) if st.stat.ema is not None else None,
        "p95_ms": round(st.stat.p95(), 1) if st.stat.ring else None, "gpu": st.gpu, "vram": st.vram, "info": st.info, "model_info": st.model_info,
        "loaded": st.loaded, "fetch": st.fetch, "auto_fetch": bool(node.get("auto_fetch")), "switching": st.switching, "power": power, "remote": _remote_view(node, st),
        "agent_power": node.get("agent_power"), "pair_auto": node.get("pair_auto"),
        "wake_seen": _wake_seen_view(node),
    }


def _wake_seen_view(node: dict) -> dict | None:
    from app.models_mgmt import node_pair

    return (seen := node.get("wake_seen")) and {**seen, "reason_text": node_pair.WAKE_REASONS.get(seen["reason"], ""),
                                                 "auto": "mac_address" not in by_hand(node)}


def _remote_view(node: dict, st: State) -> dict:
    """遠隔の操作ができるか（ペア済み・代理）。画面は paired と agent が真のときだけ更新・診断を出す。電源は lent_power でも出す。"""
    from app.models_mgmt import node_ops

    ok, why = node_ops.paired(node)
    info = st.info or {}
    lent = node_ops.lent_power(node)
    return {"paired": ok, "reason": why, "agent": bool(info.get("agent_version")), "agent_version": info.get("agent_version") or "",
            "lent_power": lent,                  # 代理の無い AONEXIS が、電源を任せてくれたか（貸し借りをしていなければ None）
            "alerts": len(node_ops.recent_alerts(node["id"])), "idle_wait": node_ops.idle_wait(node["id"]),
            "rest": node_ops.rest_view(node["id"]),                # 自動で止める見張りの判断（今日の回数・待ち時間・残り）
            "reports_use": bool(lent) or info.get("upstream") == "controldeck",        # 使用中かを知らせてくる機械（電源を切る方を選べる）
            "role": str(node.get("pair_role") or ""), "client_id": str(node.get("pair_client_id") or ""),
            "can_manage": can_manage(node), "manage_reason": "" if can_manage(node) else MANAGE_DENIED_REASON}


DEFAULT_SELF_NAME = "この機械"


def self_name() -> str:
    """この機械（ゲートウェイを持つ機械）の表示名。利用者が付けた固有の名前（無ければ「この機械」）。内部の id は local のまま変えない。"""
    return _clean_name(raw_setting("self").get("name"), DEFAULT_SELF_NAME) if raw_setting("self").get("name") else DEFAULT_SELF_NAME


def set_self_name(name: str) -> str:
    name = str(name or "").strip()
    put_raw_setting("self", {"name": _clean_name(name, DEFAULT_SELF_NAME)} if name else None)
    return self_name()


def local_view() -> dict:
    """この機械（node_id="local"）の行。管理中のランタイムの LLM をまとめる。"""
    from app.models_mgmt import local_llm, parallel_slots

    instances = local_llm.llm_instances()
    return {"id": LOCAL_ID, "name": self_name(), "kind": this_machine.node_kind, "trust": "local", "effective_trust": "local",
            "power": {"wake": "none", "mac_address": "", "broadcast": "", "wake_port": 9, "wake_timeout_s": 120,
                      "auto_wake": False, "can_suspend": False, "idle_action": "none", "idle_suspend_min": 20,
                      "homehub_device": "", "wake_order": "wol_first"},   # 司令塔が載っているので眠らせない（固定）
            "models": [str(i["alias"]) for i in instances],
            "slots_total": sum(parallel_slots.slots_of(i) for i in instances if i.get("loaded")) or
            max([parallel_slots.slots_of(i) for i in instances] or [1]),
            "slots_busy": _local_busy(instances)}


def _local_busy(instances: list[dict]) -> int:
    try:
        from app.models_mgmt import swap_scheduler

        return sum(swap_scheduler.busy(str(i["alias"])) for i in instances)
    except Exception:  # noqa: BLE001 - 読めなくても一覧は返す
        return 0


def capacity_remote() -> list[dict]:
    """登録したノードの空き枠。{node_id・trust・kind・models・slots_total・slots_busy・latency_ms・healthy}。"""
    rows = []
    for node in list_nodes():
        v = view(node)
        rows.append({"node_id": node["id"], "trust": v["effective_trust"], "kind": node["kind"], "models": v["models"],
                     "slots_total": v["slots_total"], "slots_busy": v["slots_busy"], "latency_ms": v["latency_ms"],
                     "healthy": is_available(node), "provider": str(node.get("provider") or "")})
    return rows


def local_capacity_row(local: dict) -> dict:
    return {"node_id": LOCAL_ID, "trust": "local", "kind": local.get("kind", this_machine.node_kind), "models": local["models"],
            "slots_total": local["slots_total"], "slots_busy": local["slots_busy"], "latency_ms": None, "healthy": True}


def capacity() -> list[dict]:
    """ノードごとの空き枠（この機械も node_id="local" の 1 行）。スウォームの班（capacity）と同じ形。同期の関数（thread から呼ぶ）。"""
    return [local_capacity_row(local_view()), *capacity_remote()]


def set_models(node_id: str, models: list[str]) -> None:
    _remember_models(node_id, sorted(set(models)))


def sync_runpod_nodes(endpoints: list[dict]) -> dict:
    """RunPod の endpoint を推論ノードとして登録・更新する（provider=runpod・trust=external・on_demand）。
    RunPod に無くなった endpoint のノードは外す。鍵はノードに持たせない（RunPod の設定の 1 か所）。"""
    from app.models_mgmt import runpod

    added, removed = [], []
    with _lock:
        data = _load()
        existing = {n["id"]: n for n in data["nodes"] if n.get("provider") == runpod.PROVIDER and not n.get("pod_id")}   # Pod のノードは別（register_pod_node）
        seen: set[str] = set()
        for ep in endpoints:
            node_id = runpod.NODE_PREFIX + str(ep["id"])
            seen.add(node_id)
            url = f"https://api.runpod.ai/v2/{ep['id']}/openai/v1"
            node = existing.get(node_id)
            if node is None:
                if len(data["nodes"]) >= MAX_NODES:
                    continue
                node = {"id": node_id, "name": _clean_name(f"RunPod {ep.get('name') or ep['id']}", node_id), "base_url": url,
                        "key": "", "kind": "linux", "trust": "external", "trust_confirmed_at": "", "trust_confirmed_by": "",
                        "tunnel": "", "slots": max(1, int(ep.get("workers_max") or 1)), "on_demand": True, "models": [],
                        "enabled": True, "power": normalize_power(None), "tls_fingerprint": "", "provider": runpod.PROVIDER,
                        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
                data["nodes"].append(node)
                added.append(node_id)
            node["base_url"], node["trust"], node["on_demand"], node["provider"] = url, "external", True, runpod.PROVIDER
            if ep.get("models"):
                node["models"] = list(ep["models"])
            elif ep.get("workers_max"):
                node["slots"] = max(1, int(ep["workers_max"]))
        for node_id in existing:
            if node_id not in seen:
                data["nodes"] = [n for n in data["nodes"] if n["id"] != node_id]
                removed.append(node_id)
        _save(data)
    for node_id in removed:
        _states.pop(node_id, None)
    return {"added": added, "removed": removed, "count": len(seen)}


def register_pod_node(pod_id: str, *, model: str, name: str, port: int = 0, pending: bool = True) -> dict:
    """ControlDeck が作った vLLM の Pod を推論ノード（provider=runpod・trust=external）として登録する。
    宛先は https://{podId}-{port}.proxy.runpod.net/v1 だけ（runpod.pod_proxy_url が記録のある Pod の id かを確かめる）。
    鍵は Pod ごとの推論の鍵を runpod.json に暗号化して持つ（ノードには持たせない・ControlDeck の鍵は使わない）。
    pending=True の間は「起動中」（振り分けの対象外）。準備ができたら set_pod_ready で使えるようにする。"""
    from app.models_mgmt import runpod

    url = runpod.pod_proxy_url(pod_id, port or runpod.POD_SERVE_PORT)       # 不正なら ValueError
    node_id = runpod.POD_NODE_PREFIX + pod_id
    with _lock:
        data = _load()
        node = next((n for n in data["nodes"] if n["id"] == node_id), None)
        if node is None:
            if len(data["nodes"]) >= MAX_NODES:
                raise NodeError("推論ノードの登録数の上限です")
            node = {"id": node_id, "name": _clean_name(f"RunPod Pod {name or pod_id}", node_id), "base_url": url, "key": "", "kind": "linux",
                    "trust": "external", "trust_confirmed_at": "", "trust_confirmed_by": "", "tunnel": "", "slots": 4, "on_demand": False,
                    "models": [], "enabled": True, "power": normalize_power(None), "tls_fingerprint": "", "provider": runpod.PROVIDER,
                    "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
            data["nodes"].append(node)
        node.update(base_url=url, trust="external", provider=runpod.PROVIDER, pod_id=pod_id, pending=bool(pending), models=[model] if model else [])
        _save(data)
    _states.pop(node_id, None)
    return dict(node)


def set_pod_ready(pod_id: str, models: list[str] | None = None) -> bool:
    """準備ができた Pod のノードを使えるようにする（pending を外す）。ノードが無ければ False。"""
    from app.models_mgmt import runpod

    node_id = runpod.POD_NODE_PREFIX + pod_id
    with _lock:
        data = _load()
        node = next((n for n in data["nodes"] if n["id"] == node_id), None)
        if node is None:
            return False
        node["pending"] = False
        if models:
            node["models"] = sorted(set(models))
        _save(data)
    return True


def remove_pod_node(pod_id: str) -> bool:
    """Pod のノードを外す（Pod を消した・止まった・無くなったとき）。"""
    from app.models_mgmt import runpod

    node_id = runpod.POD_NODE_PREFIX + pod_id
    with _lock:
        data = _load()
        before = len(data["nodes"])
        data["nodes"] = [n for n in data["nodes"] if n["id"] != node_id]
        if len(data["nodes"]) == before:
            return False
        if data["settings"].get("chat_main_node") == node_id:
            data["settings"]["chat_main_node"] = ""
        _save(data)
    _states.pop(node_id, None)
    return True


def reset() -> None:
    """試験用: メモリの状態を空に戻す。"""
    _states.clear()
    from app.models_mgmt import node_wake

    node_wake.reset()
