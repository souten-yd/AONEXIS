"""この Mac で動く Splash が、ほかのランタイムと同じ画面（Home・Models・既定のランタイム）に出て、操作できること。

目的:
(1) 動いている Splash が稼働中のモデルとして出て、速さと「生成中」が分かること。止めれば出ないこと
(2) Models の一覧に出て、起動・停止と自動起動の切り替えができること。失敗は理由つきで返すこと
(3) 既定のランタイムとして選べ、「自動」の会話が Splash へ流れること。ほかの GPU の設定を触らないこと
(4) Linux・別の機械の Mac・手元と認めていないノードでは、何も増えないこと
(5) Mac の常駐の操作が、ControlDeck の部品だけを対象にし、止めても自動起動の設定を変えないこと
根拠: 2026-12-21 利用者「モデル乗っていないと出る。ランタイムも優先起動もない」（Mac の Home。Splash は動いていた）。
対象: feature:models, api:GET /api/v1/models/splash, api:PUT /api/v1/models/splash, file:backend/app/models_mgmt/splash.py, file:backend/app/platforms/macos.py, file:backend/app/monitoring/gpu.py
評価: 模擬の OpenAI 互換ノード（test_inference_nodes と同じ Mock）を実際の httpx で中継する。常駐の操作は偽の窓口・偽の命令に差し替える。
"""
from __future__ import annotations

import asyncio
import plistlib

import pytest

from app.models_mgmt import capacity, gateway, live_stats, local_llm, nodes, provider_adapters, runtime_policy, splash
from app.platforms import macos
from tests.conftest import CSRF_HEADERS
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture

ALIAS = "maker/Some-Model-GGUF:UD-Q4"


class FakeHost:
    name, has_login_services = "macos", True

    def __init__(self):
        self.state = {"installed": True, "operable": True, "running": True, "pid": 1, "autostart": True}
        self.error = ""

    def login_service(self, name):
        assert name == "llm"
        return dict(self.state)

    def login_service_run(self, name, running):
        if self.error:
            return False, self.error
        self.state["running"] = running
        return True, ""

    def login_service_autostart(self, name, enabled):
        self.state["autostart"] = enabled
        return True, ""


@pytest.fixture()
def host(monkeypatch, tmp_path):
    fake = FakeHost()
    monkeypatch.setattr(splash, "host", fake)
    monkeypatch.setattr(splash, "_status", (0.0, "", None))
    monkeypatch.setattr(runtime_policy, "_path", lambda: tmp_path / "policy.json")
    monkeypatch.setattr(local_llm, "list_instances", lambda *a, **k: [])
    monkeypatch.setattr(local_llm, "llm_instances", lambda *a, **k: [])
    return fake


@pytest.fixture()
def engine(mocks, host, monkeypatch):  # noqa: F811
    node = nodes.create(name="splash", base_url=mocks(models=(ALIAS,)).url, api_key="k", kind="mac", trust="home_lan", trust_ack=True, slots=2)
    asyncio.run(nodes.probe(node))

    async def status():
        return {"ready": True, "waiting": 1, "context": 4096, "memory_bytes": 5, "memory_limit_bytes": 9, "released": False}

    monkeypatch.setattr(splash, "engine_status", status)
    return nodes.get(node["id"])


def _rows():
    return [e for e in asyncio.run(capacity.snapshot())["endpoints"] if e["runtime"] == "splash"]


def test_a_running_splash_is_shown_as_the_loaded_model(engine, host):
    row, = _rows()
    assert (row["running_alias"], row["label"], row["slots"], row["busy"], row["phase"]) == (ALIAS, "Some-Model", 2, 0, "idle")
    assert row["ctx_total"] == 4096 and row["available"] and row["accepting"] and row["deferred"] == 1
    # 数（同時処理）はノードの行だけで数え、二重に足さない
    snap = asyncio.run(capacity.snapshot())
    assert all(ALIAS not in n.get("models", []) for n in snap["nodes"] if n.get("id") == "local")
    host.state["running"] = False
    assert _rows() == []


