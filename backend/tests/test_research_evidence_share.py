"""Deep Research の根拠の配り方・充足の評価・追加検索の時間の上限の試験。

目的:
- 集めた資料が、長い順・見つけた順の先頭だけで枠を使い切らず、検索語（観点）ごとに読まれ、選ばれ、LLM に届くこと。
- 続ける・止めるの判断が、モデルの自己採点の数字でなく、サブ質問ごとの根拠の数え上げで効くこと。
- 検証の追加検索（翻訳・検索・取得）が、時間の上限で止まり、探せなかった主張を正直に出すこと。
評価: LLM・検索は偽物。件数・字数・順番・呼び出しの時間を見る。
根拠: 2026-12-23 Mac の実測。選んだ 36 件のうち LLM に届いたのは 17〜18 件で、引用も 17 件（1 件 6,000 字を先頭から詰め、98,304 字で尽きた）。
  本文を読むページは毎周「見つけた順の先頭 8 件」で、2 周目以降の検索語の結果がほとんど読まれない。coverage は 4 本・13 周すべて 0%。
  追加検索の段は上限が無く 320 秒かかった。
対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_verify.py
"""
from __future__ import annotations

import asyncio
import json
import time

from app.workflows import deep_research as dr
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


def src(i: int, query: str, chars: int, text: str = "", host: str = "") -> dict:
    body = text or (f"資料{i}の本文です。" * (chars // 8 + 1))[:chars]
    return {"title": f"t{i}", "url": f"https://{host or f'h{i}'}.test/{i}", "source": "web", "kind": "page", "query": query, "snippet": body}


# ---- 1. 根拠の枠 ----

def test_long_sources_do_not_push_the_rest_out_of_the_corpus():
    """全文 6,000 字が 28 件と短い 8 件（実測の後の形）。前は 17 件で枠が尽きた。"""
    sources = [src(i, f"q{i % 6}", 6000 if i < 28 else 300) for i in range(36)]
    corpus, stats = run(dr._build_corpus(sources, "問い", max_chars=98_304))
    assert len(corpus) <= 98_304
    assert stats["reached"] == 36 and all(f"[{i}] (" in corpus for i in range(1, 37))
    assert stats["full"] >= 8                      # 先の資料は深さ（全文）を残す。全件を一律に短くしない
    assert stats["min_chars"] >= 300 and stats["selected"] == 36


def test_a_shortened_source_keeps_the_related_part():
    filler = "この段落は会社の紹介と採用の案内についての文章です。" * 200
    key = "寒冷地の外気温マイナス十五度ではヒートポンプの成績係数が一・八まで下がる。"
    sources = [src(i, "q", 6000) for i in range(20)] + [src(20, "寒冷地 ヒートポンプ 成績係数", 0, text=filler + key + filler[:200])]
    corpus, _ = run(dr._build_corpus(sources, "寒冷地でのヒートポンプの成績係数", max_chars=40_000))
    assert key in corpus


def test_small_budget_sends_fewer_sources_instead_of_scraps():
    sources = [src(i, "q", 6000) for i in range(36)]
    corpus, stats = run(dr._build_corpus(sources, "問い", max_chars=12_000))
    assert len(corpus) <= 12_000 and 0 < stats["reached"] < 36 and stats["min_chars"] >= 700


def test_everything_fits_when_the_budget_is_enough():
    sources = [src(i, "q", 1000) for i in range(10)]
    corpus, stats = run(dr._build_corpus(sources, "問い", max_chars=98_304))
    assert stats["reached"] == stats["full"] == 10 and all(s["snippet"] in corpus for s in sources)


def test_selection_takes_turns_between_queries():
    """1 つの検索語の長いページだけで埋めない。本文を読めた資料は、抜き書きだけの資料より先。"""
    sources = [src(i, "first", 6000) for i in range(30)] + [src(30 + i, f"gap{i}", 2000) for i in range(6)] + [src(50 + i, "short", 200) for i in range(5)]
    picked = dr._select_evidence(sources, max_sources=12)
    assert {s["query"] for s in picked} == {"first"} | {f"gap{i}" for i in range(6)}
    assert picked[0]["query"] == "first" and all(len(s["snippet"]) >= 2000 for s in picked)


def test_each_round_reads_pages_of_its_own_queries():
    """2 周目の検索語で見つけたページの本文を、1 周目の残りより先に読む。1 周の中では検索語ごとに順番に読む。"""
    fetched: list[str] = []

    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        if name == "deep_research_plan":
            return json.dumps({"objective": "x", "sub_questions": ["a", "b"], "search_queries": ["alpha", "beta", "gamma"], "source_types": ["web"], "report_sections": ["x"]})
        if name == "deep_research_assessment":
            return json.dumps({"answers": [], "gaps": ["g"], "contradictions": [], "next_queries": ["delta", "epsilon"]})
        return f"## 章\n\n本文です [1]。\n\n{dr.SECTION_COMPLETE}"

    async def web(q, limit):
        return [{"title": f"{q}{i}", "url": f"https://{q}.test/{i}", "snippet": "s" * 50} for i in range(limit)]

    async def none(q, limit):
        return []

    async def fetch(url, limit):
        fetched.append(url)
        return "本文です。" * 300

    run(dr.run_deep_research("問い", complete=complete, web_search=web, academic_search=none, page_fetch=fetch, max_rounds=2, max_search_calls=12, verify=False))
    first, second = fetched[:8], fetched[8:16]
    assert {u.split("/")[2] for u in first} == {"alpha.test", "beta.test", "gamma.test"} and first[:3] == [f"https://{q}.test/0" for q in ("alpha", "beta", "gamma")]
    assert {u.split("/")[2] for u in second} == {"delta.test", "epsilon.test"}


# ---- 2. 充足の評価 ----

PLAN = dr.DeepPlan(objective="x", sub_questions=["一", "二", "三", "四"], search_queries=["q", "q2"])


def assess(answers, sources=None, **extra):
    seen = {}

    async def complete(messages, *, max_tokens, response_format=None):
        seen["prompt"], seen["schema"] = messages[-1]["content"], response_format["schema"]
        return json.dumps({"answers": answers, "gaps": [], "contradictions": [], "next_queries": ["n"], **extra})
    sources = sources or [src(i, "q", 1000) for i in range(6)]
    return run(dr._assess("問い", PLAN, sources, 2, complete)), seen


def test_coverage_is_counted_from_answers_not_from_the_models_number():
    got, seen = assess([{"question": 1, "status": "covered", "refs": [1, 2]}, {"question": 2, "status": "covered", "refs": [3, 4]},
                        {"question": 3, "status": "partial", "refs": [5]}, {"question": 4, "status": "none", "refs": []}], coverage_score=0, sufficient=True)
    assert got.coverage_score == 62 and got.sufficient is False      # 2 + 0.5 / 4。根拠の無い問いがあれば続ける
    assert "coverage_score" not in seen["schema"]["properties"] and "1. 一" in seen["prompt"]


def test_enough_answers_stop_the_search():
    got, _ = assess([{"question": i, "status": "covered", "refs": [i, i + 1]} for i in range(1, 5)])
    assert got.coverage_score == 100 and got.sufficient is True


def test_claims_of_coverage_without_real_sources_are_lowered():
    """番号の無い・範囲の外・同じサイトだけの「足りている」は、そのまま信じない。"""
    same = [src(i, "q", 1000, host="same") for i in range(4)] + [src(9, "q", 1000)]
    got, _ = assess([{"question": 1, "status": "covered", "refs": [1, 2]}, {"question": 2, "status": "covered", "refs": [99]},
                     {"question": 3, "status": "covered", "refs": []}, {"question": 4, "status": "covered", "refs": [1, 5]}], sources=same)
    assert [a["status"] for a in got.answers] == ["partial", "none", "none", "covered"] and got.coverage_score == 38


def test_assessor_sees_the_related_part_not_the_page_header():
    page = "メニュー ホーム お問い合わせ 会社概要 採用情報。" * 60 + "寒冷地の成績係数は一・八まで下がる。"
    _, seen = assess([], sources=[src(1, "寒冷地 成績係数", 0, text=page)])
    assert "寒冷地の成績係数は一・八まで下がる" in seen["prompt"]


def test_failed_assessment_does_not_invent_a_percentage():
    async def broken(messages, *, max_tokens, response_format=None):
        raise RuntimeError("down")
    got = run(dr._assess("問い", PLAN, [src(i, "q", 1000) for i in range(20)], 2, broken))
    assert got.coverage_score == 0 and got.failed and got.next_queries == [] and got.sufficient     # 資料の数で止める今の決まりは残す
    assert "評価できません" in dr._coverage_label(got)


# ---- 3. 追加検索の時間の上限 ----

def followup(slow_search=0.0, slow_llm=0.0, slow_fetch=0.0, budget=0.4):
    phases = []

    async def complete(messages, *, max_tokens, response_format=None):
        if (response_format or {}).get("name") == "claim_judge_batch":
            rows = [ln for ln in messages[-1]["content"].split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
            return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "not_found", "quote": "", "missing_conditions": [], "reason": "x"} for r in rows]})
        if "translator" in messages[0]["content"]:
            await asyncio.sleep(slow_llm)
        return "english query"

    async def search(q):
        await asyncio.sleep(slow_search)
        return [{"title": q[:20], "url": f"https://f{abs(hash(q))}-{i}.test", "snippet": "short"} for i in range(2)]

    async def fetch(url):
        await asyncio.sleep(slow_fetch)
        return "found page text. " * 40

    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The old page is about something else entirely. " * 10}]
    report = "\n\n".join(f"この{n}は {40 + i} dB の遮蔽を示すことが確かめられた。[1]" for i, n in enumerate(("複合膜", "銅の配線", "高分子の基板", "炭素の繊維", "酸化物の粒子")))
    started = time.monotonic()
    out = run(rv.verify_report(report, source, complete=complete, ledger=rv.BudgetLedger(48), search=search, fetch=fetch, time_budget_s=budget,
                               emit=lambda phase, label, **d: phases.append((phase, label))))
    return out, phases, time.monotonic() - started


def test_followup_search_stops_at_the_limit_and_says_so():
    out, phases, took = followup(slow_search=0.25)
    st = out["stats"]["followup"]
    assert 0 < st["not_searched"] < 5 and st["limit_s"] <= 0.4 and st["seconds"] <= 0.6 and took < 1.5
    assert any(w["kind"] == "followup_time_limit" for w in out["gate"]["warnings"]) and "追加の検索は、時間の上限のため" in out["report"]
    assert any(p == "verify_research" and "探せなかった" in label for p, label in phases)


def test_one_stuck_search_or_translation_cannot_hold_the_followup():
    for kw in ({"slow_search": 30}, {"slow_llm": 30}, {"slow_fetch": 30}):
        out, _, took = followup(**kw)
        assert took < 1.5, kw
        assert out["stats"]["followup"]["seconds"] <= 0.6


def test_fast_followup_has_no_warning():
    out, _, _ = followup(budget=30)
    assert out["stats"]["followup"]["not_searched"] == 0 and not any(w["kind"] == "followup_time_limit" for w in out["gate"]["warnings"])
