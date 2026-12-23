"""Deep Research「根っこまで掘る」の段（research_concepts）と、調べ方ごとの予算の配り直し（research_budget）の試験。

目的: 鍵の概念を拾い、概念ごとに調べ、上の層とのつながりを「根拠つきの有向の辺」にして報告の節「## 根っこまで（つながり）」（Mermaid の図つき）に出すこと。
抜き書きが取得した本文に無い事実は捨て、辺は「出典未確認」の印を付けること。深さ・概念の数の上限を守り、同じ概念に 2 度降りないこと。
守る資料・秘密の会話・外部調査の禁止では動かないこと。比べる・掘る・一次資料を掘るでは、ふつうの周回を減らして配り直し（上乗せしない）、自動は勧めるだけであること。
根拠: 2026-12-18 利用者「量子コンピュータを調べたら、トンネル効果について深く調査して、どういうつながりかを示したい」。設計 docs/design-research-shape.md §3.3・§3.4・§4。
  比べる段が通常の調査 約 17 分の後に足されて約 22 分かかっていた。検索・LLM は偽物（外へ出ない）。
対象: file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/research_budget.py, route:ext-research-search
"""
import asyncio
import json

from app.security import offline
from app.workflows import research_budget as rb
from app.workflows import research_concepts as rcon
from app.workflows.deep_research import run_deep_research
from tests.test_research_search_stage import _harness


def run(coro):
    return asyncio.run(coro)


PAGES = {
    "https://edu.test/josephson": "ジョセフソン接合は超伝導体の間に薄い絶縁体を挟んだ構造で、クーパー対がトンネル効果で絶縁層を通り抜ける。" * 4,
    "https://edu.test/tunnel": "トンネル効果とは、粒子が古典的には越えられないエネルギー障壁を、波動関数のしみ出しにより一定の確率で通り抜ける現象である。" * 4,
    "https://edu.test/wave": "波動関数は粒子の状態を表し、その絶対値の二乗が存在確率を与える。" * 6,
}


async def web(query, limit):
    out = []
    for key, url in (("ジョセフソン", "https://edu.test/josephson"), ("トンネル", "https://edu.test/tunnel"), ("波動関数", "https://edu.test/wave")):
        if key in query:
            out.append({"title": f"{key} 入門 解説", "url": url, "snippet": key})
    return out or [{"title": "一般", "url": "https://blog.note.com/x", "snippet": "x"}]


async def fetch(url, limit):
    return PAGES.get(url, "")[:limit]


def make_complete(calls=None, bad_quote=False, children=True):
    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        name = (response_format or {}).get("name")
        user = messages[-1]["content"]
        if calls is not None:
            calls.append(name)
        if name == "research_concepts_pick":
            return json.dumps({"root": "量子コンピュータ", "concepts": [{"name": "ジョセフソン接合", "why": "超伝導量子ビットの素子"}, {"name": "ジョセフソン接合", "why": "重複"}]})
        if name == "research_concepts_note":
            if "調べる概念: ジョセフソン接合" in user:
                return json.dumps({"facts": [{"kind": "mechanism", "text": "超伝導体の間の薄い絶縁体をクーパー対が通り抜ける", "source": 1,
                                              "quote": "クーパー対がトンネル効果で絶縁層を通り抜ける"},
                                             {"kind": "definition", "text": "作り話の事実", "source": 1, "quote": "本文に無い抜き書き"}],
                                   "link": {"related": True, "relation": "uses", "explanation": "量子コンピュータの量子ビットはジョセフソン接合を使う", "source": 1,
                                            "quote": "薄い絶縁体を挟んだ構造" if not bad_quote else "でたらめな引用"},
                                   "children": ["トンネル効果", "ジョセフソン接合"] if children else []})
            return json.dumps({"facts": [{"kind": "definition", "text": "障壁を確率的に通り抜ける現象", "source": 1, "quote": "一定の確率で通り抜ける現象である"}],
                               "link": {"related": True, "relation": "explained_by", "explanation": "接合の動作はトンネル効果で説明される", "source": 1, "quote": "波動関数のしみ出しにより"},
                               "children": ["波動関数"]})
        return "{}"
    return complete


def _dig(**kw):
    kw.setdefault("complete", make_complete())
    return run(rcon.run_dig("量子コンピュータはどういう原理で動くのか", web_search=web, academic_search=None, page_fetch=fetch, **kw))


def test_dig_builds_cited_graph_and_drops_fabricated_quotes():
    res = _dig(seeds=["ジョセフソン接合"], depth=1, max_concepts=4)
    g = res["graph"]
    assert g["root"] == "量子コンピュータ" and [n["name"] for n in g["nodes"]] == ["ジョセフソン接合"]
    assert len(g["nodes"][0]["facts"]) == 1                       # 本文に無い抜き書きの事実は捨てる
    e = g["edges"][0]
    assert (e["from"], e["to"], e["relation"], e["supported"]) == ("量子コンピュータ", "ジョセフソン接合", "uses", True)
    assert res["stats"]["unsupported"] == 1 and res["sources"][0]["url"] == "https://edu.test/josephson"


def test_unsupported_link_is_kept_but_marked():
    res = _dig(complete=make_complete(bad_quote=True), depth=1)
    e = res["graph"]["edges"][0]
    assert e["supported"] is False and e["key"] == ""
    md = rcon.render_markdown(res["graph"], {}, 1)
    assert "（出典未確認）" in md and "-.->" in md                 # 点線


