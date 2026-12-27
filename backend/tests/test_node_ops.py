"""推論ノードの代理（node-agent）の遠隔の操作と、約束（ControlDeckNode の CONTRACT.md）どおりに ControlDeck 側が動くかの試験。

目的: ペア済みでないノード・鍵違い・証明書違いへは操作を送らない／断る。決まった操作（電源・更新・戻し・ログ・診断・モデル）だけを
  約束の形で送り、代理の断り（ゲーム中・配信中）をそのまま利用者へ返す。出来事を拾って掲示板（送り箱）と通知へ出し、位置を覚える。
  使われていないノードの自動の眠りは can_suspend・wol・ペア済みのときだけ。./deck.sh node の命令が正しい口を呼ぶ。selftest がノードの異常を出す。
評価: 偽の代理（127.0.0.1 の HTTP。約束の見本 tests/fixtures/node_agent_contract.json を返す）へ本物の nodes.http_client で送り、
  届いた要求（道・本文・ヘッダ・鍵）と、ControlDeck 側の結果・監査・送り箱・通知を見る。実機・WoL のパケット・電源には触れない。
根拠: 2026-12-19 利用者「メインサーバーと事前に接続済みの場合は、WOL や、電源操作、terminal からの API サーバアプリの開発や更新などの自動化や、
  メインサーバーからの操作もできるようにして」「Noesis の掲示板を共有して」「異常状態を上位サーバーへ通知する」。
  同じ観点の試験は無い（./deck.sh test-catalog で確認。test_node_wake は WoL、test_inference_nodes は振り分け・健康確認）。
対象: feature:inference-nodes, route:node-agent-ops, route:node-board-events, route:notify-node, file:backend/app/models_mgmt/node_ops.py,
  file:backend/app/models_mgmt/node_board.py, file:backend/app/models_mgmt/node_cli.py
"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.models_mgmt import node_board, node_cli, node_ops, nodes
from tests.test_inference_nodes import mocks, no_local  # noqa: F401  (fixture)

CONTRACT = json.loads((Path(__file__).parent / "fixtures" / "node_agent_contract.json").read_text(encoding="utf-8"))
KEY = "node-key-123456"


class FakeAgent:
    """約束の見本を返す偽の代理。鍵が違えば 401。電源は mode で断り方を変える。"""

    def __init__(self) -> None:
        self.seen: list[dict] = []
        self.power_mode = "ok"          # ok / gaming / streaming
        self.status = dict(CONTRACT["status"])
        self.node_body: dict = {}       # 後ろの AONEXIS の /v1/node
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                data = json.dumps(body, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _do(self):
                n = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(n) if n else b""
                outer.seen.append({"method": self.command, "path": self.path, "body": body, "headers": dict(self.headers)})
                if self.headers.get("authorization") != f"Bearer {KEY}":
                    return self._send(401, {"error": {"type": "unauthorized"}})
                p = self.path.split("?")[0]
                if p == "/v1/models":
                    return self._send(200, {"object": "list", "data": [{"id": m} for m in outer.status["server"]["available"]]})
                if p == "/v1/node":
                    return self._send(200, outer.node_body)
                if p == "/health":
                    return self._send(200, {"status": "ok", "busy": False})
                if p == "/status":
                    return self._send(200, outer.status)
                if p == "/control/events":
                    after = int(self.path.split("after=")[1]) if "after=" in self.path else 0
                    return self._send(200, {"events": [e for e in CONTRACT["events"]["events"] if e["ts"] > after], "version": "0.2.0"})
                if p == "/control/power":
                    if outer.power_mode != "ok" and not json.loads(body).get("force") or outer.power_mode == "streaming":
                        return self._send(409, {"error": {"message": "断り", "type": "refused", "code": outer.power_mode}})
                    return self._send(202, {"accepted": True, "action": json.loads(body)["action"]})
                if p == "/diag":
                    return self._send(200, {k: None for k in CONTRACT["diag_keys"]} | {"schema": CONTRACT["diag_schema"]})
                if p == "/control/update":
                    return self._send(202, {"accepted": True, "version": "9.9.9-dev.1"})
                if p == "/control/rollback":
                    return self._send(202, {"accepted": True, "to": "0.1.0"})
                if p == "/control/logs":
                    return self._send(200, {"source": "agent", "lines": ["a", "b"]})
                if p.startswith("/control/models"):
                    return self._send(200, {"models": [], "ok": True})
                return self._send(404, {"error": {"type": "not_found"}})

            do_GET = _do
            do_POST = _do

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def paths(self):
        return [(s["method"], s["path"].split("?")[0]) for s in self.seen]


@pytest.fixture(autouse=True)
def _contract_day(monkeypatch):
    """見本の知らせ（node_agent_contract.json）は 2026-12-19 の日時。recent_alerts は 24 時間以内だけを見るので、
    試験の時計を見本の日に固定する（日が過ぎると落ちる試験にしない）。"""
    import time as _time
    from types import SimpleNamespace

    fixed = _time.mktime(_time.strptime("2026-12-19T12:00:00", "%Y-%m-%dT%H:%M:%S"))
    fake = SimpleNamespace(**{k: getattr(_time, k) for k in dir(_time) if not k.startswith("__")})
    fake.time = lambda: fixed
    monkeypatch.setattr(node_ops, "time", fake)


@pytest.fixture()
def agent(mocks):  # noqa: F811
    a = FakeAgent()
    node = nodes.create(name="ゲーム PC", base_url=a.url, api_key=KEY, trust="home_lan", trust_ack=True, node_id="pc")
    node_ops.reset()
    yield a, node
    a.close()
    node_ops.reset()


@pytest.fixture()
def board(monkeypatch):
    posts: list[dict] = []
    monkeypatch.setattr(node_board, "_enabled", lambda: True)
    from app.board import outbox

    monkeypatch.setattr(outbox, "enqueue", lambda post: posts.append(post) or True)
    return posts


@pytest.fixture()
def notified(monkeypatch):
    sent: list[dict] = []
    from app.alerts import events

    monkeypatch.setattr(events, "notify_event", lambda kind, **kw: sent.append({"kind": kind, **kw}) or {"users": 1})
    return sent


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- ペア済みだけ
def test_paired_rules():
    base = {"id": "x", "key": "enc", "base_url": "https://127.0.0.1:18791/v1"}
    assert node_ops.paired(base)[0] is False and "指紋" in node_ops.paired(base)[1]
    assert node_ops.paired({**base, "tls_fingerprint": "a" * 64})[0] is True
    assert node_ops.paired({**base, "key": ""})[0] is False
    assert node_ops.paired({**base, "provider": "runpod", "tls_fingerprint": "a" * 64})[0] is False


def test_unpaired_node_is_refused_without_sending(mocks, monkeypatch):  # noqa: F811
    a = FakeAgent()
    try:
        node = nodes.create(name="鍵なし", base_url=a.url, api_key="", node_id="nokey")
        with pytest.raises(node_ops.OpsError) as e:
            run(node_ops.power(node, "reboot"))
        assert e.value.status == 409 and e.value.code == "not_paired" and a.seen == []
    finally:
        a.close()


def test_wrong_key_is_reported_as_bad_key(agent):
    a, node = agent
    nodes.update("pc", {"api_key": "wrong-key-xxxxxx"})
    with pytest.raises(node_ops.OpsError) as e:
        run(node_ops.diag(nodes.get("pc")))
    assert e.value.code == "bad_key"


def test_pin_mismatch_is_refused(agent, monkeypatch):
    a, node = agent

    class Boom:
        async def __aenter__(self):
            raise RuntimeError(nodes.PIN_MISMATCH)

        async def __aexit__(self, *x):
            return False

    monkeypatch.setattr(nodes, "http_client", lambda *a, **k: Boom())
    with pytest.raises(node_ops.OpsError) as e:
        run(node_ops.power(node, "suspend"))
    assert e.value.code == "tls_mismatch"


# ---------------------------------------------------------------- 決まった操作
def test_power_sends_fixed_action_and_returns_refusals(agent, board):
    a, node = agent
    with pytest.raises(node_ops.OpsError):
        run(node_ops.power(node, "rm -rf /"))
    assert ("POST", "/control/power") not in a.paths()
    assert run(node_ops.power(node, "reboot"))["accepted"] is True
    sent = [s for s in a.seen if s["path"] == "/control/power"][-1]
    assert json.loads(sent["body"]) == {"action": "reboot", "force": False} and sent["headers"]["Authorization"] == f"Bearer {KEY}"
    a.power_mode = "gaming"
    with pytest.raises(node_ops.OpsError) as e:
        run(node_ops.power(node, "suspend"))
    assert e.value.status == 409 and e.value.code == "gaming"
    assert run(node_ops.power(node, "suspend", force=True))["accepted"]      # force は通る
    a.power_mode = "streaming"
    with pytest.raises(node_ops.OpsError) as e:
        run(node_ops.power(node, "suspend", force=True))
    assert e.value.code == "streaming"
    assert any(p["body"]["event"] == "node_power_reboot" for p in board)


def test_update_sends_package_with_headers(agent, tmp_path, monkeypatch):
    a, node = agent
    dist = tmp_path / "dist" / "node-agent-dev"
    dist.mkdir(parents=True)
    (dist / "controldeck-node-agent-0.2.0-dev.20261219.tar.gz").write_bytes(b"PKG")
    monkeypatch.setenv("CONTROLDECK_NODE_REPO", str(tmp_path))   # パッケージは ControlDeckNode の写しの dist/ から送る
    res = run(node_ops.update(node, dev=True))
    sent = [s for s in a.seen if s["path"] == "/control/update"][-1]
    assert res["sent_version"] == "0.2.0-dev.20261219" and sent["body"] == b"PKG" and sent["headers"]["X-Dev"] == "1"
    # 署名つきは manifest と署名が要る
    signed = tmp_path / "dist" / "node-agent"
    signed.mkdir(parents=True)
    tar = signed / "controldeck-node-agent-0.2.0.tar.gz"
    tar.write_bytes(b"SIGNED")
    with pytest.raises(node_ops.OpsError) as e:
        run(node_ops.update(node))
    assert e.value.code == "unsigned"
    Path(str(tar) + ".manifest.json").write_text('{"name":"x"}')
    Path(str(tar) + ".manifest.sig").write_text("c2ln\n")
    run(node_ops.update(node, version="0.2.0"))
    sent = [s for s in a.seen if s["path"] == "/control/update"][-1]
    assert sent["headers"]["X-Signature"] == "c2ln" and sent["headers"]["X-Manifest"] and "X-Dev" not in sent["headers"]
    # 開発用として送れるのは版に dev を含む物だけ
    (dist / "controldeck-node-agent-0.3.0.tar.gz").write_bytes(b"X")
    with pytest.raises(node_ops.OpsError) as e:
        node_ops.package_files("0.3.0", dev=True, root=tmp_path)
    assert e.value.code == "not_dev_version"


def test_logs_diag_rollback_models_use_contract_paths(agent):
    a, node = agent
    assert run(node_ops.logs(node, "server", 10000))["lines"] == ["a", "b"]
    assert any("lines=500" in s["path"] and "source=server" in s["path"] for s in a.seen)     # 上限 500
    with pytest.raises(node_ops.OpsError):
        run(node_ops.logs(node, "/etc/passwd"))
    d = run(node_ops.diag(node))
    assert d["schema"] == CONTRACT["diag_schema"] and set(CONTRACT["diag_keys"]) <= set(d)
    run(node_ops.rollback(node))
    run(node_ops.models(node, "list"))
    run(node_ops.models(node, "add", {"alias": "m", "file": "m.gguf"}))
    with pytest.raises(node_ops.OpsError):
        run(node_ops.models(node, "exec", {}))
    assert {("POST", "/control/rollback"), ("GET", "/control/models"), ("POST", "/control/models/add")} <= set(a.paths())


# ---------------------------------------------------------------- 約束（status の読み・出来事・通知・板）
def test_contract_status_is_parsed():
    parsed = nodes.parse_status(CONTRACT["status"])
    assert parsed["busy"] is False and parsed["loaded"] == ["qwen-14b"] and parsed["slots"] == 2 and parsed["info"]["agent_version"] == "0.2.0"
    busy = nodes.parse_status(CONTRACT["busy_status"])
    assert busy["busy"] is True and busy["reason"] == "streaming"
    assert set(CONTRACT["alert_kinds"]) == set(node_ops.ALERT_KINDS)
    assert tuple(CONTRACT["power_actions"]) == node_ops.POWER_ACTIONS


def test_events_go_to_board_and_alerts_and_position_is_saved(agent, board, notified):
    a, node = agent
    got = run(node_ops.pull_events(node))
    assert [e["kind"] for e in got] == ["game_start", "game_end", "loop_rollback", "agent_start"]
    events = [p["body"]["event"] for p in board]
    assert events == ["node_game_start", "node_game_end", "node_loop_rollback", "node_agent_start"]
    for p in board:
        assert p["kind"] == "machine" and p["sens"] == "public" and p["body"]["node_id"] == "pc" and p["uid"].startswith("node-pc-")
    assert [n["kind"] for n in notified] == ["node_alert", "node_alert"]      # ループの戻しと異常の再起動
    assert nodes.get("pc")["agent_events_after"] == CONTRACT["events"]["events"][-1]["ts"]
    assert run(node_ops.pull_events(nodes.get("pc"))) == []                   # 2 回目は拾わない
    assert node_ops.recent_alerts("pc") and "最後に正常だった版" in node_ops.recent_alerts("pc")[0]["text"]


def test_board_post_only_fixed_events_and_no_secrets(board):
    node = {"id": "pc", "name": "PC", "kind": "linux"}
    assert node_board.post_of(node, "shell_exec") is None
    post = node_board.post_of(node, "update_ok", {"to": "0.2.0", "prompt": "秘密の本文", "reason": "x" * 500})
    assert "prompt" not in post["body"] and len(post["body"]["reason"]) == 60 and post["body"]["work"] == "node:pc"
    assert node_board.emit(node, "update_failed", {"reason": "sk-or-v1-" + "a" * 40}) is False     # 秘密らしい値は書かない
    assert board == []


def test_board_disabled_without_noesis(monkeypatch):
    monkeypatch.setattr(node_board, "_enabled", lambda: False)
    assert node_board.emit({"id": "pc", "name": "PC"}, "woke") is False


def test_task_candidates_protected_only_hand(mocks):  # noqa: F811
    a, b = FakeAgent(), FakeAgent()
    try:
        hand = nodes.create(name="手元", base_url=a.url, api_key=KEY, trust="home_lan", trust_ack=True, node_id="hand")
        ext = nodes.create(name="外", base_url=b.url, api_key=KEY, trust="external", node_id="ext")
        for n in (hand, ext):
            run(nodes.probe(n))
        ids = lambda rows: [n["id"] for n in rows]  # noqa: E731
        assert set(ids(node_board.task_candidates(False))) == {"hand", "ext"}
        assert ids(node_board.task_candidates(True)) == ["hand"]
        nodes.report_busy(nodes.get("hand"), "gaming")
        assert ids(node_board.task_candidates(True)) == []
    finally:
        a.close()
        b.close()


# ---------------------------------------------------------------- 自動の眠り
def test_idle_candidates_need_can_suspend_wol_and_idle(agent):
    a, node = agent
    run(nodes.probe(node))
    assert node_ops.is_agent(node)
    assert node_ops.idle_candidates(now=10_000) == []                        # can_suspend が切（既定）
    nodes.update("pc", {"power": {"can_suspend": True, "idle_suspend_min": 1}})
    assert node_ops.idle_candidates(now=10_000) == []                        # 起こせない（wol でない）
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"}})
    run(nodes.probe(nodes.get("pc")))
    node_ops._idle_since.clear()  # noqa: SLF001
    assert node_ops.idle_candidates(now=10_000) == []                        # 初めて見た時刻から数える
    assert [n["id"] for n in node_ops.idle_candidates(now=10_061)] == ["pc"]
    nodes.state("pc").inflight = 1
    assert node_ops.idle_candidates(now=10_200) == []                        # 推論中は眠らせない


@pytest.mark.parametrize(("value", "current", "action"), [
    ({"can_suspend": True}, None, "suspend"),                                # 古い画面・道具は can_suspend だけを送る
    ({"can_suspend": True}, {"idle_action": "poweroff"}, "poweroff"),
    ({"can_suspend": False}, {"idle_action": "poweroff"}, "none"),
    ({"idle_suspend_min": 5}, {"can_suspend": True}, "suspend"),             # 前の版が保存した設定
    ({"idle_action": "poweroff"}, {"can_suspend": False}, "poweroff"),
    (None, None, "none"),
])
def test_idle_action_reads_the_old_setting_too(value, current, action):
    power = nodes.normalize_power(value, current)
    assert power["idle_action"] == action and power["can_suspend"] is (action != "none")
    with pytest.raises(nodes.NodeError):
        nodes.normalize_power({"idle_action": "reboot"})


def test_idle_machine_running_aonexis_is_asked_before_it_is_turned_off(agent):
    """2026-12-27 利用者「終わってアイドル時間が増えると自動でシャットダウンかサスペンドするなど(選択)にしたい」。
    生成や端末の作業が残っている間は止めず、理由を画面へ出す。答えが無いときも止めない。"""
    a, node = agent
    a.status = {**a.status, "upstream": {"mode": "controldeck", "healthy": True}}
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "idle_action": "poweroff", "idle_suspend_min": 1}})
    run(nodes.probe(nodes.get("pc")))
    sent = lambda: [json.loads(r["body"])["action"] for r in a.seen if r["path"] == "/control/power"]  # noqa: E731

    def tick():
        node_ops._idle_since["pc"] = -1e6  # noqa: SLF001
        run(node_ops.idle_tick())
        return nodes.view(nodes.get("pc"))["remote"]["idle_wait"]

    assert "確かめられません" in tick()[0] and sent() == []                    # 古い AONEXIS（答えに in_use が無い）
    a.node_body = {"in_use": ["実行中の Job: 画像"]}
    assert tick() == ["実行中の Job: 画像"] and sent() == []
    assert node_ops.idle_candidates() == []                                  # 使い終わってから数え直す
    a.node_body = {"in_use": []}
    assert tick() == [] and sent() == ["poweroff"]


def test_power_is_not_cut_on_a_machine_that_cannot_tell_its_use(agent):
    a, node = agent                                                          # 代理だけの機械（ゲーム用 PC）
    run(nodes.probe(node))
    assert run(node_ops.in_use(node, "suspend")) == [] and "電源は自動で切りません" in run(node_ops.in_use(node, "poweroff"))[0]


# ---------------------------------------------------------------- ./deck.sh node
def test_cli_calls_the_right_ops(agent, monkeypatch):
    a, node = agent
    calls: list[tuple] = []

    async def fake(name, *args):
        calls.append((name, *args))
        return {"ok": True}

    monkeypatch.setattr(node_ops, "power", lambda n, action, force=False: fake("power", n["id"], action, force))
    monkeypatch.setattr(node_ops, "update", lambda n, v=None, dev=False, allow_bad=False: fake("update", n["id"], v, dev, allow_bad))
    monkeypatch.setattr(node_ops, "rollback", lambda n: fake("rollback", n["id"]))
    monkeypatch.setattr(node_ops, "logs", lambda n, s, lines: fake("logs", n["id"], s, lines))
    monkeypatch.setattr(node_ops, "models", lambda n, action, args=None: fake("models", n["id"], action, args))
    assert run(node_cli.run(["pc", "reboot", "--force"]))[0] == 0
    assert run(node_cli.run(["ゲーム PC", "deploy", "--dev", "--version", "0.2.0-dev.1"]))[0] == 0     # 名前でも引ける
    assert run(node_cli.run(["pc", "rollback"]))[0] == 0
    assert run(node_cli.run(["pc", "logs", "--source", "server", "--lines", "5"]))[0] == 0
    assert run(node_cli.run(["pc", "models", "add", "m", "m.gguf", "--ctx", "4096"]))[0] == 0
    assert run(node_cli.run(["pc", "models", "load", "m"]))[0] == 0
    assert calls == [("power", "pc", "reboot", True), ("update", "pc", "0.2.0-dev.1", True, False), ("rollback", "pc"),
                     ("logs", "pc", "server", 5), ("models", "pc", "add", {"alias": "m", "file": "m.gguf", "ctx": 4096}),
                     ("models", "pc", "load", {"model": "m"})]
    assert run(node_cli.run(["pc", "shell", "ls"]))[0] == 2                  # 決まった操作以外は無い
    assert run(node_cli.run(["pc", "mode", "api-first"]))[0] == 3            # 段 3（設計だけ）
    with pytest.raises(SystemExit):
        run(node_cli.run(["nope", "status"]))


# ---------------------------------------------------------------- API と selftest
def test_api_power_and_audit(admin_client, agent):
    from tests.conftest import CSRF_HEADERS

    a, node = agent
    res = admin_client.post("/api/v1/inference-nodes/pc/power", headers=CSRF_HEADERS, json={"action": "reboot"})
    assert res.status_code == 202
    bad = admin_client.post("/api/v1/inference-nodes/pc/power", headers=CSRF_HEADERS, json={"action": "exec"})
    assert bad.status_code == 422
    a.power_mode = "gaming"
    res = admin_client.post("/api/v1/inference-nodes/pc/power", headers=CSRF_HEADERS, json={"action": "suspend"})
    assert res.status_code == 409 and res.headers.get("X-Node-Op-Code") == "gaming"
    assert admin_client.get("/api/v1/inference-nodes/pc/agent/diag").status_code == 200
    view = next(n for n in admin_client.get("/api/v1/inference-nodes").json()["nodes"] if n["id"] == "pc")
    assert view["remote"]["paired"] is True and KEY not in json.dumps(view)


def test_selftest_reports_node_alerts(agent, board, notified):
    from app.diagnostics import selftest

    ok, detail = selftest._inference_nodes()  # noqa: SLF001
    assert ok is True
    run(node_ops.pull_events(agent[1]))
    ok, detail = selftest._inference_nodes()  # noqa: SLF001
    assert ok == "warn" and "ゲーム PC" in detail
