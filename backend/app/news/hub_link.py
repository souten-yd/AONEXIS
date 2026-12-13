"""Noesis とつなぐ（ペアリング・鍵の封じた受け渡し・状態の保存・ハブへの呼び出し）。

2026-11-25 利用者「ControlDeck に Noesisとつなぐ機能」（docs/PLAN-integrated-knowledge.md 1.5 章・案 C。相手の仕様は Noesis の docs/DESIGN.md 3 章）。

- **つなぐ**: 利用者がハブの画面に出した 6 桁の番号と、ハブの URL を入れる → ControlDeck が X25519 の鍵対を作り、公開鍵を `POST /link/pair` で送る →
  ハブが scope=link のトークンとハブの公開鍵を返す。**両方の指紋**（公開鍵の SHA-256 の先頭 80 ビットを 4 文字ごと）を画面に出し、利用者がハブの画面の指紋と見比べて
  「同じ」と確かめるまで（verified）、同期・仕事・鍵の受け渡しはしない（途中のなりすましを防ぐのは、この目での確認だけ）。ハブの指紋は返された公開鍵から**自分で計算**する（ハブの申告は信じない）。
- **保存**: data_dir/news/hub.json（0600）。トークンと秘密鍵は既存の Fernet（security/crypto）で暗号化し、画面・API の応答・ログ・監査に出さない。
- **鍵を渡す**: 利用者が押したときだけ、OpenRouter の鍵をハブの公開鍵で封じる（ECIES: 使い捨ての X25519 → ECDH → HKDF-SHA256〔salt = 使い捨て公開鍵 ‖ ハブの公開鍵、info = qnapnewshub-link-v1〕
  → AES-256-GCM〔nonce 12 バイト、追加データ = qnapnewshub-link-v1|<名前>〕）。ハブの `link.seal` と同じ方式（試験でハブの本物のコードと往復する）。
- **複数のつなぎ先**（2026-12-01 利用者「複数の Noesis サーバー接続できるように」）: hub.json は「つなぎ先の一覧」を持てる（1 件のあいだは従来の平らな形のまま保存するので、前の版へ戻しても読める）。
  `load()`・`update()`・`call()` の既定は**書く先（正本）**＝同じ組（cluster_id）の中で役割が primary の世代（epoch）が最も高いもの。読む先の選び方（写し・遅れ・ヘッジ）は news/hub_route.py。
- 呼び出しは同期の httpx（LAN の URL へ。Web 収集の出口は私設 IP を断るのでここでは使わない）。**リダイレクトは辿らない**（トークンを別の宛先へ送らない）。async からは asyncio.to_thread で呼ぶ。
"""
from __future__ import annotations

import atexit
import base64
import hashlib
import ipaddress
import json
import logging
import os
import socket
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import data_dir
from app.http_tls import shared_ssl_context
from app.security.crypto import decrypt_text, encrypt_text
from app.web_collector import egress

logger = logging.getLogger("control_deck.news.hub")

INFO = b"qnapnewshub-link-v1"      # 通信の約束。Noesis の link.seal と一致させるため改名しない（2026-12-01）
API = "/api/v1"
DEFAULT_PORT = 8790      # ハブの既定のポート（URL に無いとき補う）
CONNECT_TIMEOUT, READ_TIMEOUT = 5.0, 30.0
NAME_DEFAULT = "ControlDeck"
SECRET_NAME = "openrouter"
_lock = threading.RLock()


class HubError(Exception):
    """利用者に見せてよい理由つきの失敗。メッセージにトークン・鍵・番号を入れない。status はハブの HTTP の状態（つながらないときは 0）。"""

    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: object) -> float | None:
    try:
        return datetime.strptime(str(value), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


# ---- 暗号（ハブの link.py と同じ方式） ----

def fingerprint(public: bytes) -> str:
    """公開鍵の指紋（短い表示）: SHA-256 の先頭 80 ビットを 4 文字ごと。例 1a2b-3c4d-5e6f-7a8b-9c0d。ハブの画面と同じ式。"""
    digest = hashlib.sha256(public).hexdigest()[:20]
    return "-".join(digest[i:i + 4] for i in range(0, 20, 4))


def _raw_public(key: X25519PrivateKey) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def seal(hub_public: bytes, name: str, plaintext: str) -> dict:
    """鍵をハブの公開鍵で封じる。送る形は {"v":1, "epk", "n", "c"}（base64）。"""
    eph = X25519PrivateKey.generate()
    epk = _raw_public(eph)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=epk + hub_public, info=INFO).derive(eph.exchange(X25519PublicKey.from_public_bytes(hub_public)))
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), INFO + b"|" + name.encode("utf-8"))
    return {"v": 1, "epk": base64.b64encode(epk).decode(), "n": base64.b64encode(nonce).decode(), "c": base64.b64encode(sealed).decode()}


