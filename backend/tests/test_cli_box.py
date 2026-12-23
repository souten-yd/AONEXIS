"""CLI の箱（Nexarch・AI アシスタントから開く Claude・Codex を、ネットワークの無い podman で動かす。2026-11-30）。

目的と根拠: 利用者の決定（2026-11-29）。①外への通信は許可した宛先だけ ②守る資料（data 全体・patents・standards・Noesis の金庫）は
クラウドの CLI の箱に見せない ③秘密（~/.ssh・gh の token・ゲートウェイの鍵）は置かない ④API キーは使わない（定額のログインだけ）。
- egress_proxy: CONNECT の宛先ホストで許可リスト（CLI の種類ごと）。許可外・IP 直指定・443 以外・平文 HTTP・
  公開でない名前の解決結果は断って記録する（実機で example.com が届かないことは real_cli_box の試験）。
- cli_box.guard: 守る場所を含む・守る場所の中のマウントは起動しない。
- ログインの写し: 定額のログインのファイルだけ。API キーの類は写さない。箱で更新されたトークンは元へ書き戻す（壊れた写しでは戻さない）。
- 箱の argv: --network none・data と ~/.ssh が無い・環境に鍵が無い（実機の podman は real_cli_box）。
- sandbox_gateway: リーダーの口（mcp_api・any_tool）を中継できる。
"""
import asyncio
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.maintenance import cli_box, egress_proxy, sandbox_gateway as gw
from tests.test_sandbox_gateway import _resp


# ---------------------------------------------------------------- egress proxy（判定）

@pytest.mark.parametrize("profile,target,ok,reason", [
    ("claude", "api.anthropic.com:443", True, "allowed"),
    ("claude", "API.Anthropic.com.:443", True, "allowed"),
    ("claude", "example.com:443", False, "host-not-allowed"),
    ("claude", "statsig.anthropic.com:443", False, "host-not-allowed"),     # 計測は許さない
    ("claude", "api.anthropic.com:80", False, "port-not-allowed"),
    ("claude", "api.anthropic.com.evil.com:443", False, "host-not-allowed"),  # 接尾辞の取り違え
    ("claude", "1.1.1.1:443", False, "bad-target"),                         # IP 直指定
    ("claude", "[::1]:443", False, "bad-target"),
    ("claude", "api.anthropic.com", False, "bad-target"),
    ("claude", "chatgpt.com:443", False, "host-not-allowed"),               # 他の CLI の宛先は許さない
    ("codex", "chatgpt.com:443", True, "allowed"),
    ("codex", "api.openai.com:443", True, "allowed"),
    ("codex", "api.anthropic.com:443", False, "host-not-allowed"),
    ("opencode", "opencode.ai:443", True, "allowed"),
    ("nope", "opencode.ai:443", False, "unknown-profile"),
])
def test_egress_decision(profile, target, ok, reason):
    assert egress_proxy.decide(profile, target)[:2] == (ok, reason)


def test_only_public_addresses_are_dialled():
    def info(address):
        return [(2, 1, 6, "", (address, 443))]
    assert egress_proxy.public_addresses(info("160.79.104.10")) == ["160.79.104.10"]
    for bad in ("127.0.0.1", "192.168.68.1", "10.0.0.5", "169.254.169.254", "0.0.0.0", "::1", "fe80::1"):
        assert egress_proxy.public_addresses(info(bad)) == [], bad
    # 1 つでも公開でなければ全部を信じない（許可した名前が LAN を指す DNS の書き換え）
    assert egress_proxy.public_addresses(info("160.79.104.10") + info("192.168.1.1")) == []


