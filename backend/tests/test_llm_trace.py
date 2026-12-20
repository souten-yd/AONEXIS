"""LLM の使われ方の記録（呼び出し元ごと）・ゲートウェイの鎖の段ごとの時間・アイドル解放の影（models_mgmt/llm_trace.py）。

目的: 最適化（docs/design-llm-route-optimization.md の P1〜P4）の効果を数で確かめる材料を、振る舞いを変えずに残すこと。
  ① 呼び出し元・種類・モデルごとの回数・トークン・時間・載せ替えが 1 分のまとめで出る（要求ごとにディスクへ書かない・軽い）
  ② ゲートウェイの 1 要求の中の段（認証・解決・調停・準備・借り受け・起動の確認・転送）と list_instances の回数・時間が出る
  ③ アイドル解放のとき「伸ばすべきだったか」を判断して記録するだけで、解放は止めない
根拠: 2026-12-01 利用者「LLM 関連機能の経路を棚卸しし、無駄や無理を排除して最適化」。設計書の「上乗せ 134 ms の主因は
list_instances の引き直し 5〜7 回」は読んだ上での見立てで、この記録で確かめる。誰が使ったかがローカルでは記録に残らなかった。"""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from app.diagnostics import loadstore
from app.diagnostics.load import LoadRecorder
from app.models_mgmt import gateway, live_stats, llm_trace, local_llm, resource_provider
from app.resources import broker as broker_module
from app.resources.broker import ResourceBroker
from app.resources.devices import fake_devices
from app.resources.schema import ResourceRequest


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    # 負荷の記録の置き場は試験ごとに別にする（全体の実行では、前の試験が同じ置き場へ書いた LLM の記録が混ざって揺れた。2026-12-02）
    loadstore.close()
    monkeypatch.setattr(loadstore, "path", lambda: tmp_path / "load.sqlite3")
    # session の `client`（lifespan）の collector が、常駐の recorder.flush で llm_trace の集計を 1 分ごとに
    # 抜き取り、同じ置き場へ書く。試験の最中に走ると件数が減ったり別の分に混ざったりして揺れた（台帳 #7・#8）。
    # 試験は自分で作った LoadRecorder を flush するので、常駐の flush だけを空にする。
    from app.diagnostics import load as load_history

    monkeypatch.setattr(load_history.recorder, "flush", lambda *args, **kwargs: 0)
    llm_trace.reset()
    llm_trace.enabled = True
    yield
    llm_trace.reset()
    loadstore.close()


# ---------------------------------------------------------------- ① 使用の記録
def test_record_call_aggregates_per_caller_kind_model_and_drains_once():
    for _ in range(3):
        llm_trace.record_call("assistant", "direct", "Qwen3.8-27B", prompt_tokens=100, completion_tokens=20, duration_ms=1000)
    llm_trace.record_call("opencode", "gateway", "Qwen3.8-27B", prompt_tokens=5, completion_tokens=1, duration_ms=200,
                          wait_ms=40, swapped=True)
    out = llm_trace.drain_load_metrics()
    base = "llm.use.assistant.direct.Qwen3_8-27B"      # モデルの . は _ に（指標名の区切りと衝突しない）
    assert out[f"{base}.calls"] == 3 and out[f"{base}.tok_in"] == 300 and out[f"{base}.tok_out"] == 60
    assert out[f"{base}.ms"] == 3000
    gw = "llm.use.opencode.gateway.Qwen3_8-27B"
    assert out[f"{gw}.swaps"] == 1 and out[f"{gw}.wait_ms"] == 40
    assert llm_trace.drain_load_metrics() == {}          # 取り出したら空（次の 1 分へ持ち越さない）


