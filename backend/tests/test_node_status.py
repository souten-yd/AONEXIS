"""目的: ノードの自己紹介と状態の口（GET /api/v1/llm/v1/node）の形・鍵・GPU 計測なしの無事と、司令塔の健康確認（nodes.probe）が
フルの ControlDeck のノード（/health 無し・/node 有り）と node-agent のノード（/health・/status 有り・server{} の入れ子）の両方の形を読めること。
根拠: 2026-12-05 API サーバ化の点検（司令塔の probe は /health と /slots だけを読み、フルの ControlDeck には両方無かった。
GPU・VRAM・空き枠・読み込み済みが取れなかった）。同じ意味の物を 2 つの形で持たない＝node-agent の /status と同じ語に合わせる。"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.models_mgmt import node_router, node_status, nodes
from tests.conftest import CSRF_HEADERS, only_in

OUTSIDE, BLOCKERS, SOON = node_status._outside_work, node_status._sleep_blockers, node_status._soon      # quiet が差し替える前の本物

INSTANCES = [
    {"alias": "chat-a", "role": "llm", "runtime": "llama.cpp", "loaded": True, "ctx_size": 32768, "n_parallel": 2},
    {"alias": "vlm-a", "role": "llm", "runtime": "llama.cpp", "loaded": False, "mmproj_path": "/x/mmproj.gguf", "ctx_size": 8192},
    {"alias": "embed-a", "role": "embedding", "runtime": "llama.cpp", "loaded": True, "ctx_size": 8192, "embedding_dim": 1024},
    {"alias": "rank-a", "role": "reranker", "runtime": "llama.cpp", "loaded": False},
]
GPU = {"name": "AMD Radeon AI PRO R9700", "utilization_percent": 37.4, "vram_used_bytes": 10 * 1024 ** 3,
       "vram_total_bytes": 32 * 1024 ** 3, "temperature_c": 61.0}


@pytest.fixture()
def fake_machine(monkeypatch):
    from app.models_mgmt import local_llm
    from app.monitoring.collector import collector

    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: [dict(i) for i in INSTANCES])
    monkeypatch.setattr(collector, "latest", {"gpu": dict(GPU)}, raising=False)


def test_build_shape_matches_node_agent_words(fake_machine, monkeypatch):
    from app.power import lent

    monkeypatch.setattr(lent.host, "power_abilities", lambda: {"can_suspend": "yes", "can_poweroff": "challenge"}, raising=False)
    body = node_status.build({"foreground": 1, "background": 2, "last_foreground_at": 5.0})
    assert body["schema"] == "controldeck-node/1"             # node-agent の SCHEMA と同じ
    assert {"node", "busy", "reason", "gpu", "server", "inflight"} <= set(body)
    assert body["busy"] is False and body["inflight"] == 3
    assert {"vendor", "busy_percent", "vram_used_mb", "vram_total_mb"} <= set(body["gpu"])   # node-agent の gpu の欄はそのまま
    assert body["gpu"]["vram_used_mb"] == 10240 and body["gpu"]["vram_total_mb"] == 32768 and body["gpu"]["vram_free_mb"] == 22528
    assert body["gpu"]["busy_percent"] == 37 and body["gpu"]["temperature_c"] == 61.0 and body["gpu"]["name"].startswith("AMD")
    assert body["server"]["loaded"] == ["chat-a", "embed-a"]
    assert body["server"]["available"] == ["chat-a", "embed-a", "rank-a", "vlm-a"]
    assert body["server"]["slots"]["total"] >= 1 and body["server"]["slots"]["in_use"] == 0
    kinds = {m["id"]: m for m in body["models"]}
    assert kinds["chat-a"]["kind"] == "chat" and kinds["chat-a"]["context_length"] == 32768 and kinds["chat-a"]["loaded"] is True
    assert kinds["vlm-a"]["kind"] == "vlm" and kinds["embed-a"]["kind"] == "embedding" and kinds["embed-a"]["embedding_dim"] == 1024
    assert kinds["rank-a"]["kind"] == "rerank" and kinds["rank-a"]["embedding_dim"] is None
    assert {"chat", "embedding", "rerank", "vlm"} <= set(body["node"]["roles"]) and body["node"]["kind"] == "controldeck"
    assert body["power"] == {"can_suspend": True, "can_poweroff": False, "wake": "none"} and body["jobs"]["background"] == 2


def test_what_power_off_closes_reaches_the_other_machine(fake_machine, monkeypatch):
    """電源を切ると閉じる物は、眠らせない理由とは別の欄で、頼む側の機械に届く（node_ops.in_use が読む。無いと、開いたままの端末ごと電源を切る）。"""
    monkeypatch.setattr(node_status, "in_use", lambda: [])
    monkeypatch.setattr(node_status, "left_open", lambda: ["入力待ちで開いたままの端末 1 件"])
    body = node_status.build()
    assert body["in_use"] == [] and body["left_open"] == ["入力待ちで開いたままの端末 1 件"]


@pytest.fixture()
def quiet(monkeypatch):
    """誰も使っていない機械。試験ごとに 1 つずつ使われている状態を足す。"""
    from types import SimpleNamespace

    import psutil

    from app.addons import desk, registry
    from app.jobs import service as jobs
    from app.maintenance import auto_update
    from app.terminals import activity
    from app.terminals.manager import manager

    state = SimpleNamespace(terminals=[{"program": "bash", "alive": True, "pid": 11}, {"program": "vim", "alive": False, "pid": 12}], busy_shells=set(), addons=[
        {"name": "画像", "enabled": True, "host_capabilities": ["resources.acquire"]}, {"name": "物語", "enabled": True, "host_capabilities": ["jobs.write", "files.export"]}, {"name": "止めてある", "enabled": False, "host_capabilities": []},
        {"name": "動かせない", "enabled": True, "state": "incompatible"}],
        users=[SimpleNamespace(host=""), SimpleNamespace(host=":0"), SimpleNamespace(host=None)], processes=["sshd: /usr/sbin/sshd -D [listener] 0 of 10-100 startups"], desktop=False)
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(desk, "_last", {})                  # 前の試験が「ほかの機械の画面」を使ったままの時刻を見ない
    real = auto_update.busy_reasons
    monkeypatch.setattr(auto_update, "busy_reasons", lambda **kw: [r for r in real(**kw) if "Job" in r])      # この機械の LLM・端末の様子は見ない
    monkeypatch.setattr(manager, "list_sessions", lambda: [{"id": str(row["pid"]), **row} for row in state.terminals])
    monkeypatch.setattr(activity, "processes", lambda *_: [])                                                # この試験を流している機械の CLI は見ない
    monkeypatch.setattr(activity, "REUSE_S", 0.0)
    activity.reset()
    monkeypatch.setattr(node_status.host, "shell_idle", lambda pid: pid not in state.busy_shells, raising=False)
    monkeypatch.setattr(node_status.host, "desktop_in_use", lambda: state.desktop, raising=False)
    monkeypatch.setattr(node_status, "_project_runs", lambda: [])
    for outside in ("_outside_work", "_sleep_blockers", "_soon"):                    # この試験を流している機械の負荷・抑止・予約は見ない（下で 1 つずつ確かめる）
        monkeypatch.setattr(node_status, outside, lambda **_: [])
    monkeypatch.setattr(registry, "list_addons", lambda: state.addons)
    monkeypatch.setattr(psutil, "users", lambda: state.users)
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [SimpleNamespace(info={"cmdline": [c]}) for c in state.processes] + [SimpleNamespace(info={"cmdline": None})])
    return state


def test_a_quiet_machine_may_be_stopped(quiet):
    """呼ばれて働く Add-on（GPU を借りる・成果物を書き出す）・動かせない Add-on・待っているだけのシェル・画面に入ったまま触っていない人は数えない。"""
    assert node_status.in_use() == []


@pytest.mark.parametrize("change,word", [
    ({"terminals": [{"program": "make", "alive": True, "pid": 11}]}, "端末で動いている作業 1 件"),
    ({"busy_shells": {11}}, "端末で動いている作業 1 件"),                                  # シェルのスクリプトは表示が bash のまま
    ({"addons": [{"name": "記録係", "enabled": True, "host_capabilities": ["jobs.write", "ai.inference"]}]}, "記録係"),
    ({"processes": ["sshd: someone@pts/0"]}, "SSH"),
    ({"processes": ["sshd-session: someone@notty"]}, "SSH"),                              # 端末を持たない rsync・エディタの接続
    ({"desktop": True}, "画面で使っている人"),
])
def test_work_that_would_be_lost_is_counted(quiet, change, word):
    for name, value in change.items():
        setattr(quiet, name, value)
    [reason] = node_status.in_use()
    assert word in reason


@pytest.mark.parametrize("phase,lost,kept", [("scheduled", "", True), ("running", "", True), ("running", "途中で止まりました", False), ("succeeded", "", False), ("failed", "", False)])
def test_an_update_of_aonexis_keeps_the_machine_awake(quiet, monkeypatch, tmp_path, phase, lost, kept):
    """目的: 本体の更新（予定・実行中）の途中で眠らせない・電源を切らない。消えた更新の記録が残っていても、いつまでも眠れなくはならない。
    評価: 更新の状態のファイルを置き、理由が出る・出ないを見る。対象: file:backend/app/models_mgmt/node_status.py, file:backend/app/maintenance/self_update.py
    根拠: 2027-01-02 の通しの試し。更新は Job ではないので使用中の理由に無く、「実行中」のまま自動の眠りに入った。"""
    import time

    from app.maintenance import self_update

    monkeypatch.setattr(self_update, "_state_path", lambda: tmp_path / "state.json")
    monkeypatch.setattr(self_update.host, "update_job_lost", lambda: lost, raising=False)
    (tmp_path / "state.json").write_text(json.dumps({"phase": phase, "started_at": int(time.time())}), encoding="utf-8")
    assert node_status.in_use() == (["AONEXIS の更新が動いている"] if kept else [])


def test_heavy_work_outside_aonexis_keeps_the_machine_awake(quiet, monkeypatch):
    """目的: SSH を切った後も動く学習・変換のように、AONEXIS の知らない重い仕事がある間は眠らせない。CPU の重い仕事は、聞かれた最初の 1 回から分かる。
    評価: 5 分の負荷と GPU の使用率を差し替え、理由が出る・出ないを見る（量の決まりは test_power_outside）。AONEXIS 自身が働いていた間の分は、終わった後に数えない。
    対象: file:backend/app/models_mgmt/node_status.py（_outside_work）。
    根拠: 2026-12-28 利用者の使い方（推論 PC は人が直接使うことも、定期の仕事が動くこともある）。それまでの理由は AONEXIS の中の物だけだった。"""
    import psutil

    from app.power import outside

    load, gpu, now = {"v": 0.1}, {"v": 0}, {"t": 1000.0}
    monkeypatch.setattr(node_status, "_outside", outside.Meter())
    monkeypatch.setattr(outside, "read", lambda: outside.Totals(0.0, 0, {}))
    monkeypatch.setattr(psutil, "cpu_count", lambda: 16)
    monkeypatch.setattr(psutil, "getloadavg", lambda: (9.0, load["v"], 0.0))            # 1 分の値は見ない（終わったばかりの仕事で止めない）
    monkeypatch.setattr(node_status, "gpu_section", lambda: {"busy_percent": gpu["v"]})
    only_in(monkeypatch, node_status, "time", monotonic=lambda: now["t"])

    def asked(minutes, **kw):
        for _ in range(minutes * 2):
            now["t"] += 30
            seen = OUTSIDE(**kw)
        return seen

    assert OUTSIDE() == []
    load["v"] = 4.8
    assert "CPU" in OUTSIDE()[0]
    load["v"], gpu["v"] = 0.1, 35
    assert asked(4) == [] and "GPU" in asked(1)[0]                                      # 使い始めたばかりでは数えない
    gpu["v"] = None                                                                     # 終わった・GPU の計測が無い機械
    assert asked(16) == []
    gpu["v"] = 90
    assert asked(30, ours=True) == []                                                   # AONEXIS の仕事が使っていた分
    gpu["v"] = 0
    assert asked(1) == []


def test_the_sleep_blockers_of_the_os_are_read(quiet, monkeypatch):
    """目的: 更新・バックアップ・動画の再生などが OS に頼んだ「眠らせないで」を尊重する。待たせるだけの印（delay）では止めない。
    評価: logind の答え（busctl --json=short の形）を読む関数と、理由の文。対象: file:backend/app/platforms/linux.py（blockers_of）。
    根拠: 設計 2.3。実機の logind の答えは未確認（形は systemd の文書の a(ssssuu)）。"""
    from app.platforms.linux import blockers_of

    said = json.dumps({"type": "a(ssssuu)", "data": [[["sleep", "NetworkManager", "x", "delay", 0, 1], ["shutdown:sleep", "Unattended Upgrade", "x", "block", 0, 2],
                                                      ["idle", "Video Player", "x", "block", 1000, 3], ["handle-power-key", "gsd", "x", "block", 1000, 4]]]})
    assert blockers_of(said) == ["Unattended Upgrade", "Video Player"] and blockers_of('{"type":"a(ssssuu)","data":[[]]}') == []
    monkeypatch.setattr(node_status.host, "sleep_blockers", lambda: ["Unattended Upgrade"], raising=False)
    assert BLOCKERS() == ["OS が眠りを止められている: Unattended Upgrade"]


@pytest.mark.parametrize("answer,seen", [
    (("", "Call failed: Connection timed out", 1), None), (("こわれた答え", "", 0), None), ("timeout", None),
    ("missing", []), (("", "Call failed: The name org.freedesktop.login1 was not provided by any .service files", 1), []),
])
def test_unknown_blockers_keep_the_machine_awake_but_a_machine_without_them_may_sleep(monkeypatch, answer, seen):
    """目的: 眠りを止めている物があるかを OS に確かめられないときは眠らせない。busctl・logind の無い機械を、そのためにいつまでも起こしておかない。
    評価: busctl の答え（時間切れ・一時の失敗・読めない答え・道具が無い・logind が無い）を差し替え、分からない（None）と、無い（空）を分ける。None は使用中の理由になる。
    対象: file:backend/app/platforms/linux.py（sleep_blockers）, file:backend/app/models_mgmt/node_status.py（_sleep_blockers）。
    根拠: 2026-12-31 の別の組の評価。busctl が失敗すると「止めている物は無い」と読み、更新の途中でも眠らせえた。実機の busctl の断りの文は未確認。"""
    import subprocess

    from app.platforms import linux

    def busctl(argv, **_):
        if answer in ("timeout", "missing"):
            raise subprocess.TimeoutExpired(argv, 3) if answer == "timeout" else FileNotFoundError(argv[0])
        return subprocess.CompletedProcess(argv, answer[2], answer[0], answer[1])

    monkeypatch.setattr(linux.subprocess, "run", busctl)
    found = linux.LinuxPlatform().sleep_blockers()
    assert found == seen
    monkeypatch.setattr(node_status.host, "sleep_blockers", lambda: found, raising=False)
    assert bool(BLOCKERS()) is (seen is None)


def test_the_machine_that_owns_a_standby_is_not_put_to_sleep_by_another(quiet, monkeypatch):
    """目的: 控えを持つ司令塔を、つながった相手の見張りが眠らせない。
    評価: 役の記録を「控えを持つ表」にし、理由が出ることを見る。控えを持たない表と、控えの側では出ない。対象: file:backend/app/standby/peer.py（in_use）。
    根拠: 2026-12-31 の別の組の評価。司令塔が「使っていない」と答え、相手から眠らせられた。"""
    from app.standby import role

    state = {**role.DEFAULT, "peer": {"node": "pc", "state": "approved"}}
    monkeypatch.setattr(role, "load", lambda: state)
    assert node_status.in_use() == ["控えを持つ表として動いている"]
    state["peer"] = None
    assert node_status.in_use() == []


def test_a_schedule_in_the_next_half_hour_keeps_the_machine_awake(admin_client, quiet, monkeypatch):
    """目的: 予約の直前に眠らせて、すぐ起こすことをしない。控えの間（予約を動かさない機械）は数えない。
    評価: 次の予約の時刻を差し替えて、理由が出る境目（30 分）を見る。対象: node_status._soon・workflows.engine.next_schedule。根拠: 設計 2.2「予約」。"""
    from datetime import datetime, timedelta, timezone

    from app.standby import role
    from app.workflows import engine

    ahead = {"m": 29}
    monkeypatch.setattr(engine, "next_schedule", lambda now, apart=None: now + timedelta(minutes=ahead["m"]))
    assert "予約" in SOON()[0]
    ahead["m"] = 31
    assert SOON() == []
    ahead["m"] = 5
    monkeypatch.setattr(role, "is_active", lambda: False)
    assert SOON() == []
    now = datetime(2026, 12, 28, 9, 0, tzinfo=timezone.utc)
    assert engine._next_time({"mode": "daily", "time": "09:30"}, now - timedelta(days=1), now) == now.replace(minute=30)
    assert engine._next_time({"mode": "daily", "time": "08:30"}, now, now) == now.replace(hour=8, minute=30) + timedelta(days=1)
    assert engine._next_time({"mode": "interval", "interval_minutes": 60}, now - timedelta(minutes=45), now) == now + timedelta(minutes=15)
    assert engine._next_time({"mode": "cron", "cron": "20 9 * * *"}, now - timedelta(minutes=1), now) == now.replace(minute=20)
    assert engine._next_time({"mode": "manual"}, None, now) is None


def test_the_hub_looks_at_its_own_bookings_before_it_puts_a_machine_to_sleep(admin_client, quiet, monkeypatch):
    """目的: 予約を動かすのは司令塔なので、控えの機械ではなく司令塔の次の予約（ワークフロー・毎日の写し）を見て、直前には眠らせない。
      短い間隔でくり返す予約のために、機械がいつまでも眠れない事も無い。
    評価: 司令塔の予約の時刻と前の回を差し替え、理由が出る境目（30 分）と、くり返しの間隔が 30 分以下の物を飛ばす事を見る。毎日の写しは、控えの機械にだけ効く。
    対象: node_status.booked_for・workflows.engine.next_schedule・standby.link.next_daily。
    根拠: 2026-12-31 の別の組の評価。見ていたのは眠る側の機械の予約だけで、控えでは常に空だった（設計 2.2 の「予約」が効いていない）。"""
    from datetime import datetime, timedelta, timezone

    from app.standby import link, role
    from app.workflows import engine

    now = datetime.now(timezone.utc)
    rows = []
    monkeypatch.setattr(engine, "_schedules", lambda db: rows)
    every = lambda minutes, ago: (1, {"mode": "interval", "interval_minutes": minutes}, now - timedelta(minutes=ago))  # noqa: E731
    rows[:] = [every(60, 40)]
    assert "この司令塔" in node_status.booked_for("pc")[0]
    rows[:] = [every(60, 20)]
    assert node_status.booked_for("pc") == []
    rows[:] = [every(30, 10)]
    assert node_status.booked_for("pc") == [] and "予約" in SOON()[0]                      # 自分で動かす予約なら、短い間隔でも起きている
    rows[:] = []
    soon = datetime.fromtimestamp(now.timestamp() + 600)
    state = {**role.DEFAULT, "peer": {"node": "pc", "state": "approved"}, "settings": {"daily": soon.strftime("%H:%M")}}
    monkeypatch.setattr(role, "load", lambda: state)
    assert "予約" in node_status.booked_for("pc")[0] and node_status.booked_for("other") == []
    assert link.next_daily("pc", now.timestamp() + 3600) > now.timestamp() + 80000           # 過ぎたら、次の日


def test_what_cannot_be_checked_keeps_the_machine_running(quiet, monkeypatch):
    monkeypatch.setattr(node_status, "_people", lambda: 1 / 0)
    monkeypatch.setattr(node_status._people, "__name__", "_people")
    assert node_status.in_use() == ["使用中かを確かめられない物がある"]


def test_the_words_of_a_chat_do_not_leave_the_machine(quiet, monkeypatch, fake_machine):
    """Job の題名には会話の書き出しや文書名が入る。鍵を持つほかの機械と、司令塔の閲覧だけの利用者には、件数だけを見せる。"""
    from types import SimpleNamespace

    from app.jobs import service as jobs
    from app.maintenance import auto_update

    job = SimpleNamespace(status="running", title="AI: だれにも見せない相談", created_at=1.0, last_activity_at=lambda: 1.0)
    monkeypatch.setattr(jobs, "_jobs", {"a": job, "b": job})
    assert node_status.in_use() == ["実行中の Job 2 件"] and "相談" not in json.dumps(node_status.build(), ensure_ascii=False)
    assert "だれにも見せない相談" in auto_update.job_reasons()[0]                           # この機械の更新の画面では、今までどおり題名が分かる


def test_build_survives_missing_gpu_and_models(monkeypatch):
    from app.models_mgmt import local_llm
    from app.monitoring.collector import collector

    class NoGpu:
        def sample(self):
            raise RuntimeError("no gpu")

    monkeypatch.setattr(collector, "latest", None, raising=False)
    monkeypatch.setattr(collector, "gpu", NoGpu(), raising=False)
    monkeypatch.setattr(local_llm, "list_instances", lambda **kw: (_ for _ in ()).throw(RuntimeError("broken config")))
    body = node_status.build()
    assert body["gpu"]["vram_total_mb"] is None and body["gpu"]["vram_free_mb"] is None and body["gpu"]["name"] is None
    assert body["models"] == [] and body["server"]["loaded"] == []
    json.dumps(body)


def test_endpoint_requires_the_gateway_key(admin_client, fake_machine):
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    assert admin_client.get("/api/v1/llm/v1/node").status_code == 401
    assert admin_client.get("/api/v1/llm/v1/node", headers={"Authorization": "Bearer wrong"}).status_code == 401
    ok = admin_client.get("/api/v1/llm/v1/node", headers={"Authorization": f"Bearer {key}"})
    assert ok.status_code == 200
    assert ok.json()["schema"] == "controldeck-node/1" and ok.json()["server"]["loaded"] == ["chat-a", "embed-a"]


# ---- 司令塔の probe: 2 つの形のノードが通る ----

class FakeNode:
    """full=True: フルの ControlDeck（/health・/status 無し・/v1/node 有り）。full=False: node-agent（/health・/status 有り・入れ子の server）。"""

    def __init__(self, full: bool):
        outer = self
        self.full, self.paths, self.extra = full, [], {}

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                outer.paths.append(self.path)
                if self.path == "/v1/models":
                    return self._json(200, {"data": [{"id": "chat-a", "ctx": 131072}]})
                if self.path == "/v1/node" and outer.full:
                    return self._json(200, {"schema": "controldeck-node/1", "node": {"name": "pc", "os": "linux", "version": "abc", "kind": "controldeck", "roles": ["chat"]},
                                            "busy": False, "reason": None,
                                            "network": {"interfaces": [], "preferred_wake": {"interface": "eth0", "mac": "AA:BB:CC:DD:EE:01", "broadcast": "192.168.1.255"}},
                                            "gpu": {"name": "R9700", "busy_percent": 5, "vram_used_mb": 100, "vram_total_mb": 1000, "vram_free_mb": 900, "temperature_c": 50.0},
                                            "server": {"state": "running", "loaded": ["chat-a"], "available": ["chat-a", "embed-a"], "slots": {"total": 4, "in_use": 1}},
                                            "models": [{"id": "chat-a", "kind": "chat", "loaded": True, "context_length": 4096, "embedding_dim": None}], **outer.extra})
                if outer.full is False and self.path == "/health":
                    return self._json(200, {"status": "ok", "busy": False, "reason": None, "game": None, **{k: v for k, v in outer.extra.items() if k != "since"}})
                if outer.full is False and self.path == "/status":
                    return self._json(200, {"schema": "controldeck-node/1", "node": {"id": "deck", "kind": "steamos", "agent_version": "1"}, "busy": False, "reason": None,
                                            "gpu": {"vendor": "amd", "busy_percent": 9, "vram_used_mb": 200, "vram_total_mb": 2000},
                                            "server": {"state": "running", "loaded": ["chat-a"], "available": ["chat-a", "m2"], "slots": {"total": 2, "in_use": 1}}, **outer.extra})
                self._json(404, {})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def fresh_nodes():
    nodes.reset()
    node_router.reset()
    for n in nodes.list_nodes():
        nodes.delete(n["id"])
    made = []
    yield made
    for n in nodes.list_nodes():
        nodes.delete(n["id"])
    nodes.reset()
    node_router.reset()
    for m in made:
        m.close()


def _probe(fake, name="n"):
    node = nodes.create(name=name, base_url=fake.url, api_key="k", trust="home_lan", trust_ack=True)
    result = asyncio.run(nodes.probe(node))
    return result, nodes.view(nodes.get(node["id"]))


def test_probe_reads_full_controldeck_node(fresh_nodes):
    fake = FakeNode(full=True)
    fresh_nodes.append(fake)
    result, view = _probe(fake)
    assert result["ok"] and "/slots" not in fake.paths                # /node で枠が取れたので /slots は読まない
    assert view["gpu"]["vram_free_mb"] == 900 and view["loaded"] == ["chat-a"]
    assert view["slots_total"] == 4 and view["slots_busy"] == 1
    assert view["info"]["os"] == "linux" and view["model_info"][0]["context_length"] == 4096
    assert view["wake_seen"]["mac"] == "aa:bb:cc:dd:ee:01" and view["wake_seen"]["broadcast"] == "192.168.1.255"      # 起こし方の欄を自動で埋める値
    assert view["models"] == ["chat-a"]            # 埋め込みの役は会話のモデルに数えない（役の一覧は infer_models が持つ）


def test_the_machine_tells_its_cpu_and_memory_from_what_it_remembers(fake_machine, monkeypatch):
    """system は、監視が覚えている標本だけから作る（cpu は 5 きざみ）。標本がまだ無ければ null で、測りに行かない。"""
    from app.monitoring.collector import collector

    assert node_status.build()["system"] == {"cpu_percent": None, "memory_used_mb": None, "memory_total_mb": None}
    monkeypatch.setattr(collector, "latest", {"cpu": {"percent": 42.9}, "memory": {"used": 10 * 1024 ** 3, "total": 64 * 1024 ** 3}})
    assert node_status.build()["system"] == {"cpu_percent": 45, "memory_used_mb": 10240, "memory_total_mb": 65536}


def test_probe_remembers_the_system_and_the_game(fresh_nodes):
    """健康確認は、相手の AONEXIS の system と、ゲーム中の代理のゲームの名前・始まった時刻を覚え、終わったら忘れる。古い版は None のまま。"""
    full, agent = FakeNode(full=True), FakeNode(full=False)
    fresh_nodes.extend([full, agent])
    _, view = _probe(full)
    assert nodes.state(view["id"]).system is None
    full.extra = {"system": {"cpu_percent": 35, "memory_used_mb": 9000, "memory_total_mb": 32000, "other": "x"}}
    asyncio.run(nodes.probe(nodes.get(view["id"])))
    assert nodes.state(view["id"]).system == {"cpu_percent": 35, "memory_used_mb": 9000, "memory_total_mb": 32000}

    agent.extra = {"busy": True, "reason": "gaming", "since": 1_790_000_000.0, "game": {"app_id": "1", "name": "作り物の冒険", "source": "reaper", "pids": [1]}}
    _, view = _probe(agent, "agent")
    held = nodes.state(view["id"])
    assert view["status"] == "busy" and (held.game, held.busy_since) == ("作り物の冒険", 1_790_000_000.0)
    agent.extra = {}
    asyncio.run(nodes.probe(nodes.get(view["id"])))
    assert (held.busy, held.game, held.busy_since) == (False, None, 0.0)


@pytest.mark.parametrize("body, want", [
    ({"game": None, "since": None}, {}), ({"game": {"name": None, "app_id": "1"}}, {}), ({"game": "文字"}, {}), ({"game": {"name": " 冒険 "}}, {"game": "冒険"}),
    ({"game": {"name": "配信中", "source": "steamshine"}}, {}), ({"since": "2026-12-31T00:00:00+00:00"}, {"busy_since": 1_798_675_200.0}), ({"since": "きのう"}, {}), ({"since": 9e12}, {}), ({"since": True}, {})])
def test_odd_game_answers_are_dropped(body, want):
    """代理の game と since は、形が違えば捨てる。配信の名前は、ゲームの名前にしない。"""
    assert nodes.parse_status({"busy": True, "reason": "gaming", **body}) == {"busy": True, "reason": "gaming", **want}


def test_probe_still_reads_node_agent_shape(fresh_nodes):
    fake = FakeNode(full=False)
    fresh_nodes.append(fake)
    result, view = _probe(fake)
    assert result["ok"] and "/v1/node" not in fake.paths             # 代理には新しい口を叩かない（llama-swap へ流れてしまう）
    assert view["gpu"]["vram_total_mb"] == 2000 and view["loaded"] == ["chat-a"]
    assert view["slots_total"] == 2 and view["slots_busy"] == 1 and view["info"]["kind"] == "steamos"


def test_probe_old_node_without_any_status_still_up(fresh_nodes):
    fake = FakeNode(full=False)
    fresh_nodes.append(fake)
    fake.full = None                                                  # 全部 404（/v1/models 以外）
    result, view = _probe(fake)
    assert result["ok"] and view["gpu"] is None and view["info"] is None and view["status"] == "up"


def test_probe_reads_ctx_of_v1_models_as_context_length(fresh_nodes):
    """目的: 代理の /v1/models の ctx（約束の名前）が model_info の context_length に入り、Add-on の一覧の context_tokens に出る。
    根拠: 2026-12-20 本番のゲーム PC の qwen4-radiance-iq6r が context_tokens None で TaleForge へ渡った（/status の models は ctx を持たない）。"""
    from app.models_mgmt import ai_gateway

    fake = FakeNode(full=False)
    fresh_nodes.append(fake)
    _, view = _probe(fake)
    by_id = {m["id"]: m for m in view["model_info"]}
    assert by_id["chat-a"]["context_length"] == 131072
    node = nodes.list_nodes()[0]
    assert ai_gateway._node_context(node, "chat-a") == 131072
    assert ai_gateway._node_context(node, "none") is None


def test_merge_v1_context_prefers_status_value():
    assert nodes._merge_v1_context([{"id": "a", "context_length": 4096}], [{"id": "a", "ctx": 999}]) == [{"id": "a", "context_length": 4096}]
    assert nodes._merge_v1_context([{"id": "a", "context_length": None}], [{"id": "a", "ctx": 999}]) == [{"id": "a", "context_length": 999}]
    assert nodes._merge_v1_context(None, [{"id": "a"}, {"id": "b", "ctx": True}, {"id": "c", "ctx": 0}]) is None
    # 素の llama-server（AONEXIS も代理も無い機械）。これが分からないと、「自動」の依頼をその機械へ回せない
    assert nodes._merge_v1_context(None, [{"id": "a", "meta": {"n_ctx": 32768, "n_ctx_train": 1048576}}, {"id": "b", "meta": None}, "x"]) == [{"id": "a", "context_length": 32768}]
