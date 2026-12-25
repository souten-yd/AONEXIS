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
from app.workflows import research_sources as rs
from app.workflows.research_check import Checker
from app.workflows.research_sentences import Shelf
from tests.research_fakes import FakeLlm, FakeWeb, outside, research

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
        assert [t.name for t in frame.things] == ["家庭用のヒートポンプ乾燥機", "ヒーター式の乾燥機"] and frame.things[0].words[1] == "ヒートポンプ" and [i.name for i in frame.items] == ["価格", "寿命", "重さ"]
        assert "円" in frame.items[0].units and "kg" in frame.items[2].units and bool(frame.failed) == bool(llm.broken)


def test_a_named_thing_takes_the_ways_of_writing_of_the_nearest_answer():
    """目的: 問いの名前と LLM の名前が少し違っても、別名を失わない。根拠: 「全固体電池のポータブル電源」と答えたため別名が落ち、その行が全部「見当たらず」になった（2026-12-25 の実測）。
    対象: scope。評価: 行の名前は問いのままで、別名は近い方から来る。取り違えない。"""
    llm = Llm(scope={**SCOPE, "things": [{"name": "リン酸鉄のポータブル電源", "words": ["LFP"]}, {"name": "全固体電池のポータブル電源", "words": ["Solid-state"]}]})
    solid, iron = asyncio.run(rcmp.scope("家庭用の全固体電池ポータブル電源と、リン酸鉄リチウムのポータブル電源を、価格・寿命・重さで比べて", SOURCES, llm, 8)).things
    assert (solid.name, iron.name) == ("家庭用の全固体電池ポータブル電源", "リン酸鉄リチウムのポータブル電源")
    assert {"全固体電池", "Solid-state"} <= set(solid.words) and {"リン酸鉄リチウム", "LFP"} <= set(iron.words) and "LFP" not in solid.words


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
    cells = made["cells"][HEAT]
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
    ("2.1 | A | 198,000円 | 機種 P9 の部品 | 製品", "部品だけの値"), ("9.9 | A | 198,000円 | 機種 P9 | 製品", "見せていない文"), ("3.1 | A | 88,000円 | 本体 | 製品", "似た別の物も挙げる題名だけが手がかり"),
])
def test_a_value_that_cannot_be_pinned_to_its_sentence_is_dropped(row, why):
    """目的: 指した文で確かめられない値を表に入れない。根拠: 依頼「値がその文に実際に書いてあることをコードで確かめる」。対象: read_values。評価: why のどれでも、値が 1 つも残らない。"""
    frame = asyncio.run(rcmp.scope(QUERY, SOURCES, Llm(), 8))
    finder = rcmp.Finder(Shelf(SOURCES), frame)
    shown = {(n, s) for n in range(1, 5) for s in range(1, len(finder.shelf.sentences(n)) + 1)}
    assert rcmp.read_values(row, frame.items[0], finder, shown) == [], why


def test_a_product_of_another_kind_is_not_a_value_of_the_thing():
    """目的: 電気自動車や電池の一般論の値を、家庭用の電源の値にしない。根拠: 全固体の電源の寿命に、電動バイクの 100,000 回が入った（2026-12-25 の実測）。対象: Finder.fits・read_values・Scope.sort。
    評価: 対象の名前に共通する種類（乾燥機）の話でない資料の製品の値は落ちる。引き合いに出した「一般的な」物の値も落ちる。名前が種類を言わない対象（MySQL と PostgreSQL）では絞らない。"""
    pages = [*SOURCES, {"title": "ヒートポンプ式の給湯の装置", "url": "https://e.example/5", "snippet": "ヒートポンプ式の大型の装置 Z1 は、工場の配管につないで使い、寿命は 90 年と書かれている。設置には、専門の業者による工事と、毎年の点検が必ず要るとされている。"},
             {"title": "乾燥機の寿命", "url": "https://f.example/6", "snippet": "ヒートポンプ式の乾燥機の寿命は約 7 年で、一般的な扇風機の寿命は約 3 年と言われている。使い方と手入れの回数で変わるため、買い替えの前に、音と乾き方の変化も見ておくとよい。"}]
    rows = "5.1 | A | 90 年 | 大型の装置 Z1 | 製品\n6.1 | A | 約 3 年 | 一般的な扇風機 | 製品\n6.1 | A | 約 7 年 | 乾燥機 | 製品"
    made, _, _ = table_of(Llm({"寿命": rows}), pages)
    assert [v.split("（")[0] for v in values(made["cells"][HEAT]["寿命"])] == ["約 7 年"]
    frame = asyncio.run(rcmp.scope("MySQL と PostgreSQL の違い", pages, Llm(scope={**SCOPE, "sort": ["乾燥機"]}), 8))
    assert frame.sort == () and rcmp.Finder(Shelf(pages), frame).sort is None
    wide = asyncio.run(rcmp.scope(QUERY, pages, Llm(scope={**SCOPE, "sort": ["乾燥機", "clothes dryer", "heater"]}), 8))
    assert wide.sort == ("乾燥機", "clothes dryer")      # はっきりした呼び方があれば、部品にも使う広い 1 語では探さない


