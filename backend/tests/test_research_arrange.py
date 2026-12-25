"""書けた一覧を整える段（同じ事実を寄せる・役に立たない行を外す・観点を移す）と、「分からない事と次に掘る所」の決まりの試験。LLM は偽物。

目的: (1) 返事の番号だけを読み、壊れた返事・外しすぎの返事では一覧を変えないこと。(2) 残す行に無い数値を持つ行は寄せないこと（情報を減らさない）。
(3) 寄せた行の出典は、その資料の文が残す文を支えると確かめられたときだけ付き、確かめられなければ元の行が残ること。(4) 照合の回数が、寄せないときより増えないこと。
(5) 結論は確かめた行をそのまま置くこと。(6) 一覧に無い数値・名前の項目、観点の名前の言い換えだけの項目、資料に答えのある項目を章に載せないこと。
根拠: 2026-12-25 の統合した流れの実測。1 資料 1 行にしたため「DR 補助金は上限 60 万円で 5/29 に終了」が 4 つの観点に並び、結論が全部〔単独の出典〕になり、
「〇〇について、この一覧では分からなかった」だけの項目が出た。
対象: file:backend/app/workflows/research_arrange.py, file:backend/app/workflows/research_next.py, file:backend/app/workflows/research_conclude.py, file:backend/app/workflows/research_check.py, file:backend/app/workflows/research_broad.py
評価: 上の 1 つでも破れると落ちる。
"""
import asyncio
import re

import pytest

from app.workflows import deep_research as dr
from app.workflows import research_arrange as ra
from app.workflows import research_broad as rb
from app.workflows import research_check as rc
from app.workflows import research_conclude as rcc
from app.workflows import research_judge as rj
from app.workflows import research_next as rnext


def run(coro):
    return asyncio.run(coro)


# ---- 返事を読む ----

def test_the_reply_is_read_as_row_numbers_only():
    assert ra.read("同じ 4=17=32, 5=9\n違う 8,21\n外す なし\n移す なし", 40, 4) == ra.Changes(same=[[3, 16, 31], [4, 8]], differ=[[7, 20]])
    got = ra.read("同じ 4=17=32\n- 同じ: ５＝９\n違う 8=21\n外す 6,19\n移す 12>C\n移す: 3→A, 40>Z\n説明: 4 行目は大事です。", 40, 4)
    assert got.same == [[3, 16, 31], [4, 8]] and got.differ == [[7, 20]] and got.drop == [5, 18] and got.move == {11: 2, 2: 0}


@pytest.mark.parametrize("reply", ["", "申し訳ありませんが、お答えできません。", '{"same": [[1, 2]]}', "同じ 90=91\n外す 77\n移す 5>Q", "外す 1,2,3,4,5,6,7,8,9"])
def test_a_broken_or_too_eager_reply_changes_nothing(reply):
    """読めない返事・範囲の外の番号・一覧の 2 割を超えて外せという返事は使わない（行を落としすぎると、集めた資料が報告から消える）。"""
    assert ra.read(reply, 20, 4) == ra.Changes()


def test_a_row_is_kept_when_joining_would_lose_its_figures():
    texts = ["国の補助金は上限60万円で、2026年5月29日に終了した。", "補助金は2026年5月29日に終了した。", "1申請あたり上限は60万円である。", "補助の単価は1kWhあたり3.45万円である。", "上限は60万円である。"]
    assert ra.keepers([1, 0, 2, 3, 4], texts) == [(0, [1, 2, 4])]
    assert ra.keepers([1, 3], texts) == []


# ---- 寄せる: 資料ごとに確かめる ----

FACT = "国の家庭用蓄電池の補助金は、上限60万円で2026年5月29日に受付を終えた。"
PAGES = [f"{FACT}詳しい条件は公募の要領にある。", "上限60万円の国の補助は、予算に達したため2026年5月29日で締め切られた。", "国の補助金は上限60万円である。いつまで受け付けるかは書かれていない。",
         "都の助成は1kWhあたり10万円である。", "工事費を含む相場は110万円から260万円である。", "工事費を含む相場は80万円から200万円である。",
         "用語集のリンクはこちらにある。", "蓄電池の保証は10年から15年である。", "国の目標価格は1kWhあたり7万円である。"]
SOURCES = [{"title": f"資料{i}", "url": f"https://s{i}.test/", "source": "web", "snippet": text + "このページでは、ほかの話題も順に説明している。" * 3} for i, text in enumerate(PAGES, 1)]
ROWS = [FACT, "国の補助金は2026年5月29日に予算に達して終了した。", "国の補助金の上限は60万円である。", *(p.split("。")[0] + "。" for p in PAGES[3:])]


class Llm:
    """観点は資料 1〜5 と 6〜9 の 2 つ。refuse の資料は、FACT を支えないと答える。"""

    def __init__(self, arrange="", refuse=(), conclusion=None, unknown="", rows=ROWS, found="1 なし"):
        self.rows, self.found = rows, found
        self.arrange, self.refuse, self.asked, self.seen = arrange, refuse, [], {}
        self.conclusion = conclusion or "1, 2"
        self.unknown = unknown or "### 分からない事\n- 工事費を含む相場は、110万円からとする資料と80万円からとする資料がある。どちらも容量が書かれていない。[5][6]\n\n### 次に掘る所\n- 2026年に設置した家庭の見積もり額を、容量ごとに比べる"

    async def __call__(self, messages, *, max_tokens, response_format=None):
        system, user = messages[0]["content"], messages[-1]["content"]
        if "根拠の検査係" in system:
            rows = []
            for part in re.split(r"(?m)^(?=主張 \d+: )", user):
                if m := re.match(r"主張 (\d+): (.*)", part):
                    point = re.search(r"(?m)^\[((\d+)\.\d+)\]", part)
                    self.asked.append((m.group(2), int(point.group(2))))
                    rows.append(f"{m.group(1)} {'P' if m.group(2) == FACT and int(point.group(2)) in self.refuse else 'S'} {point.group(1)}")
            return "\n".join(rows)
        kind = "seek" if "資料を引き直す係" in system else "arrange" if "一覧を整える" in system else "list" if "\n観点: " in user else "next" if rnext.NEXT_HEAD in user else "conclusion"
        self.seen[kind] = user
        if kind == "list":
            return "\n".join(f"{n}.1 {self.rows[int(n) - 1]}" for n in re.findall(r"(?m)^\[(\d+)\] \(", user))
        return {"arrange": self.arrange, "next": self.unknown, "conclusion": self.conclusion, "seek": self.found}[kind]


def write(llm, *, judged=True, parallel=1, chapter=None, asked=()):
    async def go():
        checker = rc.Checker(SOURCES, llm, parallel=parallel) if judged else None
        plan = dr.DeepPlan(objective="o", sub_questions=["補助", "価格"], search_queries=["補助金", "価格"], intent={"asked": list(asked)})
        report, metrics = await rb.write("家庭用蓄電池の補助と価格", plan, SOURCES, dr.DeepAssessment(), [], llm, clock=rb.Clock(0, 0), full_chars=900, max_context_chars=90_000,
                                         checker=checker, groups=[rb.Group("補助", [1, 2, 3, 4, 5]), rb.Group("価格", [6, 7, 8, 9], chapter=chapter)])
        return report, metrics, checker
    return run(go())


