"""調査の 1 本の流れ（計画 → 集める → 見つける → もう一度集める → 書く・確かめる → まとめる）を、入口の run_deep_research から最後まで通す試験。
検索・LLM・ページは偽物（tests/research_fakes.py。外へ出ない）。

目的:
1. 全体: 報告・資料・記録・計測がそろって返り、段の順番と、画面が読む鍵が変わらないこと。
2. 外へ出る範囲: 手元だけの調べで外の関数を 1 度も呼ばない。利用者が選んでいない情報源へ問い合わせない。資料の URL を LLM へ送らない。
3. 利用者が渡した物: 渡した資料と問いの中の URL は必ず読む。確かめた計画をそのまま使う（前提は test_research_plan_confirm と test_research_view）。
4. 黙って欠けない: 断られた検索・書けなかった章・時間の上限・計画や照合の失敗を、報告の冒頭か記録で知らせ、書けた所は出す。
5. 上限: 明示した検索の回数と周の数を超えない。
評価: 上の 1 つでも破れると落ちる。文章の良し悪しと速さは、ここでは見ない。
根拠: docs/design-research-renewal.md §2。2026-12-25 に、古い流れだけを見ていた試験を消し、利用者への約束をこの 1 本の流れで確かめる形へ移した。
対象: file:backend/app/workflows/research_flow.py, file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_scope.py
"""
import asyncio
import dataclasses
import re

import pytest

from app.workflows import external_search as ext
from app.workflows import github_research as gh
from app.workflows import research_budget as rbud
from app.workflows import research_check as rc
from app.workflows import research_flow as rf
from app.workflows import research_gather as rg
from app.workflows import research_plan_confirm as rpc
from app.workflows import research_scope as rsc
from tests.research_fakes import ASPECTS, PLAN, QUERIES, QUESTION, FakeLlm, FakeWeb, name_of, nothing, outside, page_text, research

STANDARD = rbud.TABLE["standard", "auto"]


def head(report: str) -> str:
    """報告の、最初の見出しより前（知らせ）。"""
    return report.split("\n## ", 1)[0]


def chapters(report: str) -> list[str]:
    return re.findall(r"(?m)^## (.+)$", report)


# ---- 1. 全体 ----

def test_one_run_returns_the_report_the_record_and_the_measurements():
    out = research()
    assert chapters(out.report) == ["結論", "観点ごとの一覧", "分からない事と次に掘る所", "検証の結果"]
    assert re.findall(r"(?m)^### (.+)$", out.report)[:6] == ASPECTS and out.result["sub_questions"] == ASPECTS
    assert not out.report.startswith(">")                                                   # うまくいった報告に、知らせは付かない
    record = out.research
    assert set(record) >= {"rounds", "search_calls", "sources_discovered", "sources_selected", "coverage", "citation_metrics", "coverage_limits", "searches", "plan",
                           "plan_fallback", "verification", "search_budget", "discovery", "gather", "compare", "dig", "budget", "stop", "llm", "stage_log", "elapsed_s"}
    assert record["rounds"] == 2 == len(record["gather"]) and record["stop"]["reason"] == "max_rounds"
    assert record["search_calls"] == len(out.web.queries) == sum(record["search_budget"]["used"].values()) <= record["search_budget"]["total"] == STANDARD.calls
    assert len(out.web.queries) == len(set(out.web.queries)) and set(QUERIES) <= set(out.web.queries)
    assert record["searches"] == {"web": {"total": len(out.web.queries), "failed": 0}} and record["coverage_limits"] == []
    assert record["sources_selected"] == len(out.result["sources"]) <= record["sources_discovered"]
    assert record["citation_metrics"]["invalid_citations"] == [] and record["citation_metrics"]["completed_sections"] == record["citation_metrics"]["section_count"]
    verification = record["verification"]
    counts = verification["counts"]      # 本文を読まずに抜き書きだけで載せた資料の文は、支持と数えず「確かめられない」と残す
    assert verification["status"] == "passed" and verification["claims_checked"] == len(verification["claims"]) == counts["supported"] + counts["unverifiable"]
    assert counts["supported"] > 10 * counts["unverifiable"]
    assert record["llm"]["calls"] == len(out.llm.calls) == sum(record["llm"]["by_role"].values()) and record["llm"]["max_concurrent"] <= 2


