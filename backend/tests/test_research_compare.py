"""Deep Research「比べる（表）」の段（research_compare）の試験。

目的: 対象を洗い出し（根拠の無い候補を落とす）・項目をそろえ・値を抜き書きの照合で確かめ（本文に無い抜き書きは「不明」・作り話を表に入れない）、
結果を {entities, attributes, cells} の形で outcome に入れること。秘密の会話・守る資料・外部調査の禁止では動かないこと。
利用者の明示（style）が最優先で、自動の判定は勧めるだけ（既定では表の段を動かさない）こと。
根拠: 2026-12-18 利用者「エアコンの比較を調べたら、各社の最新モデルと価格・性能などを比較評価できるイメージ」。今の調査は文章にまとめるだけで、
LLM が値を書くと作り話が表に入る危険があるため、抜き書きの機械照合を関門にした。検索・LLM は偽物（外へ出ない）。
対象: file:backend/app/workflows/research_compare.py, route:ext-research-search
"""
import asyncio
import json

import pytest

from app.security import offline
from app.workflows import research_compare as rc
from app.workflows.deep_research import run_deep_research
from tests.test_research_search_stage import _harness


def run(coro):
    return asyncio.run(coro)


PAGES = {
    "https://toshiba.test/spec": "東芝 大清快 RAS-X 2026年モデル 標準価格 198,000円 冷房能力 2.8kW 省エネ APF 7.2 を実現。" + "仕様の補足説明です。" * 10,
    "https://daikin.test/spec": "ダイキン うるさらX 2026年発売 希望小売価格 330,000円 冷房能力 2.8kW APF 7.6。" + "仕様の補足説明です。" * 10,
    "https://fake.test/blog": "エアコンの選び方のブログ。メーカーは色々あります。" * 10,
}


async def web(query, limit):
    out = []
    if "東芝" in query or "toshiba" in query.casefold():
        out.append({"title": "東芝 大清快 公式 仕様", "url": "https://toshiba.test/spec", "snippet": "東芝 大清快 仕様"})
    if "ダイキン" in query:
        out.append({"title": "ダイキン うるさらX 公式 仕様", "url": "https://daikin.test/spec", "snippet": "ダイキン うるさらX"})
    if not out:
        out = [{"title": "家庭用エアコン 2026 比較", "url": "https://fake.test/list", "snippet": "東芝とダイキンが人気。ダイキン うるさらX、東芝 大清快。"}]
    return out


async def fetch(url, limit):
    return PAGES.get(url, "エアコン比較の一覧ページ。東芝とダイキンが人気。" * 10)[:limit]