def _proxy_roundtrip(tmp_path, socket_dir, requests, *, resolver, profile="claude"):
    """UDS の proxy を起こして、生のリクエストを送り、最初の行を返す。許可した宛先の先は偽のサーバー。"""
    async def run():
        log = tmp_path / "denied.jsonl"
        server = await egress_proxy.serve(profile, uds=socket_dir / "e.sock", log=log, resolver=resolver)
        answers = []
        async with server:
            for raw in requests:
                reader, writer = await asyncio.open_unix_connection(str(socket_dir / "e.sock"))
                writer.write(raw)
                await writer.drain()
                answers.append((await asyncio.wait_for(reader.readline(), 5)).decode().strip())
                writer.close()
        return answers, server.recorder, log
    return asyncio.run(run())


def test_proxy_denies_and_records_everything_outside_the_list(tmp_path, socket_dir):
    async def resolver(host, port):
        return [(2, 1, 6, "", ("192.168.68.1" if host == "claude.ai" else "93.184.216.34", port))]
    answers, recorder, log = _proxy_roundtrip(tmp_path, socket_dir, [
        b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
        b"GET http://api.anthropic.com/ HTTP/1.1\r\nHost: api.anthropic.com\r\n\r\n",     # 平文の HTTP
        b"CONNECT api.anthropic.com:22 HTTP/1.1\r\n\r\n",
        b"CONNECT 8.8.8.8:443 HTTP/1.1\r\n\r\n",
        b"CONNECT claude.ai:443 HTTP/1.1\r\n\r\n",                                       # 許可した名前が LAN を指す
    ], resolver=resolver)
    assert all("403" in a for a in answers), answers
    rows = [json.loads(x) for x in log.read_text().splitlines()]
    assert [r["reason"] for r in rows] == ["host-not-allowed", "not-connect", "port-not-allowed", "bad-target", "non-public-address"]
    assert recorder.denied == 5 and recorder.allowed == 0 and oct(log.stat().st_mode & 0o777) == "0o600"


def test_proxy_passes_an_allowed_host_through_without_looking_inside(tmp_path, socket_dir):
    async def run():
        received = []

        async def origin(reader, writer):
            received.append(await reader.read(5))
            writer.write(b"pong")
            await writer.drain()
            writer.close()
        srv = await asyncio.start_server(origin, "127.0.0.1", 0)
        port = srv.sockets[0].getsockname()[1]
        # 試験の間だけ、公開アドレスの判定を通す（実際の宛先は手元のサーバー）
        original = egress_proxy.public_addresses
        egress_proxy.public_addresses = lambda infos: ["127.0.0.1"]
        egress_proxy.ALLOWED_PORTS = frozenset({443, port})
        try:
            async def resolver(host, p):
                return [(2, 1, 6, "", ("127.0.0.1", p))]
            server = await egress_proxy.serve("claude", uds=socket_dir / "e.sock", resolver=resolver)
            async with server:
                reader, writer = await asyncio.open_unix_connection(str(socket_dir / "e.sock"))
                writer.write(f"CONNECT api.anthropic.com:{port} HTTP/1.1\r\n\r\n".encode())
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
                writer.write(b"hello")
                body = await asyncio.wait_for(reader.read(10), 5)
                writer.close()
        finally:
            egress_proxy.public_addresses = original
            egress_proxy.ALLOWED_PORTS = frozenset({443})
            srv.close()
        return head, body, received
    head, body, received = asyncio.run(run())
    assert b"200" in head and body == b"pong" and received == [b"hello"]


def test_each_cli_profile_lists_only_login_and_api_hosts():
    # 計測・エラー送信の宛先は許可リストに入れない（箱の環境で出させない）
    every = set().union(*egress_proxy.PROFILES.values())
    assert not any("statsig" in h or "sentry" in h or "segment" in h or "mcp-proxy" in h for h in every)
    assert all("*" not in h for h in every)


# ---------------------------------------------------------------- 守る場所の検査

