"""手元からの呼び出しだけ資格情報を省く。外から名乗れないことを確かめる。"""

from __future__ import annotations

import pytest
from fastapi import Request

from app.security.localhost import is_loopback


def _request(host: str | None, headers: dict[str, str] | None = None, version: str = "1.1") -> Request:
    raw = [(k.lower().encode(), v.encode()) for k, v in {"Host": "127.0.0.1:8000", **(headers or {})}.items()]
    scope = {
        "type": "http", "method": "GET", "path": "/", "headers": raw, "http_version": version,
        "client": None if host is None else (host, 40000),
    }
    return Request(scope)


HEADER = {"X-Requested-With": "ControlDeck"}


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "127.0.0.5"])
def test_loopback_addresses_with_the_client_header_are_local(host):
    assert is_loopback(_request(host, HEADER)) is True


@pytest.mark.parametrize("host", ["100.64.0.9", "192.168.1.10", "10.0.0.2", "8.8.8.8"])
def test_addresses_reachable_from_outside_are_never_local(host):
    # 0.0.0.0 待受なので tailnet や LAN からも届く。ここを取り違えると全部開く。
    assert is_loopback(_request(host, HEADER)) is False


def test_the_client_header_is_required():
    # 仕込まれた頁が 127.0.0.1 を叩く手を塞ぐ。素の form や img では付けられない。
    assert is_loopback(_request("127.0.0.1")) is False
    assert is_loopback(_request("127.0.0.1", {"X-Requested-With": "XMLHttpRequest"})) is False


def test_forwarded_headers_cannot_claim_to_be_local():
    spoofed = {**HEADER, "X-Forwarded-For": "127.0.0.1", "X-Real-IP": "127.0.0.1"}
    assert is_loopback(_request("100.64.0.9", spoofed)) is False


@pytest.mark.parametrize("name", ["X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "Forwarded", "X-Real-IP", "Via",
                                  "Tailscale-User-Login", "CF-Connecting-IP", "X-Forwarded", "X-Forwarded-Client-Cert", "CF-Ray", "CF-Visitor",
                                  "X-Client-IP", "Client-IP", "True-Client-IP", "X-Cluster-Client-IP", "X-Original-Forwarded-For", "X-Original-URL",
                                  "X-Original-Host", "X-Real-Port", "X-Remote-Addr", "Remote-User", "X-Envoy-External-Address", "X-Amzn-Trace-Id",
                                  "X-Azure-ClientIP", "X-ARR-LOG-ID", "Fastly-Client-IP", "Fly-Client-IP", "X-Vercel-Forwarded-For", "CDN-Loop",
                                  "X-ProxyUser-Ip", "Max-Forwards", "X-Scheme", "Ngrok-Trace-Id"])
def test_a_relay_on_this_machine_does_not_make_outside_requests_local(name):
    """目的: 同じ機械の中継を通った外からの要求を、手元とみなさない。
    根拠: 2026-12-23 に再現（接続元が 127.0.0.1 になるので、固定の header を付けるだけで API キー無しで LLM を使えた）。"""
    assert is_loopback(_request("127.0.0.1", {**HEADER, "Host": "127.0.0.1:8000", name: "x"})) is False


@pytest.mark.parametrize("host, local", [
    ("127.0.0.1:8000", True), ("localhost:8000", True), ("[::1]:8000", True), ("LOCALHOST", True), ("127.0.0.1", True),
    ("evil.example:8000", False), ("box.tail.example", False), ("127.0.0.1.evil.example", False), ("192.168.1.2:8000", False),
    ("localhost.evil.example", False), ("", False), ("[bad", False),
])
def test_only_requests_addressed_to_loopback_names_are_local(host, local):
    """目的: 名前の向き先を 127.0.0.1 に変える頁（DNS rebinding）と、header を足さない中継を塞ぐ。評価: Host が loopback の名前だけ手元。"""
    assert is_loopback(_request("127.0.0.1", {**HEADER, "Host": host})) is local


def test_an_old_http_version_or_a_missing_host_is_not_local():
    """目的: header を足さない設定の中継（長く nginx の既定だった形: HTTP/1.0・Host は中継先の名前）を、手元とみなさない。"""
    assert is_loopback(_request("127.0.0.1", HEADER, "1.0")) is False
    bare = _request("127.0.0.1", HEADER)
    bare.scope["headers"] = [item for item in bare.scope["headers"] if item[0] != b"host"]
    assert is_loopback(Request(bare.scope)) is False


def test_every_client_we_ship_speaks_http_1_1():
    """HTTP/1.0 を手元とみなさない決まりが、自分の呼び手（httpx・urllib・curl・node）を締め出さない。箱の中継は中身を変えずに渡すか httpx を使う。"""
    import shutil
    import socket
    import subprocess
    import threading
    import urllib.request

    import httpx

    seen: list[bytes] = []
    server = socket.create_server(("127.0.0.1", 0))
    url = f"http://127.0.0.1:{server.getsockname()[1]}/"

    def answer() -> None:
        while True:
            try:
                peer, _ = server.accept()
            except OSError:
                return
            with peer:
                seen.append(peer.recv(65536).split(b"\r\n")[0])
                peer.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")

    threading.Thread(target=answer, daemon=True).start()
    try:
        httpx.get(url, trust_env=False)
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=5).read()
        tools = [["curl", "-s", "--noproxy", "*", url], ["node", "-e", f"fetch('{url}').then(r => r.text())"]]
        tools = [argv for argv in tools if shutil.which(argv[0])]
        for argv in tools:
            subprocess.run(argv, check=True, capture_output=True, timeout=30)
    finally:
        server.close()
    assert len(seen) == 2 + len(tools) and all(line.endswith(b" HTTP/1.1") for line in seen), seen


