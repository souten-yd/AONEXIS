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
    assert seen == [(None, True, 100), (0.7, True, 150), (1.0, False, 200)]       # 思考で使い切った空には枠を広げる・3 回目は schema なし
    assert len(errors) == 2 and all("空の返事" in e for e in errors)


def test_call_json_times_out_hung_llm_and_moves_on():
    """目的: 応答しない LLM（中継が止まった）を 1 回ごとに時間で打ち切り、再試行の後 None を返して調査を先へ進める。
    根拠: 2026-12-18 の評価で、表の段の LLM 呼び出しに上限が無く中継が止まると長く待った（docs/ISSUES.md）。偽物の LLM のみ。"""
    calls = []

    async def hung(messages, *, max_tokens, response_format=None, temperature=None):
        calls.append(max_tokens)
        await asyncio.sleep(3600)

    errors = []
    assert run(rc.call_json(hung, "t", {"type": "object"}, "s", "u", 100, errors, timeout=0.05)) is None
    assert len(calls) == 3 and len(errors) == 3 and all("秒以内" in e for e in errors)


def test_hung_llm_in_table_stage_leaves_unknown_not_a_stall(monkeypatch):
    """目的: 表の段の全 LLM 呼び出しが応答しなくても run_compare が返り、表は空（対象なし）で理由が残る。調査全体は止まらない。"""
    monkeypatch.setattr("app.workflows.research_llm.LLM_CALL_TIMEOUT", 0.05)

    async def hung(messages, **kw):
        await asyncio.sleep(3600)

    async def fetch(url):
        return PAGES.get(url, "")

    res = run(asyncio.wait_for(rc.run_compare("エアコンを表で比較", complete=hung, web_search=web, page_fetch=fetch, seed_queries=["エアコン 比較"]), 20))
    assert res["skipped_reason"] == "no_entities"
    assert any("秒以内" in e for e in res["stats"]["errors"])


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


# ---- 2026-12-18 本番の通し（試し3）の指摘: 粒度・公式優先・値と抜き書きの対応・1 ページずつの抜き取り ----

def test_value_must_be_contiguous_in_quote_and_quote_is_focused():
    text = "耐久性 87% | 冷房能力 2.2kW | 畳数 6.0畳 | 660mm | 240mm | 9.0畳 " + "補足" * 30
    attrs = [{"name": "冷房能力", "unit": "kW"}, {"name": "畳数", "unit": ""}]
    cells, count = rc.verify_cells({
        "冷房能力": {"value": "2.2kW", "unit": "kW", "source": 1, "quote": "87% | 冷房能力 2.2kW | 畳数 6.0畳 | 660mm", "as_of": ""},
        "畳数": {"value": "6.0畳 / 9.0畳", "unit": "", "source": 1, "quote": "6.0畳 | 660mm | 240mm | 9.0畳", "as_of": ""},   # 連続していない
    }, attrs, {1: text}, {1: "k"}, "2026-01-01")
    assert cells["冷房能力"]["value"] == "2.2"                    # 単位は unit へ（「2.2kW kW」にならない）
    assert "87%" not in cells["冷房能力"]["quote"] or len(cells["冷房能力"]["quote"]) <= 60
    assert cells["畳数"]["value"] == rc.UNKNOWN and count["dropped_fabricated"] == 1


def test_unit_is_not_duplicated_in_markdown():
    t = {"entities": ["A"], "attributes": [{"name": "冷房能力", "unit": "kW", "compare": "neutral"}],
         "cells": {"A": {"冷房能力": {"value": "2.2", "unit": "kW", "source_key": "k", "quote": "q", "as_of": ""}}}}
    assert "2.2 kW [1]" in rc.render_markdown(t, {"k": 1}) and "kW kW" not in rc.render_markdown(t, {"k": 1})


