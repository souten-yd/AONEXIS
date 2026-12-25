"""結果の形「つながりの図」（research_concepts）の試験。LLM・検索・取得は偽物（外へ出ない）。

目的:
1. 辺は、両端の言葉が指した文に書いてあり、関係も照合を通った物だけ。だから、どの辺にも出典と抜き書きがある。「関係する」「で説明される」のような中身の無い関係は出さない。
2. 図は問いの主題を根にし、つながりをたどって並べる。上下と関係の向きが逆でも、文と矢印の向きは資料のとおり。根に届かない言葉に、根とのつながりを作らない。
3. 図のために検索も取得もしない。守る資料・秘密の会話でも、手元の資料から作れる。「自動」では作らず、仕組み・理由・つながりを尋ねる問いに勧めるだけ。
根拠: 2026-12-18 利用者「どういうつながりかを示したい」。2026-12-25 の実測では、前の作りは 4 本の辺が全部「で説明される」で、3 本は出典が無く、別の分野（半導体の封止）の話が混ざった。docs/design-research-shape.md §3.4。
対象: file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/research_shape.py, file:backend/app/workflows/research_budget.py, route:ext-research-search
評価: 上の 1 つでも破れると落ちる。
"""
import asyncio
import re

import pytest

from app.workflows import research_budget as rbud
from app.workflows import research_concepts as rcon
from app.workflows import research_judge as rj
from app.workflows import research_view
from app.workflows.research_check import Checker
from app.workflows.research_sentences import Shelf
from tests.research_fakes import FakeLlm, FakeWeb, outside, research

QUERY = "ペロブスカイト太陽電池の実用化で、いま何が壁になっているか"
PAGES = [
    ("ペロブスカイト太陽電池の耐久性", "https://a.example/1", "水分が膜に入ると、ペロブスカイト層の劣化が起こる。封止は水分の侵入を抑える対策として使われている。\n"
                                                        "劣化が早いため、ペロブスカイト太陽電池の実用化は妨げられている。封止の寿命は、屋外での試験がまだ続いている。"),
    ("Stability of perovskite solar cells", "https://b.example/2", "Ion migration causes degradation of the perovskite layer under light. Additives suppress ion migration in the perovskite film."),
    ("半導体の封止樹脂", "https://c.example/3", "半導体の樹脂の封止では、熱の応力により反りが起こる。反りの抑制のために、充填材の量を増やす工夫が必要である。どの工程でも温度の管理が欠かせない。"),
]
SOURCES = [{"title": t, "url": u, "snippet": s, "source": "web"} for t, u, s in PAGES]
ROWS = """主題 | ペロブスカイト太陽電池の実用化
1.2 | 劣化 | 妨げる | ペロブスカイト太陽電池の実用化
1.1 | 水分 | 起こす | 劣化
1.1 | 封止 | 抑える | 水分
2.1 | イオンの移動 = Ion migration | 起こす | 劣化 = degradation
2.2 | 添加剤 = Additives | 抑える | イオンの移動 = ion migration"""


