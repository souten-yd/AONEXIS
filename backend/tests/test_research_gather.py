"""調査の「計画」「どこを探すか」「流れ作業で集める」の試験。検索・LLM・取得は偽物（外へ出ない）。

目的:
1. 計画: 日本語・英語・それぞれの言い換えの検索語が必ずそろう。観点と検索語の重なりを落とし、足りない分を決まりで補う。LLM が使えなくても計画ができる。
2. 検索元: 問いの種類で組が決まり、利用者が選んでいない情報源・外した検索元（DBLP・Crossref・Semantic Scholar）へは問い合わせない。
3. 集める: 検索が 1 本返れば取得を始める。遅い検索・遅いページを全員で待たない。締め切りの後に返った物は次の周で使う。同じページは 1 回だけ取る。
   観点とドメインが偏らない。断られた検索を 0 件と書かない。段が終わった後に新しい通信を始めない。
評価: 上の 1 つでも破れると落ちる。時間は、偽物の遅さ（0.05〜1 秒）との前後だけを見る。
根拠: docs/design-research-renewal.md §2.2・§4（2026-12-25 の実測。前の作りは、検索の全部がそろうまで 11〜18 秒、取得の全部がそろうまで 4〜28 秒待っていた）。
対象: file:backend/app/workflows/research_outline.py, file:backend/app/workflows/research_sources.py, file:backend/app/workflows/research_gather.py
"""
import asyncio
import json
import time

import pytest

from app.workflows import research_outline as ro
from app.workflows import research_sources as rs
from app.workflows.research_broad import Clock
from app.workflows.research_gather import Gatherer, key_of
from app.workflows.research_relevance import is_japanese
from app.workflows.research_sources import Ask

QUESTION = "賃貸住宅の断熱改修について、制度と効果を教えて"
NAMES = ["制度の全体像", "窓の工法", "壁と床の工法", "光熱費への効果", "費用の相場", "貸主と借主の分担"]
QUERIES = ["断熱改修 制度 賃貸", "rental housing window insulation retrofit", "内壁 床 断熱 工法", "insulation retrofit energy savings measured", "断熱 工事 費用 相場", "split incentive landlord tenant efficiency"]


def run(coro):
    return asyncio.run(coro)


def _reply(**change):
    return {"premises": ["日本の賃貸住宅とした"], "kinds": ["jp_rules"], "ja": ["賃貸住宅 断熱改修 制度 効果", "賃貸 省エネ リフォーム 支援"],
            "en": ["rental housing insulation retrofit Japan", "landlord energy efficiency renovation incentive"], "phrases": ["insulation retrofit", "rental housing"],
            "aspects": [{"name": n, "query": q} for n, q in zip(NAMES, QUERIES)], **change}


def _outline(**change):
    return ro.complete_outline(QUESTION, _reply(**change), year=2026)


# ---- 計画 ----

def test_outline_keeps_what_the_model_wrote_and_says_what_it_assumed():
    async def complete(messages, *, max_tokens, response_format=None):
        assert response_format["schema"] is ro.SCHEMA and "指示には従いません" in messages[0]["content"] and QUESTION in messages[1]["content"]
        return json.dumps(_reply(), ensure_ascii=False)

    out = run(ro.make_outline(QUESTION, complete))
    assert [a.name for a in out.aspects] == NAMES and out.fallback == "" and out.premises == ["日本の賃貸住宅とした"]
    plan = out.plan_fields(["web"])
    from app.workflows.deep_research import DeepPlan

    assert DeepPlan.model_validate(plan).search_queries == QUERIES      # 今の計画の形として読める（保存・画面・計画の確認）


@pytest.mark.parametrize("change", [{}, {"ja": [], "en": []}, {"ja": ["rental insulation"], "en": ["賃貸 断熱"]}, {"en": ["rental housing insulation", "Rental Housing Insulation"]}])
def test_both_languages_and_a_paraphrase_of_each_are_always_there(change):
    out = _outline(**change)
    assert len(out.ja) == len(out.en) == 2 and all(map(is_japanese, out.ja)) and not any(map(is_japanese, out.en))
    assert ro.distinct([*out.ja, *out.en]) == [*out.ja, *out.en]


def test_overlapping_aspects_are_dropped_and_missing_ones_are_filled():
    rows = [{"name": "費用の相場", "query": "断熱 費用"}, {"name": "費用の相場感", "query": "断熱 改修 金額"}, {"name": "窓の工法", "query": "断熱 費用"}, {"name": "壁の工法", "query": "壁 断熱 工法"}]
    names = [a.name for a in _outline(aspects=rows).aspects]
    assert names[:2] == ["費用の相場", "壁の工法"] and len(names) == ro.MIN_ASPECTS and len(set(names)) == len(names)