def test_progress_comes_in_order_with_what_the_screen_reads():
    out = research()
    phases = [phase for phase, _, _ in out.events]
    order = ["plan", "style", "plan_ready", "search", "fetch", "discover", "discovered", "synthesize", "section_ready", "verify_claims", "verify"]
    assert [phases.index(p) for p in order] == sorted(phases.index(p) for p in order)
    details = {phase: d for phase, _, d in out.events}
    assert details["plan_ready"]["details"]["sub_questions"] == ASPECTS and details["style"]["style"] == {"level": "standard", "shape": "auto", "suggested": "table"}      # 「選び方」を問うているので、表を勧める
    assert details["section_ready"]["title"] in ASPECTS and details["section_ready"]["text"].startswith("- ")
    meters = [d["research_progress"] for _, _, d in out.events if "research_progress" in d]
    assert [m["stage"] for m in meters][0] == "strategy" and {m["stage"] for m in meters} == {"strategy", "collection", "analysis", "verification"}
    assert all(0 <= m["completed"] <= m["total"] for m in meters if "total" in m) and all(set(m) <= {"stage", "completed", "total", "unit"} for m in meters)
    assert [s["phase"] for s in out.research["stage_log"]] == phases


def test_the_second_round_looks_for_what_was_missing():
    out = research(llm=FakeLlm(gaps=[{"aspect": 3, "query": "給湯機 除霜 実測"}]))
    assert out.web.queries[-1] == "給湯機 除霜 実測" and out.research["coverage"] == {"gaps": [ASPECTS[2]]}
    assert any(f"の資料 {name_of(s['url'])}" in s["title"] and s["query"] == "給湯機 除霜 実測" for s in out.result["sources"])


def test_what_was_asked_and_only_searched_in_english_goes_first_in_the_second_round():
    """目的: 2 周目の少ない枠を、聞かれていない観点より先に、聞かれている観点の引き直しに使う。
    根拠: 2 周目が「ポモドーロ」のような新しい言葉と聞かれていない観点に使われ、聞かれた「向かない仕事」が英語 1 本のままだった（2026-12-26 の採点）。
    対象: research_flow.run。評価: 引き直しの検索語が 2 周目の先頭に来て、枠の半分までに収まり、残りの枠で足りない観点も引く。"""
    rows = [{"name": a, "query": q} for a, q in zip(ASPECTS, QUERIES)]
    rows[3] = {"name": "本体と工事の費用", "query": "heat pump water heater installation price"}
    given = {**PLAN, "search_queries": [r["query"] for r in rows], "intent": {"asked": ["選び方", "種類", "寒冷地での効率", "本体と工事の費用"]}}
    out = research(llm=FakeLlm(gaps=[{"aspect": 6, "query": "給湯機 故障 実測"}]), plan_override=given)
    late = [q for q in out.web.queries if q not in given["search_queries"]]
    again = [q for q in out.web.queries if "工事" in q]
    assert len(again) == 1 and late.index(again[0]) < late.index("給湯機 故障 実測")


@pytest.mark.parametrize("web,gaps,rounds,reason", [
    (FakeWeb(urls=lambda _q: ["https://same.test/1", "https://other.test/1"]), [{"aspect": 1, "query": "給湯機 騒音"}], 2, "no_new_sources"),
    (FakeWeb(), [], 1, "no_new_queries")])
def test_it_stops_when_nothing_new_can_be_found(web, gaps, rounds, reason):
    out = research(web=web, llm=FakeLlm(gaps=gaps))
    assert out.research["rounds"] == rounds and out.research["stop"]["reason"] == reason and out.report


def test_a_single_source_still_makes_a_report():
    """目的: 資料が 1 件だけでも報告になり、その資料だけを引き、資料の無い観点は「見つからなかった」と書く。"""
    out = research(web=FakeWeb(urls=lambda _q: ["https://only.test/1"]))
    assert len(out.result["sources"]) == 1 and out.research["citation_metrics"]["cited_sources"] == 1 and name_of("https://only.test/1") in out.report
    assert set(re.findall(r"\[(\d+)\]", out.report)) == {"1"} and out.report.count("この観点の資料は見つかりませんでした") == len(ASPECTS) - 1
    assert "〔単独の出典〕" in out.report.split("## 観点ごとの一覧")[0]


# ---- 新しい言葉 ----

WORDS = [{"term": "除霜スリープ", "what": "霜取りの間隔を空ける制御", "why": "寒い日の電気代に効く", "query": "除霜スリープ 仕組み"},
         {"term": "給湯クレジット", "what": "使わない湯を貯める契約", "why": "費用の見方が変わる", "query": "給湯クレジット 契約"}]


