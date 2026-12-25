"""結果の形「表」（research_compare）の試験。LLM・検索・取得は偽物（外へ出ない）。

目的:
1. 範囲: 問いに名前のある対象と項目は、LLM が落としても必ず表に入る。名指しの無い問いでは、2 つ以上のサイトに出てくる対象だけを並べる。
2. 値: 指した文に無い値・別の対象の値・単位の違う値・別の使い道の値は表に入らない。製品の値がある所に、実験の値を混ぜない。照合を通らない値は使わない。
3. 埋まらない所は作らず「資料に見当たらず」と書く。値が 2 つ以上あれば、条件を添えて並べる。勧めは、条件のそろった値から言えるときだけ書く。
4. 検索: 表のために自分では検索しない。足りない所は、2 回目の集めの検索語に、枠の半分まで混ぜる。外へ出られない調べでは足さない。
根拠: 2026-12-25 の実測。前の作りは表だけで 120 秒・検索 20 本を使い、実験のセルの 200 回と 80 回を家庭用の電源の寿命として並べ、逆の勧めを書いた。docs/design-research-shape.md §3.2。
対象: file:backend/app/workflows/research_compare.py, file:backend/app/workflows/research_shape.py, file:backend/app/workflows/research_flow.py, route:ext-research-search
評価: 上の 1 つでも破れると落ちる。
"""
import asyncio
import json
import re

import pytest

from app.workflows import research_budget as rbud
from app.workflows import research_compare as rcmp
from app.workflows import research_judge as rj
from app.workflows import research_shape as shape
from app.workflows.deep_research import run_deep_research
from app.workflows.research_check import Checker
from app.workflows.research_sentences import Shelf

QUERY = "家庭用のヒートポンプ乾燥機と、ヒーター式の乾燥機を、価格・寿命・重さで比べて"
HEAT, HEATER = "ヒートポンプ乾燥機", "ヒーター式の乾燥機"
PAGES = [
    ("乾燥機の選び方", "https://a.example/1", "容量 9kg の機種では、ヒートポンプ乾燥機は 52kg、ヒーター式の乾燥機は 38kg と重さに差があります。\n"
                                       "電気代は、使う回数と部屋の温度で大きく変わるので、一概には言えません。設置の前に、置き場所の寸法と扉の開く向きも確かめてください。"),
    ("ヒートポンプ乾燥機の相場", "https://b.example/2", "| 機種 | 容量 | 価格 | 寿命 |\n| --- | --- | --- | --- |\n| 機種 P9 | 9kg | 198,000円 | 約10年 |\n| 機種 P7 | 7kg | 158,000円 | 約10年 |\n\n"
                                                  "この一覧は、販売店の表示をもとに、編集部が毎月まとめ直しています。"),
    ("半ヒートポンプ乾燥機とヒートポンプ乾燥機", "https://c.example/3", "この方式の本体は、店頭では 88,000円 から並び、置き場所を選ばない大きさです。型の新しさで値段が変わります。売り場の説明では、乾く速さと音の静かさがよく比べられています。"),
    ("乾燥の研究", "https://d.example/4", "試作したヒートポンプ乾燥機の圧縮機は、連続運転の試験で 2 年の寿命を示した。加速試験の条件は、室温 40 度である。試作した台数は 3 台で、量産の部品は使っていない。"),
]
SOURCES = [{"title": t, "url": u, "snippet": s, "source": "web"} for t, u, s in PAGES]
SCOPE = {"things": [{"name": HEAT, "words": ["ヒートポンプ式"]}, {"name": HEATER, "words": ["ヒーター式"]}],
         "items": [{"name": "価格", "words": ["値段"], "units": ["円"], "better": "low"}, {"name": "寿命", "words": ["耐用年数"], "units": ["年"], "better": "high"},
                   {"name": "重さ", "words": ["重量"], "units": ["kg"], "better": "low"}]}
ROWS = {"価格": "2.1 | A | 198,000円 | 機種 P9 | 製品", "寿命": "2.1 | A | 約10年 | 機種 P9 | 製品\n4.1 | A | 2 年 | 試作の圧縮機 | 研究",
        "重さ": "1.1 | A | 52kg | 容量 9kg | 製品\n1.1 | B | 38kg | 容量 9kg | 製品"}