def test_a_general_value_called_research_by_the_llm_is_still_compared():
    """目的: いちばん比べやすい値（同じ容量の両方の重さ）を捨てない。根拠: 選び方の記事の「1,000Wh なら 7.5kg と 11.5kg」を LLM が研究の値と答え、機種ごとのばらばらな重さだけが残った（2026-12-25 の実測）。対象: Finder.tried_only・read_values。
    評価: 売り物の話の資料で、試作とも実験とも書いていなければ、目安として並ぶ。試作と書いてある値は、研究の値のまま。"""
    made, _, _ = table_of(Llm({"重さ": ROWS["重さ"].replace("製品", "研究")}))
    assert values(made["cells"][HEAT]["重さ"]) == ["52kg（容量 9kg）"] and {a["name"]: a["compare"] for a in made["attributes"]}["重さ"] == "lower_better"
    assert values(table_of(Llm({"寿命": ROWS["寿命"].splitlines()[1]}))[0]["cells"][HEAT]["寿命"]) == ["2 年（研究の値、試作の圧縮機）"]


def test_a_value_of_the_next_row_is_not_taken_for_the_product():
    """目的: 隣の行の製品の値を取り違えない。根拠: 表の行が 1 つの文につながった資料で、前の行の ¥83,400 が次の行の製品の値として返ってきた（2026-12-25 の実測）。対象: _same_row・read_values。
    評価: 行の切れ目をはさんだ値と名前の組は落ち、同じ行の組は残る。行の切れ目の無い文では落とさない。"""
    page = {"title": "ヒートポンプ乾燥機の一覧", "url": "https://g.example/7", "snippet": "この一覧のヒートポンプ乾燥機は、店頭の表示を毎月まとめ直した物で、値段は税込みで書いてある。\n"
            "| 機種 K3 | 6kg | 83,400円 | | 機種 K5 | 8kg | 108,900円 |"}
    finder = rcmp.Finder(Shelf([page]), asyncio.run(rcmp.scope(QUERY, [page], Llm(), 8)))
    point = next((1, s) for s in range(1, 9) if "83,400" in finder.shelf.text(1, s))
    rows = "\n".join(f"{point[0]}.{point[1]} | A | {value} | 機種 {name} | 製品" for value, name in (("83,400円", "K5"), ("83,400円", "K3"), ("108,900円", "K5")))
    assert [v.shown() for v in rcmp.read_values(rows, finder.scope.items[0], finder, {point})] == ["83,400円（機種 K3）", "108,900円（機種 K5）"]
    assert rcmp._same_row("52kg", "容量 9kg", PAGES[0][2])


def test_a_condition_written_in_the_heading_of_the_table_counts_as_evidence():
    """目的: 見出しに条件がある表の値を捨てない。根拠: 「£850 – £1,200（1kWh Unit）」が、判定係が値の行だけを挙げたため「1kWh が根拠の文に無い」と下げられ、マスが空になった（2026-12-25 の実測）。
    対象: research_shape.confirm。評価: 離れた見出しの条件ごと値が残る。判定係が「一部だけ」と答えた値は残さない。"""
    page = {"title": "乾燥機の相場", "url": "https://h.example/8", "snippet": "| 方式 | 6kg の機種 | 9kg の機種 |\n| --- | --- | --- |\n| ガス式の乾燥機 | 120,000円 | 140,000円 |\n| 除湿式の乾燥機 | 90,000円 | 110,000円 |\n"
            "| ヒートポンプ乾燥機 | 150,000円 | 190,000円 |\n\nこの相場は、販売店の表示をもとに、編集部が毎月まとめ直しています。"}
    shelf = Shelf([page])
    spot = next(s for s in range(1, 9) if "190,000" in shelf.text(1, s))
    rows = {"価格": f"1.{spot} | A | 190,000円 | 9kg の機種 | 製品", "寿命": "なし", "重さ": "なし"}
    assert values(table_of(Llm(rows), [page])[0]["cells"][HEAT]["価格"]) == ["190,000円（9kg の機種）"]
    assert table_of(Llm(rows, judge=lambda text: "P"), [page])[0] is None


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