def test_recording_never_writes_to_disk_per_request_and_is_light(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("要求ごとに書いてはいけない")

    monkeypatch.setattr(loadstore, "write_minute", boom)
    started = time.perf_counter()
    for i in range(20000):
        llm_trace.record_call("news", "direct", f"m{i % 5}", prompt_tokens=10, completion_tokens=5, duration_ms=3.0)
    per_call_us = (time.perf_counter() - started) / 20000 * 1e6
    assert per_call_us < 200, f"1 件 {per_call_us:.0f}us は重い"
    assert len(llm_trace.drain_load_metrics()) == 5 * 4   # 行の数は（呼び出し元×モデル）で、件数に比例しない


def test_rows_are_capped_so_a_flood_of_names_cannot_grow_memory():
    for i in range(llm_trace.MAX_KEYS + 50):
        llm_trace.record_call(f"c{i}", "direct", "m", duration_ms=1)
    assert len(llm_trace._use) <= llm_trace.MAX_KEYS + 1   # noqa: SLF001 - あふれた分は other に


def test_disabled_recording_changes_nothing_and_records_nothing():
    llm_trace.enabled = False
    llm_trace.record_call("a", "direct", "m", duration_ms=1)
    assert llm_trace.begin_chain() is None
    assert llm_trace.drain_load_metrics() == {}


def test_caller_is_inferred_from_the_calling_feature_module_and_can_be_named():
    ns = {"__name__": "app.patents.judge", "llm_trace": llm_trace}
    exec("def call():\n    return llm_trace.infer_caller()\n", ns)      # noqa: S102 - 呼び出し元の module 名を偽る試験
    assert ns["call"]() == "patents"
    ns = {"__name__": "app.workflows.chat_router", "llm_trace": llm_trace}
    exec("def call():\n    return llm_trace.infer_caller()\n", ns)      # noqa: S102
    assert ns["call"]() == "assistant"
    ns = {"__name__": "app.addon_runtime.ai", "llm_trace": llm_trace}
    exec("def call():\n    return llm_trace.infer_caller()\n", ns)      # noqa: S102
    assert ns["call"]() == "addon"
    with llm_trace.caller_scope("deep_research"):
        assert llm_trace.infer_caller() == "deep_research"
    assert llm_trace.infer_caller() == "internal"        # 機能の module が無ければ internal


def test_live_stats_end_records_the_request_with_tokens_and_swap_flag():
    timing = live_stats.begin(9101, caller="assistant", kind="direct", model="m1", wait_ms=4200, swapped=True)
    live_stats.end(timing, {"prompt_tokens": 50, "completion_tokens": 7})
    plain = live_stats.begin(9102)                         # kind を渡さない呼び出しは記録しない（従来どおり）
    live_stats.end(plain, {"prompt_tokens": 1, "completion_tokens": 1})
    ext = live_stats.begin(9103, local=False, kind="gateway", caller="api", model="cloud:x")
    live_stats.end(ext, None)                              # 外部のモデルはローカルの使用ではない
    out = llm_trace.drain_load_metrics()
    base = "llm.use.assistant.direct.m1"
    assert out[f"{base}.calls"] == 1 and out[f"{base}.tok_in"] == 50 and out[f"{base}.tok_out"] == 7
    assert out[f"{base}.swaps"] == 1 and out[f"{base}.wait_ms"] == 4200
    assert not [k for k in out if "cloud" in k or ".api." in k]


def test_tokens_are_read_from_the_tail_without_parsing_the_whole_body():
    body = b'{"choices":[{"message":{"content":"' + b"x" * 100000 + b'"}}],"usage":{"prompt_tokens":123,"completion_tokens":45}}'
    assert llm_trace.tokens_from_body(body) == (123, 45)
    assert llm_trace.tokens_from_body(b'{"data":[{"embedding":[0.1]}]}') == (0, 0)
    assert llm_trace.tokens_from_body(None) == (0, 0)


def test_post_json_records_embed_rerank_and_direct_but_not_gateway_or_provider_calls(monkeypatch):
    from app.models_mgmt import runtime_provider as rp

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda *a, **k: original(
        *a, **{**k, "transport": httpx.MockTransport(lambda r: httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 9, "completion_tokens": 3}}))}))
    local = rp.RuntimeChatRequest(base_url="http://127.0.0.1:8094/v1", model="bge-m3", messages=[])
    gate = rp.RuntimeChatRequest(base_url=f"http://127.0.0.1:8000{gateway.API_PATH}", model="m", messages=[])

    async def run():
        await rp.post_json(local, "/embeddings", {})
        await rp.post_json(local, "/rerank", {})
        await rp.post_json(local, "/chat/completions", {})
        await rp.post_json(local, "/chat/completions", {}, record=False)     # provider.complete 経由（live_stats が記録する）
        await rp.post_json(gate, "/chat/completions", {})                    # ゲートウェイ宛はゲートウェイが記録する

    asyncio.run(run())
    out = llm_trace.drain_load_metrics()
    kinds = {k.split(".")[3]: v for k, v in out.items() if k.startswith("llm.use.") and k.endswith(".calls")}
    assert kinds == {"embed": 1, "rerank": 1, "direct": 1}
    assert [v for k, v in out.items() if k.endswith(".direct.bge-m3.tok_in")] == [9]


