"""Deep Research の深さ「しっかり」（観点ごとの一覧。前の「広く浅く」）の試験。検索・LLM・HTTP は偽物（外へ出ない）。

目的:
1. 集め方: 観点ごとに 1 本ずつ、2 周まで、候補は 240 件まで。新しい資料が増えなければ 1 周で止める。約 55 件を 1 件 900 字まで、文の番号つきで、その観点の章にだけ渡す。
2. 書き方: 結論／観点ごとの一覧／分からない事と次に掘る所、の 3 章。1 件の資料につき 1 行。編集・全体の書き直しをしない。渡していない番号の引用を残さない。
3. 照合: 書けた項目を全部、根拠の文と照らしてから結論を書く。食い違う項目は結論の材料にもしない。追加の検索をしない。時間切れは件数つきで「未照合」と出す。
   （2026-12-25 まで: 数値・比較・結論の文だけ。返事を「番号・判定・文の番号」に縮めて、同じ時間で全部を見られるようになったため広げた。）
4. 時間: 上限に達したら、そこまでの資料で報告を書き、その旨を出す。
5. 手元だけの調べ（守る資料・秘密の会話・手元のコード）は、6 章の書き方のまま。
評価: 上の 1 つでも破れると落ちる。
根拠: 2026-12-23 Mac（Splash）の実測。前の「広く浅く」は標準の倍率 1.25 で、集める量と時間だけが増え、引用した資料は標準と同じ 17 件だった。
2026-12-25: 調べ方 5 つの表を、深さ 2 段 × 形 3 つの表に作り直した（docs/design-research-renewal.md）。表の数の試験は test_research_levels にある。
対象: file:backend/app/workflows/research_broad.py, file:backend/app/workflows/research_budget.py, file:backend/app/workflows/research_verify.py, file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_view.py
"""
import asyncio
import dataclasses
import json
import re
import time

import pytest

from app.workflows import deep_research as dr
from app.workflows import research_budget as rbud
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


ASPECTS = ["全体像", "仕組み", "種類", "寒冷地の効率", "費用", "補助の制度", "故障と課題", "最近の動き"]
SOURCES = rbud.TABLE["standard", "auto"].sources      # 渡す資料の数。表の 1 か所だけで変えられる
PLAN = {"objective": "給湯機を見渡す", "sub_questions": ASPECTS, "search_queries": [f"給湯機 {a}" for a in ASPECTS],
        "evaluation_criteria": [], "source_types": ["web"], "shape": "survey"}
WHOLE = ["ヒートポンプ給湯機 見渡し", "エコキュート 概要"]      # 問い全体の検索語
OUTLINE = {"premises": [], "kinds": ["general"], "ja": WHOLE, "en": [], "phrases": ["heat pump water heater"],
           "aspects": [{"name": a, "query": q} for a, q in zip(ASPECTS, PLAN["search_queries"])]}


def _source_numbers(prompt: str) -> list[int]:
    return [int(n) for n in re.findall(r"(?m)^\[(\d+)\] \(", prompt)]


def word(n: int) -> str:
    """資料ごとに違う、数字の無い名前（同じ事実としてまとめられない長さ）。"""
    return "".join(chr(0x4E00 + (n * 97 + i * 13) % 5000) for i in range(24)).replace("倍", "熱")


class Llm:
    """観点の一覧は、渡された資料を 1 件ずつ使って書く。照合は、verdict(主張) の判定を返す。arrange は、一覧を整える段の返事。
    slow は名前（plan・assess・list・arrange・conclusion・next・verify）→ 秒。"""

    def __init__(self, *, slow=None, fail_aspect="", next_queries=("給湯機 騒音", "給湯機 寿命"), line="{w}の機種は貯湯タンクの湯を沸かす方式を採る。[{n}]", verdict=lambda text: "S", arrange="同じ・外す行はありません"):
        self.slow, self.fail_aspect, self.next_queries, self.line, self.verdict = slow or {}, fail_aspect, list(next_queries), line, verdict
        self.arrange = arrange
        self.calls: list[tuple[str, str]] = []
        self.formats: list[dict] = []

    @staticmethod
    def kind_of(messages, response_format):
        name, user = (response_format or {}).get("name"), messages[-1]["content"]
        return ("plan" if name in ("research_outline", "deep_research_plan") else "assess" if name in ("research_discovery", "deep_research_assessment")
                else "arrange" if "一覧を整える" in messages[0]["content"] else "verify" if name or "根拠の検査係" in messages[0]["content"]
                else "list" if "\n観点: " in user else "chapter" if "「## " in user else "next" if "### 次に掘る所" in user else "conclusion" if "観点ごとの一覧:" in user else "other")

    async def __call__(self, messages, *, max_tokens, response_format=None):
        user, kind = messages[-1]["content"], self.kind_of(messages, response_format)
        self.formats.append(response_format or {})
        self.calls.append((kind, "\n".join(m["content"] for m in messages)))
        await asyncio.sleep(self.slow.get(kind, 0))
        if kind == "plan":
            return json.dumps(OUTLINE if response_format["name"] == "research_outline" else PLAN)
        if kind == "arrange":
            return self.arrange
        if kind == "assess" and response_format["name"] == "research_discovery":
            return json.dumps({"words": [], "gaps": [{"aspect": i, "query": q} for i, q in enumerate(self.next_queries, 1)]})
        if kind == "assess":
            return json.dumps({"answers": [{"question": 1, "status": "partial", "refs": [1]}], "gaps": ["騒音の実測が無い"], "contradictions": [],
                               "next_queries": self.next_queries})
        if kind == "list":
            aspect = user.split("\n観点: ", 1)[1].split("\n", 1)[0]
            if aspect == self.fail_aspect:
                return ""
            return "\n".join("- " + self.line.format(n=n, w=word(n)) for n in _source_numbers(user)) + "\n- 渡していない番号を付けた文もここに書いてしまった。[999]"
        if kind == "chapter":
            title = user.split("「## ", 1)[1].split("」", 1)[0]
            return f"## {title}\n\n{title}では、大気の熱をくみ上げて湯を沸かすことを確かめた。[1][2]\n{dr.SECTION_COMPLETE}"
        if kind == "conclusion":
            return "- 給湯機は大気の熱を使うため、電気だけで沸かす方式より消費が少ない。[1]\n- 寒冷地では外気の温度で効率が下がるため、機種を選ぶ必要がある。[2]"
        if kind == "next":
            return "### 分からない事\n- 騒音の実測は今回の資料に無かった。\n\n### 次に掘る所\n- ヒートポンプ給湯機の除霜の仕組みと効率への影響：寒冷地の差の原因になるため\n- **CO2 冷媒とプロパン冷媒の違い**：機種の選び方に効くため"
        if kind == "verify" and not response_format:
            parts = re.findall(r"(?ms)^主張 (\d+): (.*?)\n根拠の文:\n.*?^\[(\d+\.\d+)\]", user)
            return "\n".join(f"{i} {self.verdict(text)} {point}" for i, text, point in parts)
        return "{}"

    def of(self, kind):
        return [text for k, text in self.calls if k == kind]