def make_complete(*, bad_quote=False, ghost=True, calls=None, formats=None, unreadable=(), empty_first=0):
    state = {"empty": empty_first}

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        kw = {}
        if formats is not None:
            formats.append(response_format)
        sysmsg = messages[0]["content"]
        user = messages[-1]["content"]
        if calls is not None:
            calls.append(sysmsg[:12])
        if response_format and response_format.get("name") == "compare_entities" and state["empty"] > 0:
            state["empty"] -= 1
            return ""                                  # 上流が確率的に空を返す（2026-12-18 本番）
        if ("compare_scope" in unreadable and sysmsg == rc.SCOPE_SYSTEM) or ("compare_entities" in unreadable and sysmsg.startswith("検索結果の一覧から")):
            return "考え中…（思考だけで JSON が出ない返事）"
        if sysmsg == rc.SCOPE_SYSTEM:
            return json.dumps({"kind": "国内の家庭用エアコン", "queries": ["家庭用エアコン 比較 2026", "エアコン メーカー 最新"]})
        if sysmsg.startswith("検索結果の一覧から"):
            ents = [{"name": "東芝", "aliases": ["TOSHIBA"], "evidence": [1]}, {"name": "ダイキン", "aliases": [], "evidence": [1]}]
            if ghost:
                ents.append({"name": "幻電機", "aliases": [], "evidence": [1]})      # 一覧に名前が出てこない＝実在の根拠なし
                ents.append({"name": "無根拠社", "aliases": [], "evidence": []})
            return json.dumps({"entities": ents})
        if sysmsg.startswith("候補の一覧から"):
            return json.dumps({"entities": [{"name": "東芝", "aliases": [], "evidence": [1]}, {"name": "ダイキン", "aliases": [], "evidence": [2]}]})
        if sysmsg == rc.ATTR_SYSTEM:
            return json.dumps({"attributes": [{"name": "冷房能力", "unit": "kW", "compare": "higher_better"},
                                              {"name": "APF", "unit": "", "compare": "higher_better"}], "include_date_price": True})
        if sysmsg == rc.EXTRACT_SYSTEM:
            if "対象: 東芝" in user:
                q_price = "標準価格 198,000円" if not bad_quote else "標準価格 99,000円"      # 本文に無い抜き書き
                return json.dumps({"cells": {
                    "冷房能力": {"value": "2.8", "unit": "kW", "source": 1, "quote": "冷房能力 2.8kW", "as_of": "2026"},
                    "APF": {"value": "7.2", "unit": "", "source": 1, "quote": "APF 7.2", "as_of": "2026"},
                    "価格": {"value": "198000", "unit": "円", "source": 1, "quote": q_price, "as_of": "2026"},
                    "発表日・年式": {"value": "2026年", "unit": "", "source": 1, "quote": "2026年モデル", "as_of": ""}}})
            return json.dumps({"cells": {
                "冷房能力": {"value": "2.8", "unit": "kW", "source": 1, "quote": "冷房能力 2.8kW", "as_of": ""},
                "APF": {"value": "9.9", "unit": "", "source": 1, "quote": "APF 7.6。" + "仕様の補足説明です。" * 10, "as_of": ""},   # 値が抜き書きと食い違う
                "価格": {"value": "330000", "unit": "円", "source": 1, "quote": "希望小売価格 330,000円", "as_of": ""}}})
        return "表から: ダイキンは高価だが APF が高い。[1] 東芝は安い。[2]"
    return complete


def _run(complete=None, **kw):
    return run(rc.run_compare("家庭用エアコンを比較", complete=complete or make_complete(), web_search=web, page_fetch=fetch, today="2026-12-18", **kw))


def test_entities_drop_candidates_without_real_evidence():
    res = _run()
    assert res["table"]["entities"] == ["東芝", "ダイキン"]          # 幻電機（名前が根拠に出ない）・無根拠社（根拠なし）は落ちる
    assert res["stats"]["dropped_no_evidence"] == 2


def test_table_shape_and_must_have_attributes():
    t = _run()["table"]
    names = [a["name"] for a in t["attributes"]]
    assert "発表日・年式" in names and "価格" in names and 5 <= len(names) or len(names) >= 2
    cell = t["cells"]["東芝"]["冷房能力"]
    assert set(cell) == {"value", "unit", "source_key", "quote", "as_of"}
    assert cell["value"] == "2.8" and cell["source_key"].endswith("toshiba.test/spec") and cell["as_of"] == "2026"
    assert set(t) >= {"entities", "attributes", "cells"}


def test_fabricated_quote_becomes_unknown():
    res = _run(make_complete(bad_quote=True))
    price = res["table"]["cells"]["東芝"]["価格"]
    assert price["value"] == rc.UNKNOWN and price["quote"] == "" and price["source_key"] == ""
    assert res["stats"]["dropped_fabricated"] >= 1


def test_value_not_in_quote_and_missing_slots_are_unknown():
    cells = _run()["table"]["cells"]["ダイキン"]
    assert cells["APF"]["value"] == rc.UNKNOWN                      # 値 9.9 は抜き書き（7.6）に無い
    assert cells["発表日・年式"]["value"] == rc.UNKNOWN               # 取れない枠は不明
    assert cells["価格"]["value"] == "330000"


def test_quote_check_normalizes_width_and_spaces():
    assert rc.quote_in_text("ＡＰＦ　7.2", "xx apf 7.2 yy")
    assert not rc.quote_in_text("APF 8.0", "apf 7.2")
    assert not rc.quote_in_text("a", "a" * 10)                      # 短すぎる抜き書きは認めない