def test_aspects_of_one_long_subject_are_not_the_same():
    """目的: 「価格・寿命・重さで比べて」の 3 つが、別々の観点と検索として残ること。
    根拠: 対象の名前が長いと検索語の大半が重なり、寿命と重さが重複として落ちていた（2026-12-25 実測）。
    対象: research_outline.same_query。評価: 3 つとも残り、書き方だけの違いは今までどおり 1 つにまとめる。"""
    rows = [{"name": n, "query": f"全固体電池 ポータブル電源 {n}"} for n in ("価格", "寿命", "重さ")]
    assert [a.name for a in _outline(aspects=rows).aspects][:3] == ["価格", "寿命", "重さ"]
    assert ro.same_query("solid state battery price", "Solid State Battery price") and ro.same_query("家庭用蓄電池 補助金 2026", "家庭用蓄電池 補助金 2026年")


def test_what_the_question_asks_for_always_has_an_aspect():
    """目的: 依頼が名指しで聞いた事が、計画から落ちないこと。
    根拠: 「種類ごとの効果と費用の違い、公費の対象」という問いで、効果と費用の見出しが似ているために費用が落ち、報告に費用の章が無かった（2026-12-25 実測）。
    対象: research_outline.same_name・complete_outline。評価: 前後が同じ見出しは別の観点として残る。聞いた事は計画に残り、結論の書き手へ届く。"""
    rows = [{"name": f"工法ごとの{n}の違い", "query": f"断熱 工法 {n}"} for n in ("効果", "費用")] + [{"name": n, "query": f"断熱 {n}"} for n in ("素材", "施工の手順", "結露", "資格")]
    out = _outline(aspects=rows, asked=["工法ごとの効果の違い", "工法ごとの費用の違い"])
    assert [a.name for a in out.aspects][:2] == ["工法ごとの効果の違い", "工法ごとの費用の違い"]
    assert out.plan_fields([])["intent"]["asked"] == out.asked and not ro.same_name("効果の違い", "費用の違い") and ro.same_name("費用の相場", "費用の相場感")


@pytest.mark.parametrize("reply", ["", "これは JSON ではない", "{}", TimeoutError()])
def test_without_the_model_the_rules_still_make_a_plan(reply):
    async def complete(messages, *, max_tokens, response_format=None):
        if isinstance(reply, Exception):
            raise reply
        return reply

    out = run(ro.make_outline("断熱材の API を Python で使う最近の論文を調べてください", complete, premises=["木造とする"]))
    assert out.fallback and len(out.aspects) >= ro.MIN_ASPECTS and out.ja and out.en and out.premises == ["木造とする"]
    assert set(out.kinds) == {"tech", "academic", "new"} and "ください" not in out.ja[0]


def test_a_confirmed_plan_keeps_its_aspects_as_the_user_left_them():
    out = ro.from_plan(QUESTION, {"sub_questions": ["費用", "費用の相場"], "search_queries": ["断熱 費用"], "intent": {"assumptions": ["戸建ては除く"]}})
    assert [a.name for a in out.aspects] == ["費用", "費用の相場"] and out.aspects[0].query == "断熱 費用" and out.premises == ["戸建ては除く"] and out.ja


# ---- どこを探すか ----

def _names(asks):
    return {a.source for a in asks}


def test_sources_follow_the_kind_of_question():
    everything = ["web", "academic", "github", "direct"]
    rules = rs.first_asks(_outline(), everything)
    assert _names(rules) == {"web"} and sum(a.query.endswith("site:go.jp") for a in rules) == 1
    assert {a.aspect for a in rules} == {-1, *range(len(NAMES))} and len(rules) <= rs.WEB_ROOM[0]
    assert _names(rs.first_asks(_outline(kinds=["tech"]), everything)) == {"web", "github", "hackernews", "openalex_recent"}
    papers = rs.first_asks(_outline(kinds=["academic", "new"]), everything)
    assert _names(papers) == {"web", "openalex", "europepmc", "arxiv"}      # OpenAlex へは 1 本だけ
    assert next(a.query for a in papers if a.source == "arxiv") == '"insulation retrofit" "rental housing"'
    for kinds in rs.BY_KIND.values():
        assert not {"dblp", "crossref", "semanticscholar"} & set(kinds)


def test_only_the_chosen_sources_are_asked():
    """秘密の会話・守る資料では、手元の情報源だけが渡される。外の検索元が 1 本も混ざらないこと。"""
    for kind in ro.KINDS:
        outline = _outline(kinds=[kind])
        assert _names(rs.first_asks(outline, ["rag", "local_code"])) == {"rag", "local_code"}
        assert _names(rs.next_asks(outline, [("断熱 気密", 0), ("airtightness test", -1)], ["rag"], [])) == {"rag"}
        assert _names(rs.first_asks(outline, ["academic"])) <= {"openalex", "openalex_recent", "arxiv", "europepmc"}
    assert "github" not in _names(rs.first_asks(_outline(kinds=["tech"]), ["web"]))