class Llm:
    """図の段だけを動かすときの偽の LLM。judge は主張 → 判定の印。"""

    def __init__(self, rows=ROWS, judge=lambda text: "S", same="なし"):
        self.rows, self.judge, self.same, self.asked = rows, judge, same, []

    async def __call__(self, messages, *, max_tokens, response_format=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        self.asked.append(user)
        if system == rcon.SYSTEM:
            return self.rows
        if system == rcon.SAME_SYSTEM:      # same は、そろえる名前の組
            number = {name: i for i, name in re.findall(r"(?m)^(\d+)\. (.+)$", user)}
            return "\n".join(", ".join(number[name] for name in group if name in number) for group in self.same) if self.same != "なし" else "なし"
        assert system == rj.SYSTEM
        return "\n".join(f"{i} {self.judge(text)} " + " ".join(re.findall(r"(?m)^\[(\d+\.\d+)\]", body))
                         for i, text, body in re.findall(r"(?ms)^主張 (\d+): (.*?)\n根拠の文:\n(.*?)(?=^主張 |\Z)", user))


def graph_of(llm=None, most=12, before=()):
    """図の段だけ。before は、本文を書く段が先に確かめた文。"""
    llm = llm or Llm()

    async def go():
        checker = Checker(SOURCES, llm)
        checker.add("耐久性", list(before))
        await checker.settle()
        return await rcon.build(QUERY, checker, llm, words=["イオンの移動"], phrases=["perovskite solar cell"], most=most), checker

    return asyncio.run(go())


def said(graph):
    return [rcon.SENTENCE[e["relation"]].format(a=e["from"], b=e["to"]) for e in [*graph["edges"], *graph["more"]]]


def written_ends(edge):
    """両端の言葉が、抜き書きの中に（日本語か英語の書き方で）あるか。"""
    english = {"イオンの移動": "ion migration", "劣化": "degradation", "添加剤": "additives"}
    return all(name in edge["quote"] or name == "ペロブスカイト太陽電池の実用化" or english.get(name, "?") in edge["quote"].lower() for name in (edge["from"], edge["to"]))


def test_every_edge_has_a_meaning_a_source_and_a_quote_from_it():
    """目的: 出典の無い辺・中身の無い関係を出さない。根拠: 4 本中 3 本が出典未確認だった。対象: build・read_edges。評価: 全部の辺に、資料の本文にある抜き書きと番号がある。関係は決めた名前だけ。"""
    graph, checker = graph_of()
    assert said(graph) == ["劣化がペロブスカイト太陽電池の実用化を妨げる", "水分が劣化を起こす", "イオンの移動が劣化を起こす", "封止が水分を抑える", "添加剤がイオンの移動を抑える"]
    for e in graph["edges"]:
        source = SOURCES[int(e["key"]) - 1]
        assert e["supported"] and written_ends(e) and e["quote"] in " ".join(source["snippet"].split()) and graph["sources"][e["key"]]["url"] == source["url"]
    assert all(c["verdict"] == "supported" for c in checker.claims) and set(rcon.RELATIONS) == set(rcon.SENTENCE)


@pytest.mark.parametrize("row, why", [
    ("1.1 | 紫外線 | 起こす | 劣化", "言葉が文に無い"), ("2.1 | 湿気 = moisture | 起こす | 劣化 = degradation", "書き方が文に無い"), ("1.1 | 水分 | 説明する | 劣化", "知らない関係"),
    ("1.1 | 水分 | 起こす | 水分", "同じ言葉"), ("9.1 | 水分 | 起こす | 劣化", "見せていない文"), ("1.1 | 水分が膜に入ると、ペロブスカイト層の劣化が起こるという現象 | 起こす | 劣化", "文のような言葉"),
])
def test_an_edge_that_cannot_be_pinned_to_its_sentence_is_dropped(row, why):
    """目的: 指した文で確かめられないつながりを図に入れない。根拠: 依頼「両端の言葉か別名がその文に出ることをコードで確かめる」。対象: read_edges。評価: why のどれでも、辺が 1 つも残らない。"""
    assert rcon.read_edges(row, Shelf(SOURCES), [(1, 1), (1, 2), (1, 3), (2, 1)], {})[1] == [], why


def test_the_subject_may_be_said_in_other_words_but_nothing_else_may():
    """目的: 問いの答えになる壁を、主題の言い方が違うだけで落とさない。根拠: 「安定性の欠如で利用が限られてきた」に「実用化」と書いていないため、主題につながる関係が 7 本とも落ち、図が答えにならなかった（2026-12-25 の実測）。
    対象: read_edges。評価: 主題の物の話をしている資料の文なら主題だけ認める。別の分野の資料・主題でない言葉では認めない。「熱」のような 1 字は、語の中の字では数えない。"""
    pages = [("太陽電池の課題", "この太陽電池は、安定性の欠如によって利用が限られてきた。加熱の工程では、膜の劣化が起こる。"), ("樹脂の話", "この樹脂は、安定性の欠如によって利用が限られてきた。")]
    shelf = Shelf([{"title": t, "url": "https://a.example/", "snippet": body + "屋外での試験は、どの場所でもまだ続いているという。"} for t, body in pages])
    rule = rcon.shape.pattern(["太陽電池"])
    rows = "主題 | 太陽電池の実用化\n1.1 | 安定性の欠如 | 妨げる | 太陽電池の実用化\n2.1 | 安定性の欠如 | 妨げる | 太陽電池の実用化\n1.1 | 安定性の欠如 | 妨げる | 太陽電池の普及\n1.2 | 熱 | 起こす | 劣化"
    assert [(e.text(), e.points) for e in rcon.read_edges(rows, shelf, [(1, 1), (1, 2), (2, 1)], {}, rule)[1]] == [("安定性の欠如が太陽電池の実用化を妨げる", [(1, 1)])]
    assert rcon._in("熱", "熱と光が膜を傷める") and not rcon._in("熱", "加熱の工程")


def test_edges_the_check_does_not_support_are_not_drawn():
    """目的: 向きや関係の取り違えを出さない。根拠: 言葉が文にあるだけでは、関係は確かめられない。対象: build。評価: 食い違うと判定した辺と、それだけでつながっていた言葉が消える。2 本に満たなければ図を作らない。"""
    graph, checker = graph_of(Llm(judge=lambda text: "C" if "封止" in text else "S"))
    assert "封止" not in [n["name"] for n in graph["nodes"]] and not any("封止" in s for s in said(graph)) and not any("封止" in c["text"] for c in checker.claims)
    assert graph_of(Llm(judge=lambda text: "N"))[0] is None


def test_the_tree_starts_at_the_subject_and_keeps_the_direction_of_the_source():
    """目的: 原因をたどって読める並びにしつつ、向きを資料のとおりに保つ。根拠: 画面は親から子への 1 本ずつで描く。対象: tree・render_mermaid。評価: 根から 1 段ずつ下り、札は親から見た役割、矢印は「A が B を起こす」の向き。"""
    graph, _ = graph_of()
    assert graph["root"] == "ペロブスカイト太陽電池の実用化"
    assert [(n["name"], n["level"], n["parent"]) for n in graph["nodes"]][:3] == [("劣化", 1, graph["root"]), ("水分", 2, "劣化"), ("イオンの移動", 2, "劣化")]
    assert graph["edges"][0]["relation"] == "blocks_by" and rcon.RELATIONS["blocks_by"] == "を妨げる物"
    names = dict(re.findall(r'(n\d+)\["(.+?)"\]', rcon.render_mermaid(graph)))
    arrows = {(names[a], label, names[b]) for a, label, b in re.findall(r"(n\d+) -->\|(.+?)\| (n\d+)", rcon.render_mermaid(graph))}
    assert ("水分", "起こす", "劣化") in arrows and ("劣化", "妨げる", graph["root"]) in arrows


def test_words_that_do_not_reach_the_subject_get_no_made_up_link():
    """目的: 根とのつながりを作り話にしない。根拠: 前の作りは、確かめられない言葉も「で説明される」で根につないだ。対象: tree と画面の写し。評価: 根とのつながりの無い言葉として置き、画面でも link が無い。"""
    graph, _ = graph_of(Llm("主題 | 普及\n1.1 | 水分 | 起こす | 劣化\n1.1 | 封止 | 抑える | 水分"))
    assert graph["root"] == "普及" and graph["nodes"][0]["parent"] == "普及" and not any(e["from"] == "普及" for e in graph["edges"])
    view = research_view.graph_view(graph, graph["sources"], [{**s, "reference_id": f"R{i}"} for i, s in enumerate(SOURCES, 1)])
    assert view["nodes"][0]["link"] is None and view["nodes"][1]["link"]["ref"] == "R1" and view["nodes"][1]["link"]["host"] == "a.example"
    assert "普及" not in rcon.render_mermaid(graph)


def test_sentences_of_another_field_are_not_shown_to_the_llm():
    """目的: 別の分野の話を混ぜない。根拠: 半導体の樹脂の封止の話が図に入った。対象: material・subject_rule。評価: 問いの主題の名前が題名にも文にも無い資料は渡らない。主題の名前がどの資料にも無いときは、絞らない。"""
    llm = Llm()
    graph_of(llm)
    assert "ペロブスカイト" in llm.asked[0] and "反り" not in llm.asked[0]
    assert rcon.subject_rule("量子計算の原理", [], SOURCES) is None


def test_checked_sentences_of_the_report_come_first_and_explain_the_link():
    """目的: 本文で確かめた文を活かす。根拠: 依頼「照合済みの一覧の文から取り出させる」。対象: material と、つながり・言葉の説明。評価: 照合済みの言い直しがつながりの説明になり、使わなかった文はその言葉の説明に付く。"""
    before = [("ペロブスカイト層は、水分が入ると劣化が起こる。", [(1, 1)]), ("封止の寿命は、屋外での試験がまだ続いている。", [(1, 3)])]
    graph, _ = graph_of(before=before)
    link = next(e for e in graph["edges"] if {e["from"], e["to"]} == {"水分", "劣化"})
    assert link["explanation"] == before[0][0] and [f["kind"] for n in graph["nodes"] if n["name"] == "封止" for f in n["facts"]] == ["said"]


def test_other_names_of_the_same_thing_become_one_word_and_keep_their_sources():
    """目的: 「実用化」と「商業化」、「長期信頼性」と「安定性」を別の言葉として並べない。根拠: 2026-12-25 の実測で、同じ壁が 5 つの名前で並び、図が 3 つに割れた。対象: same_names・merge。
    評価: 主題の言い換えは主題の名前になり、同じになったつながりは根拠の文を合わせて 1 本になる。同じ 2 つの言葉に、食い違う関係を並べない。番号の外れた返事では壊れない。"""
    rows = "主題 | 実用化\n1.1 | 劣化 | 妨げる | 実用化\n1.2 | 劣化 | 妨げる | 商業化\n2.1 | 劣化 | 要る | 実用化\n1.3 | 水分 | 起こす | 劣化"
    shelf = Shelf([{"title": "太陽電池", "url": "https://a.example/", "snippet": "膜の劣化が、この太陽電池の実用化を長いあいだ妨げてきたと言われる。膜の劣化が、この太陽電池の商業化を長いあいだ妨げてきたと言われる。水分が膜に入り込むと、膜の劣化が内側から起こると言われている。"},
                   {"title": "太陽電池", "url": "https://b.example/", "snippet": "膜の劣化のしくみを知ることが、この太陽電池の実用化には欠かせないと言われる。"}])
    root, edges = rcon.read_edges(rows, shelf, [(1, 1), (1, 2), (1, 3), (2, 1)], {})
    names = ["実用化", "劣化", "商業化", "水分"]
    called = rcon.same_names(root, "1, 3\n9, 2", names)
    assert called["商業化"] == "実用化"
    got = rcon.merge([rcon.Edge(e.x, e.kind, called.get(e.y, e.y), e.points, e.forms) for e in edges])
    assert [(e.text(), e.points) for e in got] == [("劣化が実用化を妨げる", [(1, 1), (1, 2)]), ("水分が劣化を起こす", [(1, 3)])]
    assert rcon.same_names(root, "なし", names) == {} and len(rcon.merge(edges)) == 3


def test_words_of_opposite_meaning_are_never_joined():
    """目的: そろえたせいで、つながりの意味を逆にしない。根拠: 「安定性」と「安定性の欠如」が 1 つになり、「不均一性が安定性の欠如を妨げる」という逆の辺ができた（2026-12-25 の実測）。対象: same_names。
    評価: LLM が同じと答えても、向きの逆の言葉は別のまま。向きの同じ言葉どうしは、それぞれそろう。「劣化の抑制」は良い方と数える。"""
    names = ["実用化", "安定性の欠如", "安定性", "長期安定性", "劣化のしやすさ", "劣化の抑制", "安定性の問題"]
    called = rcon.same_names("実用化", "2, 3, 4, 5, 6, 7", names)
    assert {called[n] for n in ("安定性の欠如", "劣化のしやすさ", "安定性の問題")} == {"安定性の欠如"} and {called[n] for n in ("安定性", "長期安定性", "劣化の抑制")} == {"安定性"}


def test_a_renamed_edge_is_checked_again_and_keeps_its_own_words_when_the_source_does_not_back_it():
    """目的: 名前をそろえたせいで、出典の言っていないつながりを出さない。根拠: 「光の照射が分相を起こす」が、分相とイオンの移動を同じとした返事のせいで「光がイオンの移動を起こす」になり、抜き書きと合わなくなった（2026-12-25 の実測）。
    対象: _named_alike。評価: 言い直した辺は照合し直し、支えられなければ元の言葉のまま残る。支えられれば、元の主張は記録から外れて 2 重に数えない。"""
    same = [("水分", "イオンの移動")]
    kept, _ = graph_of(Llm(same=same, judge=lambda text: "N" if "添加剤が水分" in text else "S"))
    assert "添加剤がイオンの移動を抑える" in said(kept) and "添加剤が水分を抑える" not in said(kept)
    moved, checker = graph_of(Llm(same=same))
    texts = [c["text"] for c in checker.claims]
    assert "添加剤が水分を抑える" in said(moved) and "添加剤が水分を抑える" in texts and "添加剤がイオンの移動を抑える" not in texts


def test_a_barrier_of_the_thing_is_read_as_a_barrier_of_the_subject():
    """目的: 「鉛の毒性が太陽電池を妨げる」のような、意味の通らない辺を出さない。根拠: 2026-12-25 の実測。対象: build。評価: 主題（〜の実用化）を妨げると読み替え、その文で照合する。日本語にできなかった英語の言い方は並べない。"""
    rows = "主題 | ペロブスカイト太陽電池の実用化\n1.2 | 劣化 | 妨げる | ペロブスカイト太陽電池\n1.1 | 水分 | 起こす | 劣化\n1.1 | 封止 | 抑える | 水分\n2.2 | additives | 抑える | ion migration"
    graph, checker = graph_of(Llm(rows))
    assert said(graph)[0] == "劣化がペロブスカイト太陽電池の実用化を妨げる" in [c["text"] for c in checker.claims] and "additives" not in str(graph["nodes"])


def test_the_number_of_words_stays_in_the_budget():
    """目的: 図を読める大きさに保つ。根拠: 320px の画面で読む。対象: tree・research_budget。評価: 言葉の数が上限を超えず、残った辺の両端は図にある。つながりの無い言葉が、上限のせいで 1 つだけ残らない。"""
    graph, _ = graph_of(most=2)
    names = {graph["root"], *(n["name"] for n in graph["nodes"])}
    assert len(graph["nodes"]) == 2 and all({e["from"], e["to"]} <= names for e in [*graph["edges"], *graph["more"]])
    edges = [rcon.Edge("水分", "起こす", "劣化", [(1, 1)], set()), rcon.Edge("粉", "起こす", "詰まり", [(1, 1)], set())]
    assert [n["name"] for n in rcon.tree("普及", edges, 3)[1]] == ["水分", "劣化"]      # 相手まで入らない言葉を、1 つだけで置かない


@pytest.mark.parametrize("query, plan_shape, want", [
    ("量子コンピュータはどういう原理で動くのか", "survey", "graph"), (QUERY, "survey", "graph"), ("睡眠と記憶の関係", "survey", "graph"), ("How does TLS work?", "survey", "graph"),
    ("全固体とリン酸鉄を比べて、なぜ寿命が違うのか", "compare", "table"), ("賃貸の関係法令を教えて", "survey", ""), ("住宅ローンの金利の見通し", "survey", ""),
])
def test_the_graph_is_suggested_by_the_words_of_the_question(query, plan_shape, want):
    """目的: 仕組み・理由・つながりを尋ねる問いに、図を勧める。根拠: 新しい計画は意図の形を作らないので、図が 1 度も勧められなくなっていた（2026-12-25）。対象: research_budget.suggest。
    評価: 比べる問いは今までどおり表。「関係法令」のような別の意味の語では勧めない。形を選んでいれば、何も勧めない。"""
    assert rbud.suggest("auto", plan_shape, query) == want and rbud.suggest("table", plan_shape, query) == rbud.suggest("graph", plan_shape, query) == ""


# ---- 1 本の流れの中で ----

class Flow(FakeLlm):
    """流れ全体の偽の LLM に、図の段の返事を足した物。選ばれた資料の並びは流れが決めるので、番号は文を見て書き直す。"""

    async def __call__(self, messages, *, max_tokens, response_format=None):
        if messages[0]["content"] != rcon.SYSTEM:
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
        rows = ROWS.splitlines()
        at = [re.search(rf"\[(\d+\.\d+)\] [^\n]*{text}", messages[-1]["content"]) for text in ("劣化が早いため", "劣化が起こる", "封止は水分")]
        return "\n".join([rows[0], *(m[1] + row[3:] for m, row in zip(at, rows[1:]) if m)])


class Papers(FakeWeb):
    """どの検索にも、上の 3 つのページを返す。"""

    async def search(self, query, limit):
        self.queries.append(query)
        return [dict(s) for s in SOURCES][:limit]


async def _own_documents(kind, query, limit):
    return [{**s, "source": "RAG", "kind": "document"} for s in SOURCES]


def deep(shape="auto", *, level="standard", protected=False):
    """調査を 1 本、最後まで通す（図の段を含む）。protected は、手元の資料だけの調べ（外へ出たら落ちる）。"""
    web = Papers(page=lambda url: next(s["snippet"] for s in SOURCES if s["url"] == url))
    more = {"requested_source_types": ["rag"], "specialized_search": _own_documents, "web_search": outside, "page_fetch": outside, "compare_allowed": False} if protected else {}
    outline = {"phrases": ["perovskite solar cell"]}
    return research(QUERY, llm=Flow(outline=outline), web=web, budget=rbud.choose(level, shape, local=protected), **more)


@pytest.mark.parametrize("protected", [False, True])
def test_the_graph_is_built_without_any_extra_search_even_when_protected(protected):
    """目的: 図のために外へ出ない。根拠: 前の作りは言葉ごとに検索と取得をし、断られる原因にもなった。守る資料・秘密の会話の決まり。対象: research_flow。
    評価: 検索語が「自動」と同じ。手元だけの調べでは Web を 1 度も呼ばない。どちらも、結論のすぐ後ろに図の章が出て、出典は報告の資料の番号で引ける。"""
    out, plain = deep("graph", protected=protected), deep(protected=protected)
    assert out.web.queries == plain.web.queries and (not protected or out.web.queries == [])
    heads = re.findall(r"^## (.+)$", out.report, re.M)
    assert heads[heads.index("結論") + 1] == rcon.SECTION and "```mermaid" in out.report and "### つなぎ目の説明" in out.report
    dig = out.research["dig"]
    assert dig["ran"] and dig["edges"] and all(e["supported"] for e in dig["edges"])
    assert all(out.result["sources"][s["n"] - 1]["url"] == s["url"] for s in dig["sources"].values())


def test_thorough_and_auto_no_longer_digs_but_still_suggests():
    """目的: 「自動」では図を作らず、勧めるだけ。根拠: とことん＋自動で古い段が動き、「〜とは 仕組み 原理 解説 大学 講義」のような検索を 20 本近く投げていた（2026-12-25 の実測）。
    対象: research_budget・research_flow。評価: 図もその章も無く、勧めの知らせが出て、古い段の検索語が 1 本も無い。"""
    out = deep(level="thorough")
    assert out.result["dig_graph"] is None and rcon.SECTION not in out.report and "dig_suggest" in [phase for phase, _, _ in out.events]
    assert not any("とは" in q or "講義" in q for q in out.web.queries)
