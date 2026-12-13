"""目的: Atlas の処理の係（knowledge/atlas_worker.py）の試験。LLM も埋め込みも全部模擬（ネットへ出ない・本物の LLM を呼ばない）。

守ること:
- 選別（P1.5）: 返事を検査して判定にし、重点の 9 分野の外の本は include にしない（hold へ寄せる）。返事は生のまま保存され、同じ返事を解析へ通し直せる。
- P3: **A（引用の一字一句の照合）**: 引用が原文のチャンクに無い項目は捨てる（落ちた数を測る）。quote_modern を付ける。as_of は刊行年。
  **B（規則）**: 旧単位・旧規格・刊行年に当たった項目は outdated の候補にする。
- 2026-12-13: 国会図書館の本を Noesis から借りる道（jobs の atlas.*）は削除したので、その試験も無い。台帳の処理は test_atlas_queue.py。
根拠: 計画 §11.2・§11.4・§12.2・§15、利用者「A を必ず通す・B を通す・測る口」（2026-12-11）。
"""
from __future__ import annotations

import asyncio
import json
import shutil

import pytest

from app.config import data_dir



@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from app.knowledge import atlas_llm, atlas_store

    shutil.rmtree(data_dir() / "knowledge" / "atlas", ignore_errors=True)
    atlas_store.reset_memory()
    monkeypatch.setattr(atlas_llm, "_last_busy", None)
    yield
    atlas_store.reset_memory()


class FakeLlm:
    def __init__(self, monkeypatch):
        from app.knowledge import atlas_llm

        self.prompts: list[str] = []
        self.triage_reply = None
        self.p3_items = None
        self.embedded: list[list[str]] = []
        me = self

        async def ask(system, user, *, max_tokens=2048, model="", meter=None, temperature=0.1):
            me.prompts.append(user)
            out = me.reply(user)
            if meter is not None:
                meter.llm(len(system) + len(user), len(out))
            return out

        async def embed_texts(texts):
            me.embedded.append(list(texts))
            return [[0.1, 0.2, 0.3] for _ in texts], "emb-test"

        monkeypatch.setattr(atlas_llm, "ask", ask)
        monkeypatch.setattr(atlas_llm, "embed_texts", embed_texts)

    def reply(self, user):
        if "取り込むかどうかの判定" in user:
            return json.dumps(self.triage_reply or {"summary": "変圧器の原理と構造を説明する。", "verdict": "include", "reason": "原理を含む", "kinds": ["原理"], "fields": ["電気電子"]}, ensure_ascii=False)
        items = self.p3_items(user) if callable(self.p3_items) else (self.p3_items or [])
        return "```json\n" + json.dumps({"items": items}, ensure_ascii=False) + "\n```"


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- 選別

def test_triage_parse_focus_guard_and_replay(monkeypatch):
    from app.knowledge import atlas_store, atlas_worker as aw

    ok = aw.parse_triage(json.dumps({"summary": "要約。", "verdict": "include", "reason": "r", "kinds": ["原理", "ふしぎ"], "fields": ["電気電子", "医学", "熱"]}, ensure_ascii=False))
    assert ok["fields"] == ["電気電子", "熱"] and ok["kinds"] == ["原理"]          # 重点の外の分野・知らない種類は落とす
    out_of_focus = aw.finalize_triage(aw.parse_triage(json.dumps({"summary": "要約。", "verdict": "include", "reason": "学術的", "fields": ["医学"]}, ensure_ascii=False)))
    assert out_of_focus["verdict"] == "hold" and "重点" in out_of_focus["reason"]          # 重点の外は include にしない
    keep = aw.finalize_triage(ok)
    assert keep["verdict"] == "include"
    for bad in ("not json", json.dumps({"summary": "要約", "verdict": "maybe"}), json.dumps({"verdict": "include", "summary": ""})):
        with pytest.raises(ValueError):
            aw.parse_triage(bad)
    # 返事は生のまま保存され、同じ返事を解析へ通し直せる
    llm = FakeLlm(monkeypatch)
    meter = atlas_store.Meter()
    res = _run(aw.triage({"title": "T", "opening": "本文" * 10}, key="general:1", meter=meter))
    assert res["verdict"] == "include" and res["basis"] == "llm"
    saved = atlas_store.replies("general:1", "triage")
    assert len(saved) == 1 and aw.finalize_triage(aw.parse_triage(saved[0]["raw"]))["verdict"] == "include"
    assert meter.result()["stage"]["triage"]["calls"] == 1 and llm.prompts