# ---------------------------------------------------------------- ② 鎖の段ごとの時間
def test_chain_collects_stage_times_and_list_instances_count_across_threads():
    async def scenario():
        chain = llm_trace.begin_chain()
        with llm_trace.stage("resolve"):
            await asyncio.to_thread(lambda: [llm_trace.note_list_instances(2.0) for _ in range(3)])   # to_thread へも鎖が届く
        with llm_trace.stage("forward"):
            await asyncio.sleep(0.01)
        chain.finish()
        chain.finish()                                      # 何度呼んでも 1 回だけ数える
        return chain

    chain = asyncio.run(scenario())
    assert chain.list_n == 3 and chain.list_ms == pytest.approx(6.0)
    out = llm_trace.drain_load_metrics()
    assert out["llm.stage.resolve.n"] == 1 and out["llm.stage.forward.p50"] >= 10
    assert out["llm.stage.list_n.p50"] == 3
    assert out["llm.stage.pre_total.p50"] == out["llm.stage.resolve.p50"]      # forward は上乗せに数えない
    assert out["llm.list_instances.calls"] == 3


def test_stage_without_a_chain_is_a_noop():
    with llm_trace.stage("lease"):
        pass
    assert llm_trace.drain_load_metrics() == {}


def test_local_llm_list_instances_is_counted(monkeypatch):
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: [{"alias": "a"}])
    monkeypatch.setattr(local_llm, "_strata_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_maya_s_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_container_instances", lambda runtime: [])
    assert [i["alias"] for i in local_llm.list_instances()] == ["a"]   # 重みの印（weights_*）が付くので alias で見る
    assert local_llm.find("a") == {"alias": "a"}            # find も list_instances を引く
    assert llm_trace.drain_load_metrics()["llm.list_instances.calls"] == 2


class _Request:
    def __init__(self, caller: str = "opencode"):
        self.headers = {gateway.CLIENT_HEADER: caller}

    async def json(self) -> dict:
        return {"model": "chat", "messages": [{"role": "user", "content": "hello"}]}

    async def is_disconnected(self) -> bool:
        return False


def _gateway_setup(monkeypatch):
    broker = ResourceBroker(fake_devices(100))
    adapter = resource_provider.LocalLlmCapacityProvider(broker.devices, broker.telemetry)
    monkeypatch.setattr(resource_provider, "_provider", adapter)
    monkeypatch.setattr(broker_module, "broker", broker)
    monkeypatch.setattr(gateway, "_authorize", lambda request: None)
    monkeypatch.setattr(local_llm, "_llama_instances", lambda: [{"alias": "chat", "port": 8090, "role": "llm", "loaded": False, "runtime": "llama.cpp"}])
    monkeypatch.setattr(local_llm, "_strata_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_maya_s_instances", lambda: [])
    monkeypatch.setattr(local_llm, "_container_instances", lambda runtime: [])
    monkeypatch.setattr(gateway, "_record_gateway_oom", lambda *args: None)
    monkeypatch.setattr(local_llm, "residency_key_for_alias", lambda alias: "llama:chat")

    def requirement(alias: str, job_id: str) -> ResourceRequest:
        return ResourceRequest.model_validate({
            "owner": f"llm:{alias}", "job_id": job_id, "device": "gpu0",
            "vram": {"resident_bytes": 1, "execution_peak_bytes": 1, "cold_load_peak_bytes": 1,
                     "headroom_bytes": 0, "confidence": "measured"},
            "compute_mode": "endpoint-managed", "residency_key": "llama:chat"})

    monkeypatch.setattr(adapter, "resource_request", requirement)

    async def ready(alias, timeout_seconds):
        return True

    async def admit(*args):
        return {"accepting": True}

    monkeypatch.setattr(local_llm, "ensure_ready", ready)
    monkeypatch.setattr(gateway, "_admit", admit)
    real = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 2}}))
    monkeypatch.setattr(gateway.httpx, "AsyncClient", lambda **kw: real(**{**kw, "transport": transport}))


