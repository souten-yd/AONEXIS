"""Add-on の常駐の保持（SonicForge の会話・会議の間に LLM を温める）が、選択中のランタイムで成立すること。

目的: Strata など llama.cpp 以外を選択中でも create_hold が 503 にならず、そのランタイムを起こして
      そのランタイムの residency_key で保持を作る。
根拠: 以前は llama.ensure_ready / llama.get_instance 固定で、Strata 選択中は alias が見つからず 503 だった
      （LLM・GPU の入口の統合 段 1・R5）。
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from app.addon_runtime import ai_residency
from app.models_mgmt.ai_gateway import AITarget


class _Provider:
    def __init__(self):
        self.keys: list[str] = []

    def create_residency_hold(self, key, owner, ttl_seconds):
        self.keys.append(key)
        return "hold:abc"


def test_hold_is_created_for_a_strata_target(monkeypatch):
    calls: list[tuple] = []
    provider = _Provider()
    target = AITarget(base_url="http://127.0.0.1:8200/v1", model="strata-a", gateway_managed=True)

    async def resolve(_cap, **_kwargs):
        return target

    async def ensure_ready(alias, *, timeout_seconds):
        calls.append(("ready", alias))
        return True

    marked: list[str] = []
    fake_module = SimpleNamespace(mark_used_by_base_url=lambda url: marked.append(url))
    monkeypatch.setattr(ai_residency, "resolve_ai_target", resolve)
    monkeypatch.setattr(ai_residency.local_llm, "ensure_ready", ensure_ready)
    monkeypatch.setattr(ai_residency.local_llm, "get_instance", lambda alias: {"alias": alias, "runtime": "strata"})
    monkeypatch.setattr(ai_residency.local_llm, "residency_key", lambda inst: f"strata:{inst['alias']}")
    monkeypatch.setattr(ai_residency.local_llm, "runtime_of", lambda alias: "strata")
    monkeypatch.setattr(ai_residency.local_llm, "module_for", lambda runtime: fake_module)
    monkeypatch.setattr(ai_residency.resource_provider, "provider", lambda: provider)
    monkeypatch.setattr(ai_residency, "audit_runtime", lambda *a, **k: None)
    monkeypatch.setattr(ai_residency, "_fresh_credential", lambda principal: {})

    principal = SimpleNamespace(addon_id="sonic-forge", subject="s")
    result = asyncio.run(ai_residency.create_hold(object(), principal))

    assert result["held"] is True and result["hold_id"] == "hold:abc"
    assert calls == [("ready", "strata-a")]
    assert provider.keys == ["strata:strata-a"]
    assert marked == ["http://127.0.0.1:8200/v1"]