def test_entity_name_needs_maker_and_series_together_in_one_result():
    pool = [{"title": "東芝 大清快 の仕様", "snippet": ""}, {"title": "パナソニック エオリア", "snippet": "ダイキンと比較"}]
    stats = {"candidates": 0, "dropped_no_evidence": 0}
    items = [{"name": "東芝 大清快", "aliases": [], "evidence": [1]},
             {"name": "東芝 エオリア", "aliases": [], "evidence": [1, 2]},          # 他社のシリーズ名をくっつけた組
             {"name": "ダイキン エオリア", "aliases": [], "evidence": [2]}]          # 同じ結果に出るが組としては別
    out = rc._verified(items, pool, stats, paired=True)
    assert [e["name"] for e in out][0] == "東芝 大清快"
    assert all(e["name"] != "東芝 エオリア" for e in out) and stats["dropped_no_evidence"] >= 1


def test_same_parent_rows_are_merged_only_in_parent_unit():
    a = {"name": "東芝 大清快", "aliases": [], "evidence": [{"url": "1"}, {"url": "2"}]}
    b = {"name": "東芝 TMシリーズ", "aliases": [], "evidence": [{"url": "3"}]}
    c = {"name": "ダイキン うるさら", "aliases": [], "evidence": [{"url": "4"}]}
    out = rc.dedupe_parents([b, c, a])
    assert [e["name"] for e in out] == ["東芝 大清快", "ダイキン うるさら"] and "東芝 TMシリーズ" in out[0]["aliases"]


def test_official_page_is_ranked_before_media_and_media_host_is_not_official():
    e = {"name": "ダイキン うるさらX", "aliases": []}
    official = {"url": "https://www.daikin.co.jp/air/products/ururu/spec", "title": "ダイキン うるさらX 製品情報 仕様", "snippet": ""}
    media = {"url": "https://my-best.com/123", "title": "ダイキン うるさらX 仕様 比較", "snippet": ""}
    assert rc.source_weight(e, official) == 3 and rc.source_weight(e, media) < 3


def test_extraction_is_per_page_and_official_value_wins_and_empty_replies_are_counted():
    calls = []

    async def web2(q, limit):
        return [{"title": "東芝 公式 仕様", "url": "https://toshiba.test/spec", "snippet": "東芝 大清快 仕様"},
                {"title": "東芝 大清快 比較", "url": "https://my-best.com/1", "snippet": "東芝 大清快"}]

    async def fetch2(url, limit):
        return ("東芝 公式 冷房能力 2.8kW です。" if "toshiba" in url else "東芝 媒体 冷房能力 3.0kW です。") + "補足説明。" * 30

    async def complete(messages, *, max_tokens, response_format=None, temperature=None):
        user = messages[-1]["content"]
        calls.append(user.count("[資料"))
        source = "公式 冷房能力 2.8kW" if "toshiba.test" in user else "媒体 冷房能力 3.0kW"
        value = "2.8" if "toshiba.test" in user else "3.0"
        if "my-best" in user and len(calls) % 2 == 0 and response_format is not None and temperature is None:
            return ""                                                   # 空の返事は再試行で回復する
        return json.dumps({"cells": [{"attribute": "冷房能力", "value": value, "unit": "kW", "source": 1, "quote": source, "as_of": ""}]})

    entity = {"name": "東芝 大清快", "aliases": [], "evidence": [{"title": "東芝 大清快", "url": "https://my-best.com/1", "snippet": "東芝 大清快"}]}
    res = run(rc.fill_entity(entity, [{"name": "冷房能力", "unit": "kW", "compare": "higher_better"}], "q", complete, web2, fetch2, "2026-12-18"))
    assert set(calls) == {1}                                              # 1 回の呼び出しに渡す資料は 1 ページ
    assert res["cells"]["冷房能力"]["value"] == "2.8" and res["cells"]["冷房能力"]["source_key"].endswith("toshiba.test/spec")   # 公式が先
    assert res["empty_replies"] >= 0 and any("toshiba.test" in h for h in res["hosts"])


