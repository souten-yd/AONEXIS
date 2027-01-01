"""別の機械（ノードの代理）を「探す → 選ぶ → 6 桁 → 指紋を見比べる → つなぐ」で登録する（2026-12-19 利用者「登録を簡単に。6 桁の数字を入れるだけ」）。

約束は controldeck-node-pair/1（代理の側は別のリポジトリ ControlDeckNode）。お手本は Noesis の「ControlDeck とつなぐ」。
- 探す: この機械の `tailscale status --json`（読むだけ）のオンラインの相手と、利用者が手で足した宛先の 8791 へ `GET /pair/info`（鍵なし）。
- つなぐ: `POST /pair`（番号）→ 握手で受け取った証明書の sha256 と応答の cert_sha256 を照らす（違えば中止）→ 新しい鍵は **メモリに 10 分だけ「保留」で持ち、画面へは出さない**
  → 利用者が指紋を見比べて「同じ」→ 登録（nodes.create。ピン留めつき）→ `POST /pair/confirm`。confirm が失敗したら登録を消す。「違う」は保留を捨てるだけ。
- 通信は egress の方針（loopback 以外は egress.GuardedBackend ＝ 選んだ Tailscale の住所か、設定 egress.lan_allowed_hosts の宛先だけ）。
  この通信だけ TLS の検証をしない（自己署名のため）。代わりに握手の証明書の sha256 を取り、応答の値と照らし、登録後はピン留めで守る。
- 鍵・番号の値はログ・応答・監査に出さない。
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import secrets
import ssl
import time
from typing import Any

import httpcore
import httpx

from app.models_mgmt import nodes
from app.platforms import host as platform

logger = logging.getLogger("control_deck.models.node_pair")

SCHEMA = "controldeck-node-pair/1"
PAIR_PORT = 8791
PENDING_TTL = 600.0            # 保留の鍵を持つ秒数（代理の窓と同じ 10 分）
MAX_PENDING = 8
INFO_TIMEOUT = 2.0
PAIR_TIMEOUT = 10.0
TAILSCALE_TIMEOUT = 5.0
MAX_HOSTS = 24

_pending: dict[str, dict] = {}   # pending_id → {host, url, api_key, cert_sha256, name, kind, profile, version, expires}


class PairError(Exception):
    """利用者へ返す失敗。status は API の応答の状態、code は画面が見分ける短い名前。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# ---- 指紋 ----

def short_fingerprint(sha256_hex: str) -> str:
    """証明書の sha256（64 桁）の先頭 8 バイトをコロン区切りの大文字で（代理の画面と同じ形）。"""
    text = "".join(c for c in str(sha256_hex).lower() if c in "0123456789abcdef")
    return ":".join(text[i:i + 2] for i in range(0, 16, 2)).upper()


# ---- 検証しない TLS・握手の証明書を取る ----

class _CaptureStream(httpcore.AsyncNetworkStream):
    """TLS の握手のあと、相手の証明書（DER）の sha256 を seen へ残す（検証は呼び出し側が応答の値と照らす）。"""

    def __init__(self, inner: Any, seen: list[str]) -> None:
        self._inner, self._seen = inner, seen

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
        if not der:
            await tls.aclose()
            raise httpcore.ConnectError("証明書を受け取れませんでした")
        self._seen.append(hashlib.sha256(der).hexdigest())
        return tls

    def get_extra_info(self, info):
        return self._inner.get_extra_info(info)


class _CaptureBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: Any, seen: list[str]) -> None:
        self._inner, self._seen = inner, seen

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        stream = await self._inner.connect_tcp(host, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
        return _CaptureStream(stream, self._seen)

    async def connect_unix_socket(self, *args, **kwargs):
        raise httpcore.ConnectError("UNIX ソケットへは接続しません")

    async def sleep(self, seconds):
        await self._inner.sleep(seconds)


def _client(host: str, port: int, seen: list[str], timeout: float) -> httpx.AsyncClient:
    """検証なしの https クライアント（握手の証明書の sha256 を seen へ）。loopback 以外は egress の検査つきで固定の IP へ。"""
    from app.web_collector import egress

    policy = nodes._policy({"linked": _linked(host)}, _url(host, port))  # noqa: SLF001 - 出てよい所の決まりは nodes の 1 か所
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    transport = egress.guarded_transport(policy, ssl_context=context, wrap=lambda inner: _CaptureBackend(inner, seen),
                                         backend=httpcore.AnyIOBackend() if nodes._is_loopback(host.lower()) else None)  # noqa: SLF001
    return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False)