def test_guard_refuses_protected_places(tmp_path, monkeypatch):
    from app.config import data_dir

    data = Path(data_dir())
    ok = tmp_path / "work"
    ok.mkdir()
    cli_box.guard([ok], allowed=[])                                    # 作業場は通る
    for bad in (data, data / "knowledge", Path.home() / ".ssh", Path.home() / ".config" / "gh", data.parent):
        with pytest.raises(cli_box.BoxError):
            cli_box.guard([bad], allowed=[])                           # 守る場所そのもの・その中・それを含む親
    # 実行ごとの置き場（data の中）は、その場所だけ通る
    run = data / "sandboxes" / ".cli" / "abc"
    cli_box.guard([run / "home"], allowed=[run])
    with pytest.raises(cli_box.BoxError):
        cli_box.guard([data / "sandboxes" / ".cli"], allowed=[run])


# ---------------------------------------------------------------- ログインの写し

def test_stage_login_copies_only_subscription_login_files(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / ".credentials.json").write_text('{"claudeAiOauth":{"accessToken":"a"}}')
    (source / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "x@example.com"}, "projects": {"/x": {}},
                                                     "mcpServers": {"s": {"env": {"TOKEN": "secret"}}}}))
    (source / "settings.json").write_text('{"apiKeyHelper":"x"}')
    (source / "history.jsonl").write_text("private")
    config = tmp_path / "box" / ".claude"
    cli_box.stage_login("claude", source, config, {"CLAUDE_CONFIG_DIR": str(source)})
    assert sorted(p.name for p in config.iterdir()) == [".claude.json", ".credentials.json"]
    state = json.loads((config / ".claude.json").read_text())
    assert set(state) == {"oauthAccount", "hasCompletedOnboarding"}          # 履歴・MCP の設定（token を含みうる）は写さない
    assert oct((config / ".credentials.json").stat().st_mode & 0o777) == "0o600"
    codex_src, codex_cfg = tmp_path / "c", tmp_path / "box" / ".codex"
    codex_src.mkdir()
    (codex_src / "auth.json").write_text('{"tokens":{}}')
    (codex_src / "config.toml").write_text("x")
    cli_box.stage_login("codex", codex_src, codex_cfg, {"CODEX_HOME": str(codex_src)})
    assert [p.name for p in codex_cfg.iterdir()] == ["auth.json"]


def test_refreshed_login_is_written_back_but_a_broken_copy_is_not(tmp_path):
    source, config = tmp_path / "s", tmp_path / "c"
    source.mkdir()
    config.mkdir()
    (source / "auth.json").write_text('{"tokens":{"refresh":"old"}}')
    (config / "auth.json").write_text('{"tokens":{"refresh":"old"}}')
    assert cli_box.write_back_login("codex", source, config) is False       # 変わっていない
    (config / "auth.json").write_text('{"tokens":{"refresh":"new"}}')
    assert cli_box.write_back_login("codex", source, config) is True
    assert json.loads((source / "auth.json").read_text())["tokens"]["refresh"] == "new"
    assert oct((source / "auth.json").stat().st_mode & 0o777) == "0o600"
    (config / "auth.json").write_text("{broken")
    assert cli_box.write_back_login("codex", source, config) is False
    assert json.loads((source / "auth.json").read_text())["tokens"]["refresh"] == "new"


# ---------------------------------------------------------------- 中継: リーダーの口

def test_relay_can_carry_the_leader_mcp_api_and_any_tool():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.headers.get("authorization")))
        return _resp(200, [json.dumps({"tools": [{"name": "plan"}, {"name": "finish"}]}).encode()],
                     {"content-type": "application/json"})
    api = "/api/v1/commander/leader-mcp"
    app = gw.create_app(name="leader", upstream="http://prod.invalid", transport=httpx.MockTransport(handler),
                        mcp_token="REAL", allow_llm=False, mcp_api=api, any_tool=True)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://relay") as client:
            listed = await client.get(f"{api}/tools", headers={"authorization": "Bearer box"})
            called = await client.post(f"{api}/call", json={"name": "plan", "arguments": {}}, headers={"authorization": "Bearer box"})
            other = await client.post("/api/v1/addons/agent-mcp/call", json={"name": "control_deck.report"})
            llm = await client.get("/api/v1/llm/v1/models")
        return listed, called, other, llm
    listed, called, other, llm = asyncio.run(go())
    assert [t["name"] for t in listed.json()["tools"]] == ["plan", "finish"] and called.status_code == 200
    assert all(auth == "Bearer REAL" for _m, _p, auth in seen)               # 箱から来た token は捨てて付け替える
    assert other.status_code == 403 and llm.status_code == 403               # リーダーの口以外・LLM は通さない