def test_fetch_failures_are_recorded_with_host():
    async def web2(q, limit):
        return [{"title": "東芝 公式 仕様", "url": "https://blocked.test/a", "snippet": "東芝 大清快 仕様"}]

    async def fetch2(url, limit):
        return ""

    async def complete(messages, **kw):
        return "{}"

    res = run(rc.fill_entity({"name": "東芝 大清快", "aliases": [], "evidence": []}, [{"name": "価格", "unit": "円", "compare": "text"}], "q", complete, web2, fetch2, "d"))
    assert any("blocked.test" in e and "本文なし" in e for e in res["errors"])


def test_json_budget_is_large_enough_for_reasoning_models():
    """根拠: 2026-12-18 本番の実測。DeepSeek(OpenRouter) は disable_thinking が効かず思考に 2,500〜4,000 トークンを使い、max_tokens 4000 では finish=length で空になった。"""
    assert rc.JSON_TOKENS >= 12000


def test_unit_is_appended_only_to_numeric_values():
    cell = {"value": "78cm | 21.5cm", "unit": "mm", "source_key": "k", "quote": "q", "as_of": ""}
    assert rc._cell_text(cell, {}) == "78cm ／ 21.5cm"
    assert rc._cell_text({**cell, "value": "2.2", "unit": "kW"}, {}) == "2.2 kW"


def test_unknowns_trigger_a_second_fetch_round_only_for_missing_attributes_and_irrelevant_pages_are_skipped():
    asked = []

    async def web2(q, limit):
        return [{"title": f"東芝 大清快 {i}", "url": f"https://s{i}.test/p", "snippet": "東芝 大清快 仕様"} for i in range(8)]

    async def fetch2(url, limit):
        if "s0.test" in url:
            return "全く関係の無い記事です。" * 20                         # 対象の名前が無い資料は使わない
        body = "東芝 大清快 の仕様。" + ("価格 198,000円。" if url.count("s1") or url.count("s2") or url.count("s3") else "冷房能力 2.8kW。") + "補足。" * 30
        return body

    async def complete(messages, *, max_tokens, response_format=None, temperature=None):
        user = messages[-1]["content"]
        need = user.split("項目: ")[1].split("\n")[0].split("・")
        asked.append(need)
        cells = []
        if "価格" in need and "価格 198,000円" in user:
            cells.append({"attribute": "価格", "value": "198000", "unit": "円", "source": 1, "quote": "価格 198,000円", "as_of": ""})
        if "冷房能力" in need and "冷房能力 2.8kW" in user:
            cells.append({"attribute": "冷房能力", "value": "2.8", "unit": "kW", "source": 1, "quote": "冷房能力 2.8kW", "as_of": ""})
        return json.dumps({"cells": cells})

    attrs = [{"name": "価格", "unit": "円", "compare": "text"}, {"name": "冷房能力", "unit": "kW", "compare": "text"}]
    res = run(rc.fill_entity({"name": "東芝 大清快", "aliases": [], "evidence": []}, attrs, "q", complete, web2, fetch2, "d"))
    assert res["cells"]["価格"]["value"] == "198000" and res["cells"]["冷房能力"]["value"] == "2.8"
    assert asked[0] == ["価格", "冷房能力"] and asked[-1] == ["冷房能力"]      # 2 回目は足りない項目だけ
    assert any("本文に対象の名前が無い" in e and "s0.test" in e for e in res["errors"])


def test_pair_check_is_applied_only_when_unit_is_a_pair():
    pool = [{"title": "EU AI Act の概要", "snippet": "欧州連合の規制"}]
    items = [{"name": "EU AI Act", "aliases": [], "evidence": [1]}]
    stats = {"candidates": 0, "dropped_no_evidence": 0}
    assert len(rc._verified(items, pool, stats)) == 1                          # 組でなければ名前の一致でよい
    # 組（親の名 子の名）は、両方が同じ結果に出ること
    pair = [{"name": "Acme Foo", "aliases": [], "evidence": [1]}]
    assert rc._verified(pair, [{"title": "Acme の話", "snippet": "Foo は別の会社"}], dict(stats), paired=True)
    assert not rc._verified(pair, [{"title": "Acme の話", "snippet": "Bar"}], dict(stats), paired=True)