def research(llm, *, local=False, per_query=10, same=False, chars=4_000, refused=(), web_wait=0, **kwargs):
    searches, fetches, events = [], [], []

    async def web(query, limit):
        searches.append(query)
        at = 0 if same else len(searches)
        await asyncio.sleep(web_wait)
        if refused == "all" or any(word in query for word in refused):
            raise RuntimeError("HTTP 429")
        return [{"title": f"{query} の資料 {i}", "url": f"https://s{i}-{at}.test/p", "snippet": f"{query} の要約。"} for i in range(per_query)][:limit]

    async def none(*_args):
        return []

    async def fetch(url, limit):
        fetches.append(url)
        return ("この機種は貯湯タンクの湯を沸かす方式を採る。大気の熱をくみ上げる仕組みである。" * 400)[:chars]

    out = run(dr.run_deep_research("ヒートポンプ給湯機を広く見渡す", complete=llm, web_search=web, academic_search=none, page_fetch=fetch, budget=rbud.choose("standard", local=local),
                                   progress=lambda phase, label, n, details: events.append((phase, label, details)),
                                   **{"requested_source_types": ["web"], "verify_time_budget_s": 60, "max_evidence_chars": 98_304, "llm_parallel": 2, **kwargs}))
    return out, searches, fetches, events


def limited(monkeypatch, **changes):
    monkeypatch.setitem(rbud.TABLE, ("standard", "auto"), dataclasses.replace(rbud.TABLE["standard", "auto"], **changes))


# ---- 1. 集め方 ----

def test_collects_wide_in_two_rounds_and_hands_each_aspect_its_own_short_sources():
    llm = Llm()
    out, searches, fetches, _ = research(llm)
    assert out["research"]["rounds"] == 2 and set(PLAN["search_queries"]) < set(searches[:12])                      # 観点ごと 8 本と、問い全体の検索
    assert out["research"]["sources_discovered"] == 10 * len(searches) == 140 and out["research"]["sources_selected"] == SOURCES       # (12 + 2) 本 × 10 件
    lists = llm.of("list")
    assert len(lists) == 8
    given = [_source_numbers(text) for text in lists]
    assert sorted(n for numbers in given for n in numbers) == list(range(1, SOURCES + 1))                           # 全件がどこか 1 つの観点に届く
    for text, aspect in zip(lists, ASPECTS):
        assert f"給湯機 {aspect} の資料" in text
        bodies = [part for part in text.split("\n資料:\n", 1)[1].split("\n\n---\n\n")]
        assert max(map(len, bodies)) <= 900 + 400                                                          # 1 件は約 900 字＋見出しと文の番号
    assert out["research"]["citation_metrics"]["cited_sources"] == SOURCES
    assert len(fetches) <= 64


def test_candidate_pool_stops_at_the_table_number(monkeypatch):
    """候補は、表の数（pool）で止める。1 本の検索で受け取る数は研究の流れが決める（10 件）ので、上限の方を下げて確かめる。"""
    out, *_ = research(Llm(), per_query=10)
    assert rbud.TABLE["standard", "auto"].pool == 240
    limited(monkeypatch, pool=60)
    big, *_ = research(Llm(), per_query=10)
    assert out["research"]["sources_discovered"] == 140 and big["research"]["sources_discovered"] == 60


def test_stops_when_the_next_round_returns_the_same_pages():
    """2 周目に新しい資料が 1 件も増えなければ、そこで止める（2026-12-25 の新しい流れは、1 周目の中で同じページが返っても、足りない観点を 1 度は探す）。"""
    out, searches, *_ = research(Llm(), same=True)
    assert out["research"]["rounds"] == 2 and len(searches) == 14 and out["research"]["stop"]["reason"] == "no_new_sources"