@pytest.mark.parametrize("parallel", [1, 8])
def test_the_same_fact_becomes_one_row_with_the_sources_that_back_it(parallel):
    """資料 2 は残す文を支えるので出典に足し、行は消える。資料 3 は支えない（終わった日が書かれていない）ので、元の行のまま残る。"""
    llm = Llm("同じ 1=2=3\n外す 7\n移す 5>B\n違う 5=6", refuse=(3,))
    report, metrics, checker = write(llm, parallel=parallel)
    listing = report.split("## 観点ごとの一覧")[1].split("## 分からない事")[0]
    assert f"- {FACT}[1][2]" in listing and ROWS[1] not in report and f"- {ROWS[2]}[3]" in listing
    assert "用語集" not in report and metrics["arranged"]["dropped"] == [ROWS[6]]
    assert listing.index("### 価格") < listing.index("相場は110万円")                                            # 移した行
    assert {k: metrics["arranged"][k] for k in ("joined", "moved", "differ", "failed")} == {"joined": 1, "moved": 1, "differ": 1, "failed": ""}
    assert all(c["verdict"] == "supported" for c in checker.claims) and len([c for c in checker.claims if not c["lead"]]) == 7      # 外した行・寄せた行は、主張にも数えない
    lead = [c["text"] for c in checker.claims if c["lead"]]
    assert len(lead) == len(set(lead)) <= rcc.FEW                                                                    # 同じ事の繰り返しは置かない


def test_rows_that_explain_a_new_word_are_not_left_out():
    """新しい言葉の章の行は、「外す」に挙がっても残す。問いに直には答えないので挙がりやすく、言葉の説明が消えていた（2026-12-25 の実走。MCP の定義の行）。観点の行は外す。"""
    report, metrics, _ = write(Llm("外す 4(ア), 7(ウ)"), chapter=lambda claims, line: "\n".join(map(line, claims)))
    assert ROWS[6] in report.split("## 価格")[1].split("## 観点ごとの一覧")[0] and metrics["arranged"]["dropped"] == [ROWS[3]] and ROWS[3] not in report


def test_joining_does_not_ask_more_than_checking_every_row():
    """枠が 1 つのとき、寄せる行は「残す文をその資料が支えるか」だけを聞き、自分の文は聞かない。外す行は聞かない。"""
    plain, joined = Llm("変えません"), Llm("同じ 1=2=3\n外す 7")
    write(plain)
    write(joined)
    assert len(joined.asked) <= len(plain.asked) and (FACT, 2) in joined.asked and (ROWS[1], 2) not in joined.asked


def test_a_kept_row_that_turns_out_wrong_does_not_take_the_others_with_it():
    class Wrong(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            text = await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)
            if "根拠の検査係" not in messages[0]["content"]:
                return text
            facts = [m.group(1) for part in re.split(r"(?m)^(?=主張 \d+: )", messages[-1]["content"]) if (m := re.match(rf"主張 (\d+): {re.escape(FACT)}(?s:.*)\[1\.1\]", part))]
            return re.sub(r"(?m)^(\d+) S", lambda m: f"{m.group(1)} C" if m.group(1) in facts else m.group(0), text)

    global SOURCES
    kept = SOURCES[0]["snippet"]
    SOURCES[0]["snippet"] = "補助金の話は別のページに移した。" * 6      # 決まりでは通らず、LLM が食い違うと答える
    try:
        report, _, checker = write(Wrong("同じ 1=2"))
    finally:
        SOURCES[0]["snippet"] = kept
    assert ROWS[1] in report and next(c for c in checker.claims if c["text"] == ROWS[1])["verdict"] == "supported"


def test_without_checking_only_copies_are_joined():
    """照合をしない調査では、残す文が相手の資料の文だけで言い切れるときだけ寄せる（推し量って出典を付けない）。"""
    report, metrics, _ = write(Llm("同じ 1=2=3"), judged=False)
    assert f"- {FACT}[1]\n" in report and ROWS[1] in report and ROWS[2] in report and metrics["arranged"]["joined"] == 0


# ---- 結論 ----

def test_the_conclusion_is_made_of_checked_rows_as_they_are():
    """選んだ行が、文も出典もそのまま結論に置かれ、照合の結果も同じになる（以前は LLM が書き直し、値・条件・出典が落ちた。2026-12-25 の伏せた採点で「結論が選別になっていない」）。"""
    llm = Llm("同じ 1=2", conclusion="4, 1")
    report, _, checker = write(llm)
    listing = llm.seen["conclusion"].split("観点ごとの一覧:\n")[1]
    assert f"1 {FACT}（資料 2 件）" in listing and listing.startswith("### 補助\n1 ") and ROWS[1] not in listing
    chosen = re.search(r"(?m)^4 (.*)$", listing).group(1)
    assert report.startswith("## 結論\n\n- " + chosen) and f"- {FACT}[1][2]" in report.split("## 観点ごとの一覧")[0]
    lead = [c for c in checker.claims if c["lead"]]
    assert {c["verdict"] for c in lead} == {"supported"} and 2 <= len(lead) <= rcc.FEW and all(c["dup_of"] for c in lead) and not any(FACT == t for t, _ in llm.asked[len(ROWS):])
    out = run(checker.finish(report, missing_sections=[]))
    assert f"- {FACT}[1][2]" in out["report"].split("## 観点ごとの一覧")[0]      # 引用を直す段でも外れない


ANSWER = "工事費を含む相場は、110万円から260万円とする資料と、80万円から200万円とする資料がある。"


@pytest.mark.parametrize("told,first", [("1 はい", f"- {ANSWER}[5][6]"), ("1 いいえ", f"- {ROWS[4]}[5]"), ("", f"- {ROWS[4]}[5]"), ("答えられません。", f"- {ROWS[4]}[5]")])
def test_an_answer_made_from_rows_is_shown_only_when_the_rows_say_all_of_it(told, first):
    """目的: 結論が、選んだ行の写しだけでなく、行をつないだ「問いへの答え」になること。行だけで言い切れない答えは出さないこと。
    根拠: 写しだけの結論は「どちらを選ぶか」「違いは何か」に答えず、前の版より役に立たなかった（2026-12-25、初めての問い 3 つを読み比べて）。
    対象: research_broad.write・research_conclude.answers / proved・Checker.compose。評価: 「はい」と確かめた答えは、使った行の出典を全部付けて先頭に置く。それ以外は、使おうとした行をそのまま置く。"""
    class Judge(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            if "答えごとに" in messages[0]["content"]:
                self.seen["check"] = messages[-1]["content"]
                return told
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)

    llm = Judge("変えません", conclusion=f"答え 5, 6: {ANSWER}\n行 4")
    report, metrics, checker = write(llm)
    lines = report.split("## 観点ごとの一覧")[0].splitlines()[2:]
    assert lines[0] == first and f"- {ROWS[3]}[4]" in lines and llm.seen["check"].startswith(f"答え 1: {ANSWER}\n- {ROWS[4]}\n- {ROWS[5]}")
    assert metrics["arranged"]["unproved"] == ([] if told == "1 はい" else [ANSWER])
    out = run(checker.finish(report, missing_sections=[]))
    assert first in out["report"].split("## 観点ごとの一覧")[0]