class Llm:
    """表の段の偽物の LLM。judge は主張 → 判定の印。"""

    def __init__(self, rows=None, scope=None, judge=lambda text: "S", advice="なし", broken=()):
        self.rows, self.scope, self.judge, self.advice, self.broken, self.asked = {**ROWS, **(rows or {})}, scope or SCOPE, judge, advice, broken, []

    async def __call__(self, messages, *, max_tokens, response_format=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        role = ("scope" if (response_format or {}).get("name") == "compare_scope" else "judge" if system == rj.SYSTEM else "fill" if system == rcmp.FILL_SYSTEM
                else "advise" if system == rcmp.ADVISE_SYSTEM else "")
        assert role, system[:80]
        self.asked.append((role, user))
        if role in self.broken:
            raise RuntimeError("LLM に届きません")
        if role == "scope":
            return json.dumps(self.scope, ensure_ascii=False)
        if role == "fill":
            return self.rows[re.search(r"比べる項目: (\S+?)(?:（|\n)", user).group(1)]
        if role == "advise":
            return self.advice
        out = []
        for number, text, body in re.findall(r"主張 (\d+): (.+?)\n根拠の文:\n(.*?)(?=\n\n主張 |\Z)", user, re.S):
            out.append(f"{number} {self.judge(text)} " + " ".join(re.findall(r"^\[(\d+\.\d+)\]", body, re.M)))
        return "\n".join(out)

    def count(self, role):
        return sum(r == role for r, _ in self.asked)


def table_of(llm=None, sources=None, query=QUERY):
    llm = llm or Llm()

    async def go():
        checker = Checker(sources or SOURCES, llm)
        frame = await rcmp.scope(query, checker.shelf.sources, llm, 8)
        made = await rcmp.fill(query, frame, checker, llm)
        return made, (await rcmp.advise(query, made, checker, llm) if made else ""), checker

    return asyncio.run(go())


def values(cell):
    return [v["value"] for v in ([cell, *cell.get("more", [])] if cell["source_key"] else [])]


# ---- 範囲 ----

@pytest.mark.parametrize("query, things, items", [
    (QUERY, ["家庭用のヒートポンプ乾燥機", "ヒーター式の乾燥機"], ["価格", "寿命", "重さ"]),
    ("MySQL vs PostgreSQL の性能", ["MySQL", "PostgreSQL"], []),
    ("Notion と Obsidian の違いは？", ["Notion", "Obsidian"], []),
    ("静かなキーボード（HHKB・Realforce・Keychron など）を打鍵音と価格で比較して", ["HHKB", "Realforce", "Keychron"], ["打鍵音", "価格"]),
    ("おすすめの加湿器を比較して", [], []),
])
def test_the_names_and_items_written_in_the_question_are_read_by_rule(query, things, items):
    """目的: 問いの名指しを、LLM の気まぐれに任せない。根拠: 名指しの対象が表から消えた（2026-12-19 の実走）。対象: named_things・asked_items。評価: 書き方ごとに、名前と項目がそのまま読める。"""
    assert rcmp.named_things(query) == things and rcmp.asked_items(query) == items


def test_named_things_and_items_stay_even_when_the_llm_drops_them_or_fails():
    """目的: 名指しの物は必ず枠に入れる。根拠: 同上。対象: scope。評価: LLM が別の物だけを返しても、返事が壊れていても、問いの対象 2 つと項目 3 つがそろう。"""
    odd = {"things": [{"name": "洗濯機", "words": []}], "items": [{"name": "色", "words": [], "units": [], "better": "none"}]}
    for llm in (Llm(scope=odd), Llm(broken=("scope",))):
        frame = asyncio.run(rcmp.scope(QUERY, SOURCES, llm, 8))
        assert [t.name for t in frame.things] == ["家庭用のヒートポンプ乾燥機", "ヒーター式の乾燥機"] and [i.name for i in frame.items] == ["価格", "寿命", "重さ"]
        assert "円" in frame.items[0].units and "kg" in frame.items[2].units and bool(frame.failed) == bool(llm.broken)


def test_without_names_only_things_seen_on_two_sites_are_compared():
    """目的: 名指しの無い問いで、1 つのサイトの宣伝や LLM の知識を行にしない。根拠: 依頼「複数の資料が挙げる物から選ぶ」。対象: scope。評価: 2 サイトに出る物だけが残る。"""
    pages = [{"title": f"加湿器 {i}", "url": f"https://s{i}.example/", "snippet": text} for i, text in enumerate(["機種アルファは静かです。", "機種アルファと機種ベータを並べた。", "機種ガンマは宣伝です。機種ベータもある。"])]
    names = ["機種アルファ", "機種ベータ", "機種ガンマ", "機種デルタ"]
    llm = Llm(scope={"things": [{"name": n, "words": []} for n in names], "items": SCOPE["items"]})
    assert [t.name for t in asyncio.run(rcmp.scope("おすすめの加湿器を比較して", pages, llm, 8)).things] == ["機種アルファ", "機種ベータ"]


# ---- 値 ----

def test_table_keeps_values_with_their_condition_and_source():
    """目的: 値を、何の値かと出典つきで並べる。根拠: 依頼の表の形 (3)(4)。対象: fill・render_markdown。評価: 値は指した文にそのままあり、抜き書きも本文にある。空のマスは理由を書く。"""
    made, _, checker = table_of()
    cells = made["cells"]["家庭用の" + HEAT] if "家庭用の" + HEAT in made["cells"] else made["cells"][HEAT]
    assert values(cells["重さ"]) == ["52kg（容量 9kg）"] and values(cells["価格"]) == ["198,000円（機種 P9）"]
    assert made["cells"][HEATER]["価格"] == rcmp.unknown_cell(rcmp.NOT_FOUND)
    for own in made["cells"].values():
        for cell in own.values():
            if cell["source_key"]:
                text = SOURCES[made["sources"][cell["source_key"]]["n"] - 1]["snippet"]
                assert shape.written(re.sub(r"（.*", "", cell["value"]), cell["quote"]) and cell["quote"].split()[0] in text
    page = rcmp.render_markdown(made)
    assert "| 対象 | 価格 | 寿命 | 重さ |" in page and "198,000円（機種 P9）[2]" in page and rcmp.NOT_FOUND in page
    assert all(c["verdict"] == "supported" for c in checker.claims) and len(checker.claims) == made["stats"]["kept"]


def test_values_of_an_experiment_are_not_mixed_with_products():
    """目的: 実験の値を製品の値の隣に置かない。根拠: 実験のセルの 80 回が製品の寿命として載り、逆の勧めになった。対象: fill。
    評価: 製品の値があれば実験の 2 年は出ない。製品の値が無いときだけ、「研究の値」と断って出す。"""
    made, _, _ = table_of()
    assert values(made["cells"][HEAT]["寿命"]) == ["約10年（機種 P9）"]
    alone, _, _ = table_of(Llm({"寿命": ROWS["寿命"].splitlines()[1]}))
    assert values(alone["cells"][HEAT]["寿命"]) == ["2 年（研究の値、試作の圧縮機）"]


@pytest.mark.parametrize("row, why", [
    ("2.1 | A | 98,000円 | 機種 P9 | 製品", "文に無い値"), ("2.1 | A | 8,000円 | 機種 P9 | 製品", "数値の切れ端"), ("2.1 | A | 9kg | 機種 P9 | 製品", "単位が違う"),
    ("2.1 | B | 198,000円 | 機種 P9 | 製品", "別の対象の値"), ("2.1 | A | 198,000円 | ヒーター式の機種 | 製品", "何の値かが別の対象"), ("2.1 | A | 198,000円 | 機種 P9 | 別物", "ほかの使い道の値"),
    ("9.9 | A | 198,000円 | 機種 P9 | 製品", "見せていない文"), ("3.1 | A | 88,000円 | 本体 | 製品", "似た別の物も挙げる題名だけが手がかり"),
])
def test_a_value_that_cannot_be_pinned_to_its_sentence_is_dropped(row, why):
    """目的: 指した文で確かめられない値を表に入れない。根拠: 依頼「値がその文に実際に書いてあることをコードで確かめる」。対象: read_values。評価: why のどれでも、値が 1 つも残らない。"""
    frame = asyncio.run(rcmp.scope(QUERY, SOURCES, Llm(), 8))
    finder = rcmp.Finder(Shelf(SOURCES), frame)
    shown = {(n, s) for n in range(1, 5) for s in range(1, len(finder.shelf.sentences(n)) + 1)}
    assert rcmp.read_values(row, frame.items[0], finder, shown) == [], why


def test_a_condition_that_is_not_in_the_source_is_not_shown():
    """目的: 値に、資料に無い条件を付けない。根拠: 同上。対象: read_values。評価: 作った条件だけが消え、値は残る。"""
    made, _, _ = table_of(Llm({"価格": "2.1 | A | 198,000円 | 容量 11kg の限定色 | 製品"}))
    assert values(made["cells"][HEAT]["価格"]) == ["198,000円"]


def test_values_the_check_does_not_support_never_reach_the_table_or_the_record():
    """目的: 使うのは照合を通った値だけ。根拠: 依頼の表の形 (4)。対象: fill・research_shape.confirm。評価: 食い違うと判定した値は空になり、「外した文」にも数えない。LLM に届かないときは表を作らない。"""
    made, _, checker = table_of(Llm(judge=lambda text: "C" if "52kg" in text else "S"))
    assert made["cells"][HEAT]["重さ"]["source_key"] == "" and values(made["cells"][HEATER]["重さ"]) == ["38kg（容量 9kg）"]
    assert not any("52kg" in c["text"] for c in checker.claims) and len({c["id"] for c in checker.claims}) == len(checker.claims)
    assert table_of(Llm(broken=("judge",)))[0] is None


def test_only_values_of_the_same_sentence_are_marked_as_comparable():
    """目的: 条件の違う値どうしに「いちばん良い」の色を付けない。根拠: 別の容量の重さを比べて誤読させる。対象: fill の attributes。評価: 同じ文に両方の値がある重さだけが、小さいほど良い。"""
    made, _, _ = table_of()
    assert {a["name"]: a["compare"] for a in made["attributes"]} == {"価格": "neutral", "寿命": "neutral", "重さ": "lower_better"}


# ---- 勧め ----

def test_advice_is_written_only_from_comparable_values():
    """目的: 言えないことを勧めない。根拠: 「長く使うなら全固体」と誤って勧めた。対象: advise。
    評価: 条件のそろう重さからの 1 行は残り、表に無い数値の行は落ちる。そろう値が無ければ、LLM に聞きもしない。"""
    llm = Llm(advice="- 軽さを大事にするならヒーター式の乾燥機。容量 9kg で 38kg と 52kg [1]\n- 長く使うならヒートポンプ乾燥機。寿命は 15 年 [1]\n- 安さならヒーター式 [2]")
    assert table_of(llm)[1] == "- 軽さを大事にするならヒーター式の乾燥機。容量 9kg で 38kg と 52kg[1]"
    apart = Llm({"重さ": "1.1 | B | 38kg | 容量 9kg | 製品"})
    assert table_of(apart)[1] == "" and apart.count("advise") == 0


# ---- 集める ----

def test_missing_cells_become_a_few_queries_for_the_second_round():
    """目的: 足りない対象と項目だけを、少ない本数で調べ足す。根拠: 検索は短い間に約 10 本で断られる。対象: missing。評価: 足りない多い対象が先で、上限の数を超えない。"""
    frame = asyncio.run(rcmp.scope(QUERY, SOURCES, Llm(), 8))
    asks = rcmp.missing(frame, SOURCES, 4)
    assert [q for q, _ in asks] == [f"{HEATER} 価格 寿命 重さ", f"{HEAT} 価格"] and len(rcmp.missing(frame, SOURCES, 1)) == 1


# ---- 1 本の流れの中で ----

def deep(shape_="auto", *, allowed=True, sources=("web",), local=False):
    """run_deep_research を偽物で通す。返り値 (結果, 使った検索語, 進捗の段)。"""
    llm, searched, phases = Llm(advice="- 軽さならヒーター式の乾燥機。38kg と 52kg [1]"), [], []

    async def complete(messages, *, max_tokens, response_format=None, **_):
        name, system, user = (response_format or {}).get("name"), messages[0]["content"], messages[-1]["content"]
        if name == "compare_scope" or system in (rj.SYSTEM, rcmp.FILL_SYSTEM, rcmp.ADVISE_SYSTEM):
            if system == rcmp.FILL_SYSTEM:      # 選ばれた資料の並びは流れが決めるので、文を見て答える
                item = re.search(r"比べる項目: (\S+?)(?:（|\n)", user).group(1)
                weight = re.search(r"\[(\d+\.\d+)\] 容量 9kg", user)
                llm.rows[item] = "\n".join(f"{weight.group(1)} | {mark} | {value} | 容量 9kg | 製品" for mark, value in (("A", "52kg"), ("B", "38kg"))) if item == "重さ" and weight else "なし"
            if system == rcmp.ADVISE_SYSTEM:
                llm.advice = "- 軽さならヒーター式の乾燥機。38kg と 52kg " + re.search(r"\[\d+\]", user).group(0)
            return await llm(messages, max_tokens=max_tokens, response_format=response_format)
        if name == "research_outline":
            names = ["価格の相場", "寿命の目安", "重さと設置", "電気代", "手入れ", "選び方"]
            return json.dumps({"premises": [], "kinds": ["general"], "ja": ["乾燥機 比較", "衣類乾燥 方式"], "en": ["heat pump dryer comparison", "vented dryer cost"], "phrases": ["heat pump dryer"],
                               "aspects": [{"name": n, "query": f"乾燥機 {n}"} for n in names]}, ensure_ascii=False)
        if name == "research_discovery":
            return json.dumps({"words": [], "gaps": [{"aspect": 4, "query": "乾燥機 電気代 実測"}]}, ensure_ascii=False)
        if "4〜7" in user:
            return "- 乾燥機は、方式で重さが違う。[1]"
        points = re.findall(r"^\[(\d+\.\d+)\] (.+)$", user, re.M)
        return "\n".join(f"{p} {text[:60]}" for p, text in points[:4]) or "- なし"

    async def web(query, limit, *_, **__):
        searched.append(query)
        return [{"title": s["title"], "url": s["url"], "snippet": s["snippet"]} for s in SOURCES]

    async def nothing(*_, **__):
        return []

    async def special(kind, query, limit):
        searched.append(f"{kind}:{query}")
        return [{**s, "source": "RAG", "kind": "document"} for s in SOURCES]

    async def page(url, limit):
        return next(s["snippet"] for s in SOURCES if s["url"] == url)

    out = asyncio.run(run_deep_research(
        QUERY, complete=complete, web_search=web, academic_search=nothing, specialized_search=special, page_fetch=page, budget=rbud.choose("standard", shape_, local=local),
        requested_source_types=list(sources), compare_allowed=allowed, progress=lambda phase, label, n, details: phases.append(phase)))
    return out, searched, phases


def test_auto_only_suggests_and_makes_no_table_or_graph():
    """目的: 「自動」は勧めるだけ。根拠: 利用者が形を選ぶ決まり。とことん＋自動でも古い「掘る」段が動き、的外れの検索を 20 本近く投げていた（2026-12-25）。
    対象: research_flow・research_budget.TABLE。評価: 表も図も作らず、勧めの知らせが出る。自動の量の表は、対象も図の言葉も 0。"""
    out, _, phases = deep()
    assert out["comparison"] is None and out["dig_graph"] is None and "compare_suggest" in phases and "比べる（表）" not in out["report"]
    assert all(rbud.choose(level).entities == rbud.choose(level).concepts == 0 for level in ("standard", "thorough"))


def test_table_sits_after_the_conclusion_and_adds_no_extra_searches():
    """目的: 表を先に読める所へ置き、検索の本数を増やさない。根拠: 前の作りは表のために 20 本を足した。対象: research_flow。
    評価: 表は結論のすぐ後ろで、2 周目に表の質問が混ざり、検索の本数は「自動」と同じ枠の中。"""
    out, searched, _ = deep("table")
    heads = re.findall(r"^## (.+)$", out["report"], re.M)
    assert heads[heads.index("結論") + 1] == "比べる（表）" and "### 用途別のおすすめ" in out["report"]
    assert values(out["comparison"]["cells"][HEATER]["重さ"]) == ["38kg（容量 9kg）"] and out["research"]["compare"]["ran"] is True
    assert any(q.startswith(HEATER) for q in searched) and len(searched) <= 12 + 6
    n = out["comparison"]["cells"][HEATER]["重さ"]["source_key"]
    assert f"38kg（容量 9kg）[{n}]" in out["report"] and out["sources"][int(n) - 1]["url"] == "https://a.example/1"


def test_protected_research_makes_the_table_without_going_outside():
    """目的: 外へ出ない約束を守る。根拠: 守る資料・秘密の会話の決まり（compare_allowed）。対象: research_flow。評価: Web を 1 度も引かず、表の質問も足さず、手元の資料から表を作る。"""
    out, searched, _ = deep("table", allowed=False, sources=("rag",), local=True)
    assert searched and all(q.startswith("rag:") for q in searched) and not any(q.startswith(f"rag:{HEATER} 価格") for q in searched)
    assert values(out["comparison"]["cells"][HEAT]["重さ"]) == ["52kg（容量 9kg）"]