# ---- 宛先 ----

def parse_host(value: str, port: int = PAIR_PORT) -> tuple[str, int]:
    """手で足した宛先（IP・名前・host:port）を (host, port) にする。パス・認証などは受けない。"""
    text = str(value or "").strip()
    if not text or len(text) > 200 or any(c in text for c in "/?#@ \t"):
        raise PairError(422, "bad_host", "宛先は IP アドレスか名前（例: 100.64.0.5 や pc.local。ポートを変えるときは :8791 の形）だけで書いてください")
    host = text
    if text.startswith("["):
        end = text.find("]")
        host, rest = text[1:end], text[end + 1:]
        if rest.startswith(":") and rest[1:].isdigit():
            port = int(rest[1:])
    elif text.count(":") == 1:
        host, tail = text.split(":")
        if not tail.isdigit():
            raise PairError(422, "bad_host", "ポートの形が正しくありません")
        port = int(tail)
    if not 1 <= port <= 65535 or not host:
        raise PairError(422, "bad_host", "ポートの形が正しくありません")
    return host.lower().rstrip("."), port


def _url(host: str, port: int) -> str:
    return f"https://{f'[{host}]' if ':' in host else host}:{port}"


def _linked(host: str) -> list[str]:
    """管理者が選んだ Tailscale の住所は、設定に書いてなくても、その 1 つだけを許す（登録が持つ。nodes.link_addresses と同じ考え）。"""
    return [host] if nodes.in_tailnet(host) else []


def check_destination(host: str, port: int, *, chosen: bool = True) -> str:
    """宛先を検査して https の根の URL を返す。chosen は、管理者が選んだ宛先か（代理が知らせてきた住所は、設定で許した物だけ）。"""
    try:
        return nodes.validate_base_url(_url(host, port), _linked(host) if chosen else ())
    except ValueError as exc:
        raise PairError(422, "destination_not_allowed", "この宛先へはつなげません。相手の Tailscale の住所（100. で始まる）を入れてください"
                                                        "（家の LAN の住所を使うときは、設定 egress.lan_allowed_hosts に書きます）") from exc


# ---- 探す ----

async def tailscale(*args: str) -> tuple[dict, str]:
    """`tailscale … --json` の答えと、状態（ok / missing / error）。読むだけ（引数の並び・shell=False・5 秒）。ping は --json を受けないので、答えは常に空。"""
    exe = platform.tool("tailscale")
    if not exe:
        return {}, "missing"
    try:
        proc = await asyncio.create_subprocess_exec(exe, *args, *(() if args[0] == "ping" else ("--json",)), stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                                                    env={**os.environ, "TAILSCALE_BE_CLI": "1"})      # Mac のアプリの中の命令が、画面を開かずに答える
    except OSError:
        return {}, "error"
    try:
        async with asyncio.timeout(TAILSCALE_TIMEOUT):
            out, _ = await proc.communicate()
    except TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        return {}, "error"
    try:
        said = json.loads(out.decode("utf-8", "replace") or "{}") if proc.returncode == 0 else None
    except ValueError:
        said = None
    return (said, "ok") if isinstance(said, dict) else ({}, "error")


async def tailscale_peers() -> tuple[list[dict], str]:
    """Tailscale のオンラインの相手（[{ip, name, os, dns, direct}]）と状態（ok / missing / error）。direct は、いま直に話している住所（家の中なら LAN の住所。休んでいる相手は空）。"""
    status, state = await tailscale("status")
    peers = status.get("Peer") or {}
    found: list[dict] = []
    for peer in peers.values() if isinstance(peers, dict) else []:
        if not isinstance(peer, dict) or not peer.get("Online"):
            continue
        for ip in peer.get("TailscaleIPs") or []:
            try:
                if ipaddress.ip_address(str(ip)).version != 4:
                    continue
            except ValueError:
                continue
            found.append({"ip": str(ip), "name": str(peer.get("HostName") or peer.get("DNSName") or "")[:60], "os": str(peer.get("OS") or "")[:20],
                          "dns": str(peer.get("DNSName") or "").rstrip(".").lower()[:200],
                          "direct": str(peer.get("CurAddr") or "").rsplit(":", 1)[0].strip("[]")})
            break
    return found, state


