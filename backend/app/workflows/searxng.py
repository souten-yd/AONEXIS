"""この機械で動く検索の窓口（SearXNG・RustXNG）の起動・停止・待ち。

deck.sh searxng・rustxng で直接導入したローカルインスタンス（管理アプリ「SearXNG」「RustXNG」)を
「基本停止・使う時だけ起動」で管理する。2 つは同じ形（/healthz・/search?format=json）で答えるので、
窓口ごとに違う物（名前・番号・覚え書き）だけを Window に置き、手順は共用する。
どちらを使うかは設定（app/features/rustxng.py。既定は SearXNG）で決まる:

- web.search / チャット検索 / Deep Research（engine=searxng）の呼び出し時に
  停止していれば即起動（コールドスタート 2〜3 秒）。
- アシスタント UI は SearXNG エンジン選択時にウォームアップを投げるため、
  実際の検索時にはほぼ起動済みになる。
- だれが起動したかに関わらず、最後の検索から IDLE_STOP_MINUTES（既定 15 分）たてば自動停止する。
  AONEXIS を起動し直した直後は、最後の検索の時刻が分からないので、そこから数え直す。
- AONEXIS の終了時は、AONEXIS が起動した分だけを一緒に止める。
"""
from __future__ import annotations

import asyncio
import logging
import ipaddress
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse, urlsplit

import httpx
from app.http_tls import shared_ssl_context

logger = logging.getLogger("control_deck.searxng")

DEFAULT_URL = "http://127.0.0.1:8888"
_START_WAIT_SECONDS = 25
IDLE_STOP_MINUTES = float(os.environ.get("CONTROL_DECK_SEARXNG_IDLE_MIN", "15"))


def _write_rustxng_config() -> None:
    from app.features import rustxng

    rustxng.write_config()


@dataclass
class Window:
    """検索の窓口 1 つ分の名前・番号と、起動・停止の覚え書き。"""

    app_name: str                       # 管理アプリ名（小文字で比べる）。設定に残す値と deck.sh の名前も同じ
    label: str                          # 利用者に見せる名前
    default_url: str
    prepare: Callable[[], None] | None = None    # 起動の直前に呼ぶ（設定ファイルを書き直す）
    start_lock: asyncio.Lock = field(default_factory=asyncio.Lock)      # 多重起動要求を防ぐ
    # 最後に検索した時刻と、AONEXIS が起動したか（終了のとき、自分が起動した分だけを止める）
    last_used: float = 0.0
    started_by_us: bool = False
    # 自動検出した既定 URL のキャッシュ（DB 参照を検索のたびにしないため）
    url_cache: tuple[float, str] = (0.0, "")


SEARXNG = Window("searxng", "SearXNG", DEFAULT_URL)
RUSTXNG = Window("rustxng", "RustXNG", "http://127.0.0.1:29483", prepare=_write_rustxng_config)
WINDOWS = (SEARXNG, RUSTXNG)

_URL_CACHE_TTL = 60.0


def chosen() -> Window:
    """設定で選んだ窓口。選んでいなければ SearXNG。"""
    from app.features import rustxng

    return RUSTXNG if rustxng.settings()["window"] == RUSTXNG.app_name else SEARXNG


def window_for(url: str | None) -> Window:
    """接続先の指定（searxng_url）から窓口を決める。指定が無ければ設定で選んだもの、あれば今までどおり SearXNG。
    ただし AONEXIS が入れた RustXNG を指す URL は RustXNG として扱う（画面を読まない設定を、URL の指定で素通りさせない）。"""
    explicit = (url or "").strip().rstrip("/")
    if not explicit:
        return chosen()
    # Explicit aliases cannot enter the SearXNG path if they name the reserved
    # managed port. DNS aliases are separately rejected by guarded transport.
    parsed = urlsplit(explicit)
    if _is_loopback(explicit) and parsed.port in rust_reserved_ports():
        return RUSTXNG
    return SEARXNG


def rust_reserved_ports() -> frozenset[int]:
    from app.features import rustxng

    # The configured bind port stays reserved even after registration removal
    # or provider selection changes: those do not prove the old listener has
    # stopped. The ordinary SearXNG port (8888) is not this fixed port.
    ports = {rustxng.PORT}
    try:
        if registered(RUSTXNG) or chosen() is RUSTXNG:
            port = urlsplit(default_url_sync(RUSTXNG)).port
            if port is not None:
                ports.add(port)
    except Exception:
        pass  # A registration read failure cannot unreserve the fixed port.
    return frozenset(ports)


def rust_origin_sync() -> str:
    from app.features import rustxng

    canonical = f"http://127.0.0.1:{rustxng.PORT}"
    # A stale registration must not redirect a managed query to another app.
    if default_url_sync(RUSTXNG) != canonical:
        raise ValueError("RustXNG の管理接続先が一致しません")
    return canonical


def _registered_port(window: Window) -> int | None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        app = _find_app(db, window)
        return int(app.web_port) if app is not None and app.web_port else None
    finally:
        db.close()