def test_requests_relayed_to_splash_are_timed(engine, admin_client, monkeypatch):
    port = splash.port_of(engine)
    key = admin_client.post("/api/v1/models/llm-gateway/key", headers=CSRF_HEADERS).json()["api_key"]
    auth = {"Authorization": f"Bearer {key}"}
    seen = []
    real = live_stats.end
    monkeypatch.setattr(live_stats, "end", lambda request, *a: (seen.append(live_stats.snapshot(port)["busy"]), real(request, *a)))
    for stream, text in ((True, "hello"), (False, "from-mock")):
        response = admin_client.post("/api/v1/llm/v1/chat/completions", headers=auth,
                                     json={"model": ALIAS, "stream": stream, "messages": [{"role": "user", "content": "x"}]})
        assert response.status_code == 200 and text in response.text
    assert seen == [1, 1]                                   # 処理中は 1 と数え、1 回ずつ終える
    assert live_stats.snapshot(port)["busy"] == 0           # 終わった要求が「処理中」に残らない


def test_models_list_load_unload_and_autostart(engine, host, admin_client):
    row, = admin_client.get("/api/v1/models/providers/splash/models").json()
    assert (row["id"], row["name"], row["loaded"], row["details"]["quantization"]) == (ALIAS, "Some-Model", True, "UD-Q4")
    path = "/api/v1/models/providers/splash/models/" + ALIAS.replace("/", "%2F")
    assert admin_client.post(path + "/unload", json={}, headers=CSRF_HEADERS).status_code == 200 and not host.state["running"]
    assert admin_client.post(path + "/load", json={}, headers=CSRF_HEADERS).status_code == 200 and host.state["running"]
    body = admin_client.put("/api/v1/models/splash", json={"autostart": False}, headers=CSRF_HEADERS).json()
    assert body["autostart"] is False and body["loaded"] is True
    host.state["operable"] = False          # 起動し直せない環境では、止めることも受け付けない
    with pytest.raises(provider_adapters.ProviderError, match="起動・停止できません"):
        asyncio.run(provider_adapters.unload_model("splash", ALIAS))
    assert host.state["running"] and splash.model()["registered"] and not splash.model()["controllable"]
    host.state["operable"] = True
    host.error, host.state["running"] = "起動しませんでした", False      # 動いている物のロードは何もしない
    with pytest.raises(provider_adapters.ProviderError, match="起動しませんでした"):
        asyncio.run(provider_adapters.load_model("splash", ALIAS))
    with pytest.raises(provider_adapters.ProviderError, match="登録されていません"):
        asyncio.run(provider_adapters.unload_model("splash", "other"))


def test_splash_is_a_selectable_default_runtime(engine, host, admin_client, monkeypatch):
    from app.models_mgmt import amd_gpu

    monkeypatch.setattr(amd_gpu, "apply_profile", lambda *a, **k: pytest.fail("AMD の GPU の設定を触った"))
    assert runtime_policy.get_policy().selected_runtime == "splash"        # Splash だけの Mac の初期値
    monkeypatch.setattr(gateway, "resolve_instance", lambda *a, **k: {"alias": "here", "port": 1})
    runtime_policy.save_policy(runtime_policy.RuntimePolicy(selected_runtime="llama.cpp"))
    assert gateway.settle_auto("auto") == "auto"
    saved = admin_client.put("/api/v1/models/runtime-policy", json={"selected_runtime": "splash", "selected_backend": ""}, headers=CSRF_HEADERS)
    assert saved.status_code == 200, saved.text
    option = next(r for r in saved.json()["runtimes"] if r["id"] == "splash")
    assert option["selected"] and option["installed"] and option["running"]
    assert {"runtime": "splash", "alias": ALIAS, "name": "Some-Model", "ready": True} in saved.json()["startup_models"]
    assert gateway.settle_auto("auto") == ALIAS and gateway.settle_auto("named") == "named"
    from app.models_mgmt import ai_gateway

    assert asyncio.run(ai_gateway.resolve_ai_target("text.generate")).model == ALIAS
    with pytest.raises(ai_gateway.AITargetUnavailable, match="画像"):
        asyncio.run(ai_gateway.resolve_ai_target("vision.analyze"))