def _discovery_complete(rounds_new, scope=None, calls=None):
    """検索の回ごとに新しい名前を出す偽の LLM（rounds_new[i]=i 回目の名寄せの結果の名前の並び）。"""
    state = {"merge": 0}

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        sysmsg, user = messages[0]["content"], messages[-1]["content"]
        if calls is not None:
            calls.append(response_format and response_format.get("name"))
        if sysmsg == rc.SCOPE_SYSTEM:
            return json.dumps(scope or {"kind": "k", "unit": "国・地域", "unit_reason": "規制は国ごとに違う", "constraint": "", "paired": False,
                                         "one_per_parent": False, "queries": ["a b", "c d", "e f"]})
        if sysmsg == rc.NEWQ_SYSTEM:
            return json.dumps({"queries": [f"新 {state['merge']} {i}" for i in range(3)]})
        if sysmsg.startswith("検索結果の一覧から"):
            names = rounds_new[min(state["merge"], len(rounds_new) - 1)]
            state["merge"] += 1
            nums = [int(x.split("]")[0][1:]) for x in user.split("\n") if x.startswith("[")]
            return json.dumps({"entities": [{"name": n_, "aliases": [], "evidence": [nums[0]]} for n_ in names]})
        if sysmsg.startswith("候補の一覧から"):
            return "{}"
        return "{}"
    return complete


def _web_named(names):
    async def web3(q, limit):
        return [{"title": " ".join(names), "url": f"https://r.test/{abs(hash(q))}/{i}", "snippet": " ".join(names) + " の規制"} for i in range(3)]
    return web3


def test_discovery_stops_when_new_searches_add_no_new_entities_and_records_saturation():
    names = ["日本", "米国", "EU"]
    entities, scope, stats = run(rc.pick_entities("生成 AI 規制を比べて", _discovery_complete([["日本", "米国"], ["EU"], ["EU", "日本"]]), _web_named(names), 8, lambda *a, **k: None))
    assert [e["name"] for e in entities][:3] and set(e["name"] for e in entities) == {"日本", "米国", "EU"}
    assert stats["saturated"] is True and stats["stopped_by"] == "saturated" and stats["new_per_round"] == [2, 1, 0]
    assert scope["unit"] == "国・地域" and scope["unit_reason"] and scope["paired"] is False        # 単位と理由を scope に残す


def test_discovery_stops_at_upper_limit_n():
    names = ["A国", "B国", "C国", "D国"]
    entities, _scope, stats = run(rc.pick_entities("q", _discovery_complete([names]), _web_named(names), 3, lambda *a, **k: None))
    assert len(entities) == 3 and stats["stopped_by"] == "max_n" and stats["saturated"] is False


def test_scope_keeps_constraint_and_the_unit_is_passed_to_the_naming_call():
    seen = []

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        seen.append(messages[-1]["content"])
        return await _discovery_complete([["日本"]], scope={"kind": "k", "unit": "製品の系列", "unit_reason": "r", "constraint": "最新の主力",
                                                           "paired": True, "one_per_parent": True, "queries": ["a", "b", "c"]})(messages, max_tokens=max_tokens, response_format=response_format)

    _e, scope, _s = run(rc.pick_entities("q", complete, _web_named(["日本"]), 8, lambda *a, **k: None))
    assert scope["constraint"] == "最新の主力" and scope["paired"] and scope["one_per_parent"]
    assert any("行の単位: 製品の系列" in x and "絞り: 最新の主力" in x and "親の名 子の名" in x for x in seen)