def test_depth_two_descends_once_per_concept_and_respects_cap():
    calls = []
    res = _dig(complete=make_complete(calls), depth=2, max_concepts=3)
    names = [(n["name"], n["level"], n["parent"]) for n in res["graph"]["nodes"]]
    assert names == [("ジョセフソン接合", 1, "量子コンピュータ"), ("トンネル効果", 2, "ジョセフソン接合")]      # 同じ概念（ジョセフソン接合）には降りない・上限 3 のうち 1 段目 2 枠・2 段目 1 枠
    assert calls.count("research_concepts_note") == 2 and res["stats"]["levels"] == [1, 1]
    assert rcon.split_levels(4, 1) == (4, 0) and rcon.split_levels(4, 2) == (3, 1) and rcon.clamp_depth(9) == 2 and rcon.clamp_max(0) == 1


def test_render_has_mermaid_edges_and_citation_numbers():
    res = _dig(complete=make_complete(), depth=2, max_concepts=3)
    number_of = {res["sources"][0]["key"]: 5}
    md = rcon.render_markdown(res["graph"], number_of, 2)
    assert "```mermaid" in md and "n0[" in md and "|使う|" in md and "|で説明される|" in md
    assert "### つなぎ目の説明" in md and "[5]" in md
    assert 'n0["量子コンピュータ"]' in md


def test_textbook_sources_are_read_first():
    good = {"title": "量子力学 入門 解説", "url": "https://phys.ac.jp/a"}
    bad = {"title": "個人の日記", "url": "https://x.com/a"}
    assert rcon.source_score(good) > rcon.source_score(bad)


def test_dig_blocked_when_external_research_forbidden(monkeypatch):
    calls = []

    async def spy(q, n):
        calls.append(q)
        return []

    monkeypatch.setattr(offline, "external_research_blocked", lambda: True)
    res = run(rcon.run_dig("問い", complete=make_complete(), web_search=spy, academic_search=None, page_fetch=fetch))
    assert res["skipped_reason"] == "protected" and res["graph"] is None and calls == []


def test_budget_table_redistributes_not_adds():
    assert rb.decide("dig", "survey", "", False, False) == ("dig", "explicit")
    assert rb.decide("", "survey", "dig", False, False) == ("survey", "suggested_dig")
    assert rb.decide("", "survey", "dig", False, True) == ("dig", "auto")
    assert rb.decide("", "compare", "", False, True) == ("survey", "suggested")
    std = rb.apply("survey", 4, 48, 36, 1200.0)
    assert not std["changed"] and std["rounds"] == 4
    for style in ("compare", "dig"):
        a = rb.apply(style, 4, 48, 36, 1200.0)
        assert a["changed"] and a["rounds"] < 4 and a["calls"] < 48 and a["verify_s"] < 1200.0
    assert rb.apply("broad", 4, 48, 36, 1200.0)["rounds"] == 2      # 広く浅くは、周を重ねず 1 周を広くする（docs/design-research-shape.md §8）


def _deep(style="", allowed=True, intent_shape=""):
    plan_inputs = []
    base, _w, academic, _f = _harness(plan_inputs)
    inner = make_complete()

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        if (response_format or {}).get("name", "").startswith("research_concepts"):
            return await inner(messages, response_format=response_format)
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    return run(run_deep_research("量子コンピュータはどういう原理で動くのか", complete=complete, web_search=web, academic_search=academic, page_fetch=fetch,
                                 verify=False, style=style, compare_allowed=allowed, dig_depth=1))


def test_deep_research_dig_puts_section_in_report_and_cuts_rounds():
    out = _deep(style="dig")
    r = out["research"]
    assert "## 根っこまで（つながり）" in out["report"] and "```mermaid" in out["report"]
    assert r["dig"]["ran"] and r["dig"]["concepts"][0]["name"] == "ジョセフソン接合"
    assert r["budget"]["style"] == "dig" and r["budget"]["after"]["rounds"] < r["budget"]["before"]["rounds"]
    n = r["dig"]["sources"]["https://edu.test/josephson"]["n"] if "https://edu.test/josephson" in r["dig"]["sources"] else None
    assert any(s["url"] == "https://edu.test/josephson" for s in out["sources"]) and n is not None
    assert f"[{n}]" in out["report"]


def test_deep_research_default_and_protected_do_not_dig():
    base = _deep()
    assert base["research"]["dig"] is None and base["research"]["budget"]["style"] == "survey" and "根っこまで" not in base["report"]
    prot = _deep(style="dig", allowed=False)
    assert prot["research"]["dig"]["skipped_reason"] == "protected" and "根っこまで" not in prot["report"]
    assert prot["research"]["budget"]["after"]["rounds"] == prot["research"]["budget"]["before"]["rounds"]       # 動かさないなら周回も減らさない


def test_concept_without_relation_in_sources_is_not_in_graph():
    base = make_complete()

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        if "調べる概念: トンネル効果" in messages[-1]["content"]:
            return json.dumps({"facts": [], "link": {"related": False, "relation": "uses", "explanation": "", "source": 1, "quote": ""}, "children": []})
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    res = _dig(complete=complete, depth=2, max_concepts=3)
    assert [n["name"] for n in res["graph"]["nodes"]] == ["ジョセフソン接合"] and res["stats"]["unrelated"] == ["トンネル効果"]
