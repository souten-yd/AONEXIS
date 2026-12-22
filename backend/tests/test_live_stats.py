"""Prefill / generation timing for engines without llama.cpp-style metrics."""
import time

from app.models_mgmt import live_stats, model_names


def test_relayed_stream_gives_prefill_and_generation_speed():
    timing = live_stats.begin(9999)
    assert live_stats.snapshot(9999)["phase"] == "prefill"
    pending = bytearray()
    time.sleep(0.05)
    events = b"".join(b'data: {"choices":[{"delta":{"content":"x"}}]}\n\n' for _ in range(20))
    usage = live_stats.feed_sse(timing, events[:37], pending)          # split mid-event
    usage = live_stats.feed_sse(timing, events[37:] + b'data: {"choices":[],"usage":{"prompt_tokens":500,"completion_tokens":20}}\n\n', pending) or usage
    assert live_stats.snapshot(9999)["phase"] == "generate"
    time.sleep(0.05)
    live_stats.end(timing, usage)
    snap = live_stats.snapshot(9999)
    assert snap["busy"] == 0 and snap["phase"] == "idle"
    assert snap["prefill_tokens_per_second"] > 0 and snap["tokens_per_second_single"] > 0
    assert snap["last_prompt_tokens"] == 500


def test_model_names_are_uniform():
    assert model_names.from_file("/m/Qwen3.8-27B-UD-Q4_K_M.gguf") == ("Qwen3.8-27B", "UD-Q4_K_M")
    assert model_names.from_file("/m/qwen3.8-27b-iq5r-v4.rad") == ("Qwen3.8-27B", "IQ5R-V4")
    assert model_names.from_file("/m/Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf") == ("Qwen3.8-Flash-Next", "UD-IQ4_XS")


def test_busy_during_covers_requests_that_ended_since_the_last_sample():
    since = time.monotonic()
    timing = live_stats.begin(9998)
    assert live_stats.busy_now() and live_stats.busy_during(since)
    live_stats.end(timing, {"prompt_tokens": 1200, "completion_tokens": 30})
    assert not live_stats.busy_now()
    assert live_stats.busy_during(since)                 # ended after the last sample: still counted
    assert not live_stats.busy_during(time.monotonic() + 1)
    assert live_stats.last_context(9998) == 1230


def test_context_from_engine_metrics():
    running = {"live": {"prompt_total": 180000, "prompt_tokens": 2000, "generated": 512}, "requests": []}
    assert live_stats.context_from_metrics(running) == 180512
    idle = {"live": {"prompt_tokens": None, "generated": None},
            "requests": [{"prompt_total": 9000, "output_tokens": 300}, {"prompt_total": 1, "output_tokens": 1}]}
    assert live_stats.context_from_metrics(idle) == 9300
    assert live_stats.context_from_metrics({"live": {}, "requests": []}) is None
    assert live_stats.context_from_metrics("broken") is None


def test_external_model_calls_are_not_a_local_llm_working():
    """外部モデル（ゲートウェイ経由の cloud:・外の URL）を待っている間は、LLM の電気代に数えない。"""
    from app.models_mgmt.runtime_provider import _timing_target

    assert _timing_target("http://127.0.0.1:8096/v1") == (8096, True)
    assert _timing_target("http://127.0.0.1:8765/api/v1/llm/v1")[1] is False
    assert _timing_target("https://api.example.com/v1") == (0, False)
    since = time.monotonic()
    timing = live_stats.begin(8765, local=False)
    assert not live_stats.busy_now() and not live_stats.busy_during(since)
    live_stats.end(timing, None)
    assert not live_stats.busy_during(since)


def test_speeds_come_from_the_engine_own_numbers():
    """Strata / Maya-S は自分で測った速さを持つ。中継の時間から推した値より優先する。

    根拠: 2026-11-29 利用者「Models の tok/sec の表示がおかしい」。実測（Strata 0.1.69）で、読んだ 5,462 トークン・
    prompt_ms 2085 → 前処理 2,619 tok/s、decode_tok_s 98.7。プロンプト全体 ÷ 最初の文字までの時間では、
    キャッシュから読んだ分も数えて実際より大きく出る。
    """
    metrics = {"live": {"state": "generating", "tok_s": 76.9},
               "requests": [{"prompt_read": 0, "prompt_ms": 0.0, "decode_tok_s": None},
                            {"prompt_read": 5462, "prompt_ms": 2085.3, "decode_tok_s": 98.7}]}
    speeds = live_stats.speeds_from_metrics(metrics)
    assert speeds["live"] == 76.9 and speeds["decode"] == 98.7
    assert round(speeds["prefill"]) == 2619
    idle = live_stats.speeds_from_metrics({"live": {"state": "idle", "tok_s": 50.0}, "requests": []})
    assert idle == {"live": 0.0, "decode": 0.0, "prefill": 0.0}
    assert live_stats.speeds_from_metrics(None)["live"] == 0.0


def test_per_request_speed_divides_by_generating_requests():
    """生成中の「1本あたり」は、生成している本数で割った値。前の会話の値を出さない。"""
    port = 9977
    live_stats._last.pop(port, None)
    first, second = live_stats.begin(port), live_stats.begin(port)
    time.sleep(0.02)
    for request in (first, second):
        for _ in range(30):
            live_stats.delta(request, thinking=False)
    first.first_at = second.first_at = time.monotonic() - 1.0
    snap = live_stats.snapshot(port)
    assert snap["tokens_per_second"] > 0
    assert abs(snap["tokens_per_second_single"] * 2 - snap["tokens_per_second"]) < 0.2
    live_stats.end(first)
    live_stats.end(second)


def test_home_shows_generation_before_nonstream_reply(monkeypatch):
    """2026-12-21: Maya-S が生成中なのに最初の応答まで Home が「読み込み中」になっていた。"""
    import asyncio
    from unittest.mock import AsyncMock
    from app.models_mgmt import capacity, llama, llm_last_seen, local_llm, nodes, splash

    monkeypatch.setattr(llama, "list_instances", lambda: [])
    monkeypatch.setattr(llama, "list_endpoints", lambda _: [])
    monkeypatch.setattr(splash, "endpoint", AsyncMock(return_value=None))
    monkeypatch.setattr(nodes, "capacity_remote", lambda: [])
    monkeypatch.setattr(llm_last_seen, "update", lambda _: None)
    monkeypatch.setattr(local_llm, "llm_instances", lambda **_: [
        {"alias": "test", "runtime": "maya-s", "loaded": True, "port": 9988}])
    speeds = {"live": 31.1, "decode": 0, "prefill": 0}
    monkeypatch.setattr(capacity, "_engine_context", AsyncMock(return_value=(4000, 131072, speeds)))
    request = live_stats.begin(9988)
    try:
        row, = asyncio.run(capacity.snapshot())["endpoints"]
        assert row["phase"] == "generate" and row["prefilling"] == 0 and row["tokens_per_second"] == 31.1
        speeds["live"] = 0
        assert asyncio.run(capacity.snapshot())["endpoints"][0]["phase"] == "prefill"
    finally:
        live_stats.end(request)