def test_an_answer_with_a_figure_the_rows_do_not_have_is_never_shown():
    rows = [{"text": t} for t in ROWS]
    for text, shown in {"相場は110万円から300万円である。": [], "相場は2019年に110万円である。": [], "相場は110万円からで、1 つの目安になる。": [0]}.items():
        assert rcc.proved("1 はい", rcc.answers(f"答え 5: {text}", rows), rows) == shown
    assert rcc.answers("答え 99: 相場は分からないので調べる。", rows) == []
    assert rcc.answers("答え 5、6： 相場は（工事費を含めて）110万円から260万円である。\n行 4", rows) == [("相場は（工事費を含めて）110万円から260万円である。", [4, 5])]
    assert rcc.proved("答え 1: はい\n2 いいえ\n3：はい", [("相場は名前だけの答え", [0])] * 4, rows) == [0, 2]


def test_the_question_s_own_items_are_put_to_the_writer_of_the_conclusion():
    assert "1 効果の違い\n2 費用の違い\n" in rcc.prompt("違いは？", [], [], ["効果の違い", "費用の違い"]) and "聞いているのは次の事" not in rcc.prompt("違いは？", [], [])


def test_what_the_list_cannot_answer_is_said_and_not_replaced():
    """目的: 聞かれた事の答えが一覧に無いとき、近い話で埋めずに、無いと言う。
    根拠: 「続かなかった理由」を聞いた問いで、休日の取りにくさや 2030 年の人手の予測が結論に並び、伏せた採点で「半分に答えていない」とされた（2026-12-25）。
    対象: research_conclude.absent・fill・research_broad の結論。評価: 「無し 2」が聞かれた事の名前になって 1 行で出る。見込みの行と、単位の無い数値の行は足さない。"""
    assert rcc.absent("答え 1: ある。\n無し 2、3\n無し 9", 3) == [1, 2] and rcc.absent("答え 2: 効果は無し 2 である。", 3) == []
    row = lambda section, text: {"section": section, "text": text, "verdict": "supported"}      # noqa: E731
    assert rcc.fill([], [row("将来", "2030 年に 187 万人の不足に増える見込みである。"), row("設定", "速くするため m=16 にした。"), row("人数", "在留者は 67,871 人である。")], []) == []
    report, _, _ = write(Llm("変えません", conclusion="無し 1"), asked=["続かなかった理由"])
    assert "> 「続かなかった理由」の答えは、集めた資料には見つかりませんでした。" in report


def test_the_conclusion_is_short_and_a_reply_that_is_not_numbers_is_refused():
    assert rcc.read("12, 3, 27, 8, 19, 4, 5, 6, 7, 9", 30) == [11, 2, 26, 7, 18, 3, 4, 5, 6] and rcc.read("行: 2、1、2、99", 5) == [1, 0]
    for reply in ("", "申し訳ありませんが、選べません。", '{"rows": [1, 2]}', "- 給湯機は 3 割安い。[1]", "```\n```"):
        assert rcc.read(reply, 30) == [], reply


def test_general_remarks_are_not_offered_to_the_conclusion():
    """「〜という手法がある」「〜が重要である」だけの文は、結論に置いても何も分からない。値のある文と、確かめた行が足りないときは残す。"""
    def row(text, verdict="supported"):
        return {"text": text, "verdict": verdict}
    good = [row(f"方式{i}は、同じ精度で{i}倍速い。") for i in range(2, 7)]
    empty = [row("負荷を分ける手法がある。"), row("人の確認を組み込むことが重要である。"), row("この技術は広く用いられている。")]
    kept = [row("3段の保管で 45% 速くする手法がある。"), row("費用は 12 万円である。", "partially_supported")]
    assert rcc.candidates([*empty, *good, *kept]) == [*good, kept[0]]
    assert rcc.candidates([*empty, *good[:2]]) == [*empty, *good[:2]]


# ---- 分からない事・次に掘る所 ----

def test_follow_up_questions_written_without_bullets_are_kept():
    """目的: 「次に掘る所」（画面の「掘る」ボタンの元）が消えないこと。
    根拠: モデルが行頭の「- 」を付けずに並べ、3 本の調査すべてで見出しごと消えた（2026-12-25 実測）。評価: 印が無くても 1 行を 1 項目として載せ、画面へ渡る。"""
    text = f"{rnext.UNKNOWN_HEAD}\n- 相場の幅の理由が、この一覧では分からない。[5]\n\n{rnext.NEXT_HEAD}\n2026年の見積もり額を、容量ごとに比べる。\n2027年の公募の条件を、前の年と比べる。\n"
    out = rnext.chapter(text, query="蓄電池の相場", titles=["価格"], rows=[("相場は110万円である。", [5])], differ=[], thin=[])
    assert rnext.next_questions(out) == ["2026年の見積もり額を、容量ごとに比べる", "2027年の公募の条件を、前の年と比べる"]


BODY = [("相場は80万円から200万円である。", [5]), ("相場は110万円から260万円である。", [6]), ("DR補助金の上限は60万円である。", [1])]


def chapter(text, **kw):
    return rnext.chapter(text, **{"query": "蓄電池の価格", "titles": ["製品の価格", "ROIの測定と評価"], "rows": BODY, "differ": [], "thin": [], **kw})


def test_items_with_unknown_figures_or_names_are_not_put_in_the_chapter():
    text = ("### 分からない事\n- 相場は80万円からとする資料と110万円からとする資料があり、容量が書かれていない。[5][6.2]\n- 相場が300万円になる条件が書かれていない。[5]\n- XYZ補助金の締め切りが、この一覧では分からない。\n"
            "- DR補助金の上限の60万円が、買い替えにも使えるのか分からない。[5]\n\n### 次に掘る所\n- 2027年のDR補助金の公募の時期と条件を、前の年と比べる")
    out = chapter(text)
    assert "容量が書かれていない。（資料 5・6）" in out and "300万円" not in out and "XYZ" not in out
    assert "- DR補助金の上限の60万円が、買い替えにも使えるのか分からない。\n" in out                                      # 番号の付け違いは、番号だけを外す
    assert not re.search(r"\[\d", out) and out.index(rnext.LIST_ONLY) < out.index("- 相場は") and "2027年のDR補助金" in out.split(rnext.NEXT_HEAD)[1]


def test_a_name_in_brackets_is_not_left_at_the_end_of_an_item():
    """「…この一覧には無い[観点の名前]」の印は、どの資料も指さないので消す。文の途中のかぎ括弧と、[17] の番号はそのまま読む。"""
    assert rnext._items("- 保証の年数がこの一覧には無い[蓄電池の保証]\n- 工事の額が違う[価格]。\n- [17] と [45] で額が違う。[17][45]") == [
        "保証の年数がこの一覧には無い", "工事の額が違う。", "[17] と [45] で額が違う。[17][45]"]


def test_items_that_only_restate_an_aspect_are_dropped_and_rules_fill_in():
    text = ("### 分からない事\n- ROIの測定と評価について、この一覧では分からなかった。\n- 製品の価格について、具体的な詳細がこの一覧では分からなかった。\n\n"
            "### 次に掘る所\n- 製品の価格の詳細について調査してください。\n- 2026年に工事まで終えた家庭の支払い額を、容量ごとに比べる")
    out = chapter(text, differ=[[BODY[0], BODY[1]]], thin=[("ROIの測定と評価", 2)])
    assert "分からなかった" not in out and "資料によって書いてあることが違います: 「相場は80万円から200万円である」（資料 5）／「相場は110万円から260万円である」（資料 6）" in out
    assert "「ROIの測定と評価」は、確かめられた項目が 2 件だけです。" in out
    assert rnext.next_questions(out) == ["2026年に工事まで終えた家庭の支払い額を、容量ごとに比べる"]


