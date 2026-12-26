"""検索の窓口（SearXNG・RustXNG）の起動・停止・待ちのテスト。RustXNG だけの決まりは test_rustxng.py。"""
import asyncio

import pytest


def _reset_cache():
    from app.workflows import searxng

    for window in searxng.WINDOWS:
        window.url_cache = (0.0, "")


def test_resolve_url_defaults_to_local():
    from app.workflows.searxng import DEFAULT_URL, resolve_url

    _reset_cache()
    # 未登録環境 → ハードコード既定へフォールバック
    assert asyncio.run(resolve_url("")) == DEFAULT_URL
    assert asyncio.run(resolve_url(None)) == DEFAULT_URL
    # 明示 URL はそのまま（自動検出より優先）
    assert asyncio.run(resolve_url("  http://192.168.1.5:8888/  ")) == "http://192.168.1.5:8888"


@pytest.mark.parametrize("name", ["SearXNG", "RustXNG"])
def test_default_url_autodetects_registered_app(client, name):
    """管理アプリ「SearXNG」「RustXNG」の web_port から既定 URL を自動検出する。もう一方の窓口の番号とは混ざらない。

    web.search / チャット検索 / Deep Research / warmup は全て resolve_url("") を
    通るため、ここが正しければ呼び出し経路間で URL の不整合は起きない。
    """
    from app.database import SessionLocal
    from app.models import ManagedApplication
    from app.workflows import searxng

    window, other = searxng.WINDOWS if name == "SearXNG" else reversed(searxng.WINDOWS)
    db = SessionLocal()
    try:
        app = ManagedApplication(
            name=name, application_type="shell_script",
            script_path="/tmp/run.sh", web_port=8890,
        )
        db.add(app)
        db.commit()
        app_id = app.id
    finally:
        db.close()
    try:
        _reset_cache()
        assert searxng.default_url_sync(window) == "http://127.0.0.1:8890"
        if name == "RustXNG":
            # RustXNG config binds its fixed port; a stale manager entry is not an alternate origin.
            with pytest.raises(ValueError, match="管理接続先"):
                asyncio.run(searxng.resolve_url("", window))
        else:
            assert asyncio.run(searxng.resolve_url("", window)) == "http://127.0.0.1:8890"
        # TTL キャッシュが効く（DB を消しても直後は同じ値）
        assert searxng.default_url_sync(window) == "http://127.0.0.1:8890"
        assert searxng.default_url_sync(other) == other.default_url
    finally:
        db = SessionLocal()
        try:
            row = db.get(ManagedApplication, app_id)
            if row is not None:
                db.delete(row)
                db.commit()
        finally:
            db.close()
        _reset_cache()


def test_is_local_detection():
    from app.workflows.searxng import _is_local

    assert _is_local("http://127.0.0.1:8888")
    assert _is_local("http://localhost:8888")
    assert not _is_local("https://searx.example.org")


def test_ensure_running_noop_for_remote_and_unregistered():
    """リモート URL は何もしない。未登録環境でも例外を出さない（検索側のエラーに任せる）。"""
    from app.workflows.searxng import ensure_running

    asyncio.run(ensure_running("https://searx.example.org"))  # リモート → 即 return
    # ローカル & 未登録（テスト DB に SearXNG アプリなし）→ ログのみで正常終了
    asyncio.run(ensure_running("http://127.0.0.1:59999"))


@pytest.mark.parametrize("name", ["searxng", "rustxng"])
def test_idle_check_stops_regardless_of_starter(monkeypatch, name):
    """起動元を問わずアイドル停止する。利用時刻不明時は猶予を仕切り直す。"""
    import time

    from app.workflows import searxng

    async def alive_true(url):
        return True

    stopped = {"n": 0}
    window = next(w for w in searxng.WINDOWS if w.app_name == name)

    def stop(which):
        assert which is window
        stopped["n"] += 1

    monkeypatch.setattr(searxng, "_alive", alive_true)
    monkeypatch.setattr(searxng, "_stop_registered_app", stop)

    # 利用時刻不明（backend再起動直後）→ 停止せず猶予を仕切り直す
    monkeypatch.setattr(window, "started_by_us", False)
    monkeypatch.setattr(window, "last_used", 0.0)
    assert asyncio.run(searxng._idle_check_once(window=window)) is False
    assert window.last_used > 0.0  # 猶予起点がセットされる
    assert stopped["n"] == 0

    # 直近利用あり → 停止しない
    monkeypatch.setattr(window, "last_used", time.time())
    assert asyncio.run(searxng._idle_check_once(window=window)) is False
    assert stopped["n"] == 0

    # アイドル閾値超過 → 起動元を問わず停止
    monkeypatch.setattr(window, "last_used", time.time() - searxng.IDLE_STOP_MINUTES * 60 - 1)
    assert asyncio.run(searxng._idle_check_once(window=window)) is True
    assert stopped["n"] == 1
    assert window.started_by_us is False
