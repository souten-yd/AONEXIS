"""Ordinary lifecycle contract witness using synthetic in-process manager and response."""
import asyncio
import threading
import time

import httpx
import pytest


@pytest.fixture
def fake_manager(monkeypatch, tmp_path):
    from app.features import registry, rustxng
    from app.workflows import searxng

    monkeypatch.setattr(registry, "_state_path", lambda: tmp_path / "feature-state.json")
    if hasattr(rustxng, "_uncertain_pending"):
        monkeypatch.setattr(rustxng, "_uncertain_pending", False)
    if hasattr(rustxng, "_apply_lock"):
        monkeypatch.setattr(rustxng, "_apply_lock", asyncio.Lock())
    state = {"events": [], "running": {}, "stop_error": None}
    for window in searxng.WINDOWS:
        monkeypatch.setattr(window, "start_lock", asyncio.Lock())
        monkeypatch.setattr(window, "url_cache", (time.time(), window.default_url))
        monkeypatch.setattr(window, "started_by_us", False)
        monkeypatch.setattr(window, "last_used", 0.0)
        state["running"][window.app_name] = False

    def name_for(url):
        return next(w.app_name for w in searxng.WINDOWS if w.default_url == url)

    async def alive(url):
        await asyncio.sleep(0)
        return state["running"][name_for(url)]

    def start(window):
        state["events"].append(("start", window.app_name))
        state["running"][window.app_name] = True
        return None

    def stop(window):
        state["events"].append(("stop", window.app_name))
        if state["stop_error"]:
            return state["stop_error"]
        state["running"][window.app_name] = False
        return None

    async def wait_alive(url):
        assert await alive(url)
        state["events"].append(("ready", name_for(url)))

    monkeypatch.setattr(searxng, "_alive", alive)
    monkeypatch.setattr(searxng, "_start_registered_app", start)
    monkeypatch.setattr(searxng, "_stop_registered_app", stop)
    monkeypatch.setattr(searxng, "_wait_alive", wait_alive)
    monkeypatch.setattr(searxng, "registered", lambda window=searxng.SEARXNG: True)
    return state


def test_normal_default_then_explicit_choice_coalesces_warmup(fake_manager, monkeypatch):
    from app.features import rustxng
    from app.workflows import research_tools, searxng

    async def run():
        assert rustxng.settings() == {"window": "searxng", "read_pages": False}
        assert searxng.chosen() is searxng.SEARXNG
        assert await searxng.resolve_url("", searxng.chosen()) == searxng.DEFAULT_URL
        await asyncio.gather(*(searxng.ensure_running(searxng.DEFAULT_URL) for _ in range(2)))
        assert fake_manager["events"] == [("start", "searxng"), ("ready", "searxng")]
        rustxng.save({"window": "rustxng"})
        assert not rustxng.settings()["read_pages"]
        window = searxng.chosen()
        assert window is searxng.RUSTXNG
        url = await searxng.resolve_url("", window)
        await asyncio.gather(*(searxng.ensure_running(url, window) for _ in range(2)))
        assert fake_manager["events"][-2:] == [("start", "rustxng"), ("ready", "rustxng")]
        assert fake_manager["events"].count(("start", "rustxng")) == 1
        rustxng.save({"window": "searxng"})
        assert searxng.chosen() is searxng.SEARXNG

    asyncio.run(run())


def test_normal_graceful_manager_drains_active_response(fake_manager, monkeypatch):
    from app.features import rustxng
    from app.workflows import research_tools, searxng

    async def run():
        rustxng.save({"window": "rustxng"})
        started = asyncio.Event()
        allow_response = asyncio.Event()
        stop_requested = asyncio.Event()
        response_done = threading.Event()
        loop = asyncio.get_running_loop()
        original_stop = searxng._stop_registered_app

        def graceful_stop(window):
            loop.call_soon_threadsafe(stop_requested.set)
            assert response_done.wait(2)
            return original_stop(window)

        async def response(request):
            assert request.url.path == "/search"
            started.set()
            await allow_response.wait()
            return httpx.Response(200, json={"results": [{"title": "fixture", "url": "https://example.com/a", "content": "fixture"}]})

        monkeypatch.setattr(searxng, "_stop_registered_app", graceful_stop)
        monkeypatch.setattr(research_tools.egress, "guarded_transport", lambda policy: httpx.MockTransport(response))
        query = asyncio.create_task(research_tools.engine_search("searxng", "fixture query", 1))
        await asyncio.wait_for(started.wait(), timeout=2)
        lifecycle = asyncio.create_task(searxng.lifecycle_stop())
        await asyncio.wait_for(stop_requested.wait(), timeout=2)
        assert not lifecycle.done()
        allow_response.set()
        hits = await query
        response_done.set()
        await lifecycle
        assert hits == [{"title": "fixture", "url": "https://example.com/a", "snippet": "fixture", "source": "RustXNG"}]
        assert not fake_manager["running"]["rustxng"]
        assert fake_manager["events"] == [("start", "rustxng"), ("ready", "rustxng"), ("stop", "rustxng")]

    asyncio.run(run())


def test_idle_stop_success_is_truthful(fake_manager):
    from app.workflows import searxng
    window = searxng.RUSTXNG

    async def run():
        await searxng.ensure_running(window.default_url, window)
        now = window.last_used + searxng.IDLE_STOP_MINUTES * 60 + 1
        assert await searxng._idle_check_once(now=now, window=window)
        assert not fake_manager["running"]["rustxng"]

    asyncio.run(run())


@pytest.mark.parametrize("name", ["searxng", "rustxng"])
def test_idle_manager_stop_error_does_not_claim_stopped(fake_manager, name, caplog):
    from app.workflows import searxng
    window = next(w for w in searxng.WINDOWS if w.app_name == name)

    async def run():
        await searxng.ensure_running(window.default_url, window)
        fake_manager["stop_error"] = "fixture manager temporarily busy"
        prior_use = window.last_used
        now = prior_use + searxng.IDLE_STOP_MINUTES * 60 + 1
        caplog.clear()
        stopped = await searxng._idle_check_once(now=now, window=window)
        assert fake_manager["running"][name]
        assert not stopped, "ordinary manager stop error must not be reported as idle-stop success"
        assert window.started_by_us
        assert window.last_used == prior_use
        assert "自動停止しました" not in caplog.text
        fake_manager["stop_error"] = None
        assert await searxng._idle_check_once(now=now+60, window=window)
        assert not fake_manager["running"][name]
        assert not window.started_by_us
        assert fake_manager["events"].count(("stop", name)) == 2

    asyncio.run(run())


def test_shutdown_manager_stop_error_does_not_log_success(fake_manager, caplog):
    from app.workflows import searxng
    window = searxng.RUSTXNG

    async def run():
        await searxng.ensure_running(window.default_url, window)
        fake_manager["stop_error"] = "fixture manager temporarily busy"
        caplog.clear()
        with caplog.at_level("INFO", logger="control_deck.searxng"):
            await searxng.lifecycle_stop()
        assert fake_manager["running"]["rustxng"]
        assert window.started_by_us
        assert "停止しました" not in caplog.text
        assert "停止できませんでした" in caplog.text

    asyncio.run(run())