def test_rows_that_passed_can_be_handed_to_tables_and_graphs():
    """表・図の段が使う取り出し口: 確かめられた一覧の行だけを、移した先の観点の名前と、支える資料ごとの文の番号つきで返す。finish() の前でも後でも同じ。"""
    report, metrics, checker = write(Llm("同じ 1=2=3\n外す 7\n移す 5>B", refuse=(3,)))
    rows = checker.passed()
    assert rows[0] == rc.Passed("補助", FACT, [(1, 1), (2, 1)]) and rc.Passed("価格", ROWS[4], [(5, 1)]) in rows
    assert len(rows) == 7 and not any("用語集" in row.text for row in rows)      # 結論の写し・外した行・寄せて消えた行は入らない
    run(checker.finish(report, missing_sections=[]))
    assert checker.passed() == rows


def test_rows_said_to_be_the_same_are_joined_only_when_they_share_words():
    """関係の無い 11 行を「同じ」と答えた返事が実際にあった。語がほとんど重ならない行は、照合に聞かずにそのまま残す。"""
    texts = ["国の補助金は2026年5月29日に終了した。", "国の補助金の公募は2026年5月に終了した。", "エージェントの記憶は会話の履歴を保つ。"]
    assert ra.keepers([0, 1, 2], texts) == [(0, [1])]


def test_rows_that_cannot_be_joined_are_checked_on_their_own_once():
    """残す行の「上限60万円」を書いていない資料 2 件は寄せず、元の文のまま照合する。残りどうしをもう 1 度寄せる問いは出さない（1 回の調べで約 5 秒かかり、減る行は 1〜2 行だった。2026-12-25）。"""
    ended = "国の補助金は2026年5月29日に予算に達して終了した。"
    pages = [f"{FACT}詳しい条件は公募の要領にある。", f"{ended}次の公募は決まっていない。", "国の補助金は2026年5月29日に予算へ達して受付が終了した。問い合わせの窓口は別にある。"]
    sources = [{"title": f"資料{i}", "url": f"https://s{i}.test/", "source": "web", "snippet": text + "このページでは、ほかの話題も順に説明している。" * 3} for i, text in enumerate(pages, 1)]

    async def judge(messages, *, max_tokens, response_format=None):
        parts = re.split(r"(?m)^(?=主張 \d+: )", messages[-1]["content"])
        rows = [re.match(r"主張 (\d+): (.*)", p) for p in parts]
        return "\n".join(f"{m.group(1)} {'P' if '60万円' in m.group(2) and '60万円' not in p.split(chr(10), 1)[1] else 'S'} {re.search(r'(?m)^.([0-9.]+). ', p.split(chr(10), 2)[2]).group(1)}"
                         for m, p in zip(rows, parts) if m)

    async def go():
        checker = rc.Checker(sources, judge)
        claims = checker.add("補助", [(FACT, [(1, 1)]), (ended, [(2, 1)]), ("国の補助金は2026年5月29日に予算へ達して受付が終了した。", [(3, 1)])], start=False)
        checker.join(claims[0], claims[1:])
        await checker.settle()
        return checker
    checker = run(go())
    assert [(c["cited"], c["verdict"]) for c in checker.claims] == [([1], "supported"), ([2], "supported"), ([3], "supported")] and checker.stats["joined"] == 0


def test_source_numbers_used_as_words_stay_readable():
    """「[5]と[6]とで違う」と書かれた項目から印だけを除くと「ととで違う」になる（実物）。文の中で使った番号は「資料 5」と読める形で残す。"""
    text = f"{rnext.UNKNOWN_HEAD}\n- [5.1]と[6.1]とで、工事費を含む相場の下限が 110万円と80万円とで違う。\n- [5.1]の相場が、どの容量の物か分からない。\n{rnext.NEXT_HEAD}\n- 容量ごとの見積もり額を、2026年の事例で比べる"
    out = rnext.chapter(text, query="蓄電池", titles=["価格"], rows=[(ROWS[4], [5]), (ROWS[5], [6])], differ=[], thin=[])
    assert rnext._spoken("平均は 210万円[45]という話と、12万円[37.2]という話がある。[45][37]") == "平均は 210万円という話と、12万円という話がある。"
    assert "- 資料 5 と資料 6 とで、工事費を含む相場の下限が 110万円と80万円とで違う。" in out and "- 資料 5 の相場が、どの容量の物か分からない。" in out


def test_next_questions_written_without_a_bullet_are_kept():
    """「次に掘る所」の行だけ「- 」を付けずに書く返事が 3 回続き、章と画面の「掘る」の元が消えていた（2026-12-25 の実物）。見出しと引用の行は問いにしない。"""
    asks = ["2026年7月10日から8月8日の太陽光＋蓄電池の設置総額の調査条件を調べる。", "主要6メーカーの補助金込みの実質負担額の比較。"]
    text = f"{rnext.UNKNOWN_HEAD}\n- 相場がどの容量の物か分からない。[5.1]\n\n{rnext.NEXT_HEAD}\n" + "\n".join(asks) + "\n> 補足"
    out = rnext.chapter(text, query="蓄電池", titles=["価格"], rows=[(ROWS[4], [5])], differ=[], thin=[])
    assert out.endswith(f"{rnext.NEXT_HEAD}\n\n" + "\n".join(f"- {a}" for a in asks)) and len(rnext.next_questions(out)) == 2


def test_rows_about_the_same_fact_stand_next_to_each_other():
    """出典を寄せられずに残った行も、残す行のすぐ後に並べる（同じ話が観点をまたいで何度も出るのを防ぐ）。"""
    same = ["国の補助金は2026年5月29日に予算に達して終了した。", "国の補助金の受付は5月29日に終わった。", "国の家庭用蓄電池の補助金は終了した。"]
    other = [*ROWS[3:6], ROWS[7]]
    report, *_ = write(Llm("同じ 1=6=7=8", refuse=range(1, 10), rows=[FACT, *other, *same, ROWS[8]]))
    first, second = _aspects(report)
    assert set(first[:4]) - {FACT} == set(same) and first[4:] == other and second == [ROWS[8]]


@pytest.mark.parametrize("reply", ["移す 6>A, 7>A, 8>A, 9>A", "同じ 1=6=7=8=9"])
def test_an_aspect_is_not_emptied_by_moving_its_rows(reply):
    """全部の行をよそへ移せという返事でも、その観点に行を残す。

    2026-12-25 の実走で「市場の動向」が「この観点で分かったことは、ほかの観点の一覧に載せました」の 1 行だけになった。"""
    same = ["国の補助金は2026年5月29日に予算に達して終了した。", "国の補助金の受付は5月29日に終わった。", "国の家庭用蓄電池の補助金は終了した。", "国の補助金の上限は60万円である。"]
    report, metrics, _ = write(Llm(reply, refuse=range(1, 10), rows=[FACT, *ROWS[3:6], ROWS[7], *same]))
    first, second = _aspects(report)
    assert len(second) == (rb.STAY if "移す" in reply else 4) and set(second) <= set(same) and len(first) + len(second) == 9
    assert "ほかの観点に載せました" not in report


