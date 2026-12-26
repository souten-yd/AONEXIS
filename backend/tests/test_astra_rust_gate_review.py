"""Synthetic negative-control proof for gate review. No real provider or connection."""
import asyncio
from pathlib import Path
from threading import Event
import httpx
import pytest
from app.features import rustxng, registry
from app.workflows import searxng, research_tools
from app.web_collector import egress


def setup(monkeypatch, tmp_path):
    place = tmp_path / "rustxng"
    place.mkdir()
    monkeypatch.setitem(registry.FEATURES["rustxng"], "install_dir", str(place))
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(registry, "executable", lambda name: place / "run.sh")
    rustxng.save({"window": "rustxng", "read_pages": True})
    monkeypatch.setattr(rustxng, "_apply_lock", asyncio.Lock())
    monkeypatch.setattr(rustxng, "_uncertain_pending", False)


def test_clear_fsync_and_recreation_failure_blocks_until_recovery(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    real_mark = rustxng._mark_pending
    marks = 0
    def mark():
        nonlocal marks
        marks += 1
        if marks == 2:
            raise OSError("synthetic recreation failure")
        real_mark()
    def sync(path):
        if not path.exists():
            raise OSError("synthetic fsync failure after unlink")
    async def restart(window):
        return None
    monkeypatch.setattr(rustxng, "_mark_pending", mark)
    monkeypatch.setattr(rustxng, "_sync_pending_directory", sync)
    monkeypatch.setattr(searxng, "restart", restart)
    async def run():
        with pytest.raises(registry.FeatureError):
            await rustxng.apply({"read_pages": False})
        assert not rustxng._pending_path().exists()
        assert rustxng.pending()
        assert not await rustxng.admit_dispatch()
        # A later explicit apply can mark durably again, confirm, and clear.
        monkeypatch.setattr(rustxng, "_sync_pending_directory", lambda path: None)
        await rustxng.apply({"read_pages": False})
        assert not rustxng.pending() and await rustxng.admit_dispatch()
    asyncio.run(run())


def test_selected_rust_connect_failure_rechecks_current_selection(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    from app import platforms
    from app.platforms.macos import MacPlatform
    monkeypatch.setattr(platforms, "host", MacPlatform())
    monkeypatch.setattr(searxng, "registered", lambda window=searxng.SEARXNG: False)
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (10**20, "http://127.0.0.1:29483"))
    async def ready(*a):
        pass
    monkeypatch.setattr(searxng, "ensure_running", ready)
    # Change settings only after the immutable Rust provider choice and both checks.
    def respond(request):
        rustxng.save({"window": "searxng"})
        raise httpx.ConnectError("synthetic failed connection")
    monkeypatch.setattr(egress, "guarded_transport", lambda policy:httpx.MockTransport(respond))
    fallback = []
    async def fixture_fallback(query, *args, **kwargs):
        fallback.append(query)
        return [{"title":"synthetic", "url":"https://fixture.invalid/"}]
    monkeypatch.setattr(research_tools, "_duck_search", fixture_fallback)
    with pytest.raises(research_tools.SearchEngineError, match="RustXNG"):
        asyncio.run(research_tools.engine_search("searxng", "synthetic", 1))
    assert fallback == []


def test_cancelled_apply_waits_for_marker_clear_before_next_apply(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    entered, release = Event(), Event()
    real_clear = rustxng._clear_pending
    calls = 0
    def slow_clear():
        entered.set()
        assert release.wait(5)
        real_clear()
    async def restart(window):
        nonlocal calls
        calls += 1
        return None if calls == 1 else "synthetic next failure"
    monkeypatch.setattr(rustxng, "_clear_pending", slow_clear)
    monkeypatch.setattr(searxng, "restart", restart)
    async def run():
        first = asyncio.create_task(rustxng.apply({"read_pages": False}))
        while not entered.is_set():
            await asyncio.sleep(.001)
        first.cancel()
        await asyncio.sleep(.01)
        second = asyncio.create_task(rustxng.apply({"read_pages": True}))
        try:
            await asyncio.sleep(.01)
            assert not first.done() and not second.done()
            assert calls == 1
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await first
        with pytest.raises(registry.FeatureError):
            await second
        assert calls == 2 and rustxng.pending()
        assert not await rustxng.admit_dispatch()
    asyncio.run(run())


def test_warmup_admitted_before_apply_rechecks_marker_inside_start_lock(monkeypatch, tmp_path):
    setup(monkeypatch, tmp_path)
    monkeypatch.setattr(searxng.RUSTXNG, "start_lock", asyncio.Lock())
    started = []
    async def exercise():
        warmup_entered, allow_warmup = asyncio.Event(), asyncio.Event()
        apply_entered, fail_apply = asyncio.Event(), asyncio.Event()
        first = True
        async def alive(url):
            nonlocal first
            if first:
                first = False
                warmup_entered.set()
                await allow_warmup.wait()
            return False
        def start(window):
            started.append(window)
            return "synthetic; no actual provider"
        async def failed_restart(window):
            async with window.start_lock:
                assert rustxng.pending()
                apply_entered.set()
                await fail_apply.wait()
                return "synthetic apply failure"
        monkeypatch.setattr(searxng, "_alive", alive)
        monkeypatch.setattr(searxng, "_start_registered_app", start)
        monkeypatch.setattr(searxng, "restart", failed_restart)
        warmup = asyncio.create_task(searxng.ensure_running("http://127.0.0.1:29483", searxng.RUSTXNG))
        await warmup_entered.wait()
        apply = asyncio.create_task(rustxng.apply({"read_pages": False}))
        await apply_entered.wait()
        allow_warmup.set()
        await asyncio.sleep(.01)
        assert not warmup.done()
        fail_apply.set()
        with pytest.raises(registry.FeatureError):
            await apply
        await warmup
        assert rustxng.pending()
        assert started == []
    asyncio.run(exercise())