# ---- 2. 書き方 ----

def test_report_has_three_chapters_and_no_rewrite_pass():
    llm = Llm()
    out, *_ = research(llm)
    heads = re.findall(r"(?m)^## (.+)$", out["report"])
    assert heads[:3] == ["結論", "観点ごとの一覧", "分からない事と次に掘る所"] and set(heads[3:]) <= {"検証の結果"}
    assert re.findall(r"(?m)^### (.+)$", out["report"])[:8] == ASPECTS
    assert "[999]" not in out["report"]
    # 8 観点＋整える＋結論＋次に掘る所。ほかは照合だけ（整える 1 回は、観点をまたぐ重なりを寄せるために 2026-12-25 に足した）
    assert llm.of("other") == [] and len(llm.of("list") + llm.of("arrange") + llm.of("conclusion") + llm.of("next")) == 11
    assert "集めるときに足りなかったもの:\n- 全体像\n- 仕組み\n" in llm.of("next")[0]                                # 足りなかった観点が「分からない事」へ届く


def test_a_failed_aspect_is_said_and_its_sources_are_still_listed():
    out, *_ = research(Llm(fail_aspect="費用"))
    assert "書けなかった章: 費用" in out["report"][:300] and "給湯機 費用 の資料" in out["report"]
    assert out["research"]["verification"]["status"] != "passed"


def test_each_aspect_is_written_once_with_one_line_per_source():
    """1 観点につき書く呼び出しは 1 回だけで、使ってほしい資料の番号を並べて渡し、出力の上限も資料の数で決める。
    以前は、1 度目に使わなかった資料をもう 1 度読ませていた（…looked_at_once_more）。2026-12-25 の実測で、資料ごとに 1 行と頼むと 1 度で全部の資料を使い、
    2 度目（7 回・約 17 秒で約 10 項目）が要らなくなったため外した。使える資料を落とさない、という目的は、番号を並べて頼むことで守る。"""
    llm = Llm()
    limits = []

    class Watch(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            if self.kind_of(messages, response_format) == "list":
                limits.append((len(_source_numbers(messages[-1]["content"])), max_tokens))
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)

    llm = Watch()
    out, *_ = research(llm)
    assert len(llm.of("list")) == 8 and out["research"]["citation_metrics"]["cited_sources"] == SOURCES
    for text in llm.of("list"):
        assert f"資料 {'・'.join(map(str, _source_numbers(text)))} の順に、1 件 1 行" in text
    assert all(limit <= 200 + 100 * count for count, limit in limits)                                    # 同じ行を繰り返す暴走を、ここで止める