async def tailnet_twin(address: str) -> str:
    """LAN の住所 address の機械の、Tailscale の住所（分からない・2 つ以上あって決められないなら空）。どの機械かは、Tailscale が直に話している住所で決める。
    休んでいる相手の住所は出ないので、いれば 1 回ずつ呼びかけてから決める（中の仮想の機械も、外からは同じ住所に見える。片方が休んでいる間に、もう片方へ決めない）。"""
    peers, _ = await tailscale_peers()
    if quiet := [peer["ip"] for peer in peers if not peer["direct"]]:
        if len(quiet) > 32:
            return ""
        await asyncio.gather(*(tailscale("ping", "--c=3", "--timeout=1s", ip) for ip in quiet))
        peers, _ = await tailscale_peers()
    twins = [peer["ip"] for peer in peers if peer["direct"] == address]
    return twins[0] if len(twins) == 1 else ""


async def _info(host: str, port: int, label: str) -> dict | None:
    """1 台の `GET /pair/info`。答えなければ None。約束の形（schema）でなければ None。"""
    seen: list[str] = []
    try:
        async with _client(host, port, seen, INFO_TIMEOUT) as client:
            res = await client.get(f"{_url(host, port)}/pair/info", timeout=INFO_TIMEOUT)
        body = res.json()
    except (httpx.HTTPError, ValueError, OSError, RuntimeError):
        return None
    except Exception:  # noqa: BLE001 - egress の拒否など。探すだけなので「見つからない」にする
        return None
    if res.status_code != 200 or not isinstance(body, dict) or body.get("schema") != SCHEMA:
        return None
    existing = nodes.node_for_url(f"{_url(host, port)}/v1")
    return {"via": "agent", "host": host if port == PAIR_PORT else f"{host}:{port}", "label": label, "name": str(body.get("name") or label or host)[:60],
            "kind": str(body.get("kind") or "linux")[:20], "profile": str(body.get("profile") or "")[:30],
            "version": str(body.get("version") or "")[:30], "pairing_open": bool(body.get("pairing_open")),
            "registered": existing is not None}


async def discover(extra_hosts: list[str] | None = None) -> dict:
    """探す。{found:[…], skipped:[{host, reason}], tailscale: ok|missing|error, tried: n}。宛先は検査を通ったものだけへ送る。
    相手が AONEXIS だけの機械は link/join.py が探す（found の via が aonexis）。Tailscale の相手は、住所の 8765 と、`tailscale serve` の https の名前の両方を見る。"""
    from app.link import join

    peers, ts_state = await tailscale_peers()
    targets: list[tuple[str, int, str, str]] = [(p["ip"], PAIR_PORT, p["name"], p["ip"]) for p in peers]
    skipped: list[dict] = []
    extra = list(dict.fromkeys(str(raw).strip() for raw in extra_hosts or []))[:MAX_HOSTS]
    ours = [(p["ip"], p["name"], "") for p in peers[:MAX_HOSTS]] + [(f"https://{p['dns']}", p["name"], p["ip"]) for p in peers[:MAX_HOSTS] if p.get("dns")]
    ours += [(raw, "", "") for raw in extra if raw not in {text for text, _, _ in ours}]
    for raw in extra:
        if raw.lower().startswith("https://"):          # この書き方は AONEXIS だけ
            continue
        try:
            host, port = parse_host(raw)
        except PairError as exc:
            skipped.append({"host": raw[:80], "reason": exc.message})
            continue
        targets.append((host, port, "", raw))
    checked: list[tuple[str, int, str]] = []
    seen_targets: set[tuple[str, int]] = set()
    for host, port, label, raw in targets[:MAX_HOSTS]:
        if (host, port) in seen_targets:
            continue
        seen_targets.add((host, port))
        try:
            check_destination(host, port)
        except PairError as exc:
            skipped.append({"host": raw[:80], "reason": exc.message})
            continue
        checked.append((host, port, label))
    results, looked = await asyncio.gather(asyncio.gather(*[_info(h, p, label) for h, p, label in checked]),
                                           asyncio.gather(*[join.look(*one) for one in ours]))
    agents = [row for row in results if row]
    why_not = {text[:80]: why for (text, _, _), (_, why) in zip(ours, looked) if why}              # 同じ宛先の理由は 1 つだけ。AONEXIS の側の方が、何を入れればよいかが分かる
    skipped = [row for row in skipped if row["host"] not in why_not] + [{"host": text, "reason": why} for text, why in why_not.items()]
    answered = {row["host"] for row in agents}
    return {"found": [*agents, *join.once(row for row, _ in looked if row)], "skipped": [row for row in skipped if row["host"] not in answered],
            "tailscale": ts_state, "tried": len(checked) + sum(text.lower().startswith("https://") for text, _, _ in ours)}