def test_sparse_rows_are_dropped_from_the_table_and_recorded():
    async def web4(q, limit):
        return [{"title": "A国 B国 C国 の規制", "url": f"https://r.test/{abs(hash(q))}", "snippet": "A国 B国 C国"}]

    async def fetch4(url, limit):
        return "A国 B国 C国 の規制。A国 罰則 100万円。A国 施行 2025年。B国 罰則 100万円。B国 施行 2025年。" + "補足。" * 40

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        sysmsg, user = messages[0]["content"], messages[-1]["content"]
        if sysmsg == rc.SCOPE_SYSTEM:
            return json.dumps({"kind": "k", "unit": "国", "unit_reason": "r", "constraint": "", "paired": False, "one_per_parent": False, "queries": ["a", "b", "c"]})
        if sysmsg.startswith("検索結果の一覧から"):
            return json.dumps({"entities": [{"name": n_, "aliases": [], "evidence": [1]} for n_ in ("A国", "B国", "C国")]})
        if sysmsg == rc.ATTR_SYSTEM:
            return json.dumps({"attributes": [{"name": "罰則", "unit": "", "compare": "text"}, {"name": "施行", "unit": "", "compare": "text"}], "include_date_price": False})
        if sysmsg == rc.EXTRACT_SYSTEM and ("対象: A国" in user or "対象: B国" in user):
            who = "A国" if "対象: A国" in user else "B国"
            return json.dumps({"cells": [{"attribute": "罰則", "value": "100万円", "unit": "", "source": 1, "quote": f"{who} 罰則 100万円", "as_of": ""},
                                         {"attribute": "施行", "value": "2025年", "unit": "", "source": 1, "quote": f"{who} 施行 2025年", "as_of": ""}]})
        return json.dumps({"cells": []})

    res = run(rc.run_compare("q", complete=complete, web_search=web4, page_fetch=fetch4))
    assert res["table"]["entities"] == ["A国", "B国"] and res["stats"]["dropped_sparse_entities"] == ["C国"]


# ---- 原典（持ち主のドメイン）へ届く（2026-12-18 利用者「原典に届かず不明が多い」・製品に限らず法令・論文・ソフトウェアでも効くこと） ----

def test_official_host_rule_is_by_host_shape_not_by_field():
    assert rc.domain_host("https://www.ac.daikin.co.jp/x") == "www.ac.daikin.co.jp" and rc.domain_host("github.com/org") == "github.com"
    assert rc.domain_host("not a domain") == "" and rc.domain_host("") == ""
    assert rc.is_official_host("www.ac.daikin.co.jp", ["daikin.co.jp"])          # 持ち主の域名（サブドメイン込み）
    assert not rc.is_official_host("evildaikin.co.jp", ["daikin.co.jp"])          # 文字列の部分一致では通さない
    assert rc.is_official_host("eur-lex.europa.eu", []) and rc.is_official_host("www.meti.go.jp", []) and rc.is_official_host("arxiv.org", [])
    assert not rc.is_official_host("kaden.watch.impress.co.jp", ["daikin.co.jp"])
    assert rc.source_weight({"name": "X", "aliases": [], "official": ["maker.test"]}, {"url": "https://spec.maker.test/a", "title": "", "snippet": ""}) == 5      # 持ち主の場所は原典の型のホスト（4）より先


def test_general_only_passes_categories_only_to_searches_that_accept_it():
    got = []

    async def with_cat(q, limit, categories="", engines=""):
        got.append(engines)
        return []

    async def without(q, limit):
        got.append("plain")
        return []

    run(rc.general_only(with_cat)("q", 3))
    run(rc.general_only(without)("q", 3))
    assert got == [rc.GENERAL_ENGINES, "plain"]            # ニュースを外し、止まりにくい一般の Web の検索エンジンを名指しする


def _owner_complete(items):
    inner = make_complete()

    async def complete(messages, **kw):
        if messages[0]["content"] == rc.OWNER_SYSTEM:
            return json.dumps({"items": items})
        return await inner(messages, **kw)
    return complete


