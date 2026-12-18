"""GitHub の API（api.github.com）への読むだけの問い合わせの、共通の 1 か所。

目的と根拠: 2026-12-19 0 時ごろ、認証なしの上限（1 時間 60 回）を使い切り、本体の更新の確認・Add-on の Release・Strata/Maya-S/
Sly-Radiance・音声の更新の確認が一斉に EgressHttpError で失敗した（約 3 分後に戻った）。各所が同じ 60 回を分け合っているのに、
残りも原因も見えなかった。
- 同じ URL の返事をディスクへ置いて使い回す（認証なし 10 分・トークンあり 1 分）。プロセスをまたぐ（本番・release-check・試験の
  別プロセスも同じ data の cache を見る）。
- ETag で再確認する（If-None-Match）。**304 が上限に数えられないのは認証つきのときだけ**（GitHub の文書。2026-12-19 に認証なしで
  実測し、304 でも remaining が 1 減ることを確かめた）。なので節約の本命は上の使い回しで、ETag はトークンがあるときの保険。
- 上限の残り・戻る時刻（x-ratelimit-*）を応答のたびに記録し、診断・画面に出す。使い切ったら通信せずに「GitHub の問い合わせの上限に
  当たりました。HH:MM に戻ります」と名前つきで失敗する（古い返事があればそれを返し、診断に出す）。
- 利用者が設定の「GitHub のトークン」（調査のキー）を入れていれば Authorization で使う（上限 5000）。api.github.com にだけ送り、
  リダイレクトは同じホストの中だけなので他へ漏れない。値はログ・状態に出さない。

出口は egress.pinned_fetch_sync のまま（新しい出口は作らない）。api.github.com 以外の URL は何もせず pinned_get_sync へ渡す。
"""
from __future__ import annotations

import base64
import contextlib
import contextvars
import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from app.config import data_dir
from app.web_collector import egress

log = logging.getLogger(__name__)

HOST = "api.github.com"
TTL_ANONYMOUS = 600.0       # 認証なし: この間は同じ URL を再び問い合わせない（60 回/時を分け合うため）
TTL_TOKEN = 60.0            # トークンあり: 304 は数えられないので短くてよい
STALE_MAX = 6 * 3600.0      # 上限に当たったとき、古い返事をここまで使う
LOW_REMAINING = 10          # 診断が警告する残りの数
MAX_ENTRIES = 200
_lock = threading.Lock()
_always_revalidate: contextvars.ContextVar[bool] = contextvars.ContextVar("github_always_revalidate", default=False)


class GithubRateLimited(egress.EgressHttpError):
    """GitHub の API の上限に当たった（残り 0）。戻る時刻つきの名前のある失敗（OSError なので従来の except でも捕まる）。"""

    def __init__(self, status: int, reset: float, authenticated: bool, headers=None):
        super().__init__(status, headers)
        self.reset = reset
        self.authenticated = authenticated
        self.args = (message(reset, authenticated),)

    def __str__(self) -> str:
        return self.args[0]


