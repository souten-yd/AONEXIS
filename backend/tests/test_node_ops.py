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

from app.models_mgmt import node_board, node_cli, node_ops, node_status, nodes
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
    monkeypatch.setattr(node_status, "booked_for", lambda node_id: [])        # 司令塔の予約（DB を使う）は、要る試験だけで差し替える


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
AONEXIS = {"upstream": {"mode": "controldeck", "healthy": True}}


@pytest.fixture()
def clock(monkeypatch):
    """見張りの時計（node_ops は _contract_day の偽の time を使う）。進めるのは試験だけ。"""
    now = {"t": 100_000.0}
    monkeypatch.setattr(node_ops.time, "monotonic", lambda: now["t"])
    return now


def _idle_setup(a, action="poweroff", minutes=20, **status):
    a.status = {**a.status, **status}
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff", "idle_action": action, "idle_suspend_min": minutes}})
    run(nodes.probe(nodes.get("pc")))
    nodes.state("pc").last_used = 0.0
    node_ops._up_since["pc"] = 0.0                    # ずっと前から起きている（起きてすぐの決まりは、下で別に確かめる）


def _powers(a):
    return [json.loads(r["body"])["action"] for r in a.seen if r["path"] == "/control/power"]


def _wait_text():
    return nodes.view(nodes.get("pc"))["remote"]["idle_wait"]


def test_only_a_wakeable_paired_agent_is_watched(agent):
    a, node = agent
    run(nodes.probe(node))
    watched = lambda: [n["id"] for n in node_ops.idle_watched()]  # noqa: E731
    assert node_ops.is_agent(node) and watched() == []                       # 使っていないときの動きの既定は「そのまま」
    nodes.update("pc", {"power": {"can_suspend": True, "idle_suspend_min": 1}})
    assert watched() == []                                                   # 起こせない（wol でない）
    nodes.update("pc", {"power": {"wake": "wol", "mac_address": "aa:bb:cc:dd:ee:ff"}})
    assert watched() == ["pc"]
    nodes.state("pc").inflight = 1
    assert watched() == []                                                   # 推論中は止めない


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


def test_the_machine_is_stopped_only_after_it_has_been_unused_for_the_whole_time(agent, clock):
    """2026-12-27 利用者「終わってアイドル時間が増えると自動でシャットダウンかサスペンドするなど(選択)にしたい」。
    20 分たった瞬間だけ聞くと、19 分 50 秒まで生成していた機械を切ってしまう。使い終わってから 20 分を数える。"""
    a, _ = agent
    _idle_setup(a, **AONEXIS)
    a.node_body = {"in_use": ["実行中の Job 1 件"]}
    stopped_at = None
    for second in range(0, 45 * 60, 30):
        clock["t"] = 100_000.0 + second
        if second >= 19 * 60 + 30:
            a.node_body = {"in_use": []}
        run(node_ops.idle_tick())
        if second == 600:
            assert _wait_text() == ["実行中の Job 1 件"]                       # 待っている理由を画面へ出す
        if second == 21 * 60:
            assert _wait_text() == [] and _powers(a) == []                   # 用が済めば理由は消える
        if _powers(a):
            stopped_at = second
            break
    assert _powers(a) == ["poweroff"] and 19 * 60 + 20 * 60 <= stopped_at <= 19 * 60 + 30 + 20 * 60


def test_the_machine_is_left_alone_when_its_use_is_unknown_or_it_is_fetching(agent, clock):
    a, _ = agent
    _idle_setup(a, minutes=1, **AONEXIS)

    def later():
        clock["t"] += 90
        run(node_ops.idle_tick())
        return _wait_text()

    assert "確かめられません" in later()[0]                                    # 古い AONEXIS（答えに in_use が無い）
    a.node_body = {"in_use": []}
    a.status = {**a.status, "fetch": {"running": True, "state": "fetching", "target": "big.gguf"}}
    run(nodes.probe(nodes.get("pc")))
    assert later() == ["モデルの取得中"] and _powers(a) == []
    a.status = {**a.status, "fetch": None}
    run(nodes.probe(nodes.get("pc")))
    later()
    assert later() == [] and _powers(a) == ["poweroff"]


def test_the_reason_disappears_when_the_machine_goes_to_sleep(agent, clock):
    a, _ = agent
    _idle_setup(a, **AONEXIS)
    a.node_body = {"in_use": ["実行中の Job 1 件"]}
    run(node_ops.idle_tick())
    assert _wait_text()
    nodes.report_failure(nodes.get("pc"), "応答がありません")
    nodes.state("pc").healthy = False
    run(node_ops.idle_tick())
    assert _wait_text() == []