def test_an_aspect_whose_rows_were_all_joined_elsewhere_is_named_in_one_line(monkeypatch):
    """行が全部よそへ寄せられた観点は、見出しごと省き、名前だけを最後に言う（黙って消さず、「見つからなかった」とも書かない）。"""
    said = ["国の補助金は60万円が上限。", "国の補助金は2026年5月29日に終了した。", "国の補助金は終了した。", "国の補助金の上限は60万円。"]
    monkeypatch.setitem(globals(), "SOURCES", [*SOURCES[:5], *({**s, "snippet": PAGES[1] + "このページでは、ほかの話題も順に説明している。" * 3} for s in SOURCES[5:])])
    report, metrics, _ = write(Llm("同じ 1=6=7=8=9", rows=[FACT, *ROWS[3:6], ROWS[7], *said]))
    assert metrics["arranged"]["joined"] == 4 and "### 価格" not in report and rb.NOTHING_LEFT not in report
    assert "> 「価格」で分かったことは、ほかの観点に載せました。" in report.split("## 分からない事")[0]


def test_an_aspect_keeps_its_limit_after_rows_are_moved(monkeypatch):
    """行の上限は、整える段で行を移した後にも効く（2026-12-25 の実走で、移した行が集まって 23 行になった）。入らない行は元の観点に残り、消えない。"""
    monkeypatch.setattr("app.workflows.research_rows.MOST", 6)
    rows = [FACT, *ROWS[3:6], ROWS[7], "国の補助金は2026年5月29日に予算に達して終了した。", "国の補助金の受付は5月29日に終わった。", "国の家庭用蓄電池の補助金は終了した。", ROWS[8]]
    for reply in ("移す 6>A, 7>A, 8>A", "同じ 1=6=7=8"):
        report, *_ = write(Llm(reply, refuse=range(1, 10), rows=rows))
        first, second = _aspects(report)
        assert len(first) == 6 and len(second) == 3 and {*first, *second} == set(rows)


def _aspects(report: str) -> list[list[str]]:
    """観点「補助」と「価格」の行（出典の番号は除く）。"""
    listing = report.split("## 観点ごとの一覧")[1].split("## 分からない事")[0]
    return [[re.sub(r"\[\d+\]", "", line)[2:] for line in part.splitlines() if line.startswith("- ")] for part in listing.split("### 価格")]


def test_a_heading_without_items_is_not_written():
    """根拠: 観点の名前の言い換えだけの返事で、「### 分からない事」の見出しと注記だけが残った（2026-12-25 の実物）。評価: 項目の無い見出しは出さず、集め損ねの知らせは残す。"""
    empty = f"{rnext.UNKNOWN_HEAD}\n- 製品の価格の詳細がこの一覧では分からない[5]\n\n{rnext.NEXT_HEAD}\n"
    out = chapter(empty + "- 2026年に工事まで終えた家庭の支払い額を、容量ごとに比べる")
    assert rnext.UNKNOWN_HEAD not in out and rnext.LIST_ONLY not in out and out.startswith(f"## {rnext.NEXT_TITLE}\n\n{rnext.NEXT_HEAD}\n\n- 2026年")
    none = f"{rnext.UNKNOWN_HEAD}\nなし\n\n{rnext.NEXT_HEAD}\n- なし"
    assert rnext.usable(none) and chapter(none) == ""
    assert chapter(none, lost="> 失敗した検索があります。") == f"## {rnext.NEXT_TITLE}\n\n> 失敗した検索があります。"


def test_an_item_answered_in_its_own_source_is_moved_to_the_row():
    """目的: 資料に書いてあることを「分からない事」に書かないこと。根拠: 「平均 240.6 万円の件数が分からない」と書いた資料の次の文に「22 件」があった（2026-12-25 の採点）。
    評価: 答えは近い行に条件として付き、項目と、対になる「次に掘る所」が消える。答えの無い項目は残る。見せていない文の番号・その文に無い数値の答えは使わない。"""
    unknown = (f"{rnext.UNKNOWN_HEAD}\n- 相場の80万円から200万円に、何が含まれるのか分からない。[6.1]\n- 目標価格の7万円が、いつの物か分からない。[9.1]\n\n"
               f"{rnext.NEXT_HEAD}\n- 相場に含まれる物を、見積もりの内訳で調べる\n- 国の目標価格の年度を、審議会の資料で調べる")
    row = next(r for r in ROWS if "80万円から200" in r)
    at = ROWS.index(row) + 1
    unknown = unknown.replace("[6.1]", f"[{at}.1]")
    told = re.search(r"[^。]+。", SOURCES[at - 1]["snippet"].split("。", 1)[1]).group(0).rstrip("。")
    llm = Llm("変えません", unknown=unknown, found=f"1 あり {at}.2 / {told[:30]}\n2 なし")
    report, *_ = write(llm)
    last = report.split(f"## {rnext.NEXT_TITLE}")[1]
    assert "何が含まれるのか" not in last and "内訳で調べる" not in last and "いつの物か分からない" in last and "年度を、審議会" in last
    assert f"{row.rstrip('。')}（{told[:30]}）。[{at}]" in report and "- 目標価格" not in llm.seen["seek"]
    _, asked = rnext.seek(["相場が分からない。[1.1]", "番号の無い項目。"], [{"points": [(1, 1)]}], shelf := rc.Shelf(SOURCES))
    assert list(asked) == [0] and rnext.found("1 あり 1.1 / 予算に達した", asked, shelf, []) == {0: ((1, 1), "予算に達した")}
    for reply in ("1 あり 99.1 / 22 件の平均", "1 あり 1.1 / 987 件の平均", "1 あり 1.1 / 補助金の上限", "1 なし"):      # 3 つ目は、一覧の行の言い直し
        assert rnext.found(reply, asked, shelf, [(FACT, [1])]) == {}, reply


def test_rows_that_are_never_left_out_do_not_spoil_the_reply():
    """外す行を挙げすぎた返事は使わない。ただし、もともと外さない行（言葉の説明）は数に入れない（54 行のうち 11 行を挙げ、5 行が言葉の説明だった返事を、まるごと捨てていた。2026-12-25）。"""
    reply = "外す 1(ア), 2(ア), 3(ウ), 18(ウ), 19(ウ), 20(ウ)"
    assert ra.read(reply, 20, 3).drop == [] and ra.read(reply, 20, 3, fixed={17, 18, 19}).drop == [0, 1, 2]


def test_what_the_question_is_about_is_shown_to_the_editor():
    assert ra.prompt("相場は？", [("価格", ["あ"])], "家庭が自宅に置く蓄電池").startswith("調査の問い: 相場は？\n対象: 家庭が自宅に置く蓄電池\n") and "対象: " not in ra.prompt("相場は？", [("価格", ["あ"])]).split("一覧:")[0]