def default_url_sync(window: Window = SEARXNG) -> str:
    """既定 URL を自動検出する。

    登録済み管理アプリ（SearXNG・RustXNG）の web_port（deck.sh searxng・rustxng が登録、
    SEARXNG_PORT 変更にも追従）を正とし、未登録時のみ窓口の既定の番号に落ちる。
    全呼び出し経路（web.search ノード / チャット検索 / Deep Research / warmup /
    アイドル停止）がこの関数を通ることで URL の不整合を防ぐ。
    """
    now = time.time()
    ts, cached = window.url_cache
    if cached and now - ts < _URL_CACHE_TTL:
        return cached
    try:
        port = _registered_port(window)
    except Exception:  # DB 未初期化などでも検索自体は既定で続行
        port = None
    url = f"http://127.0.0.1:{port}" if port else window.default_url
    window.url_cache = (now, url)
    return url


async def resolve_url(url: str | None, window: Window = SEARXNG) -> str:
    """URL 未指定なら自動検出したローカル既定インスタンスを使う。"""
    explicit = (url or "").strip().rstrip("/")
    if window is RUSTXNG:
        origin = await asyncio.to_thread(rust_origin_sync)
        if explicit:
            parsed = urlsplit(explicit)
            if (parsed.scheme != "http" or parsed.username is not None or parsed.password is not None
                    or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                    or parsed.port != urlsplit(origin).port
                    or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
                raise ValueError("RustXNG の接続先は管理されたループバック URL のみです")
        return origin
    if explicit:
        return explicit
    return await asyncio.to_thread(default_url_sync, window)


def _missing_program(app) -> str:
    """登録が指す実行ファイルが、この機械に無ければその場所（あれば空）。別の機械から移したデータには、登録だけが残る。"""
    path = {"shell_script": app.script_path, "python_script": app.script_path, "executable": app.executable_path}.get(app.application_type)
    return path if path and not Path(path).expanduser().is_file() else ""


def registered(window: Window = SEARXNG) -> bool:
    """この機械に窓口を入れてあるか（port が空でも登録は登録。登録だけで実体が無いものは、入っていない）。"""
    from app.database import SessionLocal

    with SessionLocal() as db:
        app = _find_app(db, window)
        return app is not None and not _missing_program(app)


def _is_local(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


def _is_loopback(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_loopback or bool(isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped and ip.ipv4_mapped.is_loopback)
    except ValueError:
        return False


async def _alive(url: str) -> bool:
    try:
        async with httpx.AsyncClient(verify=shared_ssl_context(), timeout=2, trust_env=False, follow_redirects=False) as client:
            r = await client.get(url + "/healthz")
        return r.status_code < 500
    except httpx.HTTPError:
        return False


def _find_app(db, window: Window):
    from app.models import ManagedApplication

    return next(
        (a for a in db.query(ManagedApplication).all() if a.name.strip().lower() == window.app_name),
        None,
    )


def _start_registered_app(window: Window = SEARXNG) -> str | None:
    """窓口の管理アプリを systemd 経由で起動する。失敗理由 or None を返す。"""
    from app.applications import service as apps
    from app.applications import systemd as sd
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        app = _find_app(db, window)
        if app is None:
            return f"管理アプリ「{window.label}」が未登録です（./deck.sh {window.app_name} で導入できます）"
        if missing := _missing_program(app):   # 起動を試みると、検索のたびに _START_WAIT_SECONDS 待つ
            return f"登録された {window.label} がこの機械にありません: {missing}"
        if window.prepare is not None:
            try:
                window.prepare()
            except OSError as exc:            # 前の設定のまま動かさない
                return f"{window.label} の設定を書けません: {exc}"
        if app.application_type != "systemd_service":
            if not app.systemd_unit_name:  # 外部登録などでユニット名が未設定の場合に補完
                app.systemd_unit_name = sd.unit_name_for(app.id)
                db.commit()
            apps.sync_unit(app)
            sd.reset_failed(app.systemd_unit_name)
        ok, err = sd.start(app.systemd_unit_name)
        return None if ok else f"{window.label} の起動に失敗: {err}"
    finally:
        db.close()


def _stop_registered_app(window: Window = SEARXNG) -> str | None:
    """窓口の管理アプリを止める。失敗理由 or None を返す。"""
    from app.applications import systemd as sd
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        app = _find_app(db, window)
        if app is None or not app.systemd_unit_name:
            return None
        ok, err = sd.stop(app.systemd_unit_name)
        return None if ok else f"{window.label} の停止に失敗: {err}"
    finally:
        db.close()


async def lifecycle_stop() -> None:
    """ControlDeck 終了時に呼ぶ。自動起動した分だけ道連れに停止する。"""
    for window in WINDOWS:
        if not window.started_by_us:
            continue
        try:
            await asyncio.to_thread(_stop_registered_app, window)
            logger.info("AONEXIS 終了に伴い %s を停止しました", window.label)
        except Exception:
            logger.exception("%s lifecycle_stop error", window.label)


async def _wait_alive(url: str) -> None:
    deadline = asyncio.get_event_loop().time() + _START_WAIT_SECONDS
    while asyncio.get_event_loop().time() < deadline:
        await asyncio.sleep(1.0)
        if await _alive(url):
            return


async def ensure_running(url: str, window: Window = SEARXNG) -> None:
    """ローカルの窓口が応答しなければ管理アプリを自動起動して待つ。

    リモート URL は対象外（そのまま返す）。起動できない場合も例外にはせず、
    後続の検索リクエスト側のエラーに任せる（メッセージが具体的なため）。
    """
    if not _is_local(url):
        return
    if window is RUSTXNG:
        from app.features import rustxng
        try:
            if url != await asyncio.to_thread(rust_origin_sync):
                return
        except ValueError:
            return
        if await asyncio.to_thread(rustxng.pending):
            return
    window.last_used = time.time()
    if await _alive(url):
        return
    async with window.start_lock:
        if window is RUSTXNG and await asyncio.to_thread(rustxng.pending):
            return  # A failed apply may have marked the provider while waiting.
        if await _alive(url):  # ロック待ちの間に起動済み
            return
        error = await asyncio.to_thread(_start_registered_app, window)
        if error:
            logger.info("%s 自動起動せず: %s", window.label, error)
            return
        window.started_by_us = True
        logger.info("%s を自動起動しました（%s、アイドル %d 分で自動停止）", window.label, url, IDLE_STOP_MINUTES)
        await _wait_alive(url)


def _managed_status(window: Window) -> dict:
    """Read only the registered manager identity, never arbitrary port owners."""
    from app.applications import systemd as sd
    from app.database import SessionLocal

    with SessionLocal() as db:
        app = _find_app(db, window)
        if app is None or not app.systemd_unit_name:
            return {}
        return sd.query_status(app.systemd_unit_name)


async def restart(window: Window) -> str | None:
    """Restart the provider. RustXNG additionally verifies manager state."""
    async with window.start_lock:
        if window is RUSTXNG:
            try:
                url = await asyncio.to_thread(rust_origin_sync)
            except ValueError:
                return "RustXNG の管理接続先が一致しません"
        else:
            url = await asyncio.to_thread(default_url_sync, window)
        running = await _alive(url)
        previous = await asyncio.to_thread(_managed_status, window) if window is RUSTXNG else {}
        if error := await asyncio.to_thread(_stop_registered_app, window):
            return error
        if window is RUSTXNG:
            stopped = await asyncio.to_thread(_managed_status, window)
            if (await _alive(url) or stopped.get("status") not in ("STOPPED", "FAILED")
                    or stopped.get("pid")):
                return "RustXNG の停止を確認できません"
        window.started_by_us = False
        if not running:
            return None
        if error := await asyncio.to_thread(_start_registered_app, window):
            return error
        window.started_by_us = True
        window.last_used = time.time()
        await _wait_alive(url)
        if window is RUSTXNG:
            current = await asyncio.to_thread(_managed_status, window)
            if (not await _alive(url) or current.get("status") != "RUNNING"
                    or not current.get("pid") or not current.get("started_at")
                    or (current["pid"], current["started_at"]) ==
                       (previous.get("pid"), previous.get("started_at"))):
                return "RustXNG の新しい管理プロセスを確認できません"
        return None


async def _idle_check_once(now: float | None = None, window: Window = SEARXNG) -> bool:
    """ローカルの窓口がアイドル閾値を超えていれば停止する。停止したら True。

    窓口はサーバー側完全管理（Apps からの手動起動経路なし）のため、
    起動元を問わず自動停止の対象とする。backend 再起動で利用時刻が失われた
    場合は、初回チェック時刻を起点にアイドル猶予を仕切り直す。
    """
    current = now or time.time()
    if window is RUSTXNG:
        try:
            url = await asyncio.to_thread(rust_origin_sync)
        except ValueError:
            return False  # Unknown/stale manager origin: do not probe a different app.
    else:
        url = await asyncio.to_thread(default_url_sync, window)
    if not await _alive(url):  # 稼働していない
        window.started_by_us = False
        return False
    if window.last_used == 0.0:  # 再起動直後など利用時刻不明 → 猶予を仕切り直す
        window.last_used = current
        return False
    if current - window.last_used < IDLE_STOP_MINUTES * 60:
        return False
    await asyncio.to_thread(_stop_registered_app, window)
    window.started_by_us = False
    logger.info("%s をアイドル（%d 分）のため自動停止しました", window.label, IDLE_STOP_MINUTES)
    return True


async def idle_stop_loop() -> None:
    """自動起動した窓口をアイドル一定時間で停止する常駐ループ。"""
    while True:
        try:
            await asyncio.sleep(60)
            await _idle_check_once()
            if await asyncio.to_thread(registered, RUSTXNG):      # 入れていない機械では、番号も見に行かない
                await _idle_check_once(window=RUSTXNG)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("searxng idle_stop_loop error")
