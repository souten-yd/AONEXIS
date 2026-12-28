"""会話の始まりの段（起動・順番待ち・プリフィル）を実態どおり出す（models_mgmt/model_wait.py）。

目的: 最初の 1 トークンが出るまでの間、モデルを起動している間や他のモデルの起動を待っている間に
「プリフィル中」と出さない。載っていてプロンプトを読んでいる間だけプリフィルと出す。
根拠: 2026-11-29 利用者「AI アシスタントでモデルをロードしていなくて会話を始めると『プリフィル中』と表示されるが、
実際はモデルのロード中だったり、状態がおかしい」。会話の最初に一律で phase=prefill を送っていた。
"""
from __future__ import annotations

import asyncio

import pytest

from app.models_mgmt import gateway, model_wait, swap_scheduler, vram_gate
from app.models_mgmt.swap_scheduler import ModelInfo, Settings, Snapshot, SwapScheduler


def test_loaded_model_is_prefill_and_unloaded_is_loading():
    assert model_wait.classify(None, local=True, loaded=True)["phase"] == "prefill"
    assert model_wait.classify(None, local=True, loaded=False)["phase"] == "loading"
    started = model_wait.classify(None, local=True, loaded=False, starting=True)
    assert started["phase"] == "loading" and "起動" in started["detail"]


def test_waiting_for_another_start_names_the_model_being_waited_for():
    state = model_wait.classify({"kind": "queued_start", "waiting_for": ["maya-glm"]}, local=True, loaded=False)
    assert state["phase"] == "queued" and "maya-glm" in state["detail"] and "起動の終わり" in state["detail"]
    swap = model_wait.classify({"kind": "queued_swap", "waiting_for": ["strata-x"]}, local=True, loaded=False)
    assert swap["phase"] == "queued" and "strata-x" in swap["detail"]
    assert model_wait.classify({"kind": "loading"}, local=True, loaded=False)["phase"] == "loading"


def test_external_model_is_not_called_prefill():
    """クラウドなどこちらで段が見えないモデルは、プリフィルと言わず応答待ち。"""
    assert model_wait.classify(None, local=False, loaded=None)["phase"] == "waiting"


def test_scheduler_reports_why_a_request_is_waiting():
    infos = {"A": ModelInfo("A", "strata", loaded=False, starting=True), "B": ModelInfo("B", "maya-s")}
    sched = SwapScheduler(snapshot=lambda: Snapshot(infos, False), loader=lambda alias: asyncio.sleep(0.3),
                          settings=lambda: Settings(aging_seconds=30.0, prefetch=False), poll_seconds=0.02)

    async def scenario():
        waiter = asyncio.create_task(sched.acquire("B"))
        await asyncio.sleep(0.15)
        state = sched.wait_state("B")
        waiter.cancel()
        return state

    state = asyncio.run(asyncio.wait_for(scenario(), timeout=10))
    assert state is not None and state["kind"] == "queued_start" and state["waiting_for"] == ["A"]
    assert sched.wait_state("Z") is None, "待っていないモデルは None（プリフィル側へ）"


@pytest.mark.parametrize("base", ["http://127.0.0.1:8100/v1", "http://127.0.0.1:8765/api/v1/llm/v1"])
def test_a_chat_shows_loading_and_the_wait_for_memory(monkeypatch, base):
    """目的: モデルへ直に送る会話でも、ゲートウェイ越しでも、載っていない間はプリフィルと言わず、メモリーの空き待ちは空きと必要の量を出す。
    根拠: 2026-12-28 Mac の予行。直に送る会話で、載っていないモデルが 2 分間「読み込み中（プリフィル）」と出ていた。"""
    monkeypatch.setattr(gateway, "resolve_instance", lambda model: {"alias": "gemma"})
    monkeypatch.setattr(model_wait, "_on_machine", lambda model, messages: None)
    monkeypatch.setattr(swap_scheduler, "default_snapshot",
                        lambda: Snapshot({"gemma": ModelInfo("gemma", "mlx", loaded=False, port=8100)}, False))
    monkeypatch.setattr(vram_gate, "_waiting", {})
    assert asyncio.run(model_wait.current(base, "gemma"))["phase"] == "loading"
    vram_gate._waiting["gemma"] = {"message": "メモリーの空きを待っています", "free_bytes": int(11.2 * 2 ** 30), "need_bytes": int(15.5 * 2 ** 30)}
    assert asyncio.run(model_wait.current(base, "gemma")) == {
        "phase": "queued", "detail": "メモリーの空きを待っています（空き 約 11 GiB・必要 15.5 GiB）"}


def test_an_address_that_is_not_ours_keeps_the_old_wording(monkeypatch):
    """目的: 登録に無い宛先（別の機械・自分で立てたサーバー）は、これまでどおりの段にする。"""
    monkeypatch.setattr(swap_scheduler, "default_snapshot",
                        lambda: Snapshot({"gemma": ModelInfo("gemma", "mlx", port=8100)}, False))
    assert asyncio.run(model_wait.current("https://api.example.com/v1", "x"))["phase"] == "waiting"
    assert model_wait._alias_at("http://192.168.1.20:8100/v1") == "" == model_wait._alias_at("http://127.0.0.1:8200/v1") == model_wait._alias_at("http://127.0.0.1/v1")