def test_restatements_inside_one_aspect_are_joined_even_if_the_reply_missed_them():
    """根拠: 1 つの観点に「損害賠償・対応費用・利益の損失を補償する」の言い換えが 6 行並んだ（2026-12-25 の実走）。「同じ」の挙げ残しと、「A、B、Cの3つ」の 3 が資料に無いという理由で寄らなかった。
    評価: 言い換えは 1 行に寄る。別の数値・別の中身の行と、別の観点の行は寄らない。"""
    texts = ["保険は、損害賠償、事故対応の費用、利益の損失の3つを補償する。", "保険は、損害賠償責任、事故対応費用、利益損失を補償する。", "保険は、損害賠償と事故対応の費用を1億円まで補償する。",
             "保険の加入率は、中小企業で8.2%である。", "保険は、身代金の支払いを補償しない。"]
    cities = ["京都市は、家庭の蓄電池の設置費用を補助する。", "大阪市は、家庭の蓄電池の設置費用を補助する。"]
    assert ra.restated([0, 1], cities) == []
    assert ra.restated([0, 1, 2, 3, 4], texts) == [(0, 1)] and ra.restated([1, 3, 4], texts) == [] and ra.restated([0, 1], texts, keeps={1}) == [(1, 0)]
    assert rj.unseen_figures(texts[0], "賠償責任と対応の費用と逸失利益を補償します。") == [] and rj.unseen_figures("保険は3つの損害を補償する。", "補償します。") == ["3"]


def test_a_missed_restatement_keeps_its_source_only_when_it_backs_the_row():
    rows = [FACT, "国の家庭用蓄電池の補助金は、2026年5月29日に受付を終えた。", *ROWS[2:]]
    for refuse, marks in {(): "[1][2]", (2,): "[1]"}.items():
        report, metrics, _ = write(Llm("変えません", refuse=refuse, rows=rows))
        assert f"- {FACT}{marks}\n" in report and metrics["arranged"]["joined"] == (not refuse) and (rows[1] in report) == bool(refuse)


def test_a_short_conclusion_is_filled_from_the_topics_it_does_not_mention():
    """根拠: 「効果が確かめられている方法はどれか」に、結論が認知行動療法の 2 行だけになり、運動や光の行は本文に埋もれた（2026-12-25 の実物）。
    評価: 触れていない観点の、数値のある行だけが 1 つずつ足され、FEW 行で止まる。足りていれば何も足さない。"""
    row = lambda section, text, verdict="supported": {"section": section, "text": text, "verdict": verdict}      # noqa: E731
    used = row("認知行動療法", "寛解は 54% である。")
    rows = [used, row("認知行動療法", "効果量は 0.98 である。"), row("運動", "運動は大切である。"), row("運動", "得点が 3.22 良くなった。"), row("光", "光で 10 分早まる。"), row("食事", "28 日で 5% 良くなった。")]
    rows += [row("言葉", "効率は 26% である。"), row("薬", "7 分早まる。", "not_checked")]      # 新しい言葉の説明と、確かめ切れなかった行は足さない
    assert [r["section"] for r in rcc.fill(["1 行目"], rows, [used], {"言葉"})] == ["運動", "光", "食事"] and rcc.fill(["1 行目"], rows, [used])[0] is rows[3]
    assert len(rcc.fill(["済"] * (rcc.FEW - 1), rows, [used])) == 1 and not rcc.fill(["済"] * rcc.FEW, rows, [used])


def test_a_note_goes_before_the_full_stop():
    """根拠: 「改善する。[15]（推論）[15]」と、同じ出典の印が 2 つ付いた（2026-12-25 の実物）。"""
    from app.workflows.research_check import Checker

    claim = {"text": "睡眠の質を改善する。", "verdict": "inferred", "cited": [15], "per_source": {}}
    assert Checker.line(None, claim) == "- 睡眠の質を改善する（推論）。[15]"
    assert Checker.line(None, {**claim, "text": "差は 3 点", "verdict": "supported"}) == "- 差は 3 点[15]"


def test_an_answer_is_not_made_from_rows_that_were_not_confirmed():
    """根拠: 照合が時間切れの行（資料 3）と確かめた行（資料 8）をつないだ答えが「確認済み」になり、資料 3 の事実に [8] だけが付いた（2026-12-25 の点検で再現）。
    評価: 確かめていない行を使う答えは出さず、行のまま、判定もそのままで置く。確かめた行だけの答えには、使った行の出典が全部付く。"""
    class NoCheck(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            if "答えごとに" in messages[0]["content"]:
                return "1 はい"
            if "根拠の検査係" in messages[0]["content"]:
                raise RuntimeError("落ちた")
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)

    report, _, checker = write(NoCheck("変えません", conclusion=f"答え 5, 6: {ANSWER}"))
    lead = [c for c in checker.claims if c["lead"]]
    assert ANSWER not in report and lead and not any(c.get("from_rows") for c in lead)
    row = lambda verdict, by="llm": {"verdict": verdict, "by": by}      # noqa: E731
    assert [rcc.firm(row(*x)) for x in (("supported",), ("derived",), ("supported", "fallback"), ("not_checked",), ("partially_supported",))] == [True, True, False, False, False]


def test_the_reply_about_answers_is_read_in_the_forms_models_use():
    """「1. はい」「1) はい」と、1 つだけ聞いたときの「はい」を読む。答えの文に写した行の番号は、出典の印と読み違えないよう消す。値の単位が違えば、行に無い数値とみなす。"""
    rows = [{"text": "保証は 15 年である。"}, {"text": "費用は 5% 下がった。"}]
    one = rcc.answers("答え 1: 蓄電池の保証は 15 年である[1]。", rows)
    assert one == [("蓄電池の保証は 15 年である。", [0])]
    assert all(rcc.proved(said, one, rows) == [0] for said in ("1 はい", "1. はい", "1) はい", "1、はい", "はい")) and not rcc.proved("いいえ", one, rows) and not rcc.proved("分かりません", one, rows)
    assert not rcc.proved("1 はい", [("費用が下がる状態は 5 年続いた。", [1])], rows) and rcc.proved("1 はい", [("費用は 5% 下がり、1 つの目安になる。", [1])], rows) == [0]


def test_topics_whose_sources_hold_no_answer_say_so():
    """根拠: 全部の資料に「なし」と答えた観点が「書けませんでした。別のモデルで試してください」と出て、同じことを 2 度聞いていた（2026-12-25、睡眠の問いの薬の章）。
    評価: 読んだが答えが無かったと書き、書けなかった章に数えず、聞き直さない。全部の観点がそうでも、報告は出る。"""
    class Nothing(Llm):
        calls = 0

        async def __call__(self, messages, *, max_tokens, response_format=None):
            if "観点: " in messages[-1]["content"] and "の順に、" in messages[-1]["content"]:
                Nothing.calls += 1
                return "1 なし\n2.3 なし"
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)

    report, metrics, _ = write(Nothing("変えません"))
    assert report.count("答えになる事は書いてありませんでした") == Nothing.calls == 2 and not metrics["missing_sections"] and "書けませんでした" not in report.split("## 分からない事")[0]


@pytest.mark.parametrize("answer,row,same", [
    ("寿命は 6,000回である。", "寿命は 6000サイクルである。", True), ("90% が答えた。", "90パーセントが答えた。", True), ("2,000人の試験である。", "2,000名の試験である。", True),
    ("3カ月で終わる。", "3ヶ月で終わる。", True), ("1kWhあたり18万円である。", "kWhあたり18万円である。", True), ("1年で3万円かかる。", "年間で3万円かかる。", True), ("CO2削減の幅は 30% である。", "CO2排出量は 30% 減る。", True),
    ("5 年続く。", "5% 続く。", False), ("1 割が減る。", "3 割が減る。", False), ("40% 減る。", "30% 減る。", False), ("2 倍になる。", "2% になる。", False)])