# ---- 状態の保存 ----

def _path():
    return data_dir() / "news" / "hub.json"


def _empty() -> dict:
    return {"id": "", "role": "", "epoch": 0, "cluster_id": "", "platform": "", "version": "", "remote_latest": 0, "remote_applied": None, "reachable_now": None, "probed_at": "", "probe_error": "",
            "url": "", "name": "", "token_enc": "", "private_enc": "", "public_key": "", "hub_public_key": "", "hub_fingerprint": "", "my_fingerprint": "",
            "paired_at": "", "verified": False, "verified_at": "", "cursor": 0, "latest": 0, "scope": "",
            "sync": {"last_at": "", "last_ok_at": "", "last_error": "", "failures": 0, "reachable": None, "counts": {}, "total": {"items": 0, "entities": 0, "events": 0, "removed": 0}},
            "jobs": {"last_at": "", "last_error": "", "done": 0, "failed": 0, "rejected": 0, "recent": []},
            "secret": {"sent_at": "", "error": ""}, "ui_sent": ""}


def link_id_of(url: str) -> str:
    """つなぎ先の識別子（URL から決まる短い印。URL が同じなら同じ）。"""
    return "n-" + hashlib.sha1(url.strip().rstrip("/").lower().encode("utf-8")).hexdigest()[:8]


def _normalize_link(raw: object) -> dict:
    state = _empty()
    if isinstance(raw, dict):
        for key, value in raw.items():
            if key in ("sync", "jobs", "secret") and isinstance(value, dict):
                state[key].update(value)
            elif key in state:
                state[key] = value
    if state["url"] and not state["id"]:
        state["id"] = link_id_of(state["url"])
    return state


def _load_all() -> list[dict]:
    """保存した全部のつなぎ先（保存した順）。旧い 1 件の平らな形は、そのまま一覧の 1 件に読み替える（ファイルは書き換えない）。"""
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if isinstance(raw, dict) and isinstance(raw.get("links"), list):
        return [s for s in (_normalize_link(r) for r in raw["links"]) if s["url"]]
    state = _normalize_link(raw)
    return [state] if state["url"] else []


def _save_all(links: list[dict]) -> None:
    """1 件のあいだは旧い平らな形で保存する（前の版へ戻しても読める）。2 件以上は {"version": 2, "links": [...]}。"""
    if len(links) == 1:
        _write(links[0])
    elif not links:
        _write(_empty())
    else:
        _write({"version": 2, "links": links})


def _ready_state(state: dict) -> bool:
    return bool(state["url"] and state["token_enc"] and state["verified"])


def pick_primary(links: list[dict]) -> dict | None:
    """書く先（正本）。つないで確かめた（verified）つなぎ先のうち、最初の 1 件と同じ組（cluster_id。無ければその 1 件だけ）の中で、
    役割が primary のものの世代（epoch）が最も高い 1 件。primary が無ければ、写し（replica）でない最初の 1 件、それも無ければ最初の 1 件（従来どおり）。"""
    ready_links = [s for s in links if _ready_state(s)]
    if not ready_links:
        return None
    first = ready_links[0]
    group = [s for s in ready_links if first["cluster_id"] and s["cluster_id"] == first["cluster_id"]] or [first]
    primaries = [s for s in group if s["role"] == "primary"]
    if primaries:
        return max(primaries, key=lambda s: int(s["epoch"] or 0))
    non_replica = [s for s in group if s["role"] != "replica"]
    return (non_replica or group)[0]