# ---------------------------------------------------------------- 実機の podman（箱の中身）

real = pytest.mark.real_cli_box
needs_podman = pytest.mark.skipif(not shutil.which("podman") or not shutil.which("systemd-run"), reason="podman・systemd が必要")


@real
@needs_podman
def test_real_box_has_no_network_no_data_no_secrets(tmp_path, monkeypatch):
    """実機: 箱に直接の外向きが無く、許可した宛先だけに届き、data・~/.ssh・環境の鍵が見えない。"""
    from app.config import data_dir

    monkeypatch.setenv("ANTHROPIC_API_KEY", "leak-canary-value")
    monkeypatch.setenv("OPENAI_API_KEY", "leak-canary-value")
    work = Path(os.environ.get("CLI_BOX_TEST_WORK") or tmp_path / "work")
    work.mkdir(parents=True, exist_ok=True)
    (tmp_path / "work" / ".keep").touch()
    # 試験では systemd-run が身代わりなので、許可リストの proxy は手で起こす（本物のコードそのもの）
    sock = cli_box.egress_dir() / "claude" / "test.sock"
    sock.parent.mkdir(parents=True, exist_ok=True)
    proxy = subprocess.Popen([sys.executable, "-m", "app.maintenance.egress_proxy", "--profile", "claude", "--uds", str(sock),
                              "--log", str(tmp_path / "denied.jsonl")], cwd=Path(cli_box.__file__).resolve().parents[2])
    for _ in range(50):
        if sock.exists():
            break
        import time as _t
        _t.sleep(0.1)
    monkeypatch.setattr(cli_box, "ensure_egress", lambda profile: sock)
    run = cli_box.Run("claude", work, account_env=None)
    probe = run.sock_dir / "probe.py"
    probe.write_text(r'''
import os, socket, sys
out = {}
def connect(host, port):
    try:
        socket.create_connection((host, port), 3).close(); return "OPEN"
    except OSError as exc:
        return "closed"
out["direct_internet"] = connect("1.1.1.1", 443)
out["direct_lan_gateway"] = connect("192.168.68.1", 80)
out["host_loopback_gateway"] = connect("127.0.0.1", 8765)
def via_proxy(host):
    s = socket.create_connection(("127.0.0.1", 3128), 5)
    s.sendall(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
    return s.recv(100).split(b"\r\n")[0].decode()
out["proxy_allowed"] = via_proxy("api.anthropic.com")
out["proxy_example"] = via_proxy("example.com")
out["env_keys"] = sorted(k for k in os.environ if "KEY" in k or "TOKEN" in k or "SECRET" in k)
out["sees"] = {p: os.path.exists(p) for p in sys.argv[2:]}
out["data_children"] = sorted(os.listdir(sys.argv[1])) if os.path.isdir(sys.argv[1]) else None   # 実行の置き場へ着く道の空の親だけのはず
import json; print(json.dumps(out))
''')
    exe = "/usr/bin/python3"
    watch = [str(data_dir() / "knowledge"), str(data_dir() / "secret.key"), str(Path.home() / ".ssh"), str(Path.home() / ".config" / "gh"), str(Path.home() / ".claude"),
             str(Path.home() / ".codex"), str(data_dir() / "knowledge")]
    argv, env, cleanup = run.finish([exe, str(probe), str(data_dir()), *watch], exe=exe)
    try:
        assert "--network" in argv and argv[argv.index("--network") + 1] == "none" and "host" not in argv[argv.index("--network"):][:2]
        mounts = cli_box.mount_summary(argv)
        for protected in cli_box.protected_paths():
            assert not any(Path(m) == protected or protected in Path(m).parents for m in mounts if not str(m).startswith(str(run.dir)) and "/.egress/" not in m), protected
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=120, check=False)
        assert done.returncode == 0, done.stderr[-500:]
        result = json.loads(done.stdout.strip().splitlines()[-1])
    finally:
        cleanup()
        proxy.terminate()
        try:
            proxy.wait(timeout=10)       # 止めた後を回収する（残すと試験の後に proxy が残る。2026-12-01）
        except subprocess.TimeoutExpired:
            proxy.kill()
            proxy.wait(timeout=5)
    assert result["direct_internet"] == "closed" and result["direct_lan_gateway"] == "closed" and result["host_loopback_gateway"] == "closed"
    assert "200" in result["proxy_allowed"] and "403" in result["proxy_example"]
    assert result["env_keys"] == [] , result["env_keys"]
    assert not any(result["sees"].values()), result["sees"]
    assert set(result["data_children"] or []) <= {"sandboxes"}, result["data_children"]
    assert not run.dir.exists()