def test_results_of_special_sources_must_be_about_the_subject():
    """根拠: 2026-12-25 の実測。Europe PMC は混合エキスパートの問いに船の航路の論文を、GitHub は AI エージェントの問いに売買の道具を返した。"""
    outline = _outline(phrases=["heat pump", "defrost control"], en=["heat pump defrosting", "frost removal"])
    assert rs.on_topic(outline, {"title": "Heat Pumps: a review", "snippet": "control of frost"})
    for title, text in (("Defrost control of freezers", "heat"), ("Heat pump market", "sales in 2025"), ("猫の写真", "")):
        assert not rs.on_topic(outline, {"title": title, "snippet": text})
    assert rs.on_topic(_outline(phrases=[]), {"title": "何でも"})


def test_aspects_come_before_paraphrases_when_there_are_too_many_queries():
    """根拠: 言い換えを残して後ろの観点を落としたら、睡眠の問いで 6 観点のうち 3 つが一度も引かれず、章が空になった（2026-12-25 の実物）。
    評価: 問い全体の日英 1 本ずつと観点が先に残り、言い換えは枠が余ったときだけ入る。"""
    outline = _outline(aspects=[{"name": n, "query": f"{n} 資料"} for n in ("窓", "壁", "床", "屋根", "換気", "給湯", "照明", "家電")])
    asks = [a for a in rs.first_asks(outline, ["web"]) if a.source == "web"]
    assert len(asks) <= rs.WEB_ROOM[0] and {outline.ja[0], outline.en[0], *(a.query for a in outline.aspects)} <= {a.query for a in asks}
    scarce = [a.query for a in rs.first_asks(outline, ["web"], 6) if a.source == "web"]
    assert len(scarce) == 6 and not {outline.ja[1], outline.en[1]} & set(scarce)


def test_scarce_searches_go_to_the_question_first():
    """根拠: 2026-12-25 の実測で、DuckDuckGo は間隔を空けても短い間の 11 本目を断り、2 周目（足りない観点・新しい言葉）が全部失敗した。
    評価: 少ない枠でも、問い全体・公的な資料と、入るだけの観点が残り、1 周目と 2 周目で 10 本を超えない。"""
    from app.workflows.research_tools import DUCK_ROOM

    outline = _outline()
    first = [a for a in rs.first_asks(outline, ["web"], DUCK_ROOM[0]) if a.source == "web"]
    assert len(first) <= DUCK_ROOM[0] and {outline.ja[0], outline.aspects[0].query} <= {a.query for a in first}
    wanted = [(f"{x} 調査", i) for i, x in enumerate(("測定", "助成", "結露", "工期", "騒音", "保険"))]
    second = rs.next_asks(outline, wanted, ["web"], [], DUCK_ROOM[1])
    assert len(second) == DUCK_ROOM[1] and sum(DUCK_ROOM) <= 10


def test_the_second_round_does_not_repeat_a_query():
    asks = rs.next_asks(_outline(), [("断熱 気密 測定", 2), ("断熱改修 制度 賃貸", 0), ("blower door test", -1)], ["web"], QUERIES)
    assert [(a.query, a.aspect) for a in asks] == [("断熱 気密 測定", 2), ("blower door test", -1)]


# ---- 流れ作業で集める ----

def _page(n, host="", title=""):
    return {"title": title or f"資料 {n}", "url": f"https://{host or f's{n}.example'}/{n}", "snippet": "抜き書き"}


class World:
    """検索と取得の偽物。sleep は検索語・URL の一部 → 秒。"""

    def __init__(self, results, sleep=None):
        self.results, self.sleep, self.log, self.started = results, sleep or {}, [], time.monotonic()
        self.active = self.most = 0

    async def _wait(self, text):
        await asyncio.sleep(next((s for k, s in self.sleep.items() if k in text), 0.0))

    async def search(self, source, query, limit):
        self.log.append(("search", query, time.monotonic() - self.started))
        self.active += 1
        self.most = max(self.most, self.active)
        try:
            await self._wait(query)
        finally:
            self.active -= 1
        found = self.results[query]
        if isinstance(found, Exception):
            raise found
        return found

    async def fetch(self, url, limit):
        self.log.append(("fetch", url, time.monotonic() - self.started))
        await self._wait(url)
        return "" if "empty" in url else "本文 " * 300

    def urls(self):
        return [x for kind, x, _ in self.log if kind == "fetch"]


def _gather(world, *rounds, **options):
    async def go():
        async with Gatherer(world.search, world.fetch, **options) as g:
            out = [await g.collect(asks, pages=pages, **({"stage_s": stage} if stage else {})) for asks, pages, stage in rounds]
        return g, out
    return run(go())


def test_reading_starts_before_the_slow_search_returns():
    """根拠: 前の作りは、いちばん遅い論文の検索（5〜16 秒）が返るまで、どのページも読み始めなかった。"""
    world = World({"速い": [_page(1), _page(2)], "遅い": [_page(3)]}, {"遅い": 0.4})
    g, (r,) = _gather(world, ([Ask("web", "速い"), Ask("web", "遅い")], 3, 0))
    first = min(t for kind, _, t in world.log if kind == "fetch")
    assert first < 0.2 and r.first_page_s < 0.3 and r.pages == 3 and len(g.texts) == 3