def test_gateway_request_records_stages_the_list_instances_count_and_the_caller(monkeypatch):
    _gateway_setup(monkeypatch)
    response = asyncio.run(gateway.gateway_chat(_Request("visual-review")))
    assert response.status_code == 200
    out = llm_trace.drain_load_metrics()
    stages = {k.split(".")[2] for k in out if k.startswith("llm.stage.")}
    assert {"auth", "parse", "resolve", "swap", "prepare_switch", "lease", "ready", "admit", "forward",
            "pre_total", "list_n"} <= stages
    assert out["llm.stage.list_n.p50"] >= 1                 # resolve_instance が list_instances を引いた
    base = "llm.use.visual-review.gateway.chat"            # 識別ヘッダの値のまま記録される（CALLERS の外でも）
    assert out[f"{base}.calls"] == 1 and out[f"{base}.tok_in"] == 11 and out[f"{base}.tok_out"] == 2
    assert out[f"{base}.swaps"] == 1                        # loaded=False だったので「載せ替え（起動）を伴った」


def test_gateway_failure_still_finishes_the_chain(monkeypatch):
    _gateway_setup(monkeypatch)

    async def boom(alias, timeout_seconds):
        raise RuntimeError("start failed")

    monkeypatch.setattr(local_llm, "ensure_ready", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(gateway.gateway_chat(_Request()))
    out = llm_trace.drain_load_metrics()
    assert out["llm.stage.auth.n"] == 1 and out["llm.stage.resolve.n"] == 1       # 途中で落ちても集計に出る
    assert not [k for k in out if k.startswith("llm.use.")]


def test_load_recorder_flush_stores_llm_metrics_and_usage_summary_reads_them():
    llm_trace.record_call("assistant", "direct", "m", prompt_tokens=10, completion_tokens=2, duration_ms=500, swapped=True)
    llm_trace.record_call("assistant", "direct", "m", prompt_tokens=10, completion_tokens=2, duration_ms=1500)
    chain = llm_trace.begin_chain()
    chain.add("forward", 30.0)
    chain.add("resolve", 12.0)
    chain.finish()
    recorder = LoadRecorder()
    now = time.time()
    recorder.flush(now)
    summary = llm_trace.usage_summary(1.0, now + 30)
    row = next(r for r in summary["by_caller"] if r["caller"] == "assistant")
    assert row["calls"] == 2 and row["tok_in"] == 20 and row["avg_ms"] == 1000 and row["swaps"] == 1
    assert summary["stages"]["resolve"]["p50"] == 12.0 and summary["stages"]["forward"]["n"] == 1
    assert next(r for r in summary["by_model"] if r["model"] == "m")["calls"] == 2


def test_usage_metrics_do_not_flood_the_default_load_series_or_summary():
    from app.diagnostics import router

    assert "llm." in router._LOAD_PREFIXES and "llm." in router._LOAD_DEFAULT_SKIP      # noqa: SLF001
    llm_trace.record_call("a", "direct", "m", duration_ms=1)
    LoadRecorder().flush(time.time())
    assert not [k for k in loadstore.summary(1.0)["metrics"] if k.startswith("llm.")]


def test_hour_rollup_keeps_per_minute_sums_recoverable():
    merged = loadstore.merge([(1.0, {"llm.use.a.direct.m.calls": [10.0, 10.0]}), (1.0, {})])
    assert merged["llm.use.a.direct.m.calls"][0] == 5.0          # 行に無い分は 0（平均 × 行数 = 合計）


# ---------------------------------------------------------------- ③ アイドル解放の影（P2）
def test_idle_release_is_judged_and_recorded_but_extends_only_after_two_quick_rereads(tmp_path):
    now = 1_000_000.0
    first = llm_trace.idle_release("radiance", "R1", 30, now)
    assert first["extend"] is False and first["streak"] == 0
    llm_trace._note_model_call("R1", now + 120)                 # noqa: SLF001 - 2 分後に読み直し（5 分以内）
    second = llm_trace.idle_release("radiance", "R1", 30, now + 2000)
    assert second["extend"] is False and second["streak"] == 1
    llm_trace._note_model_call("R1", now + 2000 + 600)          # noqa: SLF001 - 10 分後（15 分以内）
    third = llm_trace.idle_release("radiance", "R1", 30, now + 5000)
    assert third["streak"] == 2 and third["extend"] is True     # 2 回続いた → 伸ばすべきだった
    out = llm_trace.drain_load_metrics()
    assert out["llm.idle.release"] == 3 and out["llm.idle.would_extend"] == 1
    assert out["llm.idle.reread_5m"] == 1 and out["llm.idle.reread_30m"] == 2


def test_late_reread_breaks_the_streak_and_is_not_counted_as_quick():
    now = 2_000_000.0
    llm_trace.idle_release("strata", "S1", 30, now)
    llm_trace._note_model_call("S1", now + 3600)                # noqa: SLF001 - 1 時間後は追跡の窓（30 分）の外
    again = llm_trace.idle_release("strata", "S1", 30, now + 7200)
    assert again["streak"] == 0 and again["extend"] is False
    assert "llm.idle.reread_30m" not in llm_trace.drain_load_metrics()


def test_median_gap_between_recent_calls_is_reported():
    base = 3_000_000.0
    for offset in (0, 60, 180, 420):                            # 間隔 60・120・240 秒
        llm_trace._note_model_call("G1", base + offset)         # noqa: SLF001
    result = llm_trace.idle_release("llama", "G1", 30, base + 5000)
    assert result["median_gap_s"] == 120.0


def test_idle_history_survives_a_restart_and_keeps_following_the_pending_reread():
    now = time.time()
    llm_trace.idle_release("radiance", "R2", 30, now - 60)
    llm_trace._history = None                                   # noqa: SLF001 - 再起動（メモリの状態を捨てる）
    llm_trace._pending_reread.clear()                           # noqa: SLF001
    llm_trace.drain_load_metrics()                              # 初回の取り出しで履歴を読み直し、読み直し待ちを復元する
    llm_trace._note_model_call("R2", now)                       # noqa: SLF001
    assert llm_trace.drain_load_metrics()["llm.idle.reread_5m"] == 1


def test_idle_unload_once_records_the_shadow_and_still_stops_the_model(monkeypatch):
    """記録を足しても解放は今のまま（止める・止めない判定を変えない）。"""
    from app.models_mgmt import large_model_lifecycle as lml
    from app.models_mgmt.runtime_policy import RuntimePolicy

    stopped = []
    monkeypatch.setattr(lml, "_loaded_models", lambda: [("radiance", {"alias": "R3", "port": 0})])
    monkeypatch.setattr(lml, "last_used", lambda runtime, alias: 1.0)
    monkeypatch.setattr(lml, "_client_connected", lambda port: False)
    monkeypatch.setattr(lml, "container_modules", lambda: {"radiance": type("M", (), {
        "stop_instance": staticmethod(lambda alias: (stopped.append(alias) or True, ""))})})
    monkeypatch.setattr("app.models_mgmt.runtime_policy.get_policy",
                        lambda: RuntimePolicy(idle_unload_enabled=True, idle_unload_minutes=30))
    result = asyncio.run(lml.idle_unload_once(now=10_000.0))
    assert result == ["radiance:R3"] and stopped == ["R3"]
    assert llm_trace.drain_load_metrics()["llm.idle.release"] == 1


def test_llm_usage_api_and_report_show_usage_by_caller(admin_client):
    from fastapi.testclient import TestClient

    from app.diagnostics import report
    from app.main import app

    llm_trace.record_call("patents", "direct", "Qwen", prompt_tokens=7, completion_tokens=3, duration_ms=250)
    LoadRecorder().flush(time.time())
    assert TestClient(app).get("/api/v1/diagnostics/llm-usage").status_code in (401, 403)
    response = admin_client.get("/api/v1/diagnostics/llm-usage?hours=1")
    assert response.status_code == 200, response.text
    assert any(r["caller"] == "patents" and r["calls"] == 1 for r in response.json()["by_caller"])
    usage = report._llm_usage(1.0)      # noqa: SLF001 - 診断レポートが載せる要約（report.build 全体は重いので節だけ）
    assert usage and usage["by_caller"][0]["caller"] == "patents"
