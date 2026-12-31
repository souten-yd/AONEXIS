"""どの名前で開かれたか（Host）の検査。知らないドメイン名で来た呼び出しを、中へ入れる前に断る。

防ぐ物: 自分のドメインの向き先を、途中で 127.0.0.1 や家の機械の番地に変える頁（DNS rebinding）。ブラウザは同じ生まれの頁とみなすので、
Origin の検査も CSRF の見出しも通ってしまう。そのとき Host には、攻める人のドメイン名が入る。

絞るのは「インターネットのだれかが自分の物にして、好きな番地へ向けられる名前」だけ。次は名前を変えて攻められないので、いつでも通す:
番地そのもの・点の無い名前（localhost・Tailscale や家の短い名前）・家の中だけの終わり（.local など）・Tailscale の名前（.ts.net）。

ふつうのドメイン（手前に https の中継を置いて開く人）は、次の名前だけ:
- 設定の server.public_url の名前。
- 覚えた名前。設定の画面で足すか、管理者が有効なログインを持って開いたとき（Cookie は名前ごとなので、向き先を変えた頁には付いて来ない。
  この検査が入る前から使っている名前を、更新で止めないため）。

Cookie を見ずに自分の鍵で守る口（Webhook・ゲートウェイ・Add-on・コンパニオンの機器・AONEXIS どうし）は、名前に頼らないので見ない。
許可した相手の代わりに同じプロセスの中で作る呼び出し（addons/desk.py）も見ない。その印は、外から届く scope には入らない。
"""
from __future__ import annotations

import html
import json
import logging
import re
import threading
from collections import deque
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.requests import cookie_parser
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import data_dir, get_config
from app.jsonfile import write_json
from app.security.deps import ACTING, user_permissions

logger = logging.getLogger("control_deck.security.hosts")

API = "/api/v1"
OWN_KEY = tuple(f"{API}/{part}/" for part in ("hooks", "llm", "addon-runtime", "companion/device"))
NO_LOGIN = frozenset(f"{API}/{part}" for part in ("link/info", "link/pair", "health"))       # つなぐ番号で守る口と、生きているかの口
AT_HOME = (".local", ".localhost", ".lan", ".home", ".home.arpa", ".internal", ".localdomain", ".ts.net")
MAX_NAMES = 20
_SHAPE = re.compile(r"(?:\[[0-9A-Fa-f:.]+(?:%[0-9A-Za-z.]+)?\]|([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\.?)(?::[0-9]{1,5})?")

_lock = threading.Lock()
_names: set[str] | None = None                     # 覚えた名前（ファイルの控え）
_refused: deque[str] = deque(maxlen=5)             # 最近断った名前（画面で「この名前を足す」を出すため。メモリだけ）


def _file() -> Path:
    return data_dir() / "known-hosts.json"


def name_of(host: str) -> str | None:
    """Host の見出しから、確かめる名前。番地なら空。形がおかしければ None。"""
    found = _SHAPE.fullmatch(host)
    if found is None or len(host) > 260:
        return None
    name = (found[1] or "").lower()
    if not name or name.rsplit(".", 1)[-1].isdigit():              # 番地。最後が数字の名前は、ドメインとして登録できない
        return ""
    return name


def _home_only(name: str) -> bool:
    return "." not in name or name.endswith(AT_HOME)


def names() -> list[str]:
    """覚えた名前。"""
    global _names
    with _lock:
        if _names is None:
            try:
                saved = json.loads(_file().read_text(encoding="utf-8"))
                _names = {n for n in saved["names"] if isinstance(n, str) and name_of(n)}
            except FileNotFoundError:
                _names = set()
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("覚えた名前の一覧を読めません。設定の server.public_url の名前だけを通します")
                _names = set()
        return sorted(_names)


def public_name() -> str:
    try:
        return name_of(urlsplit(get_config().server.public_url).hostname or "") or ""
    except ValueError:
        return ""


def known(name: str) -> bool:
    return not name or _home_only(name) or name == public_name() or name in names()