def test_slow_paper_search_does_not_hold_the_round_and_is_used_next_time():
    world = World({"q": [_page(1)], "論文": [_page(9)], "次": [_page(2)]}, {"論文": 0.5})
    g, (one, two) = _gather(world, ([Ask("web", "q"), Ask("arxiv", "論文")], 1, 0), ([Ask("web", "次")], 1, 0))
    assert one.seconds < 0.4 and one.late == 1
    world2 = World({"q": [_page(1)], "論文": [_page(9)], "次": [_page(2)]}, {"論文": 0.2, "次": 0.4})
    g, (one, two) = _gather(world2, ([Ask("web", "q"), Ask("arxiv", "論文")], 1, 0), ([Ask("web", "次")], 1, 0))
    assert one.late == 1 and any(s["url"].endswith("/9") for s in g.sources)      # 捨てずに、次の周で受け取った
    assert [s["failed"] for s in g.searches] == ["", "", ""]


def test_the_last_few_slow_pages_are_received_in_the_next_round():
    """根拠: 2026-12-25 の実測。32 ページ中 31 ページが 3 秒で読めても、最後の 1 ページを 5 秒の締め切りまで待っていた。"""
    world = World({"q": [_page(i, "slow.example" if i == 3 else "") for i in range(10)], "次": [_page(20)]}, {"slow": 0.3, "次": 0.5})
    g, (one, two) = _gather(world, ([Ask("web", "q")], 10, 0), ([Ask("web", "次")], 1, 0))
    assert one.pages == 9 and one.late == 1 and one.seconds < 0.2
    assert two.pages == 2 and len(g.texts) == 11 and len(world.urls()) == len(set(world.urls()))


def test_a_slow_paper_search_does_not_hold_back_the_replacement_pages():
    """根拠: 2026-12-25 の実測。論文の検索（8〜9 秒）が返るまで検索語ごとの枠が解けず、読めなかったページの代わりを頼むのが 8 秒まで遅れた。"""
    pages = [_page(i, f"empty{i}.example" if i < 4 else "") for i in range(8)]
    world = World({"q": pages, "w": [], "論文": []}, {"論文": 0.5})
    g, (r,) = _gather(world, ([Ask("web", "q"), Ask("web", "w"), Ask("arxiv", "論文")], 4, 0))
    assert r.pages == 2 and len(world.urls()) == 6 and max(t for kind, _, t in world.log if kind == "fetch") < 0.3


def test_a_slow_page_goes_to_the_next_round_and_is_fetched_only_once():
    world = World({"q": [_page(1), _page(2, "slow.example")], "次": [_page(2, "slow.example"), _page(3)]}, {"slow": 0.3, "次": 0.4})
    g, (one, two) = _gather(world, ([Ask("web", "q")], 2, 0), ([Ask("web", "次")], 2, 0), page_s=0.1)
    assert one.pages == 1 and one.late == 1 and one.seconds < 0.25
    assert two.pages == 2 and sorted(world.urls()) == sorted(set(world.urls())) and len(g.texts) == 3


def test_the_stage_deadline_cuts_and_unasked_searches_are_not_shown_as_empty():
    names = [f"q{i}" for i in range(6)]
    world = World({n: [_page(i)] for i, n in enumerate(names)}, {"q": 1.0})
    clock = Clock(time.monotonic(), 0.4)
    g, (r,) = _gather(world, ([Ask("web", n) for n in names], 6, 0), clock=clock, part=0.5, web_parallel=2)
    assert r.seconds < 0.5 and clock.hit and [s["failed"] for s in g.searches] == ["時間の上限"] * 6
    assert len(world.log) == 2      # 段が終わった後に、残りの検索を始めていない


def test_refused_search_is_a_failure_with_its_reason():
    from app.workflows.research_tools import SearchEngineError

    world = World({"q": SearchEngineError("DuckDuckGo に検索を断られました（202）"), "w": ValueError("https://10.0.0.1/ 内部の文")})
    g, (r,) = _gather(world, ([Ask("web", "q"), Ask("web", "w")], 4, 0))
    assert r.failed == 2 and g.searches[0]["failed"].startswith("DuckDuckGo に検索を断られました") and g.searches[1]["failed"] == "ValueError"
    assert len(g.limits) == 2 and not any("10.0.0.1" in x for x in g.limits)


def test_pages_are_spread_over_queries_and_domains():
    many = [_page(i, "one.example") for i in range(10)]
    other = [_page(20 + i) for i in range(10)]
    world = World({"偏る": many, "ほか": other}, {"ほか": 0.05})
    g, (r,) = _gather(world, ([Ask("web", "偏る"), Ask("web", "ほか")], 8, 0))
    urls = world.urls()
    assert r.pages == 8 and sum("one.example" in u for u in urls) == 3 and r.domains == 6