def test_an_item_whose_source_the_aspect_was_not_given_is_left_out():
    """渡していない資料だけを挙げた項目は、根拠を見ずに書いた物なので載せない（以前は番号だけを外し、出典の無い文を残していた。2026-12-25 に、どの項目も根拠の文を持つ形へ変えた）。"""
    class Mixed(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            text = await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
            aspect = messages[-1]["content"].partition("\n観点: ")[2].split("\n", 1)[0]
            other = next((n for n in range(1, SOURCES + 1) if n not in _source_numbers(messages[-1]["content"])), 0)
            return text + f"\n- {word(900 + ASPECTS.index(aspect))}という機種は渡していない資料を挙げた。[{other}]" if aspect else text

    out, *_ = research(Mixed())
    assert "渡していない資料を挙げた" not in out["report"] and out["research"]["citation_metrics"]["cited_sources"] == SOURCES


def test_the_sentence_number_is_read_wherever_the_model_puts_it():
    """「12.3 内容」・「- 内容[12.3]」・「[12.3] 内容」を同じ項目として読む。小数で始まる文を番号と読み違えない。同じ行の繰り返しは 1 つにする
    （2026-12-25 の実測で、文の終わりに番号を付けさせると、同じ項目を 60 行以上繰り返した）。"""
    from app.workflows import research_rows as rr

    for line in ("12.3 平均価格は 60 万円だった。", "- 平均価格は 60 万円だった[12.3]。", "[12.3] 平均価格は 60 万円だった。", "- 12.3 平均価格は 60 万円だった。", "12.3. 平均価格は 60 万円だった。",
                 "12.3: 平均価格は 60 万円だった。"):
        assert rr.items(line, {12}) == [("平均価格は 60 万円だった。", [(12, 3)])], line
    assert rr.items("3.5 倍に増えたと書かれている。\n- 3.5 kWh の機種が売れている[7.1]。", {3, 7}) == [("3.5 kWh の機種が売れている。", [(7, 1)])]
    for text in ("2026年6月の補助金は 3 つである。", "4.5倍に増えたと書かれている。", "10万円の助成がある。"):      # 内容が数字で始まる行（年・額）も落とさない
        assert rr.items(f"31.20 {text}", {31}) == [(text, [(31, 20)])]
    assert rr.items("47 なし\n12.3 平均価格は 60 万円だった。\n9 なし", {9, 12, 47}) == [("平均価格は 60 万円だった。", [(12, 3)])]
    assert rr.items("12.3, 7.1 二つの資料が同じことを述べている。", {7, 12}) == [("二つの資料が同じことを述べている。", [(12, 3), (7, 1)])]
    assert len(rr.items("- 価格は下げ止まり、ほぼ安定している[14.5]。\n" * 60, {14})) == 1


def test_items_point_at_a_sentence_and_the_view_gets_the_quote_and_its_place():
    """「12.3 内容」と書いた項目から、画面には [12]、主張ごとの根拠には原文の抜粋と位置が出る。途中の本文は、観点が書けるたびに届く。"""
    class Pointing(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            text = await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
            return re.sub(r"(?m)^- (.*?)\[(\d+)\]$", r"\2.1 \1", text) if self.kind_of(messages, response_format) == "list" else text

    out, _, _, events = research(Pointing())
    body = out["report"].split("## 検証の結果")[0]
    assert re.search(r"沸かす方式を採る。\[1\]", body) and not re.search(r"\[\d+\.\d+\]|^\d+\.\d+ ", body, re.M)
    rows = out["research"]["verification"]["citation_stage"]["claims"]
    assert len(rows) == SOURCES + 2
    for row in rows[:20]:
        evidence = row["evidence"]
        assert evidence["quote"] and out["sources"][evidence["n"] - 1]["snippet"][evidence["at"]:].startswith(evidence["quote"][:10])
    ready = [details for phase, _, details in events if phase == "section_ready"]
    assert sorted(d["title"] for d in ready) == sorted(ASPECTS) and all(d["text"].startswith("- ") and "[" in d["text"] for d in ready)


def test_no_aspect_written_is_an_error():
    class Silent(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format) if response_format else ""

    with pytest.raises(RuntimeError, match="章をどれも生成できませんでした"):
        research(Silent())


def test_sources_from_other_queries_go_to_the_closest_aspect():
    from app.workflows import research_broad as rb

    plan = dr.DeepPlan(objective="o", sub_questions=["寒冷地の効率", "費用と補助金"], search_queries=["給湯機 寒冷地 効率", "給湯機 価格 補助金"])
    sources = [{"title": "a", "query": "給湯機  寒冷地 効率"}, {"title": "b", "query": "給湯機 価格 補助金"}, {"title": "補助金の一覧", "query": "2026 補助金"}, {"title": "効率の実測", "query": "寒冷地 実測"}]
    assert rb.group_sources(plan, sources) == [("寒冷地の効率", [1, 4]), ("費用と補助金", [2, 3])]
    plan = plan.model_copy(update={"search_queries": ["補助金", "寒冷地 効率", "そのほか"]})      # 数が違えば、並びでは結ばない
    assert rb.group_sources(plan, [{"title": "a", "query": "補助金"}]) == [("寒冷地の効率", []), ("費用と補助金", [1])]


# ---- 3. 照合 ----

REPORT = """## 結論

- 寒冷地では霜取りの運転が入るので湯を沸かす時間が長くなる。[1]

## 観点ごとの一覧

### 仕組み

- 大気の熱をくみ上げて貯湯タンクの湯を沸かす方式である。[1]
- 沸き上げの温度は最高で 90℃ まで選べると書かれている。[2]
- 電気だけで沸かす方式より消費する電力が少ないとされる。[1]
"""


def test_only_numbers_comparisons_and_conclusions_are_picked_and_positions_stay():
    kept, scope = rv.key_sentences(REPORT)
    assert len(kept) == len(REPORT) and (scope["sentences"], scope["unchecked_sentences"]) == (3, 1) and scope["lead_end"] == REPORT.index("\n\n## 観点")
    assert "大気の熱を" not in kept and all(kept.index(x) == REPORT.index(x) for x in ("寒冷地では", "90℃", "電気だけで"))


def test_every_item_is_checked_against_its_sentences_before_the_conclusion_is_written():
    """全部の項目を照合し、本文の件数と合う。照合は一覧のあと・結論の前に済む。
    以前は数値・比較・結論の 2 文だけを照合し、残り 56 文を「未照合」と出していた。2026-12-25 に返事を短くして全部を見る形へ替えた。
    追加の検索をしない・本文を LLM に渡して分解しない、という元の期待は変えていない。"""
    llm = Llm()
    out, searches, *_ = research(llm, search_notes=[])
    verification = out["research"]["verification"]
    total = SOURCES + 2
    assert verification["claims_checked"] == total and verification["counts"]["supported"] == total and verification["counts"]["not_checked"] == 0
    assert f"全 {total} 文のうち、照合できたのは {total} 文です。残り 0 文は未照合です" in out["report"]
    kinds = [k for k, _ in llm.calls]
    assert kinds.index("conclusion") > max(i for i, k in enumerate(kinds) if k == "list") and "verify" in kinds[:kinds.index("conclusion")]
    assert "claim_atoms" not in {f.get("name") for f in llm.formats}                                  # 1 項目 1 事柄なので、LLM で分けない
    assert len(searches) == 14 and verification["new_sources"] == 0                                 # 追加の検索をしない


def test_an_item_that_disagrees_with_its_source_never_reaches_the_conclusion():
    """食い違うと判定した項目は、本文からも、結論を書くための一覧からも外し、外したことを結果の章に書く。"""
    llm = Llm(verdict=lambda text: "C" if word(3) in text else "N" if word(5) in text else "S")
    out, *_ = research(llm)
    body, _, result = out["report"].partition("## 検証の結果")
    for n in (3, 5):
        assert word(n) not in body and word(n) in result and word(n) not in llm.of("conclusion")[0] and word(n) not in llm.of("next")[0]
    assert "根拠と食い違う" in result and "根拠が見当たらない" in result and word(4) in body


def test_conclusions_are_checked_first_when_time_is_short():
    seen = []

    async def slow(messages, *, max_tokens, response_format=None):
        seen.append(messages[-1]["content"])
        await asyncio.sleep(0.3)
        return json.dumps({"results": [{"id": 1, "verdict": "not_found", "quote": "", "reason": "無い"}]})

    report = "## 結論\n\n- 寒冷地では霜取りの運転が入るため、沸かす時間は長くなる。[3]\n\n## 観点ごとの一覧\n\n### 温度\n\n" + "\n".join(f"- 機種の沸き上げの温度は最高で {60 + i * 5}℃ と書かれている。[{1 + i % 2}]" for i in range(6))
    out = run(rv.verify_report(report, [{"url": f"https://{i}.test", "title": "x", "snippet": "温度の話。" * 20} for i in range(3)], complete=slow, time_budget_s=0.45, key_only=True))
    assert "沸かす時間は長くなる" in seen[0] and out["counts"]["not_checked"] == 6


def test_waiting_checks_are_dropped_at_the_limit_only_for_the_overview():
    async def judge(messages, *, max_tokens, response_format=None):
        await asyncio.sleep(1.0)
        return "{}"

    atoms = [{"id": "c1", "sid": "s", "at": 0, "text": "沸き上げの温度は最高で 90℃ である。", "cited": [1]}]
    sources = [{"url": "https://a.test", "title": "a", "snippet": "沸き上げの温度は最高で 90℃ と書かれている機種と、そうでない機種がある。" * 12}]
    for hard in (True, False):      # ほかの調べ方は、始めた照合の返事を待つ
        began = time.monotonic()
        got = run(rv.judge_all([dict(a) for a in atoms], sources, judge, asyncio.Semaphore(2), time_budget_s=0.3, hard_stop=hard))[0]
        assert (time.monotonic() - began < 0.9) is hard and (got["verdict"] == "not_checked") is hard


def test_slow_split_and_judge_stay_inside_the_time_and_say_what_was_not_checked():
    async def slow(messages, *, max_tokens, response_format=None):
        await asyncio.sleep(30)
        return "{}"

    began = time.monotonic()
    out = run(rv.verify_report(REPORT, [{"url": "https://a.test", "title": "a", "snippet": "本文"}, {"url": "https://b.test", "title": "b", "snippet": "温度の話"}],
                               complete=slow, time_budget_s=1.5, key_only=True))
    assert time.monotonic() - began < 6
    assert "全 4 文のうち、照合できたのは" in out["report"] and "90℃" in out["report"]                       # 時間切れの数値は消さない


def test_the_report_says_how_many_sentences_were_checked_in_one_line():
    async def judge(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        return json.dumps({"results": [{"id": 1, "verdict": "supported", "quote": "機種の沸き上げの温度は最高で 60℃ と書かれている。", "missing_conditions": [], "reason": ""}]}) if "60℃" in user else await asyncio.sleep(30)

    report = ("## 結論\n\n- 機種の沸き上げの温度は最高で 60℃ と書かれている。[1]\n\n## 観点ごとの一覧\n\n### 温度\n\n- 別の機種の沸き上げの温度は最高で 90℃ と書かれている。[2]\n"
              "- 大気の熱をくみ上げて湯を沸かす仕組みの機種である。[2]")
    sources = [{"url": "https://1.test", "title": "x", "snippet": "機種の沸き上げの温度は最高で 60℃ と書かれている。" * 10}, {"url": "https://2.test", "title": "y", "snippet": "別の話が続くだけの文である。" * 20}]
    out = run(rv.verify_report(report, sources, complete=judge, time_budget_s=0.6, key_only=True))
    lines = [line for line in out["report"].splitlines() if "未照合" in line]
    assert lines == ["全 3 文のうち、照合できたのは 1 文です。残り 2 文は未照合です（照合の対象にしない文 1・時間内に確かめられなかった文など 1。対象は数値・比較・結論の文だけ）。"]


# ---- 3b. 検索の失敗・壊れた返事 ----

def test_refused_searches_are_said_at_the_top_and_their_aspects_do_not_claim_there_is_nothing():
    out, *_ = research(Llm(next_queries=()), refused=("費用", "補助の制度"))
    top = out["report"].split("## 結論")[0]
    failed, total = map(int, re.search(r"Web 検索 (\d+) 本中 (\d+) 本が断られた・失敗したため、資料が少ない可能性があります", top).groups()[::-1])
    assert failed >= 2 and total > failed and out["research"]["searches"]["web"] == {"total": total, "failed": failed}
    assert "見つかりませんでした" not in out["report"]                                                  # 問い全体の検索で見つけた資料が、その観点へ回る

    from app.workflows import research_broad as rb
    source = {"title": "資料", "url": "https://a.test", "snippet": "本文。" * 400, "query": "給湯機 全体像"}
    report = run(rb.write("問い", dr.DeepPlan.model_validate(PLAN), [source], dr.DeepAssessment(), [], Llm(), clock=rb.Clock(0, 0), full_chars=900, max_context_chars=9000,
                          failed_queries=["給湯機 費用", "給湯機 補助の制度"]))[0]
    for aspect in ("費用", "補助の制度"):      # 1 件も回らなかったとき。同じ文が 2 つの観点に続いても消えない
        part = report.split(f"### {aspect}\n\n")[1].split("\n\n###")[0]
        assert part.startswith("> 検索が失敗したため、この観点の資料を集められませんでした") and "見つかりませんでした" not in part


def test_no_refusal_no_notice_and_an_empty_aspect_still_says_not_found():
    out, *_ = research(Llm())
    assert "断られた" not in out["report"]

    from app.workflows import research_broad as rb
    plan = dr.DeepPlan.model_validate(PLAN)
    source = {"title": "資料", "url": "https://a.test", "snippet": "本文。" * 400, "query": "給湯機 全体像"}
    write = lambda failed: run(rb.write("問い", plan, [source], dr.DeepAssessment(), [], Llm(), clock=rb.Clock(0, 0), full_chars=1500, max_context_chars=9000, failed_queries=failed))[0]      # noqa: E731
    assert "この観点の資料は見つかりませんでした。" in write([]).split("### 費用")[1][:60]
    other = write(["給湯機 寿命の長さ"]).split("### 費用")[1].split("###")[0]
    assert "失敗した検索があるため" in other and "無いとは限りません" in other                              # どの観点の検索か分からない失敗


def test_failed_searches_are_said_by_rule_and_not_handed_to_the_model():
    """失敗した検索元は、決まりの 1 文で必ず出す。内部の失敗の文は LLM に渡さない（2026-12-25 の基準の報告に「DBLP でロボット確認の応答」が事実の項目として並んでいた）。"""
    from app.workflows import research_broad as rb

    plan = dr.DeepPlan.model_validate(PLAN)
    source = {"title": "資料", "url": "https://a.test", "snippet": "本文。" * 400, "query": "給湯機 全体像"}
    limits = ["学術の検索元 dblp: DBLP はロボット確認の応答（回避しない）（3 回）", "Web検索「給湯機 寿命」: TimeoutError", "新しい資料が増えなくなったため探索を終了（ラウンド 2。8 件中 新しいもの 0 件）"]
    for llm in (Llm(), Broken("next", "")):      # 章が書けなかったときも言う
        report = run(rb.write("問い", plan, [source], dr.DeepAssessment(), limits, llm, clock=rb.Clock(0, 0), full_chars=900, max_context_chars=9000))[0]
        assert "失敗した検索や取得があります（dblp・Web）" in report and "無いと確かめたことではありません" in report and "ロボット" not in report
        assert not any("ロボット確認" in text or "dblp" in text for _, text in llm.calls)
    quiet = run(rb.write("問い", plan, [source], dr.DeepAssessment(), limits[2:], Llm(), clock=rb.Clock(0, 0), full_chars=900, max_context_chars=9000))[0]
    assert "失敗した検索や取得" not in quiet


def test_all_refused_or_no_answer_in_time_says_why(monkeypatch):
    with pytest.raises(RuntimeError, match=r"根拠を取得できませんでした（Web 検索 \d+ 本が全部断られた・失敗しました）"):
        research(Llm(), refused="all")
    with pytest.raises(RuntimeError, match=r"根拠を取得できませんでした（Web 検索 \d+ 本が全部断られた・失敗しました）"):
        research(Llm(), local=True, refused="all")
    with pytest.raises(RuntimeError, match="根拠を取得できませんでした（Web 検索 "):      # 学術の検索は 0 件で返った
        research(Llm(), refused="all", requested_source_types=["web", "academic"], preserve_academic_only=False)
    limited(monkeypatch, limit_s=2.0)
    with pytest.raises(RuntimeError, match="根拠を取得できませんでした（時間の上限までに、Web 検索が 1 本も返りませんでした）"):
        research(Llm(), web_wait=20)


def test_unknown_chapter_says_it_only_saw_the_list():
    llm = Llm()
    out, *_ = research(llm)
    part = out["report"].split("### 分からない事")[1].split("### 次に掘る所")[0]
    assert part.strip().startswith("> この一覧から見た不足です。資料の全文は確かめていません。")
    assert "「資料に無い」と書かず" in llm.of("next")[0]


JSON_REPLY = '{"text": "給湯機は大気の熱を使う", "cited": [1]}'
BROKEN = ["申し訳ありませんが、その質問にはお答えできません。", '{"items": [{"text": "給湯機は大気の熱を使う', "- 出典の無い項目だけが並んでいる。\n- 二つ目の項目にも番号が無い。"]


class Broken(Llm):
    def __init__(self, kind, reply, times=99, aspect="費用"):
        super().__init__()
        self.kind, self.reply, self.times, self.aspect = kind, reply, times, aspect

    async def __call__(self, messages, *, max_tokens, response_format=None):
        text = await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
        if self.kind_of(messages, response_format) == self.kind and self.times and (self.kind != "list" or f"\n観点: {self.aspect}\n" in messages[-1]["content"]):
            self.times -= 1
            return self.reply
        return text


@pytest.mark.parametrize("reply", [*BROKEN, JSON_REPLY])
def test_a_broken_list_is_not_put_in_the_report(reply):
    out, *_ = research(Broken("list", reply))
    assert reply not in out["report"] and out["research"]["verification"]["status"] != "passed"
    assert {"title": "費用", "reason": "出典の付いた項目がありませんでした"} in out["research"]["citation_metrics"]["missing_sections"]
    assert "給湯機 費用 の資料" in out["report"]


@pytest.mark.parametrize("reply", [*BROKEN, JSON_REPLY, "- 実在しない番号だけの結論をここに書いてしまった。[777]"])
def test_a_broken_conclusion_is_a_missing_chapter(reply):
    out, *_ = research(Broken("conclusion", reply))
    assert reply not in out["report"] and "[777]" not in out["report"] and out["research"]["verification"]["status"] != "passed"
    assert "書けなかった章: 結論" in out["report"][:400]


@pytest.mark.parametrize("form", [
    lambda t: re.sub(r"\[(\d+)\]", r"[R\1]", t), lambda t: re.sub(r"\[(\d+)\]", r"[\1, \1]", t), lambda t: re.sub(r"\[(\d+)\]", r"［\1］", t),
    lambda t: re.sub(r"\[(\d+)\]", r"【\1】", t), lambda t: re.sub(r"(?m)^- (.*?)(\[\d+\])$", r"\2 \1", t),
    lambda t: re.sub(r"(?m)^(- .*?)(\[\d+\])$", r"\1\n\2", t),
], ids=["R", "comma", "fullwidth", "lenticular", "leading", "next-line"])
def test_other_ways_of_writing_the_numbers_are_read_as_citations(form):
    class Other(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            text = await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
            return form(text) if self.kind_of(messages, response_format) in ("list", "conclusion") else text

    out, *_ = research(Other())
    metrics = out["research"]["citation_metrics"]
    body = out["report"].split("## 分からない事")[0]
    assert metrics["missing_sections"] == [] and metrics["cited_sources"] == SOURCES and "999" not in body
    assert not re.search(r"\[R|［|【|\[\d+,", body) and all(line.startswith(("- ", "#")) for line in body.splitlines() if line.strip())


def test_json_pieces_are_still_not_citations():
    from app.workflows import research_rows as rr

    for piece in ('"cited": [1, 2]', '[1, 2]', '[1, {"text": "x"}]', '{"refs": [1]}', '[1], [2]'):
        assert not rr.cited(rr.marks(piece)), piece
    assert rr.marks("- 一つ目の文。\n  [1]\n\n- 二つ目の文。\n［2］【3】\n") == "- 一つ目の文。[1]\n\n- 二つ目の文。[2][3]"
    for left in ("## 見出し\n[1]", '"cited":\n[1, 2]', '"items": [\n[1]', "[1]"):      # 見出し・JSON の途中・つなぐ文が無いとき
        assert not rr.cited(rr.marks(left)), left
    assert rr.marks("2024 年の値［１２］と [2024] と [R3、4]") == "2024 年の値[12]と [2024] と [3][4]"


def test_answers_that_fell_back_to_word_matching_are_not_counted_as_checked():
    async def broken(messages, *, max_tokens, response_format=None):
        raise RuntimeError("down")

    report = "## 結論\n\n- 機種の沸き上げの温度は最高で 60℃ と書かれている。[1]\n- 別の機種の沸き上げの温度は最高で 90℃ と書かれている。[1]"
    out = run(rv.verify_report(report, [{"url": "https://1.test", "title": "x", "snippet": "機種の沸き上げの温度は最高で 60℃ と書かれている。" * 10}], complete=broken, time_budget_s=5, key_only=True))
    assert {c["by"] for c in out["claims"]} == {"fallback"} and "全 2 文のうち、照合できたのは 0 文です。残り 2 文は未照合です" in out["report"]


def test_a_broken_reply_is_asked_once_more_and_unknown_numbers_are_removed():
    out, *_ = research(Broken("conclusion", BROKEN[0], times=1))
    assert "- 給湯機は大気の熱を使うため" in out["report"] and out["research"]["citation_metrics"]["missing_sections"] == []
    out, *_ = research(Broken("conclusion", "- 給湯機は大気の熱を使うため、電気だけで沸かす方式より消費が少ない。[1][777]"))
    assert "消費が少ない。[1]" in out["report"] and "[777]" not in out["report"]


@pytest.mark.parametrize("reply", BROKEN[:2])
def test_a_broken_unknown_chapter_is_missing(reply):
    out, *_ = research(Broken("next", reply))
    assert reply not in out["report"] and "書けなかった章: 分からない事と次に掘る所" in out["report"][:400]


# ---- 4. 時間 ----

def test_time_limit_writes_the_report_from_what_was_gathered(monkeypatch):
    from app.workflows import research_broad as rb

    limited(monkeypatch, limit_s=4.0)
    monkeypatch.setattr(rb, "MIN_CONCLUDE_S", 0.5)
    monkeypatch.setattr(rb, "MIN_VERIFY_S", 0.5)
    llm = Llm(slow={"assess": 30, "list": 0.45})             # 8 観点を 2 本ずつ。上限までに全部は書けない
    began = time.monotonic()
    out, *_ = research(llm)
    assert time.monotonic() - began < 8
    # 工程ごとの割り当てで切るので、全体が上限に達したとは書かない
    assert re.search(r"> 時間の上限（[\d.]+ 分）に収めるため、途中でやめた所があります", out["report"][:600]) and "達した" not in out["report"][:600]
    assert out["research"]["stop"]["reason"] == "time_limit"
    # 書けた観点は載る（どの資料がどの観点へ回るかは、同時に走る検索の返る順で変わるので、番号は決めない）
    assert "## 結論\n\n- 給湯機は" in out["report"] and re.search(r"貯湯タンクの湯を沸かす方式を採る。\[\d+\]", out["report"])
    late = [m["title"] for m in out["research"]["citation_metrics"]["missing_sections"]]
    assert late and all(m["reason"] == "時間の上限" for m in out["research"]["citation_metrics"]["missing_sections"])
    assert f"給湯機 {late[0]} の資料" in out["report"]                                                # 書けなかった観点も、見つけた資料は並べる


def test_slow_checking_also_stays_inside_the_whole_limit(monkeypatch):
    from app.workflows import research_broad as rb

    limited(monkeypatch, limit_s=3.0)
    monkeypatch.setattr(rb, "MIN_VERIFY_S", 0.5)
    began = time.monotonic()
    out, *_ = research(Llm(slow={"verify": 30}))
    assert time.monotonic() - began < 8 and "時間の上限（" in out["report"][:600] and out["research"]["verification"]["counts"]["not_checked"] == SOURCES + 2      # 全部を照合の対象にしたので、時間切れも全部の数


def test_finishing_in_time_does_not_mention_the_limit():
    out, *_ = research(Llm())
    assert "時間の上限" not in out["report"]


def test_a_timeout_of_the_model_itself_is_not_our_limit():
    from app.workflows import research_broad as rb

    async def own_timeout(*_a, **_k):
        raise asyncio.TimeoutError

    clock = rb.Clock(time.monotonic(), 60)
    with pytest.raises(asyncio.TimeoutError):
        run(clock.wrap(own_timeout, 0.5)([]))
    assert clock.hit is False
    assert rb.Clock(time.monotonic(), 0).wrap(own_timeout, 0.5) is own_timeout and rb.Clock(time.monotonic() - 99, 0).over(0.1) is False


# ---- 5. 手元だけの調べは変わらない ----

def test_material_kept_at_home_is_written_the_same_way():
    """手元の資料だけの調べも、観点ごとの一覧で書き、書けた主張を全部照合する（2026-12-25 に 6 章の書き方をやめた）。外へは探しに行かない。"""
    llm = Llm()

    async def own(_name, _query, _limit):
        return [{"title": f"手元の資料 {i}", "url": f"local://{i}", "snippet": f"{word(i)}の機種は貯湯タンクの湯を沸かす方式を採る。大気の熱をくみ上げる仕組みである。"} for i in range(6)]

    out, searches, fetches, _ = research(llm, local=True, compare_allowed=False, requested_source_types=["local_code"], specialized_search=own)
    assert llm.of("list") and not llm.of("chapter") and not searches and not fetches
    claims = out["research"]["verification"]["claims"]
    assert claims and all(c["verdict"] != "not_checked" for c in claims)


def test_a_shorter_verify_setting_wins(monkeypatch):
    """照合の時間は、深さの表と設定 verify_minutes の短い方。手元だけの調べは設定だけで決まる。"""
    from app.workflows import research_check, research_keys

    seen = []
    actual, begin = rv.verify_report, research_check.Checker.__init__

    async def spy(*args, **kw):
        seen.append(kw["time_budget_s"])
        return await actual(*args, **kw)

    def started(self, *args, **kw):
        seen.append(kw["budget_s"])
        begin(self, *args, **kw)

    monkeypatch.setattr(rv, "verify_report", spy)
    monkeypatch.setattr(research_check.Checker, "__init__", started)
    for local, minutes in ((False, 20), (False, 1), (True, 20)):
        monkeypatch.setattr(research_keys, "limits", lambda m=minutes: {"verify_minutes": m})
        research(Llm(), local=local, verify_time_budget_s=60 * minutes)
    assert seen == [90, 60, 1200]


# ---- 6. 画面へ渡すもの ----

def test_next_questions_are_given_to_the_view_only_for_the_overview():
    from app.workflows import research_view

    out, *_ = research(Llm())
    shape = research_view.build("q", out, out["sources"])
    assert (shape["level"], shape["shape"], shape["label"]) == ("standard", "auto", "しっかり") and shape["next"] == ["ヒートポンプ給湯機の除霜の仕組みと効率への影響", "CO2 冷媒とプロパン冷媒の違い"]
    chapters = {**out, "report": "## 概要\n\n- 除霜の仕組みと効率への影響を調べる。[1]\n\n## 未解決点\n\n- 冷媒の違い。[2]"}      # 前の版の 6 章の報告（保存した会話に残っている）
    assert research_view.build("q", chapters, [])["next"] == []


def test_next_questions_read_the_forms_models_write():
    from app.workflows import research_next as rb

    text = rb.NEXT_HEAD + "\n- 問い：寒冷地の基準値はいくつか？\n- 問い1: 除霜の損失はどの程度か[3]——理由は差が大きいため\n- 短い\n\n## 検証の結果\n- これは問いではない文です"
    assert rb.next_questions(text) == ["寒冷地の基準値はいくつか？", "除霜の損失はどの程度か"] and rb.next_questions("") == []


def test_assessment_numbers_are_choices_not_free_integers():
    """番号を自由な整数にすると、手元のモデルが桁の終わらない番号を書き続けて評価が失敗した（2026-12-23 実測）。"""
    row = dr._assessment_schema(8, 21, False)["properties"]["answers"]["items"]["properties"]
    assert row["question"]["enum"] == list(range(1, 9)) and row["refs"]["items"]["enum"] == list(range(1, 22))
    assert "enum" not in dr.ASSESSMENT_SCHEMA["properties"]["answers"]["items"]["properties"]["question"]