@pytest.mark.parametrize("change", ["linux", "another-machine", "untrusted", "not-mac"])
def test_nothing_is_added_elsewhere(engine, host, monkeypatch, change):
    if change == "linux":
        host.has_login_services = False
    elif change == "untrusted":
        monkeypatch.setattr(nodes, "is_hand", lambda n: False)
    else:
        patch = {"base_url": "http://192.0.2.7:1/v1"} if change == "another-machine" else {"kind": "linux"}
        monkeypatch.setattr(nodes, "list_nodes", lambda: [{**engine, **patch}])
    assert splash.node() is None and splash.model() is None and _rows() == []
    assert asyncio.run(provider_adapters.list_models("splash")) == []
    assert all(r["id"] != "splash" for r in asyncio.run(runtime_policy.environment())["runtimes"])
    with pytest.raises(ValueError):
        asyncio.run(runtime_policy.apply_selection(runtime_policy.RuntimePolicy(selected_runtime="splash")))


def test_status_reads_only_what_the_screen_needs():
    body = {"ready": True, "maximum_context_tokens": 8, "admission": {"waiting": 2}, "memory_actual": {"current_bytes": 3},
            "memory_governor": {"limit_bytes": 4}, "weights": {"idle_release_seconds": 600, "released": True},
            "scheduler": {"queued": 1, "prefilling": 1, "decoding": 2, "replans": 9}}
    assert splash.parse_status(body) == {"ready": True, "waiting": 2, "active": 4, "context": 8, "memory_bytes": 3, "memory_limit_bytes": 4,
                                         "idle_release_seconds": 600, "released": True}
    assert splash.parse_status({"weights": []})["ready"] is False and splash.parse_status("x") == {}


def test_mac_service_control_only_touches_controldeck_parts(monkeypatch, tmp_path):
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "com.controldeck.llm.plist").write_text("x")
    state, calls = {"loaded": False, "disabled": True}, []
    real = macos._agent

    def agent(name):
        domain, label, _ = real(name)
        return domain, label, agents / f"{label}.plist"

    def run(*argv, timeout=5.0):
        verb, label = argv[1], '"com.controldeck.llm"'
        if verb == "print":
            return (0, "\tpid = 42\n") if state["loaded"] else (113, "")
        if verb == "print-disabled":
            return 0, f'{label} => {"disabled" if state["disabled"] else "enabled"}'
        calls.append(verb)
        if verb in ("enable", "disable"):
            state["disabled"] = verb == "disable"
        else:
            state["loaded"] = verb == "bootstrap"
        return 0, ""

    monkeypatch.setattr(macos, "_agent", agent)
    monkeypatch.setattr(macos, "_run", run)
    monkeypatch.setattr(macos, "_isolated", lambda: False)
    mac = macos.MacPlatform()
    assert mac.login_service("llm") == {"installed": True, "operable": True, "running": False, "pid": None, "autostart": False, "unknown": False}
    assert mac.login_service_run("llm", True) == (True, "")
    assert calls == ["enable", "bootstrap", "disable"]        # 今だけ動かし、自動起動は切のまま
    assert mac.login_service("llm") == {"installed": True, "operable": True, "running": True, "pid": 42, "autostart": False, "unknown": False}
    assert mac.login_service_autostart("llm", True) == (True, "") and mac.login_service("llm")["autostart"]
    assert mac.login_service_run("llm", False) == (True, "") and mac.login_service("llm")["autostart"]
    assert mac.login_service_run("llm", True) == (True, "")
    monkeypatch.setattr(macos, "_isolated", lambda: True)
    assert mac.login_service_run("llm", False)[0] is False and mac.login_service("llm")["running"]
    monkeypatch.setattr(macos, "_isolated", lambda: False)
    assert mac.login_service("other")["installed"] is False and mac.login_service_run("other", True)[0] is False
    for bad in ("../x", "com.apple.x", "", "A"):
        with pytest.raises(ValueError):
            real(bad)


def test_the_gpu_of_a_mac_is_read_without_extra_tools(monkeypatch):
    stats = {"Device Utilization %": 33, "In use system memory": 1234}
    monkeypatch.setattr(macos.smc, "sensors", type("S", (), {"hottest": staticmethod(lambda places: {macos.smc.GPU: 47.5}[places])}))
    monkeypatch.setattr(macos, "_run", lambda *a, **k: (0, plistlib.dumps([{"model": "Apple GPU X", "PerformanceStatistics": stats}]).decode()))
    sample = macos.MacPlatform().gpu()
    assert (sample["name"], sample["utilization_percent"], sample["vram_used_bytes"]) == ("Apple GPU X", 33, 1234)
    assert sample["vram_total_bytes"] > 0 and sample["temperature_c"] == 47.5
    for broken in ((1, ""), (0, "junk"), (0, plistlib.dumps([]).decode())):
        monkeypatch.setattr(macos, "_run", lambda *a, _b=broken, **k: _b)
        assert macos.MacPlatform().gpu() is None