def test_a_refusal_stays_on_the_screen_until_the_next_try(agent, clock):
    """目的: 代理が止めるのを断った理由が、次の健康確認（30 秒後）で画面から消えないこと。
    評価: 断られた後の確認でも同じ理由が読め、断られなくなれば止まって消える。対象: node_ops._idle_one・idle_wait。
    根拠: 2026-12-27 の評価。遠隔の電源を切ってある機械で、90 回の確認のうち 2 回しか理由が見えなかった。"""
    a, _ = agent
    _idle_setup(a, minutes=1, **AONEXIS)
    a.node_body, a.power_mode = {"in_use": []}, "gaming"
    run(node_ops.idle_tick())
    clock["t"] += 90
    run(node_ops.idle_tick())
    refused = _wait_text()
    assert refused
    clock["t"] += 30
    run(node_ops.idle_tick())
    assert _wait_text() == refused
    a.power_mode = "ok"
    clock["t"] += 90
    run(node_ops.idle_tick())
    assert _wait_text() == [] and _powers(a)[-1] == "poweroff"


def test_one_silent_machine_does_not_hold_up_the_health_check(agent, clock, monkeypatch):
    """使用中かを聞く相手が返事をしなくても、上限で切り上げる（ほかの機械の健康確認が遅れない）。"""
    import socket
    import time

    a, _ = agent
    _idle_setup(a, **AONEXIS)
    monkeypatch.setattr(node_ops, "IDLE_ASK_TIMEOUT_S", 0.3)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen(5)
        monkeypatch.setattr(node_ops, "_root", lambda n: f"http://127.0.0.1:{sock.getsockname()[1]}")
        started = time.monotonic()
        run(node_ops.idle_tick())
    assert time.monotonic() - started < 3 and "届きません" in _wait_text()[0]


def test_the_health_loop_always_rests_and_unknown_saved_values_do_not_stop_the_machine(agent, monkeypatch):
    """新しい版が保存した知らない動きは「そのまま」と読む。見張りが失敗しても、健康確認は間をあけて続く（待たずに回り続けない）。"""
    assert nodes.normalize_power(None, {"idle_action": "hibernate"})["idle_action"] == "none"
    assert nodes.normalize_power({"idle_suspend_min": 0})["idle_suspend_min"] == 30      # 空の欄（0）を 1 分にしない
    rounds = []

    async def broken():
        rounds.append(1)
        raise RuntimeError("壊れた設定")

    monkeypatch.setattr(node_ops, "idle_tick", broken)
    monkeypatch.setattr(nodes, "PROBE_INTERVAL_SECONDS", 0.2)

    async def watch():
        task = asyncio.create_task(nodes.health_loop())
        await asyncio.sleep(0.7)
        task.cancel()

    run(watch())
    assert 1 <= len(rounds) <= 4


@pytest.fixture()
def wall(monkeypatch):
    """記録に書く時刻（node_ops._clock）。見張りの時計（clock）と一緒に進める。"""
    now = {"t": 2_000_000.0}
    monkeypatch.setattr(node_ops, "_clock", lambda: now["t"])
    return now


def _log_of():
    return [(row["what"], row["by"]) for row in nodes.get("pc").get("power_log") or []]


def _ticks(a, clock, wall, seconds, step=30):
    """seconds だけ見張りを回す。止めた時刻（始めからの秒。止めなければ None）。"""
    for second in range(0, seconds, step):
        clock["t"] += step
        wall["t"] += step
        run(node_ops.idle_tick())
        if _powers(a):
            return second + step
    return None


def _goes_down():
    """頼んだ機械の応答が切れたのを、健康確認が見つける。"""
    nodes.state("pc").healthy = False
    run(node_ops.idle_tick())


def test_a_machine_is_not_stopped_right_after_it_came_up(agent, clock, wall):
    """目的: 起こしてすぐ眠らせない（待ち時間を 1 分にしてあっても、起きてから 20 分は止めない）。
    評価: 偽の機械を見張りが見つけてから止めるまでの秒。対象: file:backend/app/models_mgmt/node_ops.py（_note_up・_idle_one）。
    根拠: 2026-12-28 利用者「頻繁なオンオフはやめてほしい」。前は、起きた 1 分後に止めることがあった。"""
    a, _ = agent
    _idle_setup(a, minutes=1, **AONEXIS)
    node_ops._up_since.clear()
    a.node_body = {"in_use": []}
    stopped = _ticks(a, clock, wall, 40 * 60)
    assert stopped is not None and 20 * 60 <= stopped <= 20 * 60 + 60
    _goes_down()
    assert _log_of() == [("up", "other"), ("sleep", "auto")]                 # 人が電源を入れた回と、自動で止めた回が残る


