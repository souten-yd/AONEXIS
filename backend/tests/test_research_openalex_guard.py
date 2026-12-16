"""Permission is checked on each request on a reused citation client."""

import asyncio

import httpx
import pytest

from app.security.offline import ExternalResearchBlocked, confidential_scope, external_guard
from app.workflows import external_search


def _mock_client(monkeypatch, on_call=lambda: None):
    """One client and transport for all requests; no socket or remote service."""
    requests = []
    opened = []

    def handle(request):
        requests.append((request.url.host, request.url.params["filter"]))
        on_call()
        if len(requests) == 1:
            return httpx.Response(
                200, json={"results": [{"id": "https://openalex.org/W1", "referenced_works": ["https://openalex.org/W2"]}]}
            )
        return httpx.Response(200, json={"results": []})

    def client(**kwargs):
        opened.append(True)
        return httpx.AsyncClient(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(external_search, "_client", client)
    return requests, opened


@pytest.mark.parametrize("limit", [1, 2])
def test_openalex_revoked_during_chain_stops_before_next_get(monkeypatch, limit):
    allowed = True
    sent = 0

    def simulate_state_change():
        nonlocal allowed, sent
        sent += 1
        if sent == limit:
            allowed = False

    def check_live_permission():
        if not allowed:
            raise ExternalResearchBlocked("access changed")

    requests, opened = _mock_client(monkeypatch, simulate_state_change)
    with external_guard(check_live_permission), pytest.raises(ExternalResearchBlocked):
        asyncio.run(external_search.openalex_links("10.1000/example"))
    assert len(opened) == 1
    assert len(requests) == limit


def test_openalex_confidential_refuses_first_get_even_on_open_client(monkeypatch):
    requests, _ = _mock_client(monkeypatch)
    with confidential_scope(), pytest.raises(ExternalResearchBlocked):
        asyncio.run(external_search.openalex_links("10.1000/example"))
    assert requests == []


def test_openalex_allowed_chain_uses_same_fixed_host_and_records_attempts(monkeypatch):
    requests, opened = _mock_client(monkeypatch)
    checked = []

    with external_guard(lambda: checked.append(True)):
        output = asyncio.run(external_search.openalex_links("10.1000/example"))

    assert len(opened) == 1
    assert len(checked) == output.http_attempts == 3
    assert requests == [
        ("api.openalex.org", "doi:https://doi.org/10.1000/example"),
        ("api.openalex.org", "openalex:W2"),
        ("api.openalex.org", "cites:W1"),
    ]
    assert output == {"backward": [], "forward": []}