def clock(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%H:%M") if epoch else "しばらくあと"


def message(reset: float, authenticated: bool) -> str:
    tail = "" if authenticated else "。設定の「GitHub のトークン」を入れると 1 時間 5000 回になります"
    limit = "5000" if authenticated else "60"
    return f"GitHub の問い合わせの上限（1 時間 {limit} 回）に当たりました。{clock(reset)} に戻ります{tail}"


def find_rate_limit(exc: BaseException | None) -> GithubRateLimited | None:
    """例外の連鎖（__cause__・__context__）の中から上限の失敗を探す。包んだ側（更新の確認など）が理由を出すため。"""
    seen = 0
    while exc is not None and seen < 8:
        if isinstance(exc, GithubRateLimited):
            return exc
        exc = exc.__cause__ or exc.__context__
        seen += 1
    return None


def note(exc: BaseException | None) -> str:
    """上限の失敗なら人が読む 1 文、でなければ空。"""
    found = find_rate_limit(exc)
    return str(found) if found else ""


@contextlib.contextmanager
def always_revalidate():
    """使い回しを使わず毎回 GitHub へ問い合わせる（Release の前の関門 `release-check` が、本物の通信の形を試すため）。"""
    token = _always_revalidate.set(True)
    try:
        yield
    finally:
        _always_revalidate.reset(token)


def _dir() -> Path:
    path = data_dir() / "cache" / "github-api"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _token() -> str:
    try:
        from app.workflows import research_keys

        return research_keys.secret("github_token").strip()
    except Exception:   # noqa: BLE001 - 鍵の保管庫が読めなくても認証なしで続ける
        return ""


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, value: dict) -> None:
    tmp = path.with_name(path.name + f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _rate_path() -> Path:
    return _dir() / "rate.json"


def _key(url: str, headers: dict | None) -> str:
    accept = (headers or {}).get("Accept", "")
    return hashlib.sha256(f"{url}\n{accept}".encode()).hexdigest()[:40]


def _record(headers: dict, authenticated: bool, *, limited: bool = False, stale: bool = False) -> None:
    """応答の上限のヘッダーを記録する（認証の有無で別の枠）。limited・stale は直近の出来事の印。"""
    mode = "token" if authenticated else "anonymous"
    with _lock:
        state = _read(_rate_path())
        row = dict(state.get(mode) or {})
        try:
            if headers.get("x-ratelimit-remaining") is not None:
                row.update({"remaining": int(headers["x-ratelimit-remaining"]), "limit": int(headers.get("x-ratelimit-limit") or 0),
                            "reset": float(headers.get("x-ratelimit-reset") or 0), "at": time.time()})
        except ValueError:
            pass
        if limited:
            row["limited_at"] = time.time()
        if stale:
            row["stale_at"] = time.time()
        state[mode] = row
        try:
            _write(_rate_path(), state)
        except OSError:
            log.debug("github rate state could not be written", exc_info=True)


def _exhausted(authenticated: bool) -> float:
    """今の枠が使い切りで、まだ戻っていなければ戻る時刻。そうでなければ 0。"""
    row = _read(_rate_path()).get("token" if authenticated else "anonymous") or {}
    reset = float(row.get("reset") or 0)
    return reset if row.get("remaining") == 0 and reset > time.time() else 0.0


def _prune() -> None:
    files = sorted((p for p in _dir().glob("*.json") if p.name != "rate.json"), key=lambda p: p.stat().st_mtime)
    for old in files[:-MAX_ENTRIES]:
        with contextlib.suppress(OSError):
            old.unlink()


def get_sync(url: str, *, hosts: Iterable[str], limit: int, headers: dict | None = None, timeout: float = 20,
             max_redirects: int = 5) -> bytes:
    """egress.pinned_get_sync の代わり（引数は同じ）。api.github.com だけ、使い回し・ETag・上限の記録・名前つきの失敗を足す。"""
    hosts = tuple(hosts)
    parts = egress.httpx.URL(url)
    if parts.scheme != "https" or parts.host != HOST or not egress.host_allowed(parts.host, hosts):
        return egress.pinned_get_sync(url, hosts=hosts, limit=limit, headers=headers, timeout=timeout, max_redirects=max_redirects)
    token = _token()
    authenticated = bool(token)
    path = _dir() / f"{_key(url, headers)}.json"
    entry = _read(path)
    body = base64.b64decode(entry["body"]) if entry.get("body") else b""
    age = time.time() - float(entry.get("fetched") or 0)
    ttl = TTL_TOKEN if authenticated else TTL_ANONYMOUS
    if entry and age < ttl and not _always_revalidate.get():
        return body

    def stale(reset: float, status: int, resp_headers) -> bytes:
        _record(resp_headers or {}, authenticated, limited=True, stale=bool(entry and age < STALE_MAX))
        if entry and age < STALE_MAX:
            log.warning("GitHub API rate limit; serving a cached response (%s)", parts.path)
            return body
        raise GithubRateLimited(status, reset, authenticated, resp_headers)

    reset = _exhausted(authenticated)
    if reset:
        return stale(reset, 403, {})
    send = dict(headers or {})
    if entry.get("etag"):
        send["If-None-Match"] = entry["etag"]
    if token:
        send["Authorization"] = f"Bearer {token}"
    try:
        status, got, data = egress.pinned_fetch_sync(url, hosts=egress.GITHUB_API, limit=limit, headers=send, timeout=timeout,
                                                     max_redirects=max_redirects)
    except egress.EgressHttpError as exc:
        remaining = exc.headers.get("x-ratelimit-remaining")
        if exc.status in (403, 429) and (remaining == "0" or exc.status == 429 or exc.headers.get("retry-after")):
            reset = float(exc.headers.get("x-ratelimit-reset") or 0) or time.time() + float(exc.headers.get("retry-after") or 60)
            return stale(reset, exc.status, exc.headers)
        _record(exc.headers, authenticated)
        raise
    _record(got, authenticated)
    if status == 304 and entry:
        entry["fetched"] = time.time()
        with _lock, contextlib.suppress(OSError):
            _write(path, entry)
        return body
    if status == 200:
        record = {"url": url, "etag": got.get("etag", ""), "fetched": time.time(), "body": base64.b64encode(data).decode()}
        with _lock:
            try:
                _write(path, record)
                _prune()
            except OSError:
                log.debug("github cache could not be written", exc_info=True)
    return data


def status() -> dict:
    """診断・画面用（通信しない）。枠ごとの残り・戻る時刻・直近の上限・古い返事を返した印・トークンの有無。"""
    state = _read(_rate_path())
    now = time.time()
    modes = {}
    for mode in ("anonymous", "token"):
        row = state.get(mode) or {}
        if not row:
            continue
        reset = float(row.get("reset") or 0)
        live = reset > now
        modes[mode] = {"remaining": row.get("remaining") if live or row.get("remaining") else row.get("remaining"),
                       "limit": row.get("limit"), "reset": reset, "reset_at": clock(reset), "live": live,
                       "limited": bool(row.get("limited_at") and live), "stale_served": bool(row.get("stale_at") and live),
                       "at": row.get("at") or 0}
    return {"has_token": bool(_token()), "modes": modes}


def check_token() -> tuple[bool, str]:
    """設定の「つながりを確かめる」: /rate_limit（上限に数えられない）でトークンの有効と残りを 1 行で返す（値は出さない）。"""
    token = _token()
    if not token:
        return False, "トークンが保存されていません"
    try:
        _, got, body = egress.pinned_fetch_sync("https://api.github.com/rate_limit", hosts=egress.GITHUB_API, limit=100_000,
                                                headers={"Authorization": f"Bearer {token}", "User-Agent": "ControlDeck"})
        core = json.loads(body)["resources"]["core"]
    except Exception as exc:    # noqa: BLE001
        return False, f"確かめられませんでした（{type(exc).__name__}）。トークンが正しいか確かめてください"
    _record({"x-ratelimit-limit": str(core["limit"]), "x-ratelimit-remaining": str(core["remaining"]),
             "x-ratelimit-reset": str(core["reset"])}, True)
    return True, f"つながりました（1 時間 {core['limit']} 回・残り {core['remaining']} 回）"