def with_words(url: str) -> str:
    """どのページにも 2 つの新しい言葉が出る。除霜スリープだけは、言い切った文で説明する。"""
    return f"{name_of(url)}では「除霜スリープ」と呼ばれる制御で、霜取りの間隔を空けて電気を減らす。" + page_text(url) + f"{name_of(url)}では「給湯クレジット」という語も見かける。"


def test_new_words_get_their_own_chapter_ordered_by_word():
    """目的: 問いにも計画にも無い言葉を探し直し、言葉 1 つに 1 行で並べる。根拠の文で説明できなかった言葉は、名前だけを挙げる（説明を作らない）。"""
    def about_words(user: str) -> str:
        n = re.search(r"(?m)^\[(\d+)\.1\] ", user).group(1)
        return f"{n}.1 除霜スリープという制御で、霜取りの間隔を空けて電気を減らす。\n{n}.2 この行には、どちらの言葉も出てこない。"

    llm = FakeLlm(words=WORDS)
    plain = llm._list
    llm._list = lambda user: about_words(user) if "観点: 問いには出てこなかった言葉" in user else plain(user)
    out = research(llm=llm, web=FakeWeb(page=with_words))
    assert [w["term"] for w in out.research["discovery"]["words"]] == ["除霜スリープ", "給湯クレジット"] and {w["query"] for w in WORDS} <= set(out.web.queries)
    chapter = out.report.split(f"## {rf.WORDS_TITLE}\n", 1)[1].split("\n## ", 1)[0]
    assert "\n\n- 除霜スリープという制御で" in chapter and "- 給湯クレジット" not in chapter
    assert "説明できなかった言葉: 給湯クレジット" in chapter and "契約" not in chapter and "どちらの言葉も出てこない" not in chapter
    label = next(label for phase, label, _ in out.events if phase == "discovered")
    assert "除霜スリープ" in label and chapters(out.report).index(rf.WORDS_TITLE) == 1


def test_no_words_means_no_chapter_for_them():
    assert rf.WORDS_TITLE not in chapters(research().report)


# ---- 2. 外へ出る範囲 ----

@pytest.mark.parametrize("kind", ["rag", "knowledge", "local_code"])
def test_local_research_never_calls_anything_outside(monkeypatch, kind):
    """目的: 手元の資料・ナレッジ・手元のコードだけの調べで、一般検索・論文・GitHub・ページの取得を 1 度も呼ばず、報告まで書けること。
    守る資料・秘密の会話・外部調査の禁止では、呼び出し側がこの形で呼ぶ（入口からの試験は test_research_explicit_ledger と test_offline_research）。"""
    monkeypatch.setattr(ext, "search", outside)
    monkeypatch.setattr(gh, "inspect_repository", outside)
    asked = []

    async def special(source, query, limit):
        asked.append((source, query))
        return [{"title": f"手元の文書 {i}", "url": "", "source": "手元", "kind": "document", "snippet": page_text(f"{query}{i}")} for i in range(3)]

    out = research("https://github.com/acme/heater と手元の資料で、" + QUESTION, llm=FakeLlm(outline={"kinds": ["tech", "academic", "new"]}, words=WORDS), web_search=outside, 
                   page_fetch=nothing, specialized_search=special, requested_source_types=[kind], budget=rbud.LOCAL["standard"], compare_allowed=False)
    assert out.web.queries == [] and asked and {source for source, _ in asked} == {kind} and out.report
    assert {s["source"] for s in out.result["sources"]} == {"手元"} and out.research["discovery"]["words"] == [] and out.research["budget"]["local"] is True


def test_the_second_local_round_asks_for_what_was_missing():
    """根拠: 手元だけの調べでは「まだ引いていない観点」がいつも全部になり、2 周目が 1 周目とほぼ同じ検索をやり直した（2026-12-25 の点検で再現）。評価: 足りないと答えた観点の検索語が使われる。"""
    asked = []

    async def special(source, query, limit):
        asked.append(query)
        return [{"title": f"手元の文書 {query}{i}", "url": "", "source": "手元", "kind": "document", "snippet": page_text(f"{query}{i}")} for i in range(3)]

    english = [{"name": n, "query": f"heat pump {word} {word}s"} for n, word in zip(("全体", "仕組み", "効率", "費用", "補助", "故障"), ("overview", "cycle", "winter", "price", "grant", "fault"))]
    research(llm=FakeLlm(outline={"aspects": english}, gaps=[{"aspect": 6, "query": "締め切り 秒数 設定"}]), web_search=outside, page_fetch=nothing, specialized_search=special,
             requested_source_types=["local_code"], budget=rbud.LOCAL["standard"], compare_allowed=False)
    assert "締め切り 秒数 設定" in asked