def test_triage_rule_skips_llm_for_local_books(monkeypatch):
    from app.knowledge import atlas_store, atlas_worker as aw

    llm = FakeLlm(monkeypatch)
    res = _run(aw.triage({"title": "電機會社沿革史"}, key="general:1", meter=atlas_store.Meter(), rules=True))
    assert res["verdict"] == "hold" and res["basis"] == "rule" and llm.prompts == []


# ---------------------------------------------------------------- A・B

CH = [{"text": "變壓器は電磁誘導を利用して電壓を變へる。\n鐵心の重量は 120 kgf である。", "modern": "x", "edits": [], "locator": {}},
      {"text": "JES 第 3 號に依り試驗する。\n損失は 5 馬力に相當する。", "modern": "y", "edits": [], "locator": {}}]


def test_validate_items_a_check_and_b_rules():
    from app.knowledge import atlas_worker as aw

    raw = [
        {"concept": "変圧器", "kind": "principle", "text": "変圧器は電磁誘導で電圧を変える。", "quote": "電磁誘導を利用して電壓を變へる", "chunk": 0},
        {"concept": "鉄心", "kind": "value", "text": "鉄心の重量は 120 kgf。", "quote": "鐵心の重量は 120 kgf である", "chunk": 0, "value": "120 kgf"},
        {"concept": "でっち上げ", "kind": "principle", "text": "存在しない。", "quote": "本文に無い引用です", "chunk": 0},          # A で落ちる
        {"concept": "試験", "kind": "design", "text": "JES に依る試験。", "quote": "JES 第 3 號に依り試驗する", "chunk": 0},          # 番号が違っても章の中を探して見つける
        {"concept": "種類違い", "kind": "bogus", "text": "x", "quote": "電磁誘導"},
    ]
    items, stats = aw.validate_items(raw, CH, base=10, year=1935)
    assert stats["a_failed"] == 1 and stats["dropped"] == 1
    by = {i["concept"]: i for i in items}
    assert set(by) == {"変圧器", "鉄心", "試験"}
    assert by["変圧器"]["quote"] == "電磁誘導を利用して電壓を變へる" and by["変圧器"]["quote_modern"] == "電磁誘導を利用して電圧を変える"          # quote は L0 のまま・quote_modern は現代語の層
    assert by["変圧器"]["chunk_ord"] == 10 and by["変圧器"]["as_of"] == 1935 and by["変圧器"]["rank"] == "normal"
    assert by["試験"]["chunk_ord"] == 11
    assert "_b" not in by["変圧器"]                                                       # principle は刊行年だけでは古さの候補にならない
    assert by["鉄心"]["_b"]["reason"] == "legacy_unit" and "kgf" in by["鉄心"]["_b"]["note"]
    assert by["試験"]["_b"]["reason"] == "superseded_standard"
    assert stats["b_flagged"] == 2


def test_year_rule_marks_old_values_but_not_definitions():
    from app.knowledge import atlas_rules

    assert atlas_rules.rule_check({"kind": "value", "text": "効率は 95 %", "quote": "", "value": ""}, 1935)["reason"] == "rule"
    assert atlas_rules.rule_check({"kind": "definition", "text": "変圧器とは", "quote": ""}, 1935) is None
    assert atlas_rules.rule_check({"kind": "value", "text": "効率は 95 %", "quote": ""}, 1995) is None
    assert atlas_rules.rule_check({"kind": "principle", "text": "交流 50 サイクル", "quote": ""}, None)["reason"] == "legacy_unit"
    assert atlas_rules.rule_check({"kind": "principle", "text": "50 Hz の交流", "quote": ""}, None) is None
    assert atlas_rules.rule_check({"kind": "principle", "text": "JEC-2200 に従う", "quote": ""}, None) is None      # 今も続く規格は旧規格にしない



def test_exact_span_returns_the_original_substring_ignoring_whitespace():
    from app.knowledge import atlas_worker as aw

    assert aw.exact_span("兩邊から 〓=〓sin0 を減 じ", "を減じ") == "を減 じ"
    assert aw.exact_span("abc def", "xyz") is None
    assert aw.exact_span("abc", "") is None