def test_the_wait_grows_with_the_number_of_sleeps_and_stops_at_the_limit(agent, clock, wall):
    """目的: 1 日に何度も止めない。4 回目からは待つ時間が延び、12 回で自動は止める。理由は画面に出る。
    評価: 記録に止めた回数を入れ、見張りが止めるまでの秒と、機械の札（remote.rest・idle_wait）を見る。対象: node_ops._idle_one・rest_view。
    根拠: 2026-12-28 利用者「パソコンの寿命を縮めるような操作はあんまりしたくない」。"""
    a, _ = agent
    _idle_setup(a, action="suspend", minutes=30, **AONEXIS)
    a.node_body = {"in_use": []}

    def slept(count):
        rows = []
        for index in range(count, 0, -1):
            rows += [{"at": wall["t"] - index * 7000, "what": "sleep", "by": "auto"}, {"at": wall["t"] - index * 7000 + 3600, "what": "wake", "by": "here"}]
        nodes.remember("pc", "power_log", rows)
        node_ops._idle_since.clear()
        a.seen.clear()

    slept(3)
    stopped = _ticks(a, clock, wall, 70 * 60)
    assert stopped is not None and 60 * 60 <= stopped <= 61 * 60             # 4 回目は 60 分
    slept(3)
    run(node_ops.idle_tick())
    rest = nodes.view(nodes.get("pc"))["remote"]["rest"]
    assert rest["count"] == 3 and rest["wait_min"] == 60 and rest["left_min"] == 60 and "延ばして" in rest["reason"]
    slept(12)
    assert _ticks(a, clock, wall, 1800, step=600) is None                      # 古い回が 24 時間を過ぎるまでは、止めない
    assert "12 回" in _wait_text()[0] and nodes.view(nodes.get("pc"))["remote"]["rest"]["limit"] == 12


def test_a_machine_that_a_person_turned_on_is_left_alone_unless_it_tells_its_use(agent, clock, wall):
    """目的: 代理だけの機械（ゲーム用 PC）は、人が画面の前にいるかを知らせてこない。人が起こした回は止めず、この機械が起こした回だけ止める。
    評価: 同じ機械で、記録の最後が「起きていた」のときと「起こした」のときの、見張りの動き。対象: node_ops._idle_one・reports_use。
    根拠: 2026-12-28 利用者「ゲーム PC が、ゲームしている場合はそれを横取りしない」。"""
    a, _ = agent
    _idle_setup(a, action="suspend", minutes=30)
    node_ops._up_since.clear()
    assert _ticks(a, clock, wall, 2 * 3600, step=300) is None and "人が起こした" in _wait_text()[0]
    assert _log_of() == [("up", "other")]
    node_ops.log_power("pc", "wake", "here")
    assert _ticks(a, clock, wall, 3600, step=300) is not None
    _goes_down()
    assert _log_of()[-1] == ("sleep", "auto")


def test_a_sleep_by_hand_is_logged_but_a_reboot_is_not(agent, wall):
    a, node = agent
    run(node_ops.power(node, "reboot"))
    _goes_down()
    assert _log_of() == []
    run(node_ops.power(node, "suspend"))
    _goes_down()
    assert _log_of() == [("sleep", "hand")]


def test_a_machine_that_only_said_yes_is_not_counted_as_asleep(agent, clock, wall):
    """目的: 頼みを受け付けただけで眠らなかった機械を「眠った」と数えない（数えると、1 度も眠っていないのに待ち時間が延び、1 日の上限に達する）。
    評価: 受け付けるが動き続ける機械を 24 時間見張り、頼んだ回数だけがあって眠った回数は 0、待ち時間は決めたまま、画面に理由が出る事を見る。
      そのあと本当に応答が切れたら、頼んだ時刻で 1 回と数える。頼んだ印は、この AONEXIS が再起動しても残る（nodes.json の覚え）。
    対象: file:backend/app/models_mgmt/node_ops.py（power・_note_up・went_down・_still_up）。根拠: 2026-12-31 の別の組の評価。"""
    a, _ = agent
    _idle_setup(a, action="suspend", minutes=30, **AONEXIS)
    a.node_body = {"in_use": []}
    for _ in range(24 * 60):
        clock["t"] += 60
        wall["t"] += 60
        run(node_ops.idle_tick())
    assert len(_powers(a)) > 20 and _log_of() in ([], [("up", "other")])
    assert node_ops.rest_view("pc")["count"] == 0 and node_ops.rest_view("pc")["wait_min"] == 30
    assert "動いたままです" in _wait_text()[0]
    before = len(_powers(a))
    while len(_powers(a)) == before:
        clock["t"] += 60
        wall["t"] += 60
        run(node_ops.idle_tick())
    asked = wall["t"]
    node_ops.reset()                                                         # 再起動
    wall["t"] += 60
    _goes_down()
    assert _log_of()[-1] == ("sleep", "auto") and nodes.get("pc")["power_log"][-1]["at"] == asked


def test_a_booking_of_the_hub_holds_the_machine_only_until_it_has_passed(agent, clock, wall, monkeypatch):
    """目的: 司令塔の予約の直前には眠らせない。使っていない時間は数え続け、過ぎたらすぐ眠れる（1 時間ごとの予約があっても、いつまでも起きていない）。
    評価: 使われていない機械に、司令塔の予約の理由を出し入れし、頼んだ回数を見る。対象: node_ops._idle_one・node_status.booked_for。根拠: 設計 2.2「予約」。"""
    a, _ = agent
    _idle_setup(a, action="suspend", minutes=30, **AONEXIS)
    a.node_body = {"in_use": []}
    soon = ["この司令塔に、もうすぐ予約がある（9 分後）"]
    monkeypatch.setattr(node_status, "booked_for", lambda node_id: soon)
    assert _ticks(a, clock, wall, 50 * 60) is None and _wait_text() == soon
    soon = []
    assert _ticks(a, clock, wall, 120) == 30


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