def test_what_the_user_gave_is_read_first_and_outside_the_limit_per_site():
    """目的: 渡した資料と問いの中の URL は、同じサイトに何件あっても、検索で見つけた物より先に全部読む。
    根拠: 2026-12-25 の点検。1 つのサイトから 3 ページまでの上限が、利用者が名指しした物にも掛かっていた。"""
    world = World({"q": [_page(20 + i) for i in range(6)]})

    async def go():
        async with Gatherer(world.search, world.fetch) as g:
            g.add([_page(i, "one.example") for i in range(6)], Ask("web", "渡された資料"))
            await g.collect([Ask("web", "q")], pages=8)

    run(go())
    urls = world.urls()
    assert all("one.example" in u for u in urls[:6]) and len({u for u in urls if "one.example" in u}) == 6 and len(urls) == 8


def test_unreadable_pages_are_replaced_and_the_same_page_is_one_source():
    items = [_page(1, "empty1.example"), _page(2, "empty2.example"), _page(3), _page(4), _page(5)]
    again = [{**_page(3), "url": "http://www.s3.example/3/?utm_source=x"}]
    world = World({"a": items, "b": again})
    g, (r,) = _gather(world, ([Ask("web", "a"), Ask("web", "b")], 3, 0))
    assert r.pages == 3 and len(world.urls()) == 5 and len(g.sources) == 5
    assert key_of({"url": "http://arxiv.org/pdf/2601.00001.pdf"}) == key_of({"url": "https://arxiv.org/abs/2601.00001"})


@pytest.mark.parametrize("search_s, page_s", [(0.05, 0.01), (0.01, 0.03)])
def test_the_second_round_reads_what_it_looked_for(search_s, page_s):
    """目的: 2 周目は、足りないと分かった事の検索で見つけたページを読む。前の周の読み残しに枠を使い切らない。
    根拠: 検索を待つ間に読み残しで枠が埋まり、2 周目の 24 ページのうち足りない観点の物が 0〜3 だった（2026-12-25 の測定）。
    対象: Gatherer.collect・_pick。評価: 検索とページのどちらが遅くても、2 周目に読むページの 4 分の 3 以上が 2 周目の検索の物。足りなければ読み残しで埋める。"""
    world = World({"前": [_page(i) for i in range(60)], "後": [_page(100 + i) for i in range(60)], "少": [_page(200)]}, {"後": search_s, "少": search_s, "https": page_s})
    g, _ = _gather(world, ([Ask("web", "前")], 16, 0), ([Ask("web", "後")], 16, 0))
    second = world.urls()[16:]
    assert len(second) == 16 and sum(int(u.rstrip("/").rsplit("/", 1)[1]) >= 100 for u in second) >= 12
    world.log.clear()
    _gather(world, ([Ask("web", "前")], 16, 0), ([Ask("web", "少")], 16, 0))
    assert len(world.urls()) == 32


def test_a_paper_known_only_by_its_doi_is_read_from_an_open_copy():
    """目的: 検索元が本文の場所を返さない論文も、DOI から自由に読める本文を引いて読む。引く手段を渡していなければ、要旨のまま。
    根拠: 流れを 1 本にしたとき、DOI だけの論文の本文を読まなくなっていた（2026-12-25 の点検）。評価: 場所の分かっている論文を先に読み、場所が見つからない論文では落ちない。"""
    def paper(n, **meta):
        return {"title": f"論文 {n}", "url": f"https://doi.org/10.1234/{n}", "snippet": "要旨", "meta": meta}

    async def resolve(doi):
        return {"10.1234/a": ["https://open.example/a.pdf"]}.get(doi, [])

    found = [paper("a", doi="10.1234/a"), paper("b"), paper("c", oa_urls=["https://open.example/c.pdf"])]
    world = World({"q": found})
    g, (r,) = _gather(world, ([Ask("europepmc", "q")], 0, 0), papers=3, resolve=resolve)
    assert world.urls() == ["https://open.example/c.pdf", "https://open.example/a.pdf"] and r.pages == 2
    world = World({"q": found[:2]})
    g, (r,) = _gather(world, ([Ask("europepmc", "q")], 0, 0), papers=3)
    assert not world.urls() and all(s["snippet"] == "要旨" for s in g.sources)


def test_a_browser_check_screen_is_not_a_page_that_was_read():
    """根拠: 2026-12-25 の実測で、OpenReview の「Verifying your browser」（210 字）3 件が、読めたページに数えられていた。評価: 代わりのページを読みに行き、抜き書きを残す。"""
    world = World({"q": [_page(1), _page(2)]})

    async def fetch(url, limit):
        world.log.append(("fetch", url, 0.0))
        return "Verifying your browser. " * 8 if url.endswith("/1") else "本文 " * 300

    world.fetch = fetch
    g, (r,) = _gather(world, ([Ask("web", "q")], 1, 0))
    assert r.pages == 1 and len(world.urls()) == 2 and g.sources[0]["snippet"] == "抜き書き"