def add(name: str) -> str:
    """名前を覚える。URL のままでも受ける。覚えた名前を返す。"""
    text = name.strip()
    try:
        found = name_of(urlsplit(text if "//" in text else f"//{text}").netloc)
    except ValueError:
        found = None
    if not found:
        raise ValueError("aonexis.example.com のような、ドメイン名を入れてください")
    have = names()
    if _home_only(found) or found in have:
        return found
    if len(have) >= MAX_NAMES:
        raise ValueError(f"覚えられる名前は {MAX_NAMES} 個までです。使わない名前を消してください")
    _save({*have, found})
    return found


def forget(name: str) -> bool:
    have = names()
    if name not in have:
        return False
    _save({n for n in have if n != name})
    return True


def _save(wanted: set[str]) -> None:
    global _names
    with _lock:
        write_json(_file(), {"names": sorted(wanted)})
        _names = set(wanted)
        for name in wanted & set(_refused):
            _refused.remove(name)


def view() -> dict:
    return {"public": public_name(), "names": names(), "refused": [n for n in _refused if not known(n)]}


def _learn(name: str, cookie: str) -> bool:
    """有効なログインの管理者が開いていれば、その名前を覚える。"""
    from app.audit import service as audit
    from app.database import SessionLocal
    from app.security.sessions import SESSION_COOKIE, resolve_session

    token = cookie_parser(cookie).get(SESSION_COOKIE, "")
    if not token:
        return False
    with SessionLocal() as db:
        found = resolve_session(db, token)
        if found is None or not found[1].is_active or "settings.manage" not in user_permissions(found[1]):
            return False
        try:
            add(name)
        except ValueError:
            return False
        audit.record(db, "host.learned", user=found[1], resource_type="host", resource_id=name)
    logger.info("ログインして開かれた名前を覚えました: %s", name)
    return True


REASON = "この名前（{name}）では開けません。AONEXIS が知らない名前です。"
FIX = ("いつもの番地か Tailscale の名前で開いてログインし、設定 → 更新と管理 の「開ける名前」で足してください。"
       "その機械の config.yaml の server.public_url に書いても使えます。")
_PAGE = """<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AONEXIS</title><style>body{{font:16px/1.8 system-ui,sans-serif;max-width:36rem;margin:12vh auto;padding:0 1.25rem;color:#18181b;background:#fff}}
@media(prefers-color-scheme:dark){{body{{color:#e4e4e7;background:#18181b}}}}h1{{font-size:1.25rem}}</style>
<h1>{reason}</h1><p>{fix}</p><p>よその頁が、この機械へ勝手につなぐのを防ぐための検査です。</p></html>"""


def refusal(name: str, path: str) -> Response:
    reason = REASON.format(name=name or "形の正しくない名前")
    if path.startswith("/api/"):
        return JSONResponse({"detail": {"code": "host_unknown", "message": f"{reason}{FIX}"}}, status_code=403)
    return HTMLResponse(_PAGE.format(reason=html.escape(reason), fix=html.escape(FIX)), status_code=403,
                        headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


class KnownHosts:
    """いちばん外に置く ASGI の入口。HTTP も WebSocket も、ほかの処理より先に名前を確かめる。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in ("http", "websocket") or ACTING in scope or scope["path"].startswith(OWN_KEY) or scope["path"] in NO_LOGIN:
            return await self.app(scope, receive, send)
        given = [value.decode("latin-1") for key, value in scope["headers"] if key == b"host"]
        name = name_of(given[0]) if len(given) == 1 else None if given else ""
        if name is not None:
            if known(name):
                return await self.app(scope, receive, send)
            cookie = "; ".join(value.decode("latin-1") for key, value in scope["headers"] if key == b"cookie")
            if cookie and await run_in_threadpool(_learn, name, cookie):
                return await self.app(scope, receive, send)
            if name not in _refused:
                _refused.append(name)
                logger.warning("知らない名前で開かれたので断りました: %s", name)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 4403, "reason": "host_unknown"})
        await refusal(name or "", scope["path"])(scope, receive, send)