@pytest.mark.parametrize("allowed,want", [(["web"], {"hackernews"}), (["academic"], {"openalex", "arxiv", "europepmc"}), (["web", "github"], {"hackernews", "github"})])
def test_only_the_chosen_kinds_of_sources_are_asked(monkeypatch, allowed, want):
    """目的: 技術と学術の問いでも、利用者が選んでいない情報源へは問い合わせない。GitHub を選んでいなければ、問いに書かれたリポジトリの中身も見ない。"""
    asked, inspected = set(), []

    async def search(source, query, limit, **_kw):
        asked.add(source)
        return [{"title": f"heat pump water heater guide {i}", "url": f"https://{source}{i}.test/{i}", "snippet": page_text(f"{source}{i}")} for i in range(4)]

    async def inspect(owner, repo, query):
        inspected.append((owner, repo))
        return {"sources": [{"title": f"{owner}/{repo}", "url": f"https://github.com/{owner}/{repo}", "snippet": page_text("repo")}]}

    monkeypatch.setattr(ext, "search", search)
    monkeypatch.setattr(gh, "inspect_repository", inspect)
    out = research("https://github.com/acme/heater の作りを調べて", llm=FakeLlm(outline={"kinds": ["tech", "academic"]}), requested_source_types=allowed)
    assert asked <= want and asked and bool(out.web.queries) is ("web" in allowed) and inspected == ([("acme", "heater")] if "github" in allowed else [])


SECRET = "極秘計画ゼータ九号"


@pytest.mark.parametrize("types,shape", [(["web", "knowledge"], "auto"), (["web", "rag"], "table"), (["rag", "patent"], "auto"), (["web", "local_code"], "graph")])
def test_names_in_private_material_never_become_a_query_that_goes_out(types, shape):
    """目的: 会話の資料・ナレッジ・手元のコードの中の名前を、外の検索へ送らない。
    根拠: 次の検索語を決める段が手元の資料も読み、そこにある名前を Web の検索語にしていた（2026-12-25 点検で再現）。
    対象: research_flow.run（discover・表の対象）。評価: 次の検索語を作る依頼に、手元の資料の言葉が 1 つも入らない。報告を書く段には入る。"""
    sent, web = [], FakeWeb()

    async def search(query, limit):
        sent.append(query)
        return await web.search(query, limit)

    async def special(kind, query, _limit):
        if kind in ("patent", "market"):
            sent.append(query)
            return [{"title": f"公報 {i}", "url": f"https://patent{i}.test/{i}", "source": "特許", "snippet": page_text(f"p{i}")} for i in range(2)]
        return [{"title": f"社内メモ {i}", "url": "", "source": "RAG", "kind": "document", "snippet": f"{SECRET}は、給湯機の試作の名前である。{name_of(str(i))}の記録。"} for i in range(3)]

    words = [{"term": SECRET, "what": "試作", "why": "問いに関わる", "query": f"{SECRET} 他社"}]
    out = research(llm=FakeLlm(words=words), web=web, web_search=search, specialized_search=special, requested_source_types=types, budget=rbud.TABLE["standard", shape])
    rounds_end = next(i for i, (kind, _) in enumerate(out.llm.calls) if kind == "list")
    assert sent and not any(SECRET in q for q in sent) and not any(SECRET in text for _, text in out.llm.calls[:rounds_end])
    assert any(SECRET in text for text in out.llm.of("list"))


@pytest.mark.parametrize("replies", [{"plan": '{"aspects": 3}'}, {"plan": '{"aspects": [{"name": "費用", "query": "給湯機 費用"}], "kinds": [{"a": 1}]}'}, {"plan": '{"aspects": [{"name": "費用", "query": "給湯機 費用"}], "kinds": 3}'},
                                     {"discover": '{"words": [], "gaps": true}'}, {"discover": '{"words": 3, "gaps": [[1]]}'}, {"discover": "[1]"}])
def test_a_reply_of_the_wrong_shape_does_not_stop_the_research(replies):
    """目的: 計画・発見の返事の形が崩れても、報告まで進む。根拠: 決まりで補う処理が try の外にあり、型の違う返事 1 つで調査の全体が落ちた（2026-12-25 点検）。
    対象: research_outline.make_outline・research_discover.discover。評価: 報告ができ、できなかった事が記録に残る。"""
    out = research(llm=FakeLlm(replies=replies))
    assert chapters(out.report)[:2] == ["結論", "観点ごとの一覧"] and (out.research["plan_fallback"] or any("探せなかった" in s for s in out.research["coverage_limits"]))