# ---- つなぐ ----

def _prune(now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    for key in [k for k, v in _pending.items() if v["expires"] <= now]:
        _pending.pop(key, None)


def pending_count() -> int:
    _prune()
    return len(_pending)


def _agent_error(status: int, body: Any) -> PairError:
    code = ""
    if isinstance(body, dict):
        err = body.get("error")
        code = str(err.get("type") or err.get("code") or "") if isinstance(err, dict) else str(err or "")
    if status == 403:
        return PairError(422, "bad_code", "番号が違います。ゲーム用 PC などの画面に出ている 6 桁を確かめてください（間違いが続くと窓が閉じます）")
    if status == 404:
        return PairError(409, "window_closed", "つなぐ窓が開いていません。相手の機械の画面（か `nodeagent.py pair`）で「つなぐ」を押して、新しい 6 桁を出してください")
    if status == 429:
        return PairError(429, "rate_limited", "番号の間違いが続いたので、この機械からの受け付けが止められています。10 分ほど待ってからもう一度どうぞ")
    return PairError(502, "agent_error", f"相手の機械が想定外の答えを返しました（{status}{'・' + code[:40] if code else ''}）")


async def start(host_text: str, code: str, *, client_name: str = "ControlDeck") -> dict:
    """`POST /pair`。握手の証明書と応答の cert_sha256 を照らし、新しい鍵を保留（メモリ 10 分）に置く。返すのは画面用の値だけ（鍵は返さない）。"""
    if not (len(code) == 6 and code.isascii() and code.isdigit()):
        raise PairError(422, "bad_code_format", "番号は数字 6 桁です")
    host, port = parse_host(host_text)
    url = check_destination(host, port)
    if nodes.node_for_url(f"{url}/v1"):
        raise PairError(409, "already_registered", "この機械はすでに登録されています。つなぎ直すときは、いったん削除してください")
    seen: list[str] = []
    try:
        async with _client(host, port, seen, PAIR_TIMEOUT) as client:
            res = await client.post(f"{url}/pair", json={"code": code, "client_name": client_name[:60]}, timeout=PAIR_TIMEOUT)
    except httpx.TimeoutException as exc:
        raise PairError(504, "timeout", "相手の機械が時間内に答えませんでした。電源・ネットワーク・ポート 8791 を確かめてください") from exc
    except Exception as exc:  # noqa: BLE001 - 接続の失敗・egress の拒否。値は出さず種類だけ
        raise PairError(502, "unreachable", f"相手の機械へ接続できませんでした（{exc.__class__.__name__}）") from exc
    try:
        body = res.json()
    except ValueError:
        body = None
    if res.status_code != 200:
        raise _agent_error(res.status_code, body)
    if not isinstance(body, dict):
        raise PairError(502, "agent_error", "相手の機械の答えの形が正しくありません")
    api_key = str(body.pop("api_key", "") or "")
    cert = str(body.get("cert_sha256") or "").lower()
    if not api_key or len(cert) != 64:
        raise PairError(502, "agent_error", "相手の機械の答えの形が正しくありません")
    if not seen or seen[-1] != cert:
        logger.warning("audit action=inference_node.pair_cert_mismatch host=%s result=denied", host)
        raise PairError(502, "cert_mismatch", "握手の証明書が、相手の答えの指紋と違います。途中で別の機械が割り込んでいる恐れがあるので、中止しました")
    kind = str(body.get("kind") or "linux")
    now = time.monotonic()
    _prune(now)
    for key in [k for k, v in _pending.items() if v["host"] == (host, port)]:
        _pending.pop(key, None)                                        # 同じ機械の前の保留は捨てる（鍵は新しいほうだけ）
    while len(_pending) >= MAX_PENDING:
        _pending.pop(min(_pending, key=lambda k: _pending[k]["expires"]), None)
    pending_id = secrets.token_urlsafe(16)
    _pending[pending_id] = {"host": (host, port), "url": url, "api_key": api_key, "cert_sha256": cert, "expires": now + PENDING_TTL,
                            "name": str(body.get("name") or host)[:60], "kind": kind if kind in nodes.KINDS else "linux",
                            "profile": str(body.get("profile") or "")[:30], "version": str(body.get("version") or "")[:30],
                            "client_id": str(body.get("client_id") or "")[:64],
                            "role": str(body.get("role") or "") if str(body.get("role") or "") in nodes.PAIR_ROLES else "",
                            "network": sanitize_network(body.get("network"))}
    return {"pending_id": pending_id, "fingerprint": short_fingerprint(cert), "name": _pending[pending_id]["name"],
            "kind": _pending[pending_id]["kind"], "profile": _pending[pending_id]["profile"],
            "version": _pending[pending_id]["version"], "role": _pending[pending_id]["role"], "expires_in": int(PENDING_TTL),
            "network_reported": _pending[pending_id]["network"] is not None}


def discard(pending_id: str) -> bool:
    """「違う」: 保留の鍵を捨てる（代理の保留は窓の期限で消える）。"""
    return _pending.pop(pending_id, None) is not None


async def confirm(pending_id: str, *, username: str = "") -> dict:
    """「同じ」: 登録 → `POST /pair/confirm`。confirm に失敗したら登録を消す。登録したノード（鍵なしの内部の形）を返す。"""
    _prune()
    item = _pending.pop(pending_id, None)         # 1 回きり（失敗しても保留は戻さない。やり直しは新しい番号で）
    if item is None:
        raise PairError(410, "expired", "保留の有効期限（10 分）が切れました。もう一度、新しい番号でつないでください")
    plan = plan_registration(item)
    name = plan["name"]
    node = None
    for attempt in range(3):
        try:
            node = nodes.create(name=name, base_url=plan["base_url"], api_key=item["api_key"], kind=plan["kind"], trust="external",
                                on_demand=plan["on_demand"], tls_fingerprint=item["cert_sha256"], username=username,
                                pair_client_id=item["client_id"], pair_role=item["role"], power=plan["power"],
                                agent_power=plan["agent_power"], pair_auto=plan["summary"], linked=plan["linked"],
                                node_id=(f"{_slug(name)}-{secrets.token_hex(2)}" if attempt else ""))
            break
        except nodes.NodeError as exc:
            if "同じ id" in str(exc) and attempt < 2:
                continue
            raise PairError(409 if "同じ URL" in str(exc) else 422, "register_failed", str(exc)) from exc
    assert node is not None
    try:
        async with nodes.http_client(node, plan["base_url"], timeout=PAIR_TIMEOUT) as client:
            res = await client.post(f"{plan['base_url']}/pair/confirm", headers=nodes.auth_headers(node), timeout=PAIR_TIMEOUT)
        ok = 200 <= res.status_code < 300
        status = res.status_code
    except Exception as exc:  # noqa: BLE001 - 失敗の種類だけ残す
        ok, status = False, exc.__class__.__name__
    if not ok:
        nodes.delete(node["id"])
        raise PairError(502, "confirm_failed", f"相手の機械が確定を受けませんでした（{status}）。登録は取り消しました。新しい番号でやり直してください")
    learn(node["id"], item.get("network"))
    return nodes.get(node["id"]) or node


# ---- 自動で入れる内容（代理の network から決める） ----

_UNKNOWN = "unknown"
_SKIP_IFACE_PREFIX = ("lo", "tailscale", "docker", "veth", "br-", "virbr", "zt", "wg", "utun")
WAKE_FIELDS = ("power.wake", "power.mac_address", "power.broadcast", "power.wake_port")
_NOT_MACS = ("00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff", "02:00:00:00:00:00")           # 本物の機器の値ではない（最後は macOS が隠したとき）
WAKE_REASONS = {
    "wifi_only": "Wi-Fi だけのため、電源を切った状態からは起こせない見込みです。有線をつなぐと自動で使えます",
    "wakeup_disabled": "この機械の Wake-on-LAN が無効のため起こせません（相手の機械で有効にすると、つなぎ直さずに設定から使えます）",
    "unknown": "相手の機械が Wake-on-LAN の可否を判定できませんでした",
    "no_interface": "有線のネットワーク機器が見つからないため、起こせません",
    # 代理（ControlDeckNode 0.5.0 の network.wake_issue）の符号
    "no_nic": "ネットワーク機器が見つからないため、起こせません",
    "no_carrier": "有線の口はありますが、ケーブルがつながっていません。有線をつなぐと自動で使えます",
    "wol_unsupported": "この機械のネットワーク機器は Wake-on-LAN に対応していません",
    "network_not_reported": "この代理は電源の情報を送りません（代理を更新すると自動で入ります）",
    "invalid": "送られてきた電源の情報が正しくないため、電源は空で登録しました（詳細から手で入れられます）",
}


def _tri(value: Any) -> Any:
    """true / false / "unknown" だけにする。代理は logind の値（yes・no・challenge・na）を送る。challenge は認証が要る＝遠隔からは使えない扱い。"""
    if isinstance(value, bool):
        return value
    text = str(value or "").strip().lower()
    if text == "yes":
        return True
    if text in ("no", "na", "challenge"):
        return False
    return _UNKNOWN


def sanitize_network(raw: Any) -> dict | None:
    """代理が送る network（約束の形）を、使う項目だけ・型を揃えて持つ。送られなければ None（古い代理）。値は長さを抑える。"""
    if not isinstance(raw, dict):
        return None
    ifaces: list[dict] = []
    for item in (raw.get("interfaces") or [])[:16] if isinstance(raw.get("interfaces"), list) else []:
        if not isinstance(item, dict):
            continue
        ifaces.append({"name": str(item.get("name") or "")[:32], "mac": str(item.get("mac") or "")[:20], "ipv4": str(item.get("ipv4") or "")[:40],
                       "broadcast": str(item.get("broadcast") or "")[:20], "carrier": bool(item.get("carrier")), "wired": bool(item.get("wired")),
                       "speed": item.get("speed") if isinstance(item.get("speed"), (int, float)) else None})
    pref = raw.get("preferred_wake")
    pref_out = None
    if isinstance(pref, dict) and pref.get("mac"):
        pref_out = {"interface": str(pref.get("interface") or "")[:32], "mac": str(pref.get("mac") or "")[:20], "broadcast": str(pref.get("broadcast") or "")[:20]}
    # 約束の名前は wake_issue（ControlDeckNode 0.5.0）。ほかの名前は古い形の読み替え
    reason = str(raw.get("wake_issue") or raw.get("preferred_wake_reason") or raw.get("wake_reason")
                 or (pref.get("reason") if isinstance(pref, dict) else "") or "")[:40]
    power = raw.get("power") if isinstance(raw.get("power"), dict) else {}
    ts = str(raw.get("tailscale_ipv4") or "")[:40]
    return {"interfaces": ifaces, "tailscale_ipv4": ts, "preferred_wake": pref_out, "wake_reason": reason,
            "power": {"can_suspend": _tri(power.get("can_suspend")), "can_poweroff": _tri(power.get("can_poweroff")),
                      "can_reboot": _tri(power.get("can_reboot")), "mem_sleep": str(power.get("sleep_type") or power.get("mem_sleep") or "")[:30]}}


def _ipv4_of(value: str) -> str:
    try:
        return str(ipaddress.ip_interface(str(value).strip()).ip) if ipaddress.ip_interface(str(value).strip()).version == 4 else ""
    except ValueError:
        return ""


def _lan_ipv4(network: dict) -> str:
    """相手の LAN の ipv4: 起こす NIC → 有線で繋がっている → 繋がっている、の順（仮想・Tailscale の NIC は除く）。"""
    ifaces = [i for i in network["interfaces"] if not i["name"].startswith(_SKIP_IFACE_PREFIX) and _ipv4_of(i["ipv4"])]
    pref = network.get("preferred_wake") or {}
    order = ([i for i in ifaces if pref and i["name"] == pref.get("interface")] + [i for i in ifaces if i["wired"] and i["carrier"]]
             + [i for i in ifaces if i["carrier"]] + ifaces)
    return _ipv4_of(order[0]["ipv4"]) if order else ""


def _unique_name(name: str) -> str:
    taken = {n["name"].lower() for n in nodes.list_nodes()}
    if name.lower() not in taken:
        return name
    for i in range(2, 100):
        if f"{name}-{i}".lower() not in taken:
            return f"{name}-{i}"
    return f"{name}-{secrets.token_hex(2)}"


def plan_power(network: dict | None) -> tuple[dict, dict, list[str]]:
    """起こし方を決める。(登録に入れる power, 画面に出すまとめ（pair_auto）の電源の部分, 自動で入れた項目の名前)。
    preferred_wake があれば wol（mac・送り先・既定ポート）。無い・検査に落ちるときは none と理由。"""
    power: dict = {"wake": "none"}
    reason, interface, filled = "", "", []
    if network is None:
        reason = "network_not_reported"
    elif network["preferred_wake"]:
        pw = network["preferred_wake"]
        try:
            power = nodes.normalize_power({"wake": "wol", "mac_address": pw["mac"], "broadcast": pw["broadcast"], "wake_port": 9})
            interface, filled = pw["interface"], list(WAKE_FIELDS)
        except nodes.NodeError:
            reason = "invalid"
    else:
        reason = network["wake_reason"] if network["wake_reason"] in WAKE_REASONS else ("no_interface" if not network["interfaces"] else _UNKNOWN)
    return power, {"wake": power["wake"], "wake_interface": interface, "wake_reason": reason, "wake_reason_text": WAKE_REASONS.get(reason, ""),
                   "network_reported": network is not None}, filled


def _wake_address(network: dict) -> dict | None:
    """起こすときに使う口の MAC・送り先と、起こせない理由（空なら起こせる）。起こせる口が無ければ、見せるために、つながっている口 → ほか の順で選ぶ。"""
    from app.models_mgmt import node_wake

    if pref := network["preferred_wake"]:
        rows = [{"name": pref["interface"], "mac": pref["mac"], "broadcast": pref["broadcast"], "wired": True, "carrier": True}]
    else:
        rows = [i for i in network["interfaces"] if not i["name"].startswith(_SKIP_IFACE_PREFIX)]
    rows = [{**i, "mac": i["mac"].lower().replace("-", ":")} for i in rows if nodes._MAC_RE.match(i["mac"])]  # noqa: SLF001
    rows = [i for i in rows if i["mac"] not in _NOT_MACS]
    if not rows:
        return None
    row = min(rows, key=lambda i: (not i["carrier"], not i["wired"]))
    if row["broadcast"]:
        try:
            node_wake.allowed_endpoint(row["broadcast"])
        except node_wake.WakeError:
            return None                                       # 家の外へ送らせようとする知らせは、丸ごと使わない
    reason = "" if pref else network["wake_reason"] if network["wake_reason"] in WAKE_REASONS else _UNKNOWN
    return {"interface": row["name"], "mac": row["mac"], "broadcast": row["broadcast"], "reason": reason, "sure": bool(pref)}


def learn(node_id: str, raw: Any, base_url: str = "") -> None:
    """機械が知らせてきた network を覚え（wake_seen）、起こし方の MAC・送り先を自動で入れる（入れた値は wake_auto）。
    入れるのは、「この口で起こせる」と知らせてきた値だけ、人が決めていない欄（nodes.by_hand）にだけ。家のハブで起こす機械の任意の MAC は、試す順が変わるので入れない。
    つないだとき起こせなかった機械は、起こせるようになった時に Wake-on-LAN を選ぶ（自動で起こす auto_wake は切のまま）。
    base_url は、聞いた宛先。答えを待つ間に宛先が替わっていたら、前の機械の答えなので使わない。"""
    from app.models_mgmt import node_wake

    network = sanitize_network(raw)
    seen = network and _wake_address(network)
    if not seen:
        return
    near = seen["broadcast"] in {str(net.broadcast_address) for net in node_wake._own_networks()}  # noqa: SLF001 - ほかの LAN・1 台の住所へは送らない
    told = {row["mac"].lower().replace("-", ":") for row in network["interfaces"]} | {seen["mac"]}

    def change(node: dict) -> None:
        if base_url and node.get("base_url") != base_url:
            return
        before, paired = node.get("wake_seen") or {}, node.get("pair_auto")
        moved = node.pop("wake_moved", False)
        if before.get("sure") and not seen["sure"]:               # ケーブルが抜けた・起きた直後など。起こす口の値は残し、理由だけ替える
            node["wake_seen"] = {**before, "reason": seen["reason"]}
            return
        node["wake_seen"] = {**seen, "broadcast": seen["broadcast"] or (before.get("broadcast", "") if before.get("mac") == seen["mac"] else "")}
        try:
            power = nodes.normalize_power(None, node.get("power"))
        except nodes.NodeError:
            return
        if not (paired or nodes.is_hand(node)):
            return
        if not seen["sure"]:
            if moved and power["wake"] == "wol" and "mac_address" not in nodes.by_hand(node) and power["mac_address"] not in told:
                node["wake_kept"] = {key: power[key] for key in ("mac_address", "auto_wake", "can_suspend", "idle_action")}
                node["power"] = {**power, "wake": "none", "mac_address": "", "broadcast": "", "auto_wake": False, "can_suspend": False, "idle_action": "none"}
                node["wake_auto"] = {"wake": "none"}              # 宛先の先が、起こせない別の機械になった。前の機械へ合図を送らない
            return
        if node.get("wake_auto") is None:                         # 前の版の登録。つないだとき自動で入れた欄で、知らせと同じ値なら、自動で入れた値
            filled = (paired or {}).get("fields") or []
            node["wake_auto"] = {**({} if "wake" in nodes.by_hand(node) else {"wake": power["wake"]}),
                                 **{key: power[key] for key, name in (("mac_address", "mac"), ("broadcast", "broadcast"))
                                    if f"power.{key}" in filled and power[key] == seen[name]}}
        auto = dict(node["wake_auto"])
        if power["wake"] == "none" and "wake" not in nodes.by_hand(node):
            power["wake"] = auto["wake"] = "wol"
            kept = node.pop("wake_kept", None) or {}
            if kept.pop("mac_address", "") == seen["mac"]:        # 有線を外していただけの、同じ機械だった
                power.update(kept)
            if paired:
                node["pair_auto"] = {**paired, "wake": "wol", "wake_interface": seen["interface"], "wake_reason": "", "wake_reason_text": "",
                                     "fields": list(dict.fromkeys([*(paired.get("fields") or []), *WAKE_FIELDS]))}
        hand = nodes.by_hand(node)
        if power["wake"] != "wol" or "mac_address" in hand:
            return
        power["mac_address"] = auto["mac_address"] = seen["mac"]
        if near and "broadcast" not in hand:
            power["broadcast"] = auto["broadcast"] = seen["broadcast"]
        if power != node.get("power"):
            logger.info("起こし方の MAC と送り先を、機械が知らせてきた値にしました（%s・%s）", node_id, seen["interface"])
        node["power"], node["wake_auto"] = power, auto

    nodes.amend(node_id, change)


def plan_registration(item: dict) -> dict:
    """保留の内容（握手の応答）から、登録に入れる値を決める。入力は利用者に求めない。
    宛先: tailscale_ipv4（DHCP で変わらない）→ 相手の LAN の ipv4 → つないだ宛先。前の 2 つは相手が知らせてきた物なので、設定で許した宛先だけを使う。
    電源: plan_power。能力（can_suspend など）は agent_power へ（自動で眠らせる power.can_suspend は既定の切のまま）。"""
    network = item.get("network")
    host, port = item["host"]
    base_url, auto = item["url"], ["name", "base_url", "kind", "on_demand", "tls_fingerprint"]
    if network:
        for cand in (_ipv4_of(network["tailscale_ipv4"]), _lan_ipv4(network)):
            if cand and cand != host:
                try:
                    base_url = check_destination(cand, port, chosen=False)
                    break
                except PairError:
                    continue
            elif cand == host:
                break
    power, wake, filled = plan_power(network)
    auto += filled
    agent_power = None
    if network:
        agent_power = dict(network["power"])
        auto.append("agent_power")
    kind = item["kind"] if item["kind"] in nodes.KINDS else ("mac" if item["profile"] in ("mac", "macos") else "linux")
    summary = {"fields": auto, **wake}
    return {"name": _unique_name(item["name"]), "base_url": base_url, "kind": kind, "on_demand": item["profile"] == "steamos",
            "linked": _linked(host) if base_url == item["url"] else [], "power": power, "agent_power": agent_power, "summary": summary}


async def info_one(host_text: str) -> dict | None:
    """1 台だけの `GET /pair/info`（代理の窓が開いたかを数秒おきに見直す用。AONEXIS は link/join.look）。宛先の検査は探すときと同じ。"""
    host, port = parse_host(host_text)
    check_destination(host, port)
    return await _info(host, port, "")


def _slug(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9_-]+", "-", str(name or "").lower()).strip("-")[:20] or "node"


def reset() -> None:
    _pending.clear()
