"""目的: ノード・ランタイムが返した 4xx（長さ超過 400・混雑 429）を、502 にまとめず code・message つきで Add-on まで渡すこと。
評価: context_length_exceeded は 400 のまま n_prompt_tokens・n_ctx を持つ。429 は Retry-After つき。5xx 相当・形不明は従来どおり 502。入力の本文は返さない。
根拠: 2026-12-20 本番で TaleForge の話者判定が 32 回 502 で断られ、理由が記録に残らず同じ要求を再送し続けた。
対象: feature:addons, feature:llm-gateway, file:backend/app/addon_runtime/ai.py, file:backend/app/models_mgmt/node_router.py
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from app.addon_runtime import ai
from app.models_mgmt import node_router
from app.models_mgmt.runtime_provider import RuntimeProviderError, upstream_error_fields

CTX = {"error": {"code": "context_length_exceeded", "type": "exceed_context_size_error",
                 "message": "request (40000 tokens) exceeds the available context size (32768 tokens)",
                 "n_prompt_tokens": 40000, "n_ctx": 32768}}


def test_upstream_error_fields_keeps_only_safe_items():
    out = upstream_error_fields({**CTX, "prompt": "本の中身"})
    assert out["code"] == "context_length_exceeded" and out["n_prompt_tokens"] == 40000 and out["n_ctx"] == 32768
    assert "prompt" not in out and upstream_error_fields("x") == {}


def test_complete_failure_passes_400_with_code():
    exc = ai._complete_failure(RuntimeProviderError("x", status=400, upstream=upstream_error_fields(CTX)))  # noqa: SLF001
    assert exc.status_code == 400 and exc.detail["code"] == "context_length_exceeded" and exc.detail["n_ctx"] == 32768


def test_complete_failure_429_has_retry_after_and_others_stay_502():
    busy = ai._complete_failure(RuntimeProviderError("x", status=429, retry_after="7"))  # noqa: SLF001
    assert busy.status_code == 429 and busy.headers["Retry-After"] == "7" and busy.detail["code"] == "upstream_busy"
    assert ai._complete_failure(RuntimeProviderError("x")).status_code == 502          # noqa: SLF001
    assert ai._complete_failure(OSError("x")).status_code == 502                       # noqa: SLF001


def test_node_relay_keeps_4xx_body_and_retry_after(monkeypatch):
    node = {"id": "n1", "slots": 8}
    r = node_router._client_error_response(node, 400, CTX, {})            # noqa: SLF001
    assert r.status_code == 400 and json.loads(r.body)["error"]["code"] == "context_length_exceeded"
    r = node_router._client_error_response(node, 429, None, {"retry-after": "3"})  # noqa: SLF001
    assert r.status_code == 429 and r.headers["retry-after"] == "3"