def test_addresses_of_the_sources_are_not_sent_to_the_model():
    """目的: 見つけた資料の URL を LLM へ送らない（クラウドのモデルへ、どこを読んだかを渡さない。モデルが URL を書き写して作り変えることも防ぐ）。"""
    out = research(initial_sources=[{"title": "渡した資料", "url": "https://given.test/a", "snippet": ""}])
    prompts = "\n".join(text for _, text in out.llm.calls)
    assert len(out.web.pages) > 10 and "渡した資料" in prompts and not [url for url in out.web.pages if url in prompts] and "https://" not in prompts


# ---- 3. 利用者が渡した物 ----

def test_given_sources_and_addresses_in_the_question_are_always_read():
    """目的: 渡した資料・問いの中の URL を、同じサイトに 4 件以上あっても全部読み、書く段まで届ける。
    根拠: 2026-12-25 の点検。1 つのサイトから 3 ページまでの上限が、利用者が名指しした物にも掛かり、4 件目から読まれなかった。"""
    named = [f"https://named.test/{i}" for i in range(6)]
    given = [{"title": f"渡した資料 {i}", "url": f"https://given.test/{i}", "snippet": "短い"} for i in range(6)] + [{"title": "渡したメモ", "text": page_text("memo")}]
    out = research(" と ".join(named) + " の給湯機の違い", initial_sources=given, web=FakeWeb(count=10))
    wanted = {*named, *(g["url"] for g in given[:6])}
    assert set(out.web.pages[:12]) == wanted                                                 # 検索で見つけた物より先に読む
    assert wanted <= {s["url"] for s in out.result["sources"]} and any(s["title"] == "渡したメモ" for s in out.result["sources"])
    assert all(name_of(url) in out.report for url in wanted)


def test_an_address_followed_by_japanese_without_a_space():
    """目的: 「https://…/aを読んで」の URL を正しく取り出す。根拠: 続く日本語まで URL に含め、読めなかった（2026-12-25 の点検）。評価: 助詞・句読点・かっこの前で切れる。"""
    text = "https://a.test/xを読んで。「https://b.test/y?z=1」と https://c.test/報告書、比べて"
    assert rf.URL_RE.findall(text) == ["https://a.test/x", "https://b.test/y?z=1", "https://c.test/報告書"]


def test_a_confirmed_plan_is_used_as_it_is():
    """目的: 計画だけを作って止まり、確かめた計画で続けると、計画を作り直さずにその観点と検索語で調べる。"""
    first = research(plan_only=True)
    assert first.result["mode"] == "deep_plan" and first.web.queries == [] and [kind for kind, _ in first.llm.calls] == ["plan"]
    assert first.result["budget"]["level"] == "standard" and first.result["plan"]["sub_questions"] == ASPECTS
    plan = {**first.result["plan"], "sub_questions": ["費用だけ", "補助だけ"], "search_queries": ["給湯機 費用", "給湯機 補助"]}
    out = research(plan_override=plan)
    assert out.llm.of("plan") == [] and {"給湯機 費用", "給湯機 補助"} <= set(out.web.queries) and not set(QUERIES) & set(out.web.queries)
    assert out.result["sub_questions"] == ["費用だけ", "補助だけ"] and "### 費用だけ" in out.report and out.research["plan"]["search_queries"] == plan["search_queries"]


# ---- 4. 黙って欠けない ----

def test_when_every_search_is_refused_the_error_says_so():
    """目的: 検索が全部断られたときに「資料が無い」と読ませない。返らなかっただけのときは、時間の上限と言う。"""
    with pytest.raises(RuntimeError, match=r"根拠を取得できませんでした（Web 検索 \d+ 本が全部断られた・失敗しました）"):
        research(web=FakeWeb(refuse="all"))
    with pytest.raises(RuntimeError, match=r"根拠を取得できませんでした$"):      # 返ってきたが、本当に何も無い
        research(web=FakeWeb(count=0))


def test_refused_searches_are_said_at_the_top_and_never_read_as_nothing_there():
    """目的: 断られた検索があれば、報告の冒頭と、その観点の所で言う。集まらなかった観点を「資料が無い」と書かず、「出尽くした」とも読まない。"""
    llm = FakeLlm()
    refuse = ["給湯機 選び方", "電気温水器", "heat pump", "hot water", QUERIES[2], "騒音"]      # 問い全体の検索（ほかの観点へも回る物）も断る
    out = research(llm=llm, web=FakeWeb(refuse=refuse))
    failed = out.research["searches"]["web"]["failed"]
    assert failed == sum(any(word in q for word in refuse) for q in out.web.queries) and f"本中 {failed} 本が断られた・失敗した" in head(out.report) and any(QUERIES[2] in x for x in out.research["coverage_limits"])
    aspect = out.report.split(f"### {ASPECTS[2]}\n", 1)[1].split("\n### ", 1)[0]
    assert "資料が無いとは限りません" in aspect and "見つかりませんでした" not in aspect and out.research["stop"]["reason"] == "max_rounds"
    assert "HTTP 429" not in out.report and not any("HTTP 429" in text for _, text in llm.calls)      # 内部の失敗の文を、報告にも LLM にも渡さない