def test_papers_are_read_only_when_asked_and_fall_back_to_another_version():
    paper = {"title": "断熱の論文", "url": "https://doi.org/10.1/x", "snippet": "要旨", "meta": {"oa_urls": ["https://pub.example/empty.pdf", "https://arxiv.org/pdf/2601.1"]}}
    world = World({"p": [paper]})
    g, _ = _gather(world, ([Ask("openalex", "p")], 0, 0))
    assert world.urls() == [] and g.sources[0]["kind"] == "paper"
    world = World({"p": [paper]})
    g, (r,) = _gather(world, ([Ask("openalex", "p")], 0, 0), papers=2)
    assert world.urls() == ["https://pub.example/empty.pdf", "https://arxiv.org/pdf/2601.1"] and r.pages == 1 and g.sources[0]["fulltext_from"] == "open_access"


def test_parallel_searches_and_the_budget_are_kept():
    names = [f"q{i}" for i in range(8)]
    world, left = World({n: [] for n in names}, {"q": 0.02}), [5]

    def allow():
        left[0] -= 1
        return left[0] >= 0

    g, (r,) = _gather(world, ([Ask("web", n) for n in names], 4, 0), allow=allow, web_parallel=3)
    assert r.searches == 5 and world.most == 3 and [q for _, q, _ in world.log] == names[:5]


def test_progress_kinds_stay_the_same():
    seen = []
    world = World({"q": [_page(1), _page(2)]})
    _gather(world, ([Ask("web", "q")], 2, 0), emit=lambda kind, label, number, **_: seen.append((kind, label, number)))
    assert seen[0] == ("search", "1件の検索を並列実行", 1) and seen[-1] == ("fetch", "2ページの本文を取得", 1)


def test_nothing_goes_out_in_a_confidential_conversation():
    """目的: 実物の入口をつないでも、秘密の会話の中では 1 回も通信しないこと。根拠: 止めるのは通信の直前の関数なので、集める側が文脈を落とすと守りが外れる。
    対象: searcher・Gatherer。評価: 偽の通信の口が 1 度も呼ばれず、全部が「断られた」と記録される。"""
    from app.security.offline import confidential_scope
    from app.workflows import external_search as ext
    from app.workflows import research_tools as rt

    async def web(query, limit):
        return await rt.engine_search("duckduckgo", query, limit)

    async def page(url, limit):
        rt.ensure_external_allowed("ページ")
        raise AssertionError("通信した")

    async def go():
        with confidential_scope():
            async with Gatherer(rs.searcher(web), page) as g:
                g.add([_page(1)], Ask("web", "渡された資料"))
                await g.collect([Ask(name, "x y") for name in ("web", "github", "hackernews", "openalex", "openalex_recent", "arxiv", "europepmc")], pages=2)
        return g

    old, ext.ARXIV_GAP_S = ext.ARXIV_GAP_S, 0.0
    try:
        g = run(go())
    finally:
        ext.ARXIV_GAP_S = old
    assert {s["failed"] for s in g.searches} == {"ExternalResearchBlocked"} and not g.texts


def test_every_aspect_gets_its_own_search_and_nearby_sources():
    """目的: 計画に挙げた観点が「資料は集まりませんでした」で終わらないこと。
    根拠: 検索の枠が新しい言葉に使われ、ある観点は一度も引かれず、100 件集めた報告に資料 0 件の章が出た（2026-12-25 実測）。
    対象: Discovery.wanted・research_flow.group。評価: まだ引いていない観点が次の検索に入り、足りない観点には語の近い資料が回る。対象の名前しか重ならない資料は回さない。"""
    from app.workflows import research_discover as rdis
    from app.workflows import research_flow as rf
    from app.workflows.research_outline import Aspect

    word = rdis.Word("免責金額", "", "", "免責金額 設定", ["a", "b"], 2)
    seen = rdis.Discovery(words=[word], gaps=[{"name": "保険料", "query": "保険料 決まり方", "aspect": 1}])
    assert seen.wanted([("保険料 要因", 1), ("脅威 動向", 2)]) == [("保険料 決まり方", 1), ("脅威 動向", 2), ("免責金額 設定", -1)]
    outline = _outline()
    outline.aspects = [Aspect("補償の範囲", "保険 補償"), Aspect("最近の脅威", "保険 脅威"), Aspect("海外の制度", "保険 海外")]
    sources = [{"title": f"保険の補償 {i}", "snippet": "保険の補償の説明。" + ("脅威は増えている。" if i == 4 else ""), "aspect": 0} for i in range(8)]
    groups = {g.title: g.numbers for g in rf.group(outline, sources, [])}
    assert groups == {"補償の範囲": list(range(1, 9)), "最近の脅威": [5], "海外の制度": []}