def test_starting_another_large_model_stops_splash_unless_it_is_answering(engine, host, monkeypatch):
    """目的: Strata などを載せる前に Splash を止め、2 つの大きなモデルを同時に載せないこと。答えている途中なら断ること。
    根拠: 32GB の Mac では、Splash と Strata のモデルは同時に載らない。"""
    from app.models_mgmt import large_model_lifecycle, live_stats, llama
    from app.platforms import host as machine

    monkeypatch.setattr(machine, "unified_memory", True, raising=False)      # Splash のある機械（どの OS で試験しても同じ）
    async def nothing(*_a, **_k):
        return None

    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(llama, "release_loaded_llms", nothing)
    with pytest.raises(RuntimeError, match="答えている途中"):        # engine_status の waiting=1
        asyncio.run(large_model_lifecycle.release_for("strata"))
    assert host.state["running"]

    async def idle():
        return {"ready": True, "waiting": 0}

    monkeypatch.setattr(splash, "engine_status", idle)
    monkeypatch.setattr(live_stats, "snapshot", lambda _port: {**dict.fromkeys(
        ("busy", "tokens_per_second", "tokens_per_second_single", "prefill_tokens_per_second", "prefilling"), 0), "phase": "idle"})
    asyncio.run(large_model_lifecycle.release_for("splash"))
    assert host.state["running"]                                      # 自分のためには止めない
    asyncio.run(large_model_lifecycle.release_for("strata"))
    assert not host.state["running"]


def test_a_request_brings_splash_back_after_a_swap(engine, host, monkeypatch):
    """目的: 載せ替えで止まった Splash へ要求が来たら、ほかを降ろしてから起動すること。止められない環境では触らないこと。"""
    from app.models_mgmt import large_model_lifecycle

    freed = []

    async def release(runtime, **_k):
        freed.append(runtime)

    monkeypatch.setattr(large_model_lifecycle, "release_for", release)
    assert asyncio.run(splash.ensure_ready(ALIAS)) is False           # 動いている
    host.state["running"] = False
    assert asyncio.run(splash.ensure_ready("other")) is False
    assert asyncio.run(splash.ensure_ready(ALIAS)) is True and host.state["running"] and freed == ["splash"]
    host.state.update(running=False, operable=False)
    assert asyncio.run(splash.ensure_ready(ALIAS)) is False and freed == ["splash"]


@pytest.mark.parametrize(("available", "stops"), [(1 << 40, []), (1, ["llama.cpp"])])
def test_a_llama_model_stops_splash_only_when_memory_is_short(engine, host, monkeypatch, tmp_path, available, stops):
    """目的: 小さな llama.cpp のモデルは Splash と並べ、空きに収まらないときだけ Splash を降ろすこと。"""
    from app.models_mgmt import large_model_lifecycle
    from app.platforms import host as machine
    from app.platforms.base import Memory

    model = tmp_path / "m.gguf"
    model.write_bytes(b"x" * 100)
    freed = []

    async def release(runtime, **_k):
        freed.append(runtime)

    async def nothing(*_a, **_k):
        return True

    monkeypatch.setattr(large_model_lifecycle, "release_for", release)
    monkeypatch.setattr(large_model_lifecycle, "release_gpu_helpers", nothing)
    monkeypatch.setattr(large_model_lifecycle, "_wait_idle_requests", nothing)
    monkeypatch.setattr(large_model_lifecycle, "_loaded_models", lambda: [])
    monkeypatch.setattr(machine, "memory", lambda: Memory(total=1 << 40, available=available), raising=False)
    monkeypatch.setattr(local_llm, "find", lambda _a: {"runtime": "llama.cpp", "loaded": False, "model_path": str(model)})
    asyncio.run(large_model_lifecycle.prepare_switch("m"))
    assert freed == stops