def _target_index(links: list[dict], link_id: str | None = None) -> int | None:
    if link_id:
        return next((i for i, s in enumerate(links) if s["id"] == link_id), None)
    chosen = pick_primary(links)
    if chosen is not None:
        return links.index(chosen)
    return 0 if links else None


def load(link_id: str | None = None) -> dict:
    """つなぎ先 1 件の状態。link_id を渡さなければ**書く先（正本）**（つなぎが 1 件なら従来どおりその 1 件。無ければ空の状態）。"""
    links = _load_all()
    idx = _target_index(links, link_id)
    return links[idx] if idx is not None else _empty()


def load_links() -> list[dict]:
    """全部のつなぎ先（保存した順）。"""
    return _load_all()


def _write(state: dict) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def update(fn, link_id: str | None = None) -> dict:  # noqa: ANN001
    """状態を読んで fn(state) で書き換え、保存して返す（同時に書き換えない）。link_id が無ければ書く先（正本）の状態。"""
    with _lock:
        links = _load_all()
        idx = _target_index(links, link_id)
        if idx is None:
            state = _empty()
            fn(state)
            if state["url"]:
                state["id"] = state["id"] or link_id_of(state["url"])
                _save_all([state])
            return state
        fn(links[idx])
        _save_all(links)
        return links[idx]


def linked(state: dict | None = None) -> bool:
    state = state or load()
    return bool(state["url"] and state["token_enc"])


def ready(state: dict | None = None) -> bool:
    """同期・仕事・鍵の受け渡しをしてよいか（つないで、指紋を利用者が確かめた）。"""
    state = state or load()
    return linked(state) and bool(state["verified"])


def _token(state: dict) -> str:
    try:
        return decrypt_text(state["token_enc"])
    except Exception:  # noqa: BLE001
        raise HubError("保存したトークンを読めません。いったん切って、つなぎ直してください") from None


def public_view(state: dict | None = None) -> dict:
    """画面向け。トークン・秘密鍵・番号は含まない。state 無しなら書く先（正本）の 1 件（従来の形）。"""
    state = state or load()
    return {"linked": linked(state), "verified": bool(state["verified"]), "url": state["url"], "name": state["name"], "my_fingerprint": state["my_fingerprint"],
            "hub_fingerprint": state["hub_fingerprint"], "paired_at": state["paired_at"], "verified_at": state["verified_at"], "cursor": int(state["cursor"] or 0),
            "latest": int(state["latest"] or 0), "sync": state["sync"], "jobs": state["jobs"], "secret": state["secret"], **link_facts(state)}


def link_facts(state: dict) -> dict:
    """つなぎ先の見分け（役割・世代・組・機械・版・状態）。トークン・鍵は含まない。"""
    return {"id": state["id"], "role": state["role"], "epoch": int(state["epoch"] or 0), "cluster_id": state["cluster_id"], "platform": state["platform"],
            "version": state["version"], "remote_latest": int(state["remote_latest"] or 0), "reachable": state["reachable_now"], "probed_at": state["probed_at"],
            "probe_error": state["probe_error"]}


def links_view() -> list[dict]:
    """全部のつなぎ先（画面の一覧）。is_primary = いま書く先。"""
    links = _load_all()
    chosen = pick_primary(links)
    return [{**public_view(s), "is_primary": chosen is not None and s["id"] == chosen["id"]} for s in links]


# ---- ハブへの呼び出し ----

def normalize_url(value: object) -> str:
    """ハブの URL（http か https・利用者情報・クエリなし）。末尾の / は除く。**ポートが無ければ 8790 を補う**（http・https とも。明示があればそのまま）。"""
    text = str(value or "").strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise HubError("ハブの URL の形が正しくありません（ポートは 1〜65535 の数字です）") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise HubError("ハブの URL は http:// か https:// で始まる形で入れてください（利用者名・パスワード・クエリは入れません）")
    if port is None:
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        text = parts._replace(netloc=f"{host}:{DEFAULT_PORT}").geturl()
    return text.rstrip("/")