class Flow(FakeLlm):
    """流れ全体の偽の LLM に、表の段の返事を足した物。選ばれた資料の並びは流れが決めるので、値は文を見て答える。"""

    async def __call__(self, messages, *, max_tokens, response_format=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        if (response_format or {}).get("name") == "compare_scope":
            return json.dumps(SCOPE, ensure_ascii=False)
        if system == rcmp.FILL_SYSTEM:
            at = re.search(r"\[(\d+\.\d+)\] 容量 9kg", user)
            return f"{at[1]} | A | 52kg | 容量 9kg | 製品\n{at[1]} | B | 38kg | 容量 9kg | 製品" if at and "比べる項目: 重さ" in user else "なし"
        if system == rcmp.ADVISE_SYSTEM:
            return "- 軽さならヒーター式の乾燥機。38kg と 52kg " + re.search(r"\[\d+\]", user)[0]
        return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)


class Shops(FakeWeb):
    """どの検索にも、上の 4 つのページを返す。"""

    async def search(self, query, limit):
        self.queries.append(query)
        return [dict(s) for s in SOURCES][:limit]


async def _own_documents(kind, query, limit):
    return [{**s, "source": "RAG", "kind": "document"} for s in SOURCES]


def deep(shape_="auto", *, level="standard", protected=False):
    """調査を 1 本、最後まで通す（表の段を含む）。protected は、手元の資料だけの調べ（外へ出たら落ちる）。"""
    web = Shops(page=lambda url: next(s["snippet"] for s in SOURCES if s["url"] == url))
    more = {"requested_source_types": ["rag"], "specialized_search": _own_documents, "web_search": outside, "page_fetch": outside, "compare_allowed": False} if protected else {}
    return research(QUERY, llm=Flow(), web=web, budget=rbud.choose(level, shape_, local=protected), **more)


def test_auto_only_suggests_and_makes_no_table_or_graph():
    """目的: 「自動」は勧めるだけ。根拠: 利用者が形を選ぶ決まり。とことん＋自動でも古い「掘る」段が動き、的外れの検索を 20 本近く投げていた（2026-12-25）。
    対象: research_flow・research_budget。評価: どちらの深さでも表も図も作らず、勧めの知らせが出る。"""
    for level in ("standard", "thorough"):
        out = deep(level=level)
        assert out.result["comparison"] is None and out.result["dig_graph"] is None and rcmp.SECTION not in out.report
        assert "compare_suggest" in [phase for phase, _, _ in out.events] and out.research["budget"]["suggested"] == "table"


def test_table_sits_after_the_conclusion_and_adds_no_extra_searches():
    """目的: 表を先に読める所へ置き、検索の本数を増やさない。根拠: 前の作りは表のために 20 本を足した。対象: research_flow・missing。
    評価: 表は結論のすぐ後ろ。2 周目に表の質問が混ざり、検索の本数は 2 周の枠を超えない。値の出典は、報告の資料の番号で引ける。"""
    out = deep("table")
    heads = re.findall(r"^## (.+)$", out.report, re.M)
    assert heads[heads.index("結論") + 1] == rcmp.SECTION and "### 用途別のおすすめ" in out.report
    cell = out.result["comparison"]["cells"][HEATER]["重さ"]
    assert values(cell) == ["38kg（容量 9kg）"] and f"38kg（容量 9kg）[{cell['source_key']}]" in out.report
    assert out.result["sources"][int(cell["source_key"]) - 1]["url"] == "https://a.example/1" and out.research["compare"]["ran"] is True
    assert any(q.startswith(HEATER) for q in out.web.queries) and len(out.web.queries) <= sum(rs.WEB_ROOM)


def test_protected_research_makes_the_table_without_going_outside():
    """目的: 外へ出ない約束を守る。根拠: 守る資料・秘密の会話の決まり（compare_allowed）。対象: research_flow。評価: Web の検索も取得も 1 度も呼ばず、手元の資料から表を作る。"""
    out = deep("table", protected=True)
    assert values(out.result["comparison"]["cells"][HEAT]["重さ"]) == ["52kg（容量 9kg）"] and out.web.queries == [] == out.web.pages
    assert not any(q.startswith(HEATER) for q in (s["query"] for s in out.result["sources"]))
