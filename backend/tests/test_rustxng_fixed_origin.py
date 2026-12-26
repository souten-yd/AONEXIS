"""Narrow managed RustXNG endpoint regression; mocked HTTP only."""
import asyncio
from dataclasses import replace

import httpx
import pytest

from app.features import rustxng
from app.web_collector import egress
from app.workflows import research_tools, searxng


@pytest.fixture
def setup(monkeypatch, tmp_path):
    from app.features import registry
    monkeypatch.setattr(registry, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(searxng, "registered", lambda window=searxng.SEARXNG: window is searxng.RUSTXNG)
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (10**20, "http://127.0.0.1:29483"))
    monkeypatch.setattr(searxng.SEARXNG, "url_cache", (10**20, "http://127.0.0.1:8888"))
    rustxng.save({"window": "rustxng"})
    sent = []
    ready = []
    policies = []
    responses = [httpx.Response(200, json={"results": [{"title": "fixture"}]})]
    async def ensure(base, window):
        ready.append((base, window))
    def transport(policy):
        policies.append(policy)
        def reply(request):
            sent.append(str(request.url))
            return responses[0]
        return httpx.MockTransport(reply)
    async def no_duck(*args, **kwargs):
        pytest.fail("no provider fallback")
    monkeypatch.setattr(searxng, "ensure_running", ensure)
    monkeypatch.setattr(egress, "guarded_transport", transport)
    monkeypatch.setattr(research_tools, "_duck_search", no_duck)
    return sent, ready, policies, responses


def search(url=""):
    return asyncio.run(research_tools.engine_search("searxng", "synthetic", 2, searxng_url=url))


@pytest.mark.parametrize("url", ["", "http://127.0.0.1:29483", "http://localhost:29483/", "http://[::1]:29483"])
def test_fixed_origin_canonicalizes_only_accepted_loopback_aliases(setup, url):
    sent, ready, policies, _ = setup
    assert search(url)[0]["source"] == "RustXNG"
    assert ready == [("http://127.0.0.1:29483", searxng.RUSTXNG)]
    assert len(sent) == 1 and sent[0].startswith("http://127.0.0.1:29483/search?")
    assert policies[0].fixed_target == ("127.0.0.1", 29483)


@pytest.mark.parametrize("url", ["http://localhost:29483/prefix", "http://127.0.0.1:29483/?q=ignored",
                                 "http://127.0.0.1:29483/#x", "https://127.0.0.1:29483",
                                 "http://u:p@127.0.0.1:29483", "http://127.0.0.2:29483",
                                 "http://[::ffff:127.0.0.1]:29483"])
def test_invalid_managed_url_never_health_or_query(setup, url):
    sent, ready, policies, _ = setup
    with pytest.raises(research_tools.SearchEngineError, match="RustXNG"):
        search(url)
    assert not sent and not ready and not policies


@pytest.mark.parametrize("location", ["http://192.168.1.10:80/search", "https://outside.invalid/search",
                                     "http://127.0.0.1:29483/other", "/other"])
def test_redirect_is_error_not_a_second_request(setup, location):
    sent, _, _, responses = setup
    responses[0] = httpx.Response(307, headers={"location": location}, json={"results": [{"title": "no"}]})
    with pytest.raises(research_tools.SearchEngineError, match="リダイレクト"):
        search()
    assert len(sent) == 1


def test_stale_registration_and_default_other_provider(setup, monkeypatch):
    sent, ready, policies, _ = setup
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (10**20, "http://127.0.0.1:9999"))
    with pytest.raises(research_tools.SearchEngineError, match="RustXNG"):
        search()
    assert not sent and not ready
    rustxng.save({"window": "searxng"})
    assert "source" not in search()[0]
    assert sent[0].startswith("http://127.0.0.1:8888/search?")
    assert policies[0].fixed_target is None
    assert policies[0].deny_loopback_ports == {29483, 9999}


def test_guarded_resolution_exact_target_and_loopback_alias_deny():
    target = replace(egress.PRIVATE_OK_POLICY, fixed_target=("127.0.0.1", 29483),
                     ports=frozenset({29483}))
    assert asyncio.run(egress.resolve_public("127.0.0.1", 29483, target)) == ["127.0.0.1"]
    for host, port in (("127.0.0.1", 8888), ("192.168.1.10", 29483), ("outside.invalid", 29483)):
        with pytest.raises(egress.EgressRejected, match="固定接続先"):
            asyncio.run(egress.resolve_public(host, port, target))
    policy = replace(egress.PRIVATE_OK_POLICY, deny_loopback_ports=frozenset({29483}),
                     resolver_override={"alias.invalid": ["127.0.0.1"],
                                        "mapped.invalid": ["::ffff:127.0.0.1"],
                                        "mixed.invalid": ["8.8.8.8", "127.0.0.2"]})
    for host in ("alias.invalid", "mapped.invalid", "mixed.invalid"):
        with pytest.raises(egress.EgressRejected, match="専用"):
            asyncio.run(egress.resolve_public(host, 29483, policy))
    assert asyncio.run(egress.resolve_public("127.0.0.1", 8888, policy)) == ["127.0.0.1"]


def test_health_check_ignores_environment_proxy_and_redirect(monkeypatch):
    calls = []
    # Save original before monkeypatching module's httpx class (shared object).
    real = httpx.AsyncClient
    def client(**kwargs):
        calls.append(kwargs)
        return real(transport=httpx.MockTransport(lambda req: httpx.Response(200)))
    monkeypatch.setattr(searxng.httpx, "AsyncClient", client)
    assert asyncio.run(searxng._alive("http://127.0.0.1:29483"))
    assert calls[0]["trust_env"] is False and calls[0]["follow_redirects"] is False


def test_reserved_port_does_not_disappear_when_registration_and_selection_removed(setup, monkeypatch):
    sent, ready, policies, _ = setup
    monkeypatch.setattr(searxng, "registered", lambda window=searxng.SEARXNG: False)
    rustxng.save({"window": "searxng"})
    rustxng._mark_pending()
    assert rustxng.pending()
    assert rustxng.PORT in searxng.rust_reserved_ports()
    with pytest.raises(research_tools.SearchEngineError, match="設定反映"):
        search("http://127.0.0.1:29483")
    assert not sent and not ready
    assert "source" not in search()[0]  # SearXNG normal configured 8888 unaffected.
    assert policies[0].deny_loopback_ports == {29483}


def test_stale_managed_warmup_reports_conflict_not_internal_error(setup, monkeypatch):
    from fastapi import HTTPException
    from app.workflows import chat_router
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (10**20, "http://127.0.0.1:9999"))
    with pytest.raises(HTTPException) as caught:
        asyncio.run(chat_router.searxng_warmup())
    assert caught.value.status_code == 409
    assert "管理接続先" in str(caught.value.detail)
    sent, ready, _, _ = setup
    assert not sent and not ready


def test_guard_against_stale_idle_url_probe(setup, monkeypatch):
    visited = []
    monkeypatch.setattr(searxng.RUSTXNG, "url_cache", (10**20, "http://127.0.0.1:9999"))
    async def alive(url):
        visited.append(url)
        return True
    monkeypatch.setattr(searxng, "_alive", alive)
    assert asyncio.run(searxng._idle_check_once(window=searxng.RUSTXNG)) is False
    assert not visited