def test_units_written_another_way_are_the_same_figure(answer, row, same):
    """目的: 行に無い数値を止めながら、単位の書き方が違うだけの正しい答えを捨てないこと（2026-12-25 の点検で、両方の誤りを再現）。"""
    assert (rcc.proved("1 はい", [(answer, [0])], [{"text": row}]) == [0]) is same


def test_a_value_of_another_thing_and_a_repeated_answer_are_not_in_the_conclusion():
    """目的: 結論に、別の物の値と、同じ文の繰り返しを出さない。
    根拠: 電源の比較で、世界のリチウムイオン電池全体の平均価格が「リン酸鉄は 117 ドル/kWh」になり、LLM の検査も「はい」と答え、同じ答えが 2 行並んだ（2026-12-25 の実物）。
    対象: research_conclude の answers・proved。評価: 取り違えと繰り返しは使わず、同じ物の別の名前・行に主語の無い値・正しい比較は使う。"""
    rows = [{"text": t} for t in ("2026年の世界のリチウムイオン電池パックの平均価格は、117ドル/kWhとなる見込みである。", "リン酸鉄リチウムは、重くなりやすい。", "全固体電池の製造コストは61円/Whである。",
                                  "生ワクチンは1回10,670円、不活化ワクチンは2回で合計41,042円である。", "不活化ワクチン（シングリックス）は、50歳以上が対象である。")]
    wrong = "答え 1, 2, 3: 価格は全固体電池が61円/Whで、リン酸鉄は2026年に117ドル/kWhの見込みである。"
    assert len(rcc.answers(f"{wrong}\n{wrong}\n{wrong}", rows)) == 1
    assert rcc.proved("1 はい", rcc.answers(wrong, rows), rows) == []
    for right in ("答え 1, 3: 全固体電池は61円/Whで、世界のリチウムイオン電池は2026年に117ドル/kWhの見込みである。", "答え 4, 5: 費用は生ワクチンが10,670円で、シングリックスは合計41,042円である。", "答え 1, 3: 相場は117ドル/kWhである。"):
        assert rcc.proved("1 はい", rcc.answers(right, rows), rows) == [0], right


def test_a_refused_answer_leaves_the_rows_with_values_it_used():
    """目的: 言い切れなかった答えの代わりに、使おうとした行のうち、値のある読みやすい行を残す。答えが 2 つ落ちたら、順に 1 行ずつ。
    根拠: 「方法ごとの効果」の答えが落ちて 1 つの方法だけが残り、次の「始める時期」の行は、行の数の上限で入らなかった（2026-12-25 の実物）。
    対象: research_conclude.in_turn。評価: 値のある行が先・統計の言葉のままの行は後・答えごとに 3 行まで・交互に並ぶ。"""
    rows = [{"text": t} for t in ("効果がある。", "A は 60% 減らす。", "B は 50% 減らす。", "RR は 0.84 である（95% CI 0.7 to 0.9）。", "C は 30% 減らす。", "始めるのは 6 歳からである。")]
    assert rcc.in_turn([[0, 1, 2, 3, 4], [5]], rows) == [1, 5, 2, 4] and rcc.in_turn([], rows) == []


def test_an_answer_keeps_only_the_rows_it_needs():
    """目的: 答えに付く出典を、値と言葉を出すのに要る行の物だけにする。
    根拠: 使った行を 12 挙げた答えに、出典が 11 個付いた（2026-12-25 の実物）。
    対象: research_conclude.needed。評価: 値を持つ行と、残りの言葉を持つ行だけが残る。何も重ならなければ、挙げた行のまま（上限まで）。"""
    rows = [{"text": t} for t in ("夜のレンズは、2 年で 32〜63% 抑える。", "夜のレンズは、日中のレンズと同等の効果を示した。", "目薬は副作用が少ない。", "夜のレンズは、効果がある。")]
    assert rcc.needed("夜のレンズは、2 年で 32〜63% 抑え、日中のレンズと同等の効果を示す。", [3, 2, 1, 0], rows) == [1, 0]
    assert rcc.needed("qqqq", [2, 3], rows) == [2, 3]


def test_an_answer_without_a_subject_is_not_shown():
    """目的: 何の話かが分からない答えを結論に置かない。
    根拠: 「中小企業の場合、利用ルール策定と社員教育、仕組みの両輪で構成されます。」と、主語（セキュリティ対策）が落ちた答えが検査を通った（2026-12-25 の実物）。
    対象: research_conclude.proved。評価: 主語も原因も無い答えは「はい」でも使わない。"""
    rows = [{"text": "セキュリティ対策は、ルールと社員教育の両輪で構成される。"}]
    assert rcc.proved("1 はい\n2 はい", [("中小企業の場合、ルールと社員教育の両輪で構成されます。", [0]), ("セキュリティ対策は、ルールと社員教育の両輪である。", [0])], rows) == [1]


def test_the_rows_for_a_refused_answer_stand_at_its_place():
    """目的: 結論を、聞かれた事の順に並べる。
    根拠: 1 つ目に聞かれた「失敗する理由」の答えが検査で落ち、代わりの行がいちばん後ろに置かれた（2026-12-25 の実物）。
    対象: research_broad の結論。評価: 1 つ目が落ちても、その行（都の助成）が先頭に来て、確かめられた 2 つ目の答えが後に続く。"""
    class Second(Llm):
        async def __call__(self, messages, *, max_tokens, response_format=None):
            if "答えごとに" in messages[0]["content"]:
                return "1 いいえ\n2 はい"
            return await super().__call__(messages, max_tokens=max_tokens, response_format=response_format)

    report, _, _ = write(Second("変えません", conclusion=f"答え 4: 都の助成は、国より多い。\n答え 5, 6: {ANSWER}"))
    lead = report.split("## 結論")[1].split("\n## ")[0]
    assert 0 < lead.index(ROWS[3][:12]) < lead.index(ANSWER[:20]) and "国より多い" not in lead


def test_what_is_asked_for_each_thing_is_answered_one_thing_a_line():
    """目的: 「方法ごとの効果・費用・始める時期」に、方法 1 つにつき 1 行で答えさせる。
    根拠: 3 つを別々に頼むと、効果の 1 行に 17 の行を詰め込んで検査で落ち、いちばん知りたい効果が結論から消えた（2026-12-25 の実物）。
    対象: research_conclude.questions・prompt・結論の「見つかりませんでした」。評価: 同じ「〇〇ごと」だけがまとまり、ほかの聞かれた事の順と番号は変わらない。"""
    asked = ["方法ごとの効果", "向かない人", "方法ごとの費用", "地域ごとの差"]
    assert [name for name, _ in rcc.questions(asked)] == ["方法ごとの効果・費用", "向かない人", "地域ごとの差"]
    text = rcc.prompt("近視", [], [], asked)
    assert "1 方法ごとの効果・費用。1 行に書く方法は 1 つだけ" in text and "\n2 向かない人\n3 地域ごとの差" in text
    report, _, _ = write(Llm("変えません", conclusion="無し 1"), asked=["方法ごとの効果", "方法ごとの費用"])
    assert "> 「方法ごとの効果・費用」の答えは、集めた資料には見つかりませんでした。" in report