def test_an_unwritten_chapter_is_told_at_the_top_and_never_passes():
    llm = FakeLlm(chapter={ASPECTS[1]: "", ASPECTS[3]: RuntimeError("HTTP 503 混雑しています")})
    out = research(llm=llm)
    metrics, verification = out.research["citation_metrics"], out.research["verification"]
    assert [m["title"] for m in metrics["missing_sections"]] == [ASPECTS[1], ASPECTS[3]] and "混雑しています" in metrics["missing_sections"][1]["reason"]
    assert f"書けなかった章: {ASPECTS[1]}、{ASPECTS[3]}" in head(out.report) and "重大な誤りの疑い" not in out.report
    place = out.report.split(f"### {ASPECTS[1]}\n", 1)[1].split("\n### ", 1)[0]
    assert "この章は書けませんでした" in place and "の資料 " in place                          # 集めた資料の題名は残す
    assert verification["status"] != "passed" and any(b["kind"] == "missing_sections" for b in verification["blockers"])
    told = [d for phase, _, d in out.events if phase == "synthesize_missing"]
    assert told and told[-1]["sections_missing"] == [ASPECTS[1], ASPECTS[3]]
    assert sum(f"観点: {ASPECTS[1]}\n" in text for text in llm.of("list")) == 2                   # 書き直しは 1 回だけ


def test_a_chapter_that_was_empty_once_is_written_again_without_a_notice():
    llm = FakeLlm()
    plain, asked = llm._list, []

    def empty_once(user: str) -> str:
        if f"観点: {ASPECTS[1]}\n" not in user:
            return plain(user)
        asked.append(user)
        return plain(user) if len(asked) > 1 else ""

    llm._list = empty_once
    out = research(llm=llm)
    assert len(asked) == 2 and out.research["citation_metrics"]["missing_sections"] == [] and not out.report.startswith(">") and out.research["verification"]["status"] == "passed"


def test_nothing_written_at_all_is_an_error():
    with pytest.raises(RuntimeError, match="章をどれも生成できませんでした"):
        research(llm=FakeLlm(chapter=dict.fromkeys(ASPECTS, "")))


@pytest.mark.parametrize("reply", [RuntimeError("断られた"), "", "これは JSON ではない", '{"premises": []}'])
def test_a_fixed_plan_is_told_with_its_reason(reply):
    """目的: 計画の LLM が使えず決まりの計画に落ちたら、進捗・記録・報告の冒頭に理由が残る。調査は続く。"""
    out = research(llm=FakeLlm(replies={"plan": reply}))
    reason = out.research["plan_fallback"]
    assert reason and "固定の検索語で調べました" in head(out.report) and any("固定の検索語" in x for x in out.research["coverage_limits"]) and chapters(out.report)
    assert [label for phase, label, _ in out.events if phase == "plan_fallback"] and ("断られた" in reason) is isinstance(reply, RuntimeError)
    assert research().research["plan_fallback"] == ""


def test_the_reason_of_a_fixed_plan_survives_the_confirmation():
    planned = research(llm=FakeLlm(replies={"plan": RuntimeError("断られた")}), plan_only=True).result
    assert "断られた" in rpc.render("q", planned["plan"], planned["plan_fallback"]) and "固定の検索語" not in rpc.render("q", planned["plan"])
    out = research(plan_override=planned["plan"], plan_fallback=planned["plan_fallback"])
    assert "断られた" in out.research["plan_fallback"] and "断られた" in head(out.report)


def test_a_failing_discovery_only_loses_the_new_words():
    out = research(llm=FakeLlm(replies={"discover": RuntimeError("接続が切れた")}))
    assert out.research["rounds"] == 2 and any("新しい言葉を探せなかった" in x for x in out.research["coverage_limits"]) and out.research["verification"]["status"] == "passed"


