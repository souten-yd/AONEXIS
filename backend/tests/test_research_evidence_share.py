"""Deep Research の根拠の配り方の試験。

目的: 集めた資料が、長い順・見つけた順の先頭だけで枠を使い切らず、検索語（観点）ごとに読まれ、選ばれ、LLM に届くこと。
評価: LLM・検索は偽物。件数・字数・順番を見る。
根拠: 2026-12-23 Mac の実測。選んだ 36 件のうち LLM に届いたのは 17〜18 件で、引用も 17 件（1 件 6,000 字を先頭から詰め、98,304 字で尽きた）。
  本文を読むページは毎周「見つけた順の先頭 8 件」で、2 周目以降の検索語の結果がほとんど読まれない。
2026-12-25: 資料を 1 つの材料に詰める段・充足の自己採点・検証の追加検索をやめたので、その 3 つの内側の試験は消した
  （時間の上限と未照合の知らせは test_research_flow と test_research_check、足りない観点の探し直しは test_research_discover で確かめる）。
対象: file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_gather.py, file:backend/app/workflows/research_sentences.py
"""
from __future__ import annotations

from app.workflows import deep_research as dr
from tests.research_fakes import FakeLlm, FakeWeb, name_of, page_text, research


def src(i: int, query: str, chars: int, text: str = "", host: str = "") -> dict:
    body = text or (f"資料{i}の本文です。" * (chars // 8 + 1))[:chars]
    return {"title": f"t{i}", "url": f"https://{host or f'h{i}'}.test/{i}", "source": "web", "kind": "page", "query": query, "snippet": body}


def test_every_selected_source_reaches_the_model_whatever_its_length():
    """長い資料が混ざっても、選んだ資料は全部が LLM に届く。長いページは、先頭でなく観点に関係する文が届く。"""
    filler = "この段落は会社の紹介と採用の案内についての文章です。" * 200
    key = "寒冷地での効率は、外気温がマイナス十五度になると成績係数が一・八まで下がる。"

    def page(url: str) -> str:
        return {"0": page_text(url) * 6, "1": f"{filler}{name_of(url)}の話。{key}{filler}"}.get(url[-1], page_text(url))

    out = research(web=FakeWeb(count=8, page=page))
    prompts = out.llm.of("list")
    lengths = [len(s["snippet"]) for s in out.result["sources"]]
    assert max(lengths) > 5000 > 1000 > min(lengths) and len(lengths) > 36
    assert all(any(name_of(s["url"]) in text for text in prompts) for s in out.result["sources"])
    assert any(key in text for text in prompts) and max(len(text) for text in prompts) < 12_000


def test_selection_takes_turns_between_queries():
    """1 つの検索語の長いページだけで埋めない。本文を読めた資料は、抜き書きだけの資料より先。"""
    sources = [src(i, "first", 6000) for i in range(30)] + [src(30 + i, f"gap{i}", 2000) for i in range(6)] + [src(50 + i, "short", 200) for i in range(5)]
    picked = dr._select_evidence(sources, max_sources=12)
    assert {s["query"] for s in picked} == {"first"} | {f"gap{i}" for i in range(6)}
    assert picked[0]["query"] == "first" and all(len(s["snippet"]) >= 2000 for s in picked)


def test_every_query_of_both_rounds_gets_its_pages_read():
    """どの検索語も、見つけたページの上から読まれる。2 周目に足した検索語のページも読まれ、書く段へ渡る。
    （2 周目の枠の残りは、1 周目に読まなかったページにも順番に回る。）"""
    out = research(llm=FakeLlm(gaps=[{"aspect": 1, "query": "騒音 実測"}, {"aspect": 2, "query": "除霜 頻度"}]), web=FakeWeb(count=12, page_wait=0.02))
    assert out.web.queries[-2:] == ["騒音 実測", "除霜 頻度"]
    read = [url.split("//")[1].split(".")[0] for url in out.web.pages]
    assert all(f"site{n}x{rank}" in read for n in range(1, len(out.web.queries) + 1) for rank in (0, 1))
    assert {"騒音 実測", "除霜 頻度"} <= {s["query"] for s in out.result["sources"]}