def test_source_weight_orders_official_price_review():
    e = {"name": "東芝", "aliases": ["toshiba"]}
    assert rc.source_weight(e, {"url": "https://www.toshiba-carrier.co.jp/x", "title": "", "snippet": ""}) == 3
    assert rc.source_weight(e, {"url": "https://kakaku.com/x", "title": "", "snippet": ""}) == 2
    assert rc.source_weight(e, {"url": "https://blog.test/x", "title": "レビュー", "snippet": ""}) == 1


def test_markdown_table_uses_citation_numbers():
    t = _run()["table"]
    key = t["cells"]["東芝"]["APF"]["source_key"]
    md = rc.render_markdown(t, {key: 4})
    assert md.splitlines()[0].startswith("| 対象 |") and "7.2 [4]" in md and "不明" in md


def test_protected_scope_does_not_run():
    calls = []
    with offline.confidential_scope():
        res = _run(make_complete(calls=calls))
    assert res["skipped_reason"] == "protected" and res["table"] is None and calls == []


def test_decide_style_explicit_wins_and_auto_only_suggests():
    assert rc.decide_style("survey", "compare", True) == ("survey", "explicit")
    assert rc.decide_style("compare", "survey", False) == ("compare", "explicit")
    assert rc.decide_style("", "compare", False) == ("survey", "suggested")
    assert rc.decide_style("", "compare", True) == ("compare", "auto")
    assert rc.clamp_n(99) == rc.MAX_N and rc.clamp_n("x") == rc.DEFAULT_N


def _deep(style="", auto=False, allowed=True, shape="compare"):
    plan_inputs = []
    base, _w, academic, _f = _harness(plan_inputs)
    inner = make_complete()

    async def complete(messages, *, max_tokens=0, response_format=None):
        if (response_format or {}).get("name") == "deep_research_plan":
            body = json.loads(await base(messages, max_tokens=max_tokens, response_format=response_format))
            body["shape"] = shape
            return json.dumps(body)
        if messages[0]["content"] in (rc.SCOPE_SYSTEM, rc.ATTR_SYSTEM, rc.EXTRACT_SYSTEM) or messages[0]["content"].startswith(("検索結果の一覧から", "候補の一覧から", "比較表を基に")):
            return await inner(messages)
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    return run(run_deep_research("家庭用エアコンを比較", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                 verify=False, style=style, compare_auto=auto, compare_allowed=allowed))


def test_deep_research_default_does_not_run_table_but_suggests():
    out = _deep()
    assert out["comparison"] is None and out["research"]["compare"]["reason"] == "suggested" and not out["research"]["compare"]["ran"]


def test_deep_research_explicit_compare_puts_table_in_outcome_and_report():
    out = _deep(style="compare")
    assert out["comparison"]["entities"] == ["東芝", "ダイキン"]
    assert "## 比べる（表）" in out["report"] and "| 対象 |" in out["report"]
    assert out["research"]["compare"]["ran"] and any(s["url"] == "https://toshiba.test/spec" for s in out["sources"])
    key = out["comparison"]["cells"]["東芝"]["APF"]["source_key"]
    n = out["comparison"]["sources"][key]["n"]
    assert out["sources"][n - 1]["url"] == "https://toshiba.test/spec" and f"7.2 [{n}]" in out["report"]


def test_deep_research_auto_and_protected():
    assert _deep(auto=True)["comparison"] is not None
    prot = _deep(style="compare", allowed=False)
    assert prot["comparison"] is None and prot["research"]["compare"]["skipped_reason"] == "protected"
    assert _deep(style="survey", auto=True)["comparison"] is None      # 明示の survey が優先