def test_a_question_that_wants_a_choice_is_answered_first():
    """目的: 「どちらが安いか」に、どちらかを言い切る 1 行を先頭に頼む。
    根拠: 暖房の問いで、広さごとの金額だけが並び、結局どちらが安いかを言わない結論になった（2026-12-25 の実物）。
    対象: research_conclude.questions・prompt。評価: 選ぶ問い・できるかの問い・何かを聞く問いだけに足す。聞かれた事が無い計画には足さない。"""
    first = lambda q: rcc.questions(["費用の差"], q)[0]      # noqa: E731
    assert first("エアコンと石油ファンヒーターのどちらが安いか")[0] == first("SQLite を使うのはどこまで現実的か")[0] == first("効いた取り組みは何か")[0] == "問いへの答え"
    assert first("種類ごとの費用の違い") == ("費用の差", "費用の差") and rcc.questions([], "どちらか") == []
    assert "1 問いへの答えそのもの。どちら" in rcc.prompt("どちらが安いか", [], [], ["費用の差"]) and "\n2 費用の差" in rcc.prompt("どちらが安いか", [], [], ["費用の差"])


def test_the_same_answer_in_other_words_is_kept_once():
    """目的・根拠: 「6〜8 畳の部屋では」「6〜8 畳の個室では」と、同じ値の答えが 2 行並んだ（2026-12-25 の実物）。対象: research_conclude.answers。評価: 値も言葉も重なる物だけを除き、広さの違う答えは残す。"""
    rows = [{"text": "x"}] * 3
    raw = ("答え 1: 6〜8畳の部屋では、エアコンが月額約2,520円、石油ファンヒーターが月額約3,300円である。\n答え 2: 6〜8畳の個室では、エアコンの月額は約2,520円、石油ファンヒーターの月額は約3,300円である。\n"
           "答え 3: 14〜18畳の部屋では、エアコンが月額約6,480円、石油ファンヒーターが月額約8,430円である。")
    assert [used for _, used in rcc.answers(raw, rows)] == [[0], [2]]


def test_an_answer_without_its_row_number_is_traced_back_by_its_values():
    """目的: 行の番号を書き忘れた答えを、値と言葉から元の行を見つけて残す。
    根拠: 返事の先頭 5 行だけ番号が無く、いちばん知りたい効果の数字が結論から丸ごと消えた（2026-12-25 の介護の問いの実物）。
    対象: research_conclude.answers。評価: 値が全部ある 1 行に結び付く。値の無い行・一覧に無い値の行・前置きは、確かめられないので捨てる。"""
    rows = [{"text": "介護労働安定センターの調査では、職場定着に効果があった方策の 1 位は、休暇の取得や勤務日時の変更をしやすい職場づくりで 57.9% だった。"},
            {"text": "見守りロボットの導入後に、月平均の訪室回数が約 25％減り、残業が月 3 時間ほど減った。"}, {"text": "導入コストが高い割合が 68.1％である。"}]
    raw = ("以下が答えです。\n見守りロボットの導入により、月平均の訪室回数が約25％減り、残業が月3時間ほど減った。\n職場定着に効果があるのは、休暇の取得や勤務日時の変更をしやすい職場づくりである。\n"
           "職場定着の 1 位は、休暇の取得をしやすい職場づくりで 71% である。\n答え 3: 導入コストが高い割合は 68.1％である。")
    assert [used for _, used in rcc.answers(raw, rows)] == [[1], [2]]


def test_an_answer_that_names_no_one_is_not_shown():
    """目的・根拠: 「AIエージェントと複数システムを連携させ、判断を伴う業務を自動化する。」が、うまくいった会社の答えとして結論に出た（2026-12-25 の実物）。
    対象: research_conclude.proved。評価: 主語も値も無い答えは使わない。値のある短い答えは使う。"""
    rows = [{"text": "AIエージェントと複数システムを連携させ、判断を伴う業務を自動化する。"}, {"text": "試行は 3 か月で終わる。"}]
    assert rcc.proved("1 はい\n2 はい", [(rows[0]["text"], [0]), ("試行を 3 か月で終える。", [1])], rows) == [1]


def test_a_contradiction_needs_two_sources():
    """目的・根拠: 「月額費用が、資料によって異なる。（資料 3）」のように、同じ資料の中の別の広さの値を見比べただけの項目が 3 つ並んだ（2026-12-25 の暖房の問いの実物）。
    対象: research_next.chapter。評価: 食い違いは 2 件以上を指した物だけを載せ、対になる「次に掘る所」も一緒に落とす。食い違いでない項目は 1 件でも残す。"""
    rows = [("6 畳は月 2,520 円である。", [3]), ("6 畳は月 3,300 円である。", [4])]
    text = (f"{rnext.UNKNOWN_HEAD}\n- 6 畳の月の費用が、資料によって異なる。[3]\n- 6 畳の月の費用は、2,520 円とする資料と 3,300 円とする資料がある。[3][4]\n- 6 畳の月 2,520 円に、契約の基本料金が入るかがこの一覧では分からない。[3]\n"
            f"{rnext.NEXT_HEAD}\n- 広さごとの月の費用\n- 6 畳の費用の試算の条件\n- 基本料金を含む月の費用")
    out = rnext.chapter(text, query="暖房の費用", titles=["電気代"], rows=rows, differ=[], thin=[])
    assert "資料によって異なる" not in out and "広さごとの月の費用" not in out
    assert "3,300 円とする資料がある。（資料 3・4）" in out and "基本料金が入るか" in out and "- 6 畳の費用の試算の条件\n- 基本料金を含む月の費用" in out


def test_an_answer_does_not_say_what_it_lacks():
    """目的・根拠: 「…初年度は約 27 万円、開始時期は無し。」と、分からない事まで答えの行に書いた（2026-12-25 の近視の問いの実物）。
    対象: research_conclude.answers。評価: 終わりの断りだけが消え、「副作用は少なく、中断は無し」のような文の途中や、値の話は残る。"""
    rows = [{"text": "光の治療は、1 年で約 80% 抑え、費用は約 27 万円である。"}]
    assert rcc.answers("答え 1: 光の治療は、1 年で約 80% 抑え、費用は約 27 万円、開始時期は無し。", rows) == [("光の治療は、1 年で約 80% 抑え、費用は約 27 万円。", [0])]
    assert rcc.answers("答え 1: 光の治療は、費用は不明とされるが、1 年で約 80% 抑える。", rows)[0][0].endswith("不明とされるが、1 年で約 80% 抑える。")


def test_an_answer_that_lost_its_currency_is_not_shown():
    """目的・根拠: 資料の「約$120」が、結論の答えで「月額約120である」になり、円と読めた（2026-12-25 の pgvector の問いの試し書き）。
    対象: research_conclude.proved・answers。評価: 通貨の落ちた答えだけを使わない。「$120」「120 ドル」は使う。重ねて書いた「答え 1:」は本文に残さない。"""
    rows = [{"text": "pgvector を RDS で使う月額は、1,000 万件で約$120、100 万件で約$50 である。"}]
    written = rcc.answers("答え 1: pgvector の月額は、1,000 万件で約120である。\n答え 1: 100 万件なら、pgvector の月額は約 50 ドルで済む。", rows)
    assert rcc.proved("1 はい\n2 はい", written, rows) == [1]
    assert rcc.answers("答え 1: 答え 1: pgvector の月額は、1,000 万件で約$120 である。", rows) == [("pgvector の月額は、1,000 万件で約$120 である。", [0])]