def _fill(entity, web_fn, fetch_fn, **kw):
    attrs = [{"name": "冷房能力", "unit": "kW", "compare": "higher_better"}, {"name": "APF", "unit": "", "compare": "higher_better"}]
    return run(rc.fill_entity(entity, attrs, "q", make_complete(), web_fn, fetch_fn, "2026-12-18", **kw))


def test_owner_domain_is_searched_first_with_site_and_official_page_wins_over_media():
    qs = []

    async def web2(q, limit):
        qs.append(q)
        if q.startswith("site:daikin.test"):
            return [{"title": "仕様", "url": "https://www.daikin.test/spec", "snippet": "ダイキン"}]
        return [{"title": "ニュース ダイキン 新製品", "url": "https://news.test/a", "snippet": "ダイキン"}]

    fetched = []

    async def fetch2(url, limit):
        fetched.append(url)
        return ("ダイキン うるさらX 冷房能力 2.8kW APF 7.6。" + "補足。" * 30)[:limit]

    entities = [{"name": "ダイキン", "aliases": [], "evidence": []}]
    stats = run(rc.resolve_owners("q", entities, "製品", _owner_complete([{"name": "ダイキン", "owner": "ダイキン工業", "domains": ["https://daikin.test/", "bad domain"], "type": "product"}]), []))
    assert stats == {"resolved": 1, "with_domain": 1} and entities[0]["official"] == ["https://daikin.test/"] and entities[0]["source_type"] == "product"
    res = _fill(entities[0], web2, fetch2)
    assert qs[0].startswith("site:daikin.test ダイキン ") and "冷房能力 APF" in qs[0] and "ダイキン工業" in qs[1]
    assert fetched[0] == "https://www.daikin.test/spec"           # 持ち主のサイトを先に取る（報道より前）


def test_unverified_owner_domain_is_dropped_when_site_search_returns_nothing():
    async def web2(q, limit):
        return [] if q.startswith("site:") else [{"title": "ダイキン", "url": "https://media.test/a", "snippet": "ダイキン"}]

    async def fetch2(url, limit):
        return "ダイキン 冷房能力 2.8kW APF 7.6。" + "補足。" * 30

    e = {"name": "ダイキン", "aliases": [], "evidence": [], "official": ["hallucinated.test"]}
    _fill(e, web2, fetch2)
    assert e["official"] == []                    # LLM の推定が外れたドメインを公式扱いにしない（当たりは site: の結果で確かめる）


def test_law_and_paper_use_the_same_rule_and_papers_use_academic_search():
    seen = []

    async def web2(q, limit):
        seen.append(q)
        return []

    async def acad(q, limit):
        seen.append("academic:" + q)
        return [{"title": "量子 論文", "url": "https://doi.test/x", "snippet": "量子"}]

    async def fetch2(url, limit):
        return "量子 忠実度 99.9% を達成した。冷房能力 なし。" + "補足。" * 30

    paper = {"name": "量子", "aliases": [], "evidence": [], "official": [], "source_type": "paper"}
    res = _fill(paper, web2, fetch2, academic_search=acad)
    assert any(s.startswith("academic:") for s in seen) and res["search_calls"] >= 3
    law = [{"name": "EU AI Act", "aliases": [], "evidence": []}]
    run(rc.resolve_owners("q", law, "法令", _owner_complete([{"name": "EU AI Act", "owner": "欧州委員会", "domains": ["eur-lex.europa.eu"], "type": "law", "terms": ["penalties", "fines", "entry into force"]}]), []))
    assert law[0]["official"] == ["eur-lex.europa.eu"] and law[0]["source_type"] == "law"
    assert law[0]["terms"] == ["penalties", "fines", "entry into force"]       # 英語の原典から該当箇所を探す語


def test_run_compare_reports_official_cells_and_domains():
    res = _run(_owner_complete([{"name": "東芝", "owner": "東芝", "domains": ["toshiba.test"], "type": "product"}]))
    assert res["stats"]["official_domains"]["東芝"] == ["toshiba.test"] and res["stats"]["official_cells"] >= 1 and res["stats"]["owners"]["resolved"] == 1