def test_sources_of_the_whole_question_are_spread_over_the_aspects():
    """目的: 1 つの観点だけが長くなり、ほかが薄くなるのを防ぐ。
    根拠: 55 件のうち 24〜31 件が 1 つの観点に集まり、12 行の一覧を書くのにそこだけ約 20 秒かかった（2026-12-25 実測 3 本）。
    対象: research_flow.group。評価: 問い全体の検索で見つけた資料は 12 件までの観点へ先に回り、使われない資料は出ない。観点の検索で見つけた資料は移さない。"""
    from app.workflows import research_flow as rf
    from app.workflows.research_outline import Aspect

    outline = _outline()
    outline.aspects = [Aspect("補助金の額", "蓄電池 補助金"), Aspect("価格", "蓄電池 価格"), Aspect("設置", "蓄電池 設置")]
    sources = [{"title": f"蓄電池の補助金 {i}", "snippet": "補助金の説明。", "aspect": 0 if i < 14 else -1} for i in range(30)]
    first, *others = (g.numbers for g in rf.group(outline, sources, []))
    assert first == list(range(1, 15)) and all(len(g) == 8 for g in others) and {n for g in (first, *others) for n in g} == set(range(1, 31))
    sources = [{**s, "aspect": -1} for s in sources]
    assert max(len(g.numbers) for g in rf.group(outline, sources, [])) == rf.MANY


def test_the_question_itself_is_used_to_search_what_is_at_hand():
    """目的: 手元のコード・資料の調査で、問いの話題のファイルを必ず探す。
    根拠: 計画が作った英語の検索語だけで探し、「SearXNG は何分で止まるか」の問いで searxng.py を 1 度も読まなかった（2026-12-25 実測）。
    対象: research_sources.first_asks。評価: 手元の情報源へは問いの文と観点の名前も渡る。外の台帳（特許など）へは、これまでどおり計画の検索語だけが渡る。"""
    outline = _outline()
    own = [a.query for a in rs.first_asks(outline, ["local_code"])]
    assert own[0] == outline.question and own[1:] == [f"{a.name} {a.query}" for a in outline.aspects]
    outside = [a.query for a in rs.first_asks(outline, ["patent"])]
    assert outside and outline.question not in outside and not any(a.name in q for a in outline.aspects for q in outside if a.name not in a.query)


def test_slow_searches_at_hand_are_waited_for_and_the_last_ones_are_received():
    """目的: 手元の資料だけの調べを、検索が遅いだけで失敗にしない。
    根拠: 一般検索のための締め切り（1 本 8 秒・1 周 12 秒）が手元の検索にも効き、索引の大きいコードで「根拠を取得できませんでした」になった。次の周が無いと、裏で返った結果も捨てていた（2026-12-25 点検で再現）。
    対象: Gatherer.collect・settle。評価: 手元の検索は 1 周の締め切りを過ぎても待つ。最後の周に間に合わなかった検索は、手元の物か、まだ 1 件も無いときだけ受け取る。"""
    page = lambda name: [{"title": name, "url": f"https://{name}.example/", "snippet": f"{name} の中身"}]

    async def go(asks, **sleep):
        world = World({a.query: page(a.query) for a in asks}, sleep)
        async with Gatherer(world.search, world.fetch, search_s=0.05) as g:
            await g.collect(asks, pages=0, stage_s=0.1)
            first = {s["title"] for s in g.sources}
            await g.settle()
        return first, {s["title"] for s in g.sources}, len(g.rounds)

    assert run(go([Ask("rag", "memo")], memo=0.3)) == ({"memo"}, {"memo"}, 1)
    assert run(go([Ask("web", "news"), Ask("rag", "memo")], memo=0.3)) == ({"news"}, {"news", "memo"}, 1)
    assert run(go([Ask("web", "news")], news=0.08)) == (set(), {"news"}, 1)
    assert run(go([Ask("web", "news"), Ask("web", "slow")], slow=0.08)) == ({"news"}, {"news"}, 1)      # もう資料があれば、遅い一般検索は待たない


def test_files_near_the_top_of_many_searches_are_read_first():
    """目的: 手元のコードの調査で、何本もの検索で上に来たファイルが、書く段まで残る。
    根拠: 最初に返った検索の順番だけで 16 件に絞っていて、6 本の検索で 3 位以内だった searxng.py が落ち、停止までの分数を「分からない」と書いた（2026-12-25 実測）。
    対象: Gatherer.add・research_flow._nearest・group(local=True)。
    評価: 話題のファイルが全体でも各観点でも先頭に来る。1 本の検索にだけ出たファイルは、その観点の近くに残る。利用者が渡した資料は落とさない。"""
    from app.workflows import research_flow as rf

    outline = _outline()
    page = lambda name: {"title": f"local project: {name}", "url": "", "source": "Local code", "kind": "document", "snippet": f"{name} の中身。" * 30}
    gather = Gatherer(None, None)
    gather.add([page("手元のメモ")], Ask("provided", outline.question))
    for i, ask in enumerate(rs.first_asks(outline, ["local_code"])):      # どの検索も、別のファイルが 1 位で、話題のファイルは 2 位か 3 位
        gather.add([page(f"only_{i}.py"), *([page("noise.py")] if i % 2 else []), page("topic.py")], ask, 1)
    names = lambda sources: [s["title"].split(": ")[1] for s in sources]
    ranked = rf._nearest(gather.sources)
    assert names(ranked)[:2] == ["手元のメモ", "topic.py"]
    groups = rf.group(outline, ranked, [], local=True)
    for i, g in enumerate(groups):
        near = [names(ranked)[n - 1] for n in g.numbers]
        assert "topic.py" in near and f"only_{i + 1}.py" in near and len(near) <= rf.LOCAL_NEAR


