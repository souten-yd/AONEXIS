"""No private content, container, live model or network is used in these tests."""
import asyncio
from pathlib import Path

import pytest

from app.integrations.opencode import chat_server as server
from app.security import offline


def _unexpected(*args, **kwargs):
    pytest.fail("must not touch server lookup, HTTP, or callbacks")


@pytest.mark.parametrize("network", ["none", "host", "pasta"])
def test_unsupported_network_rejected_before_existing_server_lookup(network, monkeypatch):
    monkeypatch.setattr(server, "server_key", _unexpected)
    monkeypatch.setattr(server, "load", _unexpected)
    with pytest.raises(server.ChatServerError, match="network"):
        asyncio.run(server.ensure(Path("/synthetic/project"), 1, network=network))


def test_confidential_ensure_checks_before_workspace_lookup(monkeypatch):
    monkeypatch.setattr(server, "workspace_box", _unexpected)
    with offline.confidential_scope(), pytest.raises(server.ChatServerError, match="秘密"):
        asyncio.run(server.ensure(Path("/synthetic/project"), 1))


@pytest.mark.parametrize("operation", ["session", "steer", "turn", "events"])
def test_secret_transport_never_creates_http_client(operation, monkeypatch):
    monkeypatch.setattr(server.httpx, "AsyncClient", _unexpected)
    # Deliberately omit endpoint/password: policy must run before either is read.
    class Dummy:
        project = "/synthetic/project"

    async def exercise():
        if operation == "session":
            await server.create_session(Dummy(), "synthetic-title")
        elif operation == "steer":
            await server.steer_turn(Dummy(), "ses_fixture", "synthetic-followup")
        elif operation == "turn":
            await server.run_turn(Dummy(), "ses_fixture", "synthetic-prompt", on_text=_unexpected,
                                  on_reasoning=_unexpected, on_tool=_unexpected, on_permission=_unexpected)
        else:
            await anext(server.events(Dummy()))

    with offline.confidential_scope(), pytest.raises(server.ChatServerError, match="秘密"):
        asyncio.run(exercise())