_clients: dict[tuple[str, str, int], httpx.Client] = {}   # 宛先（スキーム・ホスト・ポート）ごとの使い回しのクライアント（古い順）
_clients_lock = threading.Lock()
MAX_CLIENTS = 8


def _origin(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    return (parts.scheme, (parts.hostname or "").lower(), parts.port or (443 if parts.scheme == "https" else 80))


def _client(url: str) -> httpx.Client:
    """宛先ごとに 1 つのクライアントを使い回す（keep-alive）。**作るたびに約 15 ms（httpx が CA 証明書を読み直す）＋接続の張り直し**が掛かり、
    5 ms で済むハブの呼び出しの待ちの大半だったため。出口は egress の 1 か所のまま: ハブは利用者が登録した LAN（または同じ機械）の宛先なので LAN・ループバックは通すが、
    クラウドのメタデータ（169.254.x.x）へは出ない。接続を張るたびに名前解決→全アドレス検査→検査済みの IP へ固定（GuardedSyncBackend）。
    リダイレクトは辿らない（call が拒否する）。timeout・トークンは要求ごとに渡すので、クライアントは宛先だけで分ける（URL が変われば別のクライアント）。"""
    key = _origin(url)
    with _clients_lock:
        client = _clients.pop(key, None)
        if client is None or client.is_closed:
            client = egress.guarded_sync_client(timeout=READ_TIMEOUT, policy=egress.PRIVATE_OK_POLICY, ssl_context=shared_ssl_context())
        _clients[key] = client   # 最近使ったものを末尾へ
        while len(_clients) > MAX_CLIENTS:
            old = _clients.pop(next(iter(_clients)))
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        return client


def close_clients() -> None:
    """使い回しのクライアントを全部閉じる（プロセスの終わり・試験の後始末）。"""
    with _clients_lock:
        olds = list(_clients.values())
        _clients.clear()
    for old in olds:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass


atexit.register(close_clients)


def _detail(response: httpx.Response) -> str:
    try:
        detail = response.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, str) and detail:
        return detail[:200]
    return f"ハブが {response.status_code} を返しました"


observe = None      # 呼び出しの時間の受け手（news/hub_route が入れる）。observe(link_id, method, path, ms, status)。受け身の記録だけで、通信を足さない


def _observed(link_id: str | None, method: str, path: str, started: float, status: int) -> None:
    hook = observe
    if hook is None or not link_id:
        return
    try:
        hook(link_id, method, path, (time.monotonic() - started) * 1000, status)
    except Exception:  # noqa: BLE001 - 記録の失敗で通信を止めない
        logger.debug("呼び出しの時間の記録に失敗しました", exc_info=True)


def call(method: str, path: str, *, url: str | None = None, token: str | None = None, link_id: str | None = None, json_body: dict | None = None, content: bytes | None = None,
         params: dict | None = None, headers: dict | None = None, raw: bool = False, timeout: float | None = None):
    """ハブの API を呼ぶ。url・token を渡さなければ保存した値（つないで確かめた後だけ）。失敗は HubError。timeout（秒）は検索の補助のように待てない呼び出しが短く切るため。"""
    state = None
    if url is None or token is None:
        state = load(link_id)
        if not ready(state):
            raise HubError("ハブとつながっていないか、指紋の確認が済んでいません", 409)
        url, token, link_id = state["url"], _token(state), state["id"]
    head = {"Authorization": f"Bearer {token}", "Accept": "application/json", **(headers or {})} if token else {"Accept": "application/json", **(headers or {})}
    started = time.monotonic()
    try:
        limit = READ_TIMEOUT if timeout is None else max(0.05, float(timeout))
        response = _client(url).request(method, f"{url}{API}{path}", headers=head, params=params, json=json_body, content=content,
                                        timeout=httpx.Timeout(limit, connect=min(CONNECT_TIMEOUT, limit)))
    except httpx.TimeoutException:
        _observed(link_id, method, path, started, 0)
        raise HubError(f"ハブが時間内に答えませんでした（試したアドレス: {url}）") from None
    except egress.EgressRejected as exc:
        raise HubError(f"ハブへは接続しません（{exc}）") from None
    except httpx.HTTPError as exc:
        _observed(link_id, method, path, started, 0)
        raise HubError(f"ハブにつながりません（{type(exc).__name__}。試したアドレス: {url}。ポートは通常 {DEFAULT_PORT}。設定の「探す」で LAN から探せます）") from None
    _observed(link_id, method, path, started, response.status_code)
    if 300 <= response.status_code < 400:
        raise HubError("ハブがリダイレクトを返しました（URL を確かめてください。辿りません）", response.status_code)
    if response.status_code in (401, 403) and token:
        raise HubError("ハブが認証を断りました（ハブの画面で取り消された可能性があります）。つなぎ直してください", response.status_code)
    if response.status_code >= 400:
        raise HubError(_detail(response), response.status_code)
    if raw:
        return response
    try:
        return response.json()
    except ValueError:
        raise HubError("ハブの応答が JSON ではありません", response.status_code) from None