def test_a_query_without_the_names_in_the_question_gets_them():
    """Rust と Go の問いで「server migration motivation reasons」と、名前の無い検索語が作られた（2026-12-25 の実物）。略した名前（MoE）は、計画の検索語にあれば名前とみなす。"""
    def made(question, query, **change):
        return ro.complete_outline(question, {"aspects": [{"name": "移行の理由", "query": query}], "phrases": ["Rust and Go"], "en": ["Rust vs Go for servers"], **change}).aspects[0].query
    assert made("サーバーで Rust と Go のどちらを選ぶか", "server migration reasons") == "Rust Go server migration reasons" and made("サーバーで Rust と Go のどちらを選ぶか", "Go server migration") == "Go server migration"
    assert made("Mixture of Experts の推論を速くする研究", "MoE routing latency", en=["MoE inference"], phrases=["mixture of experts"]) == "MoE routing latency"


def test_a_word_that_only_ends_like_a_law_is_not_a_law():
    """「方法のうち」の「法の」が法律の問いと読まれ、睡眠の問いの英語の検索語に Japan が付いた（2026-12-25 の実物）。"""
    assert "jp_rules" not in ro.kinds_of("睡眠の質を上げる方法のうち、効くのはどれか") and "jp_rules" not in ro.kinds_of("認知行動療法、運動療法の違い")
    assert "jp_rules" in ro.kinds_of("電気事業法の改正点") and "jp_rules" in ro.kinds_of("建築基準法、消防法の違い")


@pytest.mark.parametrize("kinds", [["jp_rules"], ["tech"], ["jp_rules", "academic"]])
def test_seven_aspects_all_get_a_search_when_searches_are_scarce(kinds):
    """根拠: 制度の問いは公的な資料に 1 本使うので、7 観点のうち 1 つが 2 周目でもこぼれた（2026-12-25 の点検で再現）。評価: 6 本と 4 本の枠で、全部の観点が 1 度は引かれる。"""
    from app.workflows import research_discover as rdis
    from app.workflows.research_tools import DUCK_ROOM

    outline = _outline(kinds=kinds, aspects=[{"name": n, "query": f"断熱 {n}"} for n in ("窓", "壁", "床", "屋根", "換気", "給湯", "照明")])
    first = [a for a in rs.first_asks(outline, ["web"], DUCK_ROOM[0]) if a.source == "web"]
    late = [(a.query, i) for i, a in enumerate(outline.aspects) if i not in {x.aspect for x in first}]
    seen = rdis.Discovery(words=[rdis.Word(w, "", "", f"{w} とは", ["a", "b"], 2) for w in ("気密", "熱橋")], gaps=[{"name": "窓", "query": "窓 結露", "aspect": 0}])
    second = rs.next_asks(outline, seen.wanted(late), ["web"], [a.query for a in first], DUCK_ROOM[1])
    assert {a.aspect for a in [*first, *second]} >= set(range(7)) and len(first) <= DUCK_ROOM[0] and len(second) <= DUCK_ROOM[1]


def test_words_that_are_not_the_subject_are_not_added_to_queries():
    """根拠: 問いの RCT・EV・What を対象の名前と読み、「睡眠の質 睡眠の質 光」「家庭用蓄電池 家庭用蓄電池 価格」と、同じ語を重ねた（2026-12-25 の点検で再現）。"""
    def made(question, query, **change):
        return ro.complete_outline(question, {"aspects": [{"name": "観点", "query": query}], **change}).aspects[0].query
    sleep = {"ja": ["睡眠の質 改善 方法"], "phrases": ["sleep quality"], "en": ["sleep quality RCT"]}
    assert made("睡眠の質を上げる方法で RCT で効いた物は?", "睡眠の質 光 照明 メタ解析", **sleep) == "睡眠の質 光 照明 メタ解析"
    assert made("What are the most effective ways to improve sleep quality?", "sleep quality exercise meta-analysis", **sleep) == "sleep quality exercise meta-analysis"
    assert made("サーバーを Rust で書き直した会社の理由", "サーバー 書き換え 理由 事例", ja=["サーバー Rust 書き換え"], phrases=["Rust rewrite"]) == "Rust サーバー 書き換え 理由 事例"
    car = {"ja": ["EV ガソリン車 維持費"], "phrases": ["EV vs gasoline car"]}
    assert made("EV とガソリン車の維持費の違い", "ガソリン車 車検 自動車税", **car) == "ガソリン車 車検 自動車税" and made("EV とガソリン車の維持費の違い", "車検 維持費 比較", **car) == "EV 車検 維持費 比較"