def test_when_the_checking_stage_breaks_the_report_says_it_is_not_verified(monkeypatch):
    """目的: 照合の段が落ちても、書いた報告は出る。ただし検証していないことを、報告と記録の両方に残す。"""
    async def broken(self, report, **_kwargs):
        raise ValueError("照合の部品が壊れた")

    monkeypatch.setattr(rc.Checker, "finish", broken)
    out = research()
    assert "検証されていません" in out.report and "### " + ASPECTS[0] in out.report and out.result["sources"]
    assert out.research["verification"] == {"status": "unverified", "error": "ValueError"} and "照合の部品が壊れた" not in out.report


def test_a_model_that_never_judges_leaves_the_report_unverified():
    def reworded(user: str) -> str:      # 資料の文のままでない書き方にして、決まりだけでは済まないようにする
        return "\n".join(f"{n}.1 {name}の湯は、夜に作り置きされる。" for n, name in re.findall(r"(?m)^\[(\d+)\.1\] (\w{14})という", user))

    out = research(llm=FakeLlm(replies={"list": reworded, "verify": RuntimeError("接続できない")}))
    assert out.report.startswith("> 未検証") and out.research["verification"]["status"] == "unverified" and out.research["verification"]["counts"]["supported"] == 0
    assert research(verify=False).research["verification"] is None


def test_claims_against_their_source_do_not_stay_in_the_report():
    def wrong(user: str) -> str:
        return "\n".join(f"{n}.1 {name}の湯は、{'昼' if i else '夜'}に作り置きされる。" for i, (n, name) in enumerate(re.findall(r"(?m)^\[(\d+)\.1\] (\w{14})という", user)))

    out = research(llm=FakeLlm(replies={"list": wrong}, verdict=lambda claim: "C" if "昼" in claim else "S"))
    body, _, result = out.report.partition("## 検証の結果")
    assert "昼に作り置き" not in body and "夜に作り置き" in body and "根拠と食い違う" in result
    assert not any("昼に作り置き" in text for text in out.llm.of("conclusion"))                  # 結論の書き手にも渡さない


def test_the_time_limit_gives_the_report_so_far(monkeypatch):
    """目的: 時間の上限に達したら、そこまでの資料と書けた章で報告を出し、途中でやめたことを冒頭で言う。"""
    monkeypatch.setattr("app.workflows.research_broad.MIN_CONCLUDE_S", 0.3)
    monkeypatch.setattr("app.workflows.research_broad.MIN_VERIFY_S", 0.2)
    quick = dataclasses.replace(STANDARD, limit_s=1.0, shape_s=0)
    web = FakeWeb()

    async def slow(query, limit):
        await asyncio.sleep(30 if query in QUERIES[3:] else 0)
        return await web.search(query, limit)

    out = research(web=web, web_search=slow, budget=quick)
    assert "時間の上限" in head(out.report) and out.result["sources"] and f"### {ASPECTS[0]}" in out.report and out.research["elapsed_s"] < 3


# ---- 5. 上限 ----

@pytest.mark.parametrize("cap", [1, 2, 4, 9])
@pytest.mark.parametrize("kinds", [["general"], ["tech", "academic", "new"]])
def test_an_explicit_number_of_searches_is_never_exceeded(monkeypatch, cap, kinds):
    """目的: max_search_calls は、一般検索・論文・開発者向けの検索を合わせた回数。どの組み合わせでも超えず、最初の 1 回は問い全体の検索に使う。"""
    papers = []

    async def search(source, query, limit, **_kw):
        papers.append(source)
        return []

    monkeypatch.setattr(ext, "search", search)
    out = research(llm=FakeLlm(outline={"kinds": kinds}), max_search_calls=cap, requested_source_types=["web", "academic", "github"])
    assert 0 < len(out.web.queries) + len(papers) == out.research["search_calls"] <= cap == out.research["search_budget"]["total"]
    assert out.web.queries[0] == "ヒートポンプ給湯機 選び方"


@pytest.mark.parametrize("rounds", [1, 2, 3])
def test_an_explicit_number_of_rounds_is_never_exceeded(rounds):
    asked = iter(range(100))
    llm = FakeLlm()
    llm._discover = lambda _user: '{"words": [], "gaps": [{"aspect": 1, "query": "追加の調べ %d"}]}' % next(asked)
    out = research(llm=llm, max_rounds=rounds)
    assert out.research["rounds"] == rounds == out.research["budget"]["after"]["rounds"] and out.research["stop"]["reason"] == "max_rounds"