# ---- つなぐ・確かめる・切る ----

def pair(url: str, code: str, name: str = NAME_DEFAULT) -> dict:
    """番号でつなぐ。トークンと自分の鍵を保存する（まだ verified ではない）。画面に出す両方の指紋を返す。"""
    base = normalize_url(url)
    code = str(code or "").strip()
    if not (len(code) == 6 and code.isdigit()):
        raise HubError("つなぐ番号は 6 桁の数字です")
    name = " ".join(str(name or NAME_DEFAULT).split())[:60] or NAME_DEFAULT
    priv = X25519PrivateKey.generate()
    mine = _raw_public(priv)
    reply = call("POST", "/link/pair", url=base, token="", json_body={"code": code, "name": name, "public_key": base64.b64encode(mine).decode()})
    try:
        token = str(reply["token"])
        hub_pub = base64.b64decode(str(reply["public_key"]), validate=True)
        if not token or len(hub_pub) != 32:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        raise HubError("ハブの応答の形が正しくありません") from None
    theirs = fingerprint(hub_pub)
    claimed = str(reply.get("fingerprint") or "")
    secret_raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())

    fresh = _empty()
    fresh.update(id=link_id_of(base), url=base, name=name, token_enc=encrypt_text(token), private_enc=encrypt_text(base64.b64encode(secret_raw).decode()),
                 public_key=base64.b64encode(mine).decode(), hub_public_key=base64.b64encode(hub_pub).decode(), hub_fingerprint=theirs,
                 my_fingerprint=fingerprint(mine), paired_at=now_iso())
    with _lock:
        links = _load_all()
        # 同じ URL は置き換え（つなぎ直し）。違う URL は 2 台目として足す（前の 1 台は切らない）
        links = [s for s in links if s["id"] != fresh["id"]] + [fresh]
        _save_all(links)
    logger.info("Noesis とつなぎました（指紋の確認待ち）")
    return {**public_view(fresh), "claimed_fingerprint_matches": (not claimed) or claimed == theirs}


def confirm(match: bool, link_id: str | None = None) -> dict:
    """利用者が、画面の指紋とハブの画面の指紋を見比べた結果。同じなら使い始める。違うなら保存したものを捨てる（ハブの画面で相手を取り消す）。
    link_id が無ければ、確認待ちの最後の 1 件（無ければ書く先）。"""
    links = _load_all()
    if link_id is None:
        pending = [s for s in links if linked(s) and not s["verified"]]
        link_id = (pending[-1] if pending else (load() if links else {"id": ""}))["id"] or None
    if not links or not any(s["id"] == link_id for s in links):
        raise HubError("まだつながっていません", 409)
    if not match:
        return disconnect(link_id)

    def apply(state: dict) -> None:
        state["verified"], state["verified_at"] = True, now_iso()
    update(apply, link_id)
    return public_view()


def disconnect(link_id: str | None = None) -> dict:
    """つなぎを切る（保存したトークン・鍵・cursor を捨てる）。link_id が無ければ全部、あればその 1 台だけ。ハブ側の取り消しは、ハブの画面の「つないだ ControlDeck」から。取り込んだ記事は消さない。"""
    with _lock:
        links = [s for s in _load_all() if link_id and s["id"] != link_id]
        _save_all(links)
    return public_view()


# ---- 画面の URL を知らせる（Noesis の「たずねる」の行き先） ----