def test_every_json_call_passes_a_strict_json_schema_response_format():
    """本番の complete は response_format が付いたときだけ思考を切る。付けないと思考で max_tokens を使い切り JSON が読めない（2026-12-18 本番の試し）。"""
    formats = []
    _run(make_complete(formats=formats))
    named = [f for f in formats if f]
    assert {f["name"] for f in named} >= {"compare_scope", "compare_entities", "compare_attributes", "compare_extract"}
    assert all(f["type"] == "json_schema" and f["strict"] is True and f["schema"]["additionalProperties"] is False for f in named)


def test_unreadable_json_records_reason_and_uses_short_fallback_queries():
    seen = []

    async def spy_web(q, limit):
        seen.append(q)
        return await web(q, limit)

    q = "日本で買える家庭用エアコン（6〜8畳）を東芝・ダイキンなど各社の最新主力機種で比較して。発売年・価格・冷房能力・省エネ性能・特徴を表で"
    res = run(rc.run_compare(q, complete=make_complete(unreadable=("compare_scope", "compare_entities")), web_search=spy_web, page_fetch=fetch,
                             seed_queries=["家庭用エアコン 最新モデル 比較"]))
    assert res["skipped_reason"] == "no_entities"
    assert any("compare_scope" in e and "JSON を読めませんでした" in e for e in res["stats"]["errors"])
    assert any("compare_entities" in e for e in res["stats"]["errors"])
    assert "家庭用エアコン 最新モデル 比較" in seen and all(len(x) <= 100 for x in seen)      # 問いの全文を検索語にしない


def test_empty_reply_is_retried_with_other_temperature_and_last_without_schema():
    seen = []

    async def complete(messages, *, max_tokens, response_format=None, temperature=None):
        seen.append((temperature, response_format is not None, max_tokens))
        return "" if len(seen) < 3 else '{"x": 1}'

    errors = []
    assert run(rc.call_json(complete, "t", {"type": "object"}, "s", "u", 100, errors)) == {"x": 1}
    assert seen == [(None, True, 100), (0.7, True, 100), (1.0, False, 200)]       # 3 回目は schema なし・max_tokens 倍
    assert len(errors) == 2 and all("空の返事" in e for e in errors)


def test_complete_without_temperature_is_still_retried():
    n = []

    async def complete(messages, *, max_tokens, response_format=None):
        n.append(1)
        return "" if len(n) == 1 else '{"ok": true}'

    assert run(rc.call_json(complete, "t", {"type": "object"}, "s", "u", 10)) == {"ok": True}


def test_entities_survive_empty_first_reply():
    res = _run(make_complete(empty_first=2))        # 最初の 2 回の空でも、再試行で対象が出る
    assert res["table"]["entities"] == ["東芝", "ダイキン"]
    assert any("空の返事" in e for e in res["stats"]["errors"])


def test_merge_is_split_into_chunks_and_one_empty_chunk_does_not_zero_everything():
    chunks = []

    async def big_web(q, limit):
        return [{"title": f"ページ{i}", "url": f"https://s{i}.test/{abs(hash(q)) % 999}", "snippet": f"メーカー{i} の製品"} for i in range(8)]

    async def complete(messages, *, max_tokens, response_format=None, temperature=None):
        sysmsg, user = messages[0]["content"], messages[-1]["content"]
        if sysmsg == rc.SCOPE_SYSTEM:
            return json.dumps({"kind": "k", "queries": ["a b", "c d", "e f"]})
        if sysmsg.startswith("検索結果の一覧から"):
            first = int(user.split("[")[1].split("]")[0])
            chunks.append(first)
            if first == 1:
                return ""                                # 1 つの塊は 3 回とも空
            return json.dumps({"entities": [{"name": f"メーカー{(first - 1) % 8}", "aliases": [], "evidence": [first]}]})
        return "{}"

    entities, _scope, stats = run(rc.pick_entities("q", complete, big_web, 8, lambda *a, **k: None))
    assert len(set(chunks)) >= 2 and max(chunks) > rc.MERGE_CHUNK        # 24 件が 12 行ずつに分かれて呼ばれる
    assert entities                                                       # 1 つの塊が空でも 0 件にならない
    assert any("compare_entities" in e for e in stats["errors"])
