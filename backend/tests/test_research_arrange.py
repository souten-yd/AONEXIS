"""書けた一覧を整える段（同じ事実を寄せる・役に立たない行を外す・観点を移す）と、「分からない事と次に掘る所」の決まりの試験。LLM は偽物。

目的: (1) 返事の番号だけを読み、壊れた返事・外しすぎの返事では一覧を変えないこと。(2) 残す行に無い数値を持つ行は寄せないこと（情報を減らさない）。
(3) 寄せた行の出典は、その資料の文が残す文を支えると確かめられたときだけ付き、確かめられなければ元の行が残ること。(4) 照合の回数が、寄せないときより増えないこと。
(5) 複数の資料が支える行が結論の書き手に先に見え、写した結論に出典が全部付くこと。(6) 一覧に無い数値・名前の項目と、観点の名前の言い換えだけの項目を章に載せないこと。
根拠: 2026-12-25 の統合した流れの実測。1 資料 1 行にしたため「DR 補助金は上限 60 万円で 5/29 に終了」が 4 つの観点に並び、結論が全部〔単独の出典〕になり、
「〇〇について、この一覧では分からなかった」だけの項目が出た。
対象: file:backend/app/workflows/research_arrange.py, file:backend/app/workflows/research_next.py, file:backend/app/workflows/research_check.py, file:backend/app/workflows/research_broad.py
評価: 上の 1 つでも破れると落ちる。
"""
import asyncio
import re

import pytest

from app.workflows import deep_research as dr
from app.workflows import research_arrange as ra
from app.workflows import research_broad as rb
from app.workflows import research_check as rc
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

    def __init__(self, arrange="", refuse=(), conclusion=None, unknown="", rows=ROWS):
        self.rows = rows
        self.arrange, self.refuse, self.asked, self.seen = arrange, refuse, [], {}
        self.conclusion = conclusion or f"- {FACT}[1.1]\n- 国の目標価格は1kWhあたり7万円である。[9.1]"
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
        kind = "arrange" if "一覧を整える" in system else "list" if "\n観点: " in user else "next" if rnext.NEXT_HEAD in user else "conclusion"
        self.seen[kind] = user
        if kind == "list":
            return "\n".join(f"{n}.1 {self.rows[int(n) - 1]}" for n in re.findall(r"(?m)^\[(\d+)\] \(", user))
        return {"arrange": self.arrange, "next": self.unknown, "conclusion": self.conclusion}[kind]


def write(llm, *, judged=True, parallel=1, chapter=None):
    async def go():
        checker = rc.Checker(SOURCES, llm, parallel=parallel) if judged else None
        plan = dr.DeepPlan(objective="o", sub_questions=["補助", "価格"], search_queries=["補助金", "価格"])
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
    assert all(c["verdict"] == "supported" for c in checker.claims) and len(checker.claims) == 7 + 2                # 外した行・寄せた行は、主張にも数えない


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

def test_the_conclusion_sees_the_well_supported_rows_first_and_keeps_all_their_sources():
    llm = Llm("同じ 1=2")
    report, *_ = write(llm)
    marked = llm.seen["conclusion"].split("観点ごとの一覧:\n")[1]
    assert marked.startswith("### 複数の資料が支えること\n\n- " + FACT + "[1.1][2.") and "（資料 2 件）" in marked and marked.count(FACT) == 1
    assert f"- {FACT}[1][2]" in report.split("## 観点ごとの一覧")[0]                                               # [1.1] だけを挙げた結論にも、同じ文を支える資料が付く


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


def test_a_paraphrased_conclusion_keeps_the_sources_of_its_row():
    """結論が行を少し言い換え、出典を 1 つしか付けず、照合も決め手を 1 つしか挙げなくても、その行を支えると分かっている資料は全部付ける
    （2026-12-25 の実測: 3 件の資料が支える行を写した結論が、全部〔単独の出典〕になった）。"""
    said = "国の家庭用蓄電池の補助金は、2026年5月29日に受付を終えており、上限は60万円とされていた。"
    report, _, checker = write(Llm("同じ 1=2=3\n外す 7", refuse=(3,), conclusion=f"- {said}[1.1]"))
    assert f"- {said}[1][2]" in report.split("## 観点ごとの一覧")[0]
    out = run(checker.finish(report, missing_sections=[]))
    assert f"- {said}[1][2]" in out["report"]      # 引用を直す段でも外れない


def test_the_conclusion_is_short():
    many = "\n".join(f"- {t}[{n}.1]" for n, t in enumerate(ROWS, 1))
    report, *_ = write(Llm("変えません", conclusion=many))
    assert report.split("## 観点ごとの一覧")[0].count("\n- ") == rb.CONCLUDE_MOST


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