def ui_url_for(hub_url: str) -> str:
    """この ControlDeck の画面の URL（Noesis が「たずねる」で新しいタブに開く先）。設定の公開の URL があればそれ。
    無ければ、LAN に開いて待ち受けているとき（0.0.0.0 など）の、ハブから見えるこの機械の住所。127.0.0.1 だけの待ち受けは空（別の機械の画面からは開けない）。
    住所は UDP のソケットを connect するだけで決める（パケットは送らない）。"""
    from app.config import get_config

    server = get_config().server
    public = (server.public_url or "").strip().rstrip("/")
    if public:
        parts = urlsplit(public)
        return public if parts.scheme in ("http", "https") and parts.hostname and not (parts.query or parts.fragment) else ""
    host = (server.host or "").strip()
    if host in ("", "0.0.0.0", "::"):
        target = urlsplit(hub_url)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target.hostname or "", target.port or DEFAULT_PORT))
                host = sock.getsockname()[0]
        except (OSError, UnicodeError):
            return ""
    try:
        if ipaddress.ip_address(host).is_loopback or ipaddress.ip_address(host).is_unspecified:
            return ""
    except ValueError:
        if host == "localhost":
            return ""
    return f"http://{host}:{server.port}"


def send_ui_url(link_id: str) -> bool:
    """画面の URL をつなぎ先へ知らせる（Noesis の POST /link/ui-url）。前に知らせた値と同じなら呼ばない。古い Noesis（404・405）や失敗は黙って次の機会へ。
    URL は鍵ではないが、ログには出さない。"""
    state = load(link_id)
    if not ready(state):
        return False
    url = ui_url_for(state["url"])
    if not url or url == state.get("ui_sent"):
        return False
    try:
        call("POST", "/link/ui-url", link_id=link_id, json_body={"url": url})
    except HubError as exc:
        logger.debug("画面の URL を知らせられませんでした（%s）", exc.status)
        return False
    update(lambda s: s.update(ui_sent=url), link_id)
    logger.info("画面の URL をつなぎ先へ知らせました")
    return True


# ---- OpenRouter の鍵を渡す ----

def send_openrouter_key(link_id: str | None = None) -> dict:
    """利用者が押したときだけ。ControlDeck の OpenRouter の鍵を、つなぎ先の公開鍵で封じて送る。値は画面・ログ・応答に出さない。

    link_id を渡せばその 1 台へ。渡さなければ**指紋を確かめた全部のつなぎ先へ**（2026-12-01: QNAP の Noesis を 2 台目に足して押したら、
    鍵が 1 台目（推論 PC）にだけ渡り、QNAP には届いていなかった。鍵は相手ごとの公開鍵で封じるので、同期では写らない）。
    """
    from app.models_mgmt import cloud

    targets = [load(link_id)] if link_id is not None else [s for s in _load_all() if ready(s)]
    if not targets or not all(ready(s) for s in targets):
        raise HubError("ハブとつながっていないか、指紋の確認が済んでいません", 409)
    value = cloud.api_key("openrouter")
    if not value:
        raise HubError("ControlDeck に OpenRouter の鍵が入っていません（設定 → API キー）", 409)
    sent: list[str] = []
    failed: list[dict] = []
    try:
        for state in targets:
            lid = state.get("id") or link_id_of(state["url"])
            try:
                box = seal(base64.b64decode(state["hub_public_key"]), SECRET_NAME, value)
                call("POST", "/link/secret", link_id=lid, json_body={"name": SECRET_NAME, "sealed": box})
            except HubError as exc:
                update(lambda s, m=exc.message: s["secret"].update(error=m), lid)
                failed.append({"url": state["url"], "error": exc.message})
                continue
            update(lambda s: s["secret"].update(sent_at=now_iso(), error=""), lid)
            sent.append(lid)
            logger.info("OpenRouter の鍵を %s へ封じて渡しました（値は記録しません）", state["url"])
    finally:
        value = ""
    if not sent:
        raise HubError(f"{failed[0]['url']}: {failed[0]['error']}", 502)
    return {"ok": not failed, "sent": sent, "failed": failed}