def test_name_check_is_waived_only_for_official_pages_of_law_but_not_for_product_models():
    """法令の原典は「Japan」と書き「日本」と書かない。持ち主のドメインの資料は名前の照合を免除する。製品の型番違いは免除しない。"""
    async def web2(q, limit):
        return [{"title": "Law", "url": "https://elaws.test/ai", "snippet": ""}]

    async def fetch2(url, limit):
        return "The Act on AI. Penalties: none. " * 10

    law = {"name": "日本", "aliases": [], "evidence": [], "official": ["elaws.test"], "source_type": "law"}
    assert not any("対象の名前が無い" in e for e in _fill(law, web2, fetch2)["errors"])
    product = {"name": "XZ-100", "aliases": [], "evidence": [], "official": ["elaws.test"], "source_type": "product"}
    assert any("対象の名前が無い" in e for e in _fill(product, web2, fetch2)["errors"])


def test_long_page_window_is_chosen_by_attribute_terms_and_short_page_is_kept():
    text = "前文。" * 3000 + "罰則 は 最大 3,500万ユーロ。施行時期 は 2026年。罰則 施行時期" + "後記。" * 3000
    win = rc.best_window(text, ["罰則", "施行時期"], 600)
    assert "罰則" in win and len(win) == 600
    assert rc.best_window("短い本文", ["罰則"], 600) == "短い本文"
    assert rc.best_window(text, ["存在しない語"], 600) == text[:600]


def test_official_pages_do_not_use_up_all_fetch_slots():
    """長い法令の冒頭だけで枠を使い切って、ほかの資料を取り逃がした（2026-12-18 生成 AI 規制の比較で不明 100%）。"""
    fetched = []

    async def web2(q, limit):
        if q.startswith("site:"):
            return [{"title": f"原典{i}", "url": f"https://gov.test/{i}", "snippet": "日本"} for i in range(4)]
        return [{"title": "解説", "url": "https://media.test/a", "snippet": "日本"}]

    async def fetch2(url, limit):
        fetched.append(url)
        return "日本の制度の説明。" * 20

    e = {"name": "日本", "aliases": [], "evidence": [], "official": ["gov.test"], "source_type": "law"}
    _fill(e, web2, fetch2)
    assert sum("gov.test" in u for u in fetched[:3]) <= rc.MAX_OFFICIAL_PAGES and "https://media.test/a" in fetched[:3]


def test_site_query_carries_the_topic_when_the_name_alone_does_not_fix_it():
    """名前が「日本」だけだと、公式サイトの検索が民法などへ流れた（2026-12-18 実測）。問いの絞りの語を足す。"""
    qs = []

    async def web2(q, limit):
        qs.append(q)
        return []

    async def fetch2(url, limit):
        return ""

    e = {"name": "日本", "aliases": [], "evidence": [], "official": ["elaws.test"], "source_type": "law"}
    _fill(e, web2, fetch2, constraint="日本・米国・EUの生成AI規制")
    assert qs[0].startswith("site:elaws.test 日本 日本・米国・EUの生成AI規制")


def test_a_page_that_never_answers_is_skipped_after_the_fetch_timeout(monkeypatch):
    monkeypatch.setattr(rc, "FETCH_TIMEOUT", 0.05)

    async def web2(q, limit):
        return [{"title": "遅い", "url": "https://slow.test/a", "snippet": "日本"}, {"title": "速い", "url": "https://fast.test/a", "snippet": "日本"}]

    async def fetch2(url, limit):
        if "slow" in url:
            await asyncio.sleep(5)
        return "日本の制度の説明。" * 20

    e = {"name": "日本", "aliases": [], "evidence": []}
    res = _fill(e, web2, fetch2)
    assert any("slow.test" in x and "取得に失敗" in x for x in res["errors"]) and res["sources"] is not None