def test_a_request_without_a_peer_address_is_not_local():
    assert is_loopback(_request(None, HEADER)) is False
    assert is_loopback(_request("not-an-address", HEADER)) is False


def test_llm_gateway_needs_no_key_from_this_machine_but_still_does_from_outside():
    from fastapi import HTTPException

    from app.models_mgmt import gateway

    gateway._authorize(_request("127.0.0.1", HEADER))  # 例外が出ないこと

    with pytest.raises(HTTPException) as outside:
        gateway._authorize(_request("100.64.0.9", HEADER))
    assert outside.value.status_code in (401, 503)


def test_expired_mcp_token_is_refused_even_from_this_machine():
    """目的: 期限切れの MCP token は loopback からでも通さない。根拠: 漏れた古い token が永続的に使える
    （2026-11-29 全体の監査 §1.3）。長い session は橋・中継が token を更新し続ける（別の試験）。"""
    import time

    from fastapi import HTTPException

    from app.addons import agent_mcp, tokens

    token = tokens.issue(
        "control-deck", subject="opencode:tui-1", kind="agent-mcp",
        actor_user_id=1, ttl_seconds=1,
    )
    # 署名の検証としては期限切れが弾かれる（allow_expired の既定は False）
    with pytest.raises(tokens.AddonTokenError):
        tokens.verify(token, addon_id="control-deck", kind="agent-mcp",
                      max_ttl_seconds=agent_mcp.MCP_TOKEN_TTL_SECONDS, now=int(time.time()) + 5)
    # エンドポイントの入口（loopback＋固定ヘッダ）でも通らない
    import app.addons.agent_mcp as module

    real_time = time.time
    time.time = lambda: real_time() + 5
    try:
        with pytest.raises(HTTPException) as refused:
            module._bearer_user(f"Bearer {token}", None, _request("127.0.0.1", HEADER))
    finally:
        time.time = real_time
    assert refused.value.status_code == 401


def test_a_tampered_token_is_refused_even_from_this_machine():
    """期限を見ないだけで、署名を見ないわけではない。"""
    from app.addons import agent_mcp, tokens

    token = tokens.issue(
        "control-deck", subject="opencode:tui-1", kind="agent-mcp",
        actor_user_id=1, ttl_seconds=60,
    )
    body, _, signature = token.partition(".")
    with pytest.raises(tokens.AddonTokenError):
        tokens.verify(
            f"{body}x.{signature}", addon_id="control-deck", kind="agent-mcp",
            max_ttl_seconds=agent_mcp.MCP_TOKEN_TTL_SECONDS, allow_expired=True,
        )


@pytest.mark.parametrize("host", ["evil@127.0.0.1:8000", "evil.example/@127.0.0.1", "127.0.0.1/evil.example", "127.0.0.1:8000/", "127.0.0.1?x", "127.0.0.1#x", "127.0.0.1\\evil",
                                  "127.0.0.1, evil.example", "127.0.0.1 evil", "127.0.0.1:80:80", "127.0.0.1:x", "[::1]evil", "127.0.0.1\t"])
def test_a_host_that_is_not_just_a_name_and_a_port_is_not_local(host):
    """目的: Host の読み方が中継とこちらでずれる書き方を、手元とみなさない。根拠: 2026-12-23 の再評価（@ と / を含む値の後ろ半分を宛先と読んでいた）。"""
    assert is_loopback(_request("127.0.0.1", {**HEADER, "Host": host})) is False


def test_two_hosts_are_not_local():
    """目的: Host が 2 つある要求で、都合のよい方だけを見ない。"""
    for first, second in ((b"127.0.0.1", b"evil.example"), (b"evil.example", b"127.0.0.1"), (b"127.0.0.1", b"127.0.0.1")):
        request = _request("127.0.0.1", HEADER)
        request.scope["headers"] = [(b"host", first), (b"host", second), *(item for item in request.scope["headers"] if item[0] != b"host")]
        assert is_loopback(Request(request.scope)) is False


@pytest.mark.parametrize("name", ["X_Forwarded_For", "x_real_ip", "Client_IP", "CF_Connecting_IP", "X-Forwarded_For", "True_Client_IP", "Remote_User", "x.forwarded.for"])
def test_relay_headers_spelled_with_other_marks_are_seen(name):
    """目的: 下線で書いた中継の header も見る（下線とハイフンを同じ名前として渡す中継がある）。"""
    assert is_loopback(_request("127.0.0.1", {**HEADER, name: "x"})) is False


def test_the_client_header_given_twice_is_not_local():
    request = _request("127.0.0.1", HEADER)
    request.scope["headers"] = [*request.scope["headers"], (b"x-requested-with", b"x")]
    assert is_loopback(Request(request.scope)) is False