# ---------------------------------------------------------------- AI アシスタントの OpenCode の箱（pod と中継）

def test_assistant_box_config_holds_no_gateway_key_and_launches_in_a_pod(tmp_path, monkeypatch):
    """目的: AI アシスタントの OpenCode の箱が `--network host` でなく pod で動き、設定に鍵・本物の token を置かないこと。
    根拠: 箱から本番のゲートウェイ（loopback は鍵なしで通る）・MCP へ直に届き、設定に平文の鍵があった（2026-11-29 監査 2）。"""
    from app.integrations.opencode import provider as op

    monkeypatch.setattr(op, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(op, "_skill_paths", lambda *a, **k: [])
    monkeypatch.setattr(op, "_model_limits", lambda model: {})
    monkeypatch.setattr(op, "isolation_mode", lambda: "box")
    monkeypatch.setattr(op, "is_gateway_url", lambda url: True)
    from app.models_mgmt import gateway

    monkeypatch.setattr(gateway, "get_api_key", lambda create=False: "GATEWAY-SECRET-KEY")      # 付けるかの判定は本物を通す
    config = op._runtime_config("assistant-1", "http://127.0.0.1:8765/api/v1/llm/v1", "auto", owner_user_id=7)
    text = (config / "opencode" / "opencode.json").read_text(encoding="utf-8")
    link = op._BOX_LINKS[str(config)]
    assert "GATEWAY-SECRET-KEY" not in text and ":8765" not in text            # 本番のポートも鍵も箱の設定に無い
    assert f"127.0.0.1:{link.relay_port}/api/v1/llm/v1" in text and f"127.0.0.1:{link.relay_port}/api/v1/addons/agent-mcp" in text
    assert link.mcp_token and link.mcp_token not in text and '"CONTROL_DECK_ADDON_MCP_TOKEN": "box"' in text
    # 起動: pod の中（host network ではない）。会話サーバーは serve のポートを公開する
    started = []
    monkeypatch.setattr(cli_box, "start_assistant", lambda l, serve_port=None, **kw: started.append((l, serve_port)) or "cd-asst-x")
    project = tmp_path / "proj"
    project.mkdir()
    argv, _env = op._launch("v2", ["/x/opencode", "serve", "--hostname", "127.0.0.1", "--port", "19555"], project, config, interactive=False)
    assert argv[argv.index("--pod") + 1] == "cd-asst-x" and "host" not in argv and "--network" not in argv
    assert started == [(link, 19555)]
    # 箱へ見せないもの: data 全体・~/.ssh・gh
    mounts = cli_box.mount_summary(argv)
    assert not any(m in {str(Path.home() / ".ssh"), str(Path.home() / ".config" / "gh")} for m in mounts)
    stopped = []
    monkeypatch.setattr(cli_box, "stop_assistant", lambda name: stopped.append(name))
    op._discard_runtime_config("v2", config)
    assert stopped == [cli_box.assistant_name(config)] and str(config) not in op._BOX_LINKS


def test_assistant_keeps_host_network_only_for_what_the_relay_cannot_carry(tmp_path, monkeypatch):
    """チームリーダー（別の MCP の口）・ゲートウェイ以外の直結のエンドポイントは中継に載らないので、箱の link を作らない（従来どおり）。"""
    from app.integrations.opencode import provider as op

    monkeypatch.setattr(op, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(op, "_skill_paths", lambda *a, **k: [])
    monkeypatch.setattr(op, "_model_limits", lambda model: {})
    monkeypatch.setattr(op, "isolation_mode", lambda: "box")
    monkeypatch.setattr(op, "is_gateway_url", lambda url: url.startswith("http://127.0.0.1:8765"))
    leader = op._runtime_config("leader-1", "http://127.0.0.1:8765/api/v1/llm/v1", "auto", extra_mcp={"nexarch_team": {"type": "local"}})
    direct = op._runtime_config("direct-1", "http://127.0.0.1:9000/v1", "auto")
    assert str(leader) not in op._BOX_LINKS and str(direct) not in op._BOX_LINKS


def test_assistant_pod_network_is_direct_by_default_and_only_the_gate_when_asked():
    """目的: pod の外向きの指定。既定（切）は今のまま（中継の `-T` だけ・外へは直接）、関所の設定のときだけ外向きの送り元を
    loopback に縛り（`-o 127.0.0.1`）、関所の 1 ポートを `-T` で足す。
    根拠: 2026-12-02 実機（podman 4.9.3・pasta）で `-o 127.0.0.1` だと 1.1.1.1・LAN・UDP の DNS へ届かず、-T と -p は生きた（docs/ISSUES.md）。"""
    assert cli_box.assistant_network(18900) == "pasta:-T,18900"
    assert cli_box.assistant_network(18900, 18901) == "pasta:-T,18900,-T,18901,-o,127.0.0.1"


def test_pod_egress_gate_setting_is_off_by_default_and_puts_the_proxy_into_the_box_env(tmp_path, monkeypatch):
    """目的: 設定 pod_egress_gate は既定で切。入にしたとき、箱の環境に関所（HTTPS_PROXY）が入り、ControlDeck の中継は直に使う。
    根拠: 利用者の決定（2026-12-02）。切り替えは利用者の判断なので既定は今のまま。"""
    from app.integrations.opencode import provider as op

    assert op.DEFAULT_SETTINGS["pod_egress_gate"] is False
    monkeypatch.setattr(op, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(op, "_skill_paths", lambda *a, **k: [])
    monkeypatch.setattr(op, "_model_limits", lambda model: {})
    monkeypatch.setattr(op, "isolation_mode", lambda: "box")
    monkeypatch.setattr(op, "is_gateway_url", lambda url: True)
    monkeypatch.setattr(op, "_api_key_for", lambda url: "sk-no-key")
    config = op._runtime_config("assistant-gate", "http://127.0.0.1:8765/api/v1/llm/v1", "auto", owner_user_id=7)
    seen = {}

    def fake_start(link, serve_port=None, **kw):
        seen["gate"] = kw.get("gate")
        link.egress_port = 19777 if kw.get("gate") else 0
        return "cd-asst-x"

    monkeypatch.setattr(cli_box, "start_assistant", fake_start)
    monkeypatch.setattr(op, "get_settings", lambda: {**op.DEFAULT_SETTINGS, "pod_egress_gate": True})
    project = tmp_path / "proj"
    project.mkdir()
    argv, _env = op._launch("v2", ["/x/opencode", "serve", "--port", "19556"], project, config, interactive=False)
    assert seen["gate"] is True
    text = " ".join(argv)
    assert "HTTPS_PROXY=http://127.0.0.1:19777" in text and "NO_PROXY=127.0.0.1,localhost" in text
    assert "OPENCODE_DISABLE_MODELS_FETCH=1" in text      # 許可リスト外の取得を試みて断られ続けない
