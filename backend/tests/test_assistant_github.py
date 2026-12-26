"""目的: GitHub の認証を箱へ渡さず clone・push・PR を扱う。根拠: 2026-12-22 OpenCode・Nexarch の依頼。"""
import asyncio
import json
import secrets
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from app.commander import leader_mcp, team_runner
from app.integrations.opencode import provider
from app.maintenance import github_bridge


def test_host_only_credential_and_revocation(tmp_path, monkeypatch):
    settings = tmp_path / "settings.json"
    seen = []
    host_token = secrets.token_hex(16)

    async def fake_token():
        return host_token

    def upstream(request):
        seen.append(request)
        return httpx.Response(201, json={"number": 42}, headers={"set-cookie": "private", "location": "https://example.org"})

    monkeypatch.setattr(github_bridge, "credential", fake_token)
    monkeypatch.setattr(github_bridge.egress, "guarded_transport", lambda policy: httpx.MockTransport(upstream))
    client = TestClient(github_bridge.create_app(settings))
    url = "https://api.github.com/repos/user/repo/pulls"
    assert client.post(url).status_code == 403
    settings.write_text('{"github_box":true}')
    result = client.post(url, json={"title": "new"}, headers={"authorization": "token box", "cookie": "abc"})
    assert result.status_code == 201 and result.json()["number"] == 42
    assert "set-cookie" not in result.headers and "location" not in result.headers
    assert seen[-1].headers["authorization"] == f"Bearer {host_token}" and "cookie" not in seen[-1].headers
    assert json.loads(seen[-1].content) == {"title": "new"}
    for action in ("git-upload-pack", "git-receive-pack"):
        response = client.post("http://github.com/user/repo.git/" + action, content=b"pack")
        assert response.status_code == 201
        assert seen[-1].url.scheme == "https" and seen[-1].headers["authorization"].startswith("Basic ")
        assert seen[-1].content == b"pack"
    for blocked in ("https://example.org/", "https://api.github.com.evil.org/user", "https://github.com/login",
                    "https://api.github.com/repos/user/repo/actions/secrets", "https://api.github.com/user/keys"):
        assert client.get(blocked).status_code == 403
    assert client.delete("https://api.github.com/repos/user/repo").status_code == 403
    settings.write_text('{"github_cli":true,"github_box":false}')
    assert client.get(url).status_code == 403 and len(seen) == 3


@pytest.mark.parametrize("enabled,gate,allowed,expected", [(False, False, True, False), (True, True, True, False),
                                                           (True, False, False, False), (True, False, True, True)])
def test_github_skill_and_link(monkeypatch, tmp_path, enabled, gate, allowed, expected):
    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path)
    monkeypatch.setattr(provider, "isolation_mode", lambda: "box")
    monkeypatch.setattr(provider, "is_gateway_url", lambda url: True)
    monkeypatch.setattr(provider, "_github_admin", lambda owner: True)
    provider.save_workflow({"github_box": enabled, "github_cli": True})
    config = provider._runtime_config("gh", "http://127.0.0.1:1/api/v1/llm/v1", "auto",
                                      egress_gate=gate, allow_github=allowed)
    link = provider._BOX_LINKS.pop(str(config))
    assert link.github is expected
    payload = json.loads((config / "opencode/opencode.json").read_text())
    assert any(Path(p).name == "github" for p in payload.get("skills", [])) is expected
    env = provider.github_box_env(tmp_path, "/usr/bin")
    assert "GH_TOKEN" not in env and "GITHUB_TOKEN" not in env
    assert (Path(env["GIT_EXEC_PATH"]) / "git-remote-https").is_file()


def test_nexarch_closed_team(monkeypatch):
    for team, allowed in [({"local_only": True, "data_class": "dev"}, False), ({"data_class": ""}, False), ({"data_class": "protected"}, False),
                          ({"data_class": "dev"}, True)]:
        monkeypatch.setattr(leader_mcp, "_read", lambda team_id: team)
        assert team_runner._github_allowed({"team": "t1"}) is allowed


def test_workflow_api_for_admin_only(admin_client, monkeypatch, tmp_path):
    from app.database import SessionLocal
    from app.models import User

    monkeypatch.setattr(provider, "_integration_dir", lambda: tmp_path)
    with SessionLocal() as db:
        admin = db.query(User).filter_by(username="admin").one()
        assert provider._github_admin(admin.id)
        assert not provider._github_admin(None) and not provider._github_admin(-1)
    from fastapi import FastAPI
    from app.integrations.opencode.router import router

    # テスト本体はオプション機能を起動しないので、専用アプリへ実際のルーターを載せる。
    api = FastAPI()
    api.include_router(router, prefix="/api/v1")
    url = "/api/v1/opencode/workflow"
    client = TestClient(api)
    assert client.put(url, json={"github_box": True}).status_code in (401, 403)
    client.cookies.update(admin_client.cookies)
    result = client.put(url, json={"github_box": True}, headers={"X-Requested-With": "ControlDeck"})
    assert result.status_code == 200
    assert result.json()["github_box"] and not result.json()["github_cli"]
    assert client.get(url).json()["github_box"]


def test_a_slow_gh_is_left_to_finish(tmp_path, monkeypatch):
    """gh は期限の近いトークンを入れ替えてから返すことがあり、途中で止めるとログインを失う（gh 2.108 の `gh auth token --help`）。"""
    log = tmp_path / "log"
    fake = tmp_path / "gh"
    fake.write_text(f"#!/bin/sh\necho start >> {log}\n/bin/sleep 1\necho saved >> {log}\necho new-token\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(github_bridge, "_asking", None)
    monkeypatch.setattr(github_bridge, "WAIT", 0.2)

    async def scene():
        for _ in range(2):
            with pytest.raises(TimeoutError):
                await github_bridge.credential()
        monkeypatch.setattr(github_bridge, "WAIT", 10)
        assert await github_bridge.credential() == "new-token"

    asyncio.run(scene())
    assert log.read_text().split() == ["start", "saved"], "途中で止めず、重ねて動かさない"