def test_no_new_request_starts_after_the_collecting_stage(monkeypatch):
    """目的: 書く段に入った後で、検索やページの取得を新しく始めない（遅れて返った物を使わないのに、相手へ頼み続けない）。"""
    monkeypatch.setattr(rg, "SEARCH_S", 0.05)
    out = research(web=FakeWeb(wait=0.01))
    at = [phase for phase, _, _ in out.events].index("synthesize")
    assert not {"search", "fetch"} & {phase for phase, _, _ in out.events[at:]}


def test_what_the_question_is_about_reaches_the_writer_and_the_editor():
    """根拠: 「家庭用」の問いに工場向けの補助や電池メーカー向けの計画、言語モデルの問いに火災検知の論文が混ざった（2026-12-25 の採点）。
    評価: 計画の 1 句（対象）が、書く依頼の全部と整える依頼に入り、計画に無ければ（古い保存・返事の欠け）何も足さない。"""
    for target in ("家庭に置くヒートポンプ給湯機", ""):
        out = research(llm=FakeLlm(outline={"target": target}))
        asked = [*out.llm.of("list"), *out.llm.of("arrange")]
        assert out.llm.of("arrange") and all((f"対象: {target}\n" in text) if target else ("\n対象: " not in text) for text in asked)


def test_sources_about_something_else_are_not_handed_to_the_writer():
    """根拠: 言語モデルの問いに、火災検知・タンパク質の論文の行が並んだ（2026-12-25 の採点）。
    評価: 挙がった資料は、どの観点の書き手にも渡らず、記録に残る。挙げた理由が対象の言葉を含む物・上限を超えた分・利用者が渡した資料は外さない。"""
    plain = research(llm=FakeLlm(outline={"target": "家庭に置く給湯機"}))
    out = research(llm=FakeLlm(outline={"target": "家庭に置く給湯機"}, replies={"scope": "3 火災の検知\n4 業務用の給湯機\n5 タンパク質\n5 タンパク質"}))
    asked, = out.llm.of("scope")
    assert "対象: 家庭に置く給湯機\n" in asked and re.search(r"(?m)^3 .+｜", asked)
    assert out.research["citation_metrics"]["arranged"]["away"] == {3: "火災の検知", 5: "タンパク質"} and plain.research["citation_metrics"]["arranged"]["away"] == {}
    handed = "\n".join(out.llm.of("list"))
    assert "\n[4] (" in handed and "\n[3] (" not in handed and "\n[5] (" not in handed and "\n[3] (" in "\n".join(plain.llm.of("list"))
    web = [{"url": f"https://a.test/{i}", "round": 1} for i in range(12)]
    assert rsc.read("1 火災の検知\n2 画像\n3 工場", "給湯機", web) == {1: "火災の検知", 2: "画像"}
    assert rsc.read("1 火災の検知\n2 画像", "給湯機", [{"url": "https://a.test/", "round": 0}, {"url": "file:手元.md", "round": 1}, *web]) == {}
    places = [{"url": f"https://a.test/{i}", "round": 1, "title": t} for i, t in enumerate(["Battery Rebates in 2026", "神奈川県の補助金", "Battery Subsidies in Japan", *"あいうえおかきくけこさしすせそ"])]
    assert rsc.read("1 アメリカの補助金\n2 神奈川県の補助金\n3 海外の補助金\n4 2027年の制度", "日本の家庭の給湯機", places) == {1: "アメリカの補助金"}      # 対象の国の資料を、場所の取り違えで外さない
    assert rsc.without([1, 2], {1: "", 2: ""}) == [1, 2] and rsc.without([1, 2, 3], {1: ""}) == [2, 3]
    # 対象と同じ言葉（介護）が入る「米国の介護施設」も外す。題名が日本語なら残す（2026-12-25: 日本の介護施設の問いに、米国の資料 7 件が全部残っていた）
    care = [{"url": f"https://a.test/{i}", "round": 1, "title": t} for i, t in enumerate(["Skilled nursing facility shortages", "米国の介護施設に学ぶ", *"あいうえおかきくけこ"])]
    assert rsc.read("1 米国の介護施設\n2 米国の介護施設", "日本の介護施設", care) == {1: "米国の介護施設"}
    assert rsc.read("1 米国の介護施設\n2 米国の介護施設", "介護施設の人手", care) == {}      # 国を限らない問いでは、ほかの国の結果も答えになる（週休3日制の海外の試行が外れた。2026-12-25）
    # 別の物でなく、別の面の話（睡眠の問いの「運動の習慣」「食事の影響」）は外さない
    assert rsc.read("1 運動の習慣\n2 食事の影響\n3 県の補助金\n4 大麻の成分", "睡眠の質を上げる方法", [*web, *web]) == {4: "大麻の成分"}
