"""別の機械（ノードの代理）を「探す → 選ぶ → 6 桁 → 指紋を見比べる → つなぐ」で登録する（2026-12-19 利用者「登録を簡単に。6 桁の数字を入れるだけ」）。

約束は controldeck-node-pair/1（代理の側は別のリポジトリ ControlDeckNode）。お手本は Noesis の「ControlDeck とつなぐ」。
- 探す: この機械の `tailscale status --json`（読むだけ）のオンラインの相手と、利用者が手で足した宛先の 8791 へ `GET /pair/info`（鍵なし）。
- つなぐ: `POST /pair`（番号）→ 握手で受け取った証明書の sha256 と応答の cert_sha256 を照らす（違えば中止）→ 新しい鍵は **メモリに 10 分だけ「保留」で持ち、画面へは出さない**
  → 利用者が指紋を見比べて「同じ」→ 登録（nodes.create。ピン留めつき）→ `POST /pair/confirm`。confirm が失敗したら登録を消す。「違う」は保留を捨てるだけ。
- 通信は egress の方針（宛先は nodes.validate_base_url。loopback 以外は egress.GuardedBackend ＝ egress.lan_allowed_hosts の LAN・Tailscale だけ）。
  この通信だけ TLS の検証をしない（自己署名のため）。代わりに握手の証明書の sha256 を取り、応答の値と照らし、登録後はピン留めで守る。
- 鍵・番号の値はログ・応答・監査に出さない。
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import secrets
import shutil
import ssl
import time
from typing import Any

import httpcore
import httpx

from app.models_mgmt import nodes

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


def _client(host: str, seen: list[str], timeout: float) -> httpx.AsyncClient:
    """検証なしの https クライアント（握手の証明書の sha256 を seen へ）。loopback 以外は egress の LAN の方針で固定の IP へ。"""
    from app.web_collector import egress

    policy = egress.configured_lan_policy()
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    transport = egress.guarded_transport(policy, ssl_context=context, wrap=lambda inner: _CaptureBackend(inner, seen),
                                         backend=httpcore.AnyIOBackend() if nodes._is_loopback(host.lower()) else None)  # noqa: SLF001
    return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False, trust_env=False)


# ---- 宛先 ----

def parse_host(value: str) -> tuple[str, int]:
    """手で足した宛先（IP・名前・host:port）を (host, port) にする。パス・認証などは受けない。"""
    text = str(value or "").strip()
    if not text or len(text) > 200 or any(c in text for c in "/?#@ \t"):
        raise PairError(422, "bad_host", "宛先は IP アドレスか名前（例: 100.64.0.5 や pc.local。ポートを変えるときは :8791 の形）だけで書いてください")
    host, port = text, PAIR_PORT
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


def check_destination(host: str, port: int) -> str:
    """宛先を検査して https の根の URL を返す（nodes.validate_base_url ＝ loopback か egress.lan_allowed_hosts の宛先だけ）。"""
    url = _url(host, port)
    try:
        return nodes.validate_base_url(url)
    except ValueError as exc:
        raise PairError(422, "destination_not_allowed",
                        "この宛先は許可されていません。設定の egress.lan_allowed_hosts に、この機械の LAN・Tailscale の範囲を書いてください") from exc


# ---- 探す ----

async def tailscale_peers() -> tuple[list[dict], str]:
    """`tailscale status --json` のオンラインの相手（[{ip, name, os}]）と状態（ok / missing / error）。読むだけ（引数の並び・shell=False・5 秒）。"""
    exe = shutil.which("tailscale")
    if not exe:
        return [], "missing"
    try:
        proc = await asyncio.create_subprocess_exec(exe, "status", "--json", stdin=asyncio.subprocess.DEVNULL,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except OSError:
        return [], "error"
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), TAILSCALE_TIMEOUT)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()
        return [], "error"
    if proc.returncode != 0:
        return [], "error"
    try:
        import json

        status = json.loads(out.decode("utf-8", "replace"))
        peers = status.get("Peer") or {}
    except (ValueError, AttributeError):
        return [], "error"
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
            found.append({"ip": str(ip), "name": str(peer.get("HostName") or peer.get("DNSName") or "")[:60], "os": str(peer.get("OS") or "")[:20]})
            break
    return found, "ok"


async def _info(host: str, port: int, label: str) -> dict | None:
    """1 台の `GET /pair/info`。答えなければ None。約束の形（schema）でなければ None。"""
    seen: list[str] = []
    try:
        async with _client(host, seen, INFO_TIMEOUT) as client:
            res = await client.get(f"{_url(host, port)}/pair/info", timeout=INFO_TIMEOUT)
        body = res.json()
    except (httpx.HTTPError, ValueError, OSError, RuntimeError):
        return None
    except Exception:  # noqa: BLE001 - egress の拒否など。探すだけなので「見つからない」にする
        return None
    if res.status_code != 200 or not isinstance(body, dict) or body.get("schema") != SCHEMA:
        return None
    existing = nodes.node_for_url(f"{_url(host, port)}/v1")
    return {"host": host if port == PAIR_PORT else f"{host}:{port}", "label": label, "name": str(body.get("name") or label or host)[:60],
            "kind": str(body.get("kind") or "linux")[:20], "profile": str(body.get("profile") or "")[:30],
            "version": str(body.get("version") or "")[:30], "pairing_open": bool(body.get("pairing_open")),
            "registered": existing is not None}


async def discover(extra_hosts: list[str] | None = None) -> dict:
    """探す。{found:[…], skipped:[{host, reason}], tailscale: ok|missing|error, tried: n}。宛先は検査を通ったものだけへ送る。"""
    peers, ts_state = await tailscale_peers()
    targets: list[tuple[str, int, str]] = [(p["ip"], PAIR_PORT, p["name"]) for p in peers]
    skipped: list[dict] = []
    for raw in (extra_hosts or [])[:MAX_HOSTS]:
        try:
            host, port = parse_host(raw)
        except PairError as exc:
            skipped.append({"host": str(raw)[:80], "reason": exc.message})
            continue
        targets.append((host, port, ""))
    checked: list[tuple[str, int, str]] = []
    seen_targets: set[tuple[str, int]] = set()
    for host, port, label in targets[:MAX_HOSTS]:
        if (host, port) in seen_targets:
            continue
        seen_targets.add((host, port))
        try:
            check_destination(host, port)
        except PairError as exc:
            skipped.append({"host": host, "reason": exc.message})
            continue
        checked.append((host, port, label))
    results = await asyncio.gather(*[_info(h, p, label) for h, p, label in checked])
    return {"found": [r for r in results if r], "skipped": skipped, "tailscale": ts_state, "tried": len(checked)}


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
        async with _client(host, seen, PAIR_TIMEOUT) as client:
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
                            "role": str(body.get("role") or "") if str(body.get("role") or "") in nodes.PAIR_ROLES else ""}
    return {"pending_id": pending_id, "fingerprint": short_fingerprint(cert), "name": _pending[pending_id]["name"],
            "kind": _pending[pending_id]["kind"], "profile": _pending[pending_id]["profile"],
            "version": _pending[pending_id]["version"], "role": _pending[pending_id]["role"], "expires_in": int(PENDING_TTL)}


def discard(pending_id: str) -> bool:
    """「違う」: 保留の鍵を捨てる（代理の保留は窓の期限で消える）。"""
    return _pending.pop(pending_id, None) is not None


async def confirm(pending_id: str, *, username: str = "") -> dict:
    """「同じ」: 登録 → `POST /pair/confirm`。confirm に失敗したら登録を消す。登録したノード（鍵なしの内部の形）を返す。"""
    _prune()
    item = _pending.pop(pending_id, None)         # 1 回きり（失敗しても保留は戻さない。やり直しは新しい番号で）
    if item is None:
        raise PairError(410, "expired", "保留の有効期限（10 分）が切れました。もう一度、新しい番号でつないでください")
    on_demand = item["profile"] == "steamos"
    name = item["name"]
    node = None
    for attempt in range(3):
        try:
            node = nodes.create(name=name, base_url=item["url"], api_key=item["api_key"], kind=item["kind"], trust="external",
                                on_demand=on_demand, tls_fingerprint=item["cert_sha256"], username=username,
                                pair_client_id=item["client_id"], pair_role=item["role"],
                                node_id=(f"{_slug(name)}-{secrets.token_hex(2)}" if attempt else ""))
            break
        except nodes.NodeError as exc:
            if "同じ id" in str(exc) and attempt < 2:
                continue
            raise PairError(409 if "同じ URL" in str(exc) else 422, "register_failed", str(exc)) from exc
    assert node is not None
    try:
        async with nodes.http_client(node, item["url"], timeout=PAIR_TIMEOUT) as client:
            res = await client.post(f"{item['url']}/pair/confirm", headers=nodes.auth_headers(node), timeout=PAIR_TIMEOUT)
        ok = 200 <= res.status_code < 300
        status = res.status_code
    except Exception as exc:  # noqa: BLE001 - 失敗の種類だけ残す
        ok, status = False, exc.__class__.__name__
    if not ok:
        nodes.delete(node["id"])
        raise PairError(502, "confirm_failed", f"相手の機械が確定を受けませんでした（{status}）。登録は取り消しました。新しい番号でやり直してください")
    return node


def _slug(name: str) -> str:
    import re

    return re.sub(r"[^a-z0-9_-]+", "-", str(name or "").lower()).strip("-")[:20] or "node"


def reset() -> None:
    _pending.clear()
