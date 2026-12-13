"""埋め込み・reranker（補助のモデル）の llama-server のスレッド数の既定（2026-12-13）。

目的: role が embedding・reranker で threads=-1（全論理コア）のときは 4 にし、LLM（role=llm）と明示した値は今までどおりにする。
根拠: 本番の実測。bge-m3 が CPU に逃げているとき、全 16 コアだと負荷のある機械でコアを取り合い、11 トークンの問い 1 つに 2.6〜2.8 秒（検索の待ちの上限 0.35 秒を超え、
意味の検索がほぼ毎回間に合わない）。4 にすると約 75 ms（検索の道の全体）。
"""
from __future__ import annotations

from app.models_mgmt import llama


def test_aux_models_default_to_few_threads_and_llm_keeps_all_cores():
    assert llama._threads_for({"role": "embedding", "threads": -1}, "threads") == llama.AUX_THREADS
    assert llama._threads_for({"role": "reranker"}, "threads_batch") == llama.AUX_THREADS
    assert llama._threads_for({"role": "llm", "threads": -1}, "threads") == -1
    assert llama._threads_for({"role": "embedding", "threads": 8}, "threads") == 8
