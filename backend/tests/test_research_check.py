"""書けた文から順に根拠の文と照らす流れ（Lane・Checker・短い返事の読み取り）の試験。LLM は偽物。

目的: (1) 並列 1 では書く呼び出しを照合が待たせないこと。(2) 決まりで済む主張は LLM に渡らないこと。(3) LLM の返事は「番号 判定 文の番号」だけで、
抜粋と位置はこちらで切り出すこと。(4) 時間切れ・LLM の失敗・読めない返事を、確認済みとして数えないこと。(5) 食い違う・根拠の無い文を本文から外すこと。
(6) 並列 1 と 8 で結果が同じこと。
根拠: 2026-12-25 の依頼 2〜4・6、docs/design-research-renewal.md §2.2 の 6。「確かめられなかった」を「確かめた」に混ぜない決まりは前の照合（research_verify）から引き継ぐ。
対象: file:backend/app/workflows/research_check.py, file:backend/app/workflows/research_judge.py
"""
import asyncio
import re
import time

import pytest

from app.workflows import research_check as rc
from app.workflows import research_judge as rj
from app.workflows import research_verify as rv
from app.workflows.research_sentences import Shelf

TEXTS = [f"機種{i}の価格は{100 + i}万円で、{2000 + i}年に発売された。詳しい仕様は販売店の資料に載っている。" + "取り付けの工事は別の業者が行い、日程は相談して決める。" * 3 for i in range(1, 25)]
SOURCES = [{"title": f"資料{i}", "url": f"https://example.com/{i}", "source": "web", "snippet": t} for i, t in enumerate(TEXTS, 1)]


def run(coro):
    return asyncio.run(coro)


def copied(i):
    return (f"機種{i}の価格は{100 + i}万円で、{2000 + i}年に発売された。", [(i, 1)])


def reworded(i):
    return (f"{2000 + i}年に出た機種{i}は{100 + i}万円である。", [(i, 1)])


class Judge:
    """主張の番号を読み、answer(主張の文) の判定を、見せられた最初の文の番号と一緒に返す偽の LLM。"""

    def __init__(self, answer=lambda text: "S", wait=0.0):
        self.answer, self.wait, self.asked, self.now, self.most = answer, wait, [], 0, 0

    async def __call__(self, messages, *, max_tokens, response_format=None):
        self.now += 1
        self.most = max(self.most, self.now)
        await asyncio.sleep(self.wait)
        self.now -= 1
        rows = []
        for part in re.split(r"(?m)^(?=主張 \d+: )", messages[-1]["content"]):
            if m := re.match(r"主張 (\d+): (.*)", part):
                self.asked.append(m.group(2))
                sentence_number = r"(?m)^\[(\d+[.]\d+)\]"
                rows.append(f"{m.group(1)} {self.answer(m.group(2))} {re.search(sentence_number, part).group(1)}")
        return "\n".join(rows)


def report_of(checker):
    return "## 観点ごとの一覧\n\n" + "\n".join(map(checker.line, checker.claims))


async def check(items, judge, **kw):
    checker = rc.Checker(SOURCES, judge, **kw)
    checker.add("観点", items)
    await checker.settle()
    return checker, await checker.finish(report_of(checker))


def test_copied_claims_are_settled_without_the_llm_and_the_rest_are_asked():
    judge = Judge()
    checker, out = run(check([copied(1), reworded(2), copied(3)], judge))
    assert [c["by"] for c in out["claims"]] == ["match", "llm", "match"] and judge.asked == [reworded(2)[0]]
    assert out["counts"]["supported"] == 3 and len({c["id"] for c in out["claims"]}) == 3
    first = out["claims"][0]["evidence"]
    assert first["n"] == 1 and first["sentence"] == 1 and first["quote"] in TEXTS[0] and TEXTS[0][first["at"]:].startswith(first["quote"][:6])
    assert "全 3 文のうち、照合できたのは 3 文です。残り 0 文は未照合です" in out["report"]


def test_wrong_and_unsupported_claims_leave_the_report_and_are_listed():
    judge = Judge(lambda text: "C" if "機種2" in text else "N" if "機種4" in text else "S")
    _, out = run(check([copied(1), reworded(2), reworded(3), reworded(4)], judge))
    body, _, result = out["report"].partition("## 検証の結果")
    assert "機種2" not in body and "機種4" not in body and "機種1" in body and "機種3" in body
    assert "根拠と食い違う" in result and "根拠が見当たらない" in result and len(out["removed_numbers"]) == 2
    assert sum("機種2" in text for text in judge.asked) == 2                         # 支持以外は、根拠を広く見せてもう 1 度だけ聞く


def test_supported_with_a_number_that_is_not_in_the_evidence_is_lowered():
    """LLM が「支持」と返しても、数値が根拠の文に無ければ確認済みにしない。"""
    _, out = run(check([("2005年に出た機種5は190万円である。", [(5, 1)])], Judge()))
    assert out["claims"][0]["verdict"] == "partially_supported" and "190" in out["claims"][0]["reasons"][-1]


@pytest.mark.parametrize("parallel", [1, 8])
def test_the_result_does_not_depend_on_the_number_of_lanes(parallel):
    judge = Judge(lambda text: "C" if "機種7" in text else "S", wait=0.002)
    _, out = run(check([reworded(i) for i in range(1, 25)], judge, parallel=parallel))
    assert out["counts"]["supported"] == 23 and out["counts"]["contradicted"] == 1 and judge.most <= parallel


def test_out_of_time_claims_stay_in_the_report_as_unchecked():
    checker, out = run(check([copied(1)] + [reworded(i) for i in range(2, 6)], Judge(), budget_s=0))
    assert out["counts"][rv.NOT_CHECKED] == 4 and out["counts"]["supported"] == 1       # 決まりの照合は時間切れでも走る
    assert "機種3" in out["report"].split("## 検証の結果")[0] and "残り 4 文は未照合です" in out["report"]
    assert out["claims"][1]["evidence"]["n"] == 2 and out["quality"]["ungrounded_numbers"] == 0


def test_numbers_are_checked_first_when_time_is_short():
    """時間が足りないとき、数値の入った文から確かめる（後から渡しても先に聞く）。残りは未照合と数え、始めた照合も上限で止める。"""
    judge = Judge(wait=0.2)
    plain = [(f"販売店{'甲乙丙丁戊己庚辛'[i]}の資料に仕様の説明がある。", [(i + 1, 1)]) for i in range(8)]
    began = time.monotonic()
    _, out = run(check([*plain, *(reworded(i) for i in range(9, 17))], judge, budget_s=0.3))
    assert judge.asked[:8] == [reworded(i)[0] for i in range(9, 17)] and time.monotonic() - began < 1
    assert out["counts"][rv.NOT_CHECKED] == 8 and all(c["verdict"] != rv.NOT_CHECKED for c in out["claims"][8:])


def test_a_failing_llm_is_not_counted_as_checked():
    async def broken(messages, *, max_tokens, response_format=None):
        raise RuntimeError("接続できない")

    _, out = run(check([reworded(i) for i in range(1, 4)], broken))
    assert {c["by"] for c in out["claims"]} == {"fallback"} and out["health"]["fallback"] == 3
    assert "全 3 文のうち、照合できたのは 0 文です。残り 3 文は未照合です" in out["report"]
    assert "機種1" in out["report"] and "確認済みとして扱わないでください" in out["report"] and out["gate"]["status"] != "passed"


def test_an_unreadable_reply_is_asked_once_more():
    calls = []

    async def twice(messages, *, max_tokens, response_format=None):
        calls.append(1)
        return "わかりました。判定します。" if len(calls) == 1 else "1 S 1.1\n2 S 2.1"

    _, out = run(check([reworded(1), reworded(2)], twice))
    assert len(calls) == 2 and out["counts"]["supported"] == 2


def test_a_source_that_disagrees_is_dropped_when_another_supports_the_claim():
    """並べた 2 つの資料の片方とだけ食い違う主張は、支える資料の出典だけを残す。"""
    seen = []

    async def judge(messages, *, max_tokens, response_format=None):
        seen.append(messages[-1]["content"])
        return "1 C 2.1" if "[2.1]" in seen[-1] else "1 S 1.1"

    _, out = run(check([("2001年に出た機種1は101万円である。", [(1, 1), (2, 1)])], judge))
    assert out["claims"][0]["verdict"] == "supported" and out["claims"][0]["cited"] == [1] and "source_conflict" in out["claims"][0]["flags"]
    assert "[2]" not in out["report"].split("## 検証の結果")[0]


def test_a_row_repeated_in_the_conclusion_is_not_asked_again():
    judge = Judge()

    async def go():
        checker = rc.Checker(SOURCES, judge)
        rows = checker.add("観点", [reworded(1)])
        await checker.settle()
        lead = checker.repeat("結論", rows)
        await checker.settle()
        return rows[0], lead[0]

    row, lead = run(go())
    assert (lead["verdict"], lead["dup_of"], lead["text"], lead["lead"], lead["section"]) == ("supported", row["id"], row["text"], True, "結論") and len(judge.asked) == 1


# ---- 落とした条件を文に足す ----
# 根拠: 2026-12-25 の伏せた採点。誤りの大半が条件落ち（「1 社の 22 件の平均」「上限」「同じ精度のモデルと比べて」）で、前の照合は 146 件中 140 件を支持とした。
PRICE = "家庭用蓄電池の設置費用は、平均すると240.6万円です。この金額はある販売会社が集めた見積もり22件の値で、全国の平均としては扱えません。" + "工事の日程は相談して決めます。" * 6
SPEED = "Our engine reaches 2.8x higher throughput. The gain is measured against a dense model of the same quality. " + "The rest of this page explains how to install the engine on a server. " * 4


async def _mend(text, snippet, replies, **kwargs):
    asked = []

    async def judge(messages, *, max_tokens, response_format=None):
        asked.append(messages)
        return replies[min(len(asked), len(replies)) - 1]

    checker = rc.Checker([{"title": "資料", "url": "https://a.test/1", "source": "web", "snippet": snippet}], judge)
    claim, = checker.add("観点", [(text, [(1, 1)])], mend=True, **kwargs)
    await checker.settle()
    return claim, asked


def test_a_dropped_condition_in_the_words_of_the_source_is_added_to_the_row():
    """決め手の文とその前後の言葉で書かれた条件は、聞き直さずに足す。数値が資料に無い条件は足さない。"""
    claim, asked = run(_mend("家庭用蓄電池の設置費用は平均240.6万円である。", PRICE, ["1 P 1.1 1.2 / ある販売会社が集めた見積もり22件の値"]))
    assert claim["text"] == "家庭用蓄電池の設置費用は平均240.6万円である（ある販売会社が集めた見積もり22件の値）。" and claim["verdict"] == "supported" and len(asked) == 1
    assert "落とした条件" in asked[0][0]["content"] and "[1.1] → " in asked[0][1]["content"] and "見積もり22件の値で、全国の平均としては扱えません" in asked[0][1]["content"]
    claim, _ = run(_mend("家庭用蓄電池の設置費用は平均240.6万円である。", PRICE, ["1 P 1.1 1.2 / ある販売会社が集めた見積もり99件の値"]))
    assert "99" not in claim["text"] and claim["verdict"] == "partially_supported"


@pytest.mark.parametrize("second,added", [("1 S 1.1", True), ("1 P 1.1 / 同じ品質の密なモデルと比べた値", True), ("1 C 1.1", False), ("1 N", False)])
def test_a_translated_condition_is_looked_at_once_more(second, added):
    """根拠の文にそのまま無い（訳した）条件は、足した文を広い根拠で聞き直し、食い違う・書いていないと返れば使わない。"""
    was = "このエンジンは処理量を2.8倍にする。"
    claim, asked = run(_mend(was, SPEED, ["1 P 1.1 1.2 / 同じ品質の密なモデルと比べた値", second]))
    assert len(asked) == 2 and "2.8倍にする（同じ品質の密なモデルと比べた値）。" in asked[1][1]["content"]
    assert (claim["text"], claim["verdict"]) == (("このエンジンは処理量を2.8倍にする（同じ品質の密なモデルと比べた値）。", "supported") if added else (was, "partially_supported"))


def test_a_condition_already_in_the_row_changes_nothing():
    text = "ある販売会社が集めた見積もり22件では、家庭用蓄電池の設置費用は平均240.6万円である。"
    claim, asked = run(_mend(text, PRICE, ["1 P 1.1 1.2 / 販売会社が集めた見積もり22件"]))
    assert (claim["text"], claim["verdict"], len(asked)) == (text, "supported", 1)


@pytest.mark.parametrize("claim,evidence,text", [
    ("国の補助額は1申請あたり60万円である。", "補助額(補助上限額)は、国の事業では1申請あたり60万円となっています。", "国の補助額は1申請あたり最大60万円である。"),
    ("補助額は60万円である。", "この事業の補助上限額は、下の表のとおり1申請あたり60万円です。", "補助額は最大60万円である。"),
    ("設置費用は240万円である。", "見積もりを平均すると240万円でした。", "設置費用は平均240万円である。"),
    ("1日8時間使うと7,276円である。", "1か月の例は、平均2kW・1日8時間で使った場合で、7,276円（全国平均の灯油価格で計算）です。", "1日8時間使うと7,276円である。"),
    ("設置費用は240万円である。", "設置費用は240万円（22件の平均）でした。", "設置費用は平均240万円である。"),
])
def test_limits_and_averages_are_added_without_asking_what_was_dropped(claim, evidence, text):
    """LLM が支持と答えても、数値に付いている上限・平均は決まりで見つけて足す。"""
    assert run(_mend(claim, evidence + "申し込みの方法は次のページにあります。" * 6, ["1 S 1.1"]))[0]["text"] == text


def test_a_sentence_followed_by_a_caveat_is_shown_to_the_llm():
    """語も数値もそのまま写した文でも、すぐ後の文が断りなら決まりだけで通さない。"""
    copied_text = "この方式は、従来の装置より3割速い。"
    for after, asks in {"ただし、同じ条件で比べた値ではありません。": 1, "装置は3月に発売されました。": 0}.items():
        assert len(run(_mend(copied_text, copied_text + after + "取り付けの工事は別の業者が行います。" * 6, ["1 S 1.1"]))[1]) == asks


def test_the_rival_named_in_the_sentence_before_is_added():
    """根拠: 「2〜3.2 倍になる」の比べた相手（PyTorch）は 1 つ前の文にしか無く、LLM は支持と答えた（2026-12-25 の採点）。評価: 名前で書いてある相手だけを足し、もう比べ方を書いた文・速さの話でない文には足さない。"""
    page = "The generic engine gives a 24% to 60% performance improvement over PyTorch on this cluster in our own tests. With every feature enabled the speedup gets boosted to 3.2x on the same cluster. " + "The rest of this page explains how to install the engine. " * 5
    for text, want in {"全機能を使うと、処理は3.2倍速くなる。": "全機能を使うと、処理は3.2倍速くなる（PyTorch との比較）。", "全機能を使うと、PyTorchより3.2倍速い。": "全機能を使うと、PyTorchより3.2倍速い。"}.items():
        assert run(_mend(text, page, ["1 S 1.2"]))[0]["text"] == want
    assert rj.dropped_rival("性能向上は2x–3.2xになる。", "24% to 60% improvement over PyTorch. Additionally, it gets boosted (2x – 3.2x).") == "PyTorch との比較"
    assert rj.dropped_rival("価格は 3 倍になった。", "The price went over Tokyo.") == ""


PADDING = "The rest of this page explains how to install the engine. " * 5


@pytest.mark.parametrize("text,page,want", [
    ("この手法は、推論を1.42倍に速める。", "Our method achieves a 1.42× inference\nspeed-up during the prefill stage. ", "この手法は、推論を1.42倍に速める（prefill stage での値）。"),
    ("この手法は、プリフィルの段階で推論を1.42倍に速める。", "Our method achieves a 1.42× inference speed-up during the prefill stage. ", ""),
    ("この指針は2025年2月17日に出た。", "February 17, 2025. This guide covers risks in autonomous systems. ", ""),
    ("この手法は、推論を1.42倍に速める。", "In multi-agent systems, our method achieves a 1.42× speed-up in this stage. ", ""),
    ("家庭用の価格は、2023年度に11.1万円である。", "家庭用の価格は、2023年度11.1万円（国の補助事業のデータをもとにした推計）です。", "家庭用の価格は、2023年度に11.1万円である（国の補助事業のデータをもとにした推計）。"),
    ("家庭用の価格は、2023年度に約11.1万円と推計されている。", "家庭用の価格は、2023年度11.1万円（国の補助事業のデータをもとにした推計）です。", ""),
])
def test_where_a_figure_holds_is_added_without_asking(text, page, want):
    """根拠: 「1.42 倍」（入力を読む段だけの値）・「11.1 万円」（推計）の条件を、LLM は 3 通りの頼み方のどれでも安定して拾わなかった（2026-12-25 の実測）。
    評価: 根拠の文の、値の後ろに書いてある段階・機器・推計の断りだけを足す。主張に同じ種類の言葉がある物・日付の数・値の前の言葉では足さない。"""
    claim, _ = run(_mend(text, page + PADDING, ["1 S 1.1"]))
    assert claim["text"] == (want or text) and claim["verdict"] == "supported"


@pytest.mark.parametrize("claim,evidence,title,want", [
    ("既存の方式と比べて推論を最大2.2倍に速めた。", "Our solution beats the older one with up to 2.2x improvement.", "Exploiting Expert Affinity for Inference ...", "「Exploiting Expert Affinity for Inference」より"),
    ("提案された配置は、推論を速める。", "論文が提案する配置は、推論を速めた。", "専門家の配置を工夫した推論の高速化", "「専門家の配置を工夫した推論の高速化」より"),
    ("提案手法は、推論を速める。", "提案手法は、推論を速める。", "PDF 【2026年】専門家の配置を工夫した推論の高速化 | 学会", "「専門家の配置を工夫した推論の高速化」より"),
    ("家庭用の GPU を用いた実装では、1 秒に 2 トークンを出す。", "論文の実装では、家庭用の GPU で 1 秒に 2 トークンを出します。", "混合した専門家のモデルの高速な推論", "「混合した専門家のモデルの高速な推論」より"),
    ("MoEShard は、推論を速める。", "We introduce MoEShard, a faster system.", "Accelerating Inference with Sharding", ""),
    ("量子化により、計算を減らせる。", "Quantization reduces the compute.", "What is quantization?", ""),
    ("3年間の試験において、度数の進行を59%抑制した。", "3 年間の試験で、度数の進行を 59% 抑えました。", "ソフトコンタクトレンズの近視抑制の効果", "「ソフトコンタクトレンズの近視抑制の効果」より"),
    ("費用が 59% 減った。", "費用が 59% 減りました。", "ソフトコンタクトレンズの近視抑制の効果", ""),
])
def test_a_row_without_a_name_gets_the_title_of_its_source(claim, evidence, title, want):
    """根拠: 論文の「我々の手法は」が、だれの話か分からない行になった（2026-12-25 の採点で 11 件中 3 件）。書き手に名前へ直させると、資料に無い主語（「DuckDuckGo は」）を作った。
    評価: 根拠の文が自分を指していて、行に名前が無いときだけ、題名（飾りと媒体の名前を除く）を足す。"""
    assert rj.nameless(claim, evidence, title) == want


def test_a_reply_that_only_repeats_the_row_or_borrows_a_date_is_not_added():
    """実物: 「業界標準となった（業界標準になった）」「…（2026年11月6日の値）」（前の文にある、情報を確かめた日）「…（More Agents…」の報告）」。"""
    for lack in ("業界の標準になった", "現在", "Many Agents」の報告", "例として挙げられているもの", "卸売業(売上高 約1,000億円", "補助金が交付されており", "密なモデルと比べた値"):      # 最後は、数値の無い主張に付いた数値の条件
        assert rj.mended("この規格は、業界の標準となった。", lack) in ("", "この規格は、業界の標準となった。"), lack
    page = "価格の情報を確認した日は2026年11月6日で、その後に変わることがあります。" + "家庭用の装置の費用は、成約した件数の中心の値で見ると約200万円前後です。" + "工事の日程は相談して決めます。" * 9
    claim, _ = run(_mend("家庭用の装置の費用は、約200万円前後である。", page, ["1 P 1.2 / 2026年11月6日の成約の値", "1 S 1.2"]))
    assert "11月" not in claim["text"]


def test_tables_and_graphs_keep_the_short_question():
    """表の升・図の線は短い決まった形なので、条件を足す指示も、文の書き換えもしない（足すと、升に入らない）。"""
    judge = Judge(lambda text: "P")
    checker, _ = run(check([("家庭用蓄電池の設置費用は平均240.6万円である。", [(1, 1)])], judge))
    assert checker.claims[0]["text"] == "家庭用蓄電池の設置費用は平均240.6万円である。" and checker.stats["mended"] == 0


def test_another_sentence_with_the_same_figure_is_shown():
    """数値の条件（比べた相手・対象の部門）は、離れた別の文に書いてあることがある。年だけが同じ文は選ばない。"""
    filler = [f"{i}番目の段落では、2026年の会社の沿革を順に説明しています。" for i in range(1, 30)]
    text = "自動化で作業が70%減りました。" + "".join(filler) + "財務の部門では、作業の70%を自動化しました。"
    q = rj.Question("2026年に、自動化で作業が70%減った。", [(1, 1)])
    shelf = Shelf([{"title": "", "url": "https://a.test/", "snippet": text}])
    shown = "".join(shelf.text(*p) for p in rj.show(shelf, q))
    assert "財務の部門では、作業の70%" in shown and "15番目" not in shown


def test_writing_goes_before_checking_when_there_is_one_lane():
    order = []

    async def go():
        lane = rc.Lane(1)

        async def use(name, rank):
            async with lane.slot(rank):
                order.append(name)
                await asyncio.sleep(0.001)

        first = asyncio.ensure_future(use("書く1", rc.WRITE_FIRST))
        await asyncio.sleep(0)
        await asyncio.gather(first, use("照合1", rc.CHECK_AFTER), use("照合2", rc.CHECK_AFTER), use("書く2", rc.WRITE_FIRST), use("書く3", rc.WRITE_FIRST))
        assert lane.free == 1

    run(go())
    assert order == ["書く1", "書く2", "書く3", "照合1", "照合2"]


def test_a_cancelled_wait_gives_the_lane_back():
    async def go():
        lane = rc.Lane(1)

        async def hold():
            async with lane.slot():
                await asyncio.sleep(0.01)

        holder, waiter = asyncio.ensure_future(hold()), asyncio.ensure_future(hold())
        await asyncio.sleep(0.001)
        waiter.cancel()
        await asyncio.gather(holder, waiter, return_exceptions=True)
        assert lane.free == 1
        async with lane.slot():
            pass

    run(asyncio.wait_for(go(), 2))


def _read(raw: str, batch: list[rj.Question]) -> dict[int, tuple[str, list]]:
    return {i: (reply.verdict, reply.points) for i, reply in rj.read(raw, batch).items()}


def test_short_replies_are_read_and_unknown_sentences_are_ignored():
    shelf = Shelf(SOURCES)
    batch = [rj.Question("a", [(1, 1)]), rj.Question("b", [(2, 1)]), rj.Question("c", [(3, 1)])]
    for q in batch:
        q.shown = rj.show(shelf, q)
    assert _read("1 S 1.1\n主張 2: C [2.1]\n３ Ｎ", batch) == {0: ("supported", [(1, 1)]), 1: ("contradicted", [(2, 1)]), 2: ("not_found", [])}
    assert _read("1 S 9.9\n7 S 1.1\nよく分かりません", batch) == {0: ("supported", [])}                 # 見せていない文・無い番号は使わない


def test_a_sentence_number_without_its_source_is_read_when_it_is_the_only_one():
    """「1 S 38」（正しくは 30.38）という返事を、束の 8 件とも「支える文を挙げなかった」と読み、全部を広い根拠で聞き直していた（2026-12-25 の実測。1 回 約 9 秒）。
    見せた文の中で 1 つに決まるときだけ読む。2 つの資料に同じ番号の文がある・資料の番号とも読めるときは使わない（後の検査が格下げして聞き直す）。"""
    one, two, both = rj.Question("a", [(30, 38)]), rj.Question("b", [(30, 38), (31, 38)]), rj.Question("c", [(3, 4), (4, 3)])
    one.shown, two.shown, both.shown = [(30, 37), (30, 38)], [(30, 38), (31, 38)], [(3, 4), (4, 3)]
    assert _read("1 S 38\n2 S 38\n3 S 4", [one, two, both]) == {0: ("supported", [(30, 38)]), 1: ("supported", []), 2: ("supported", [])}
    assert _read("1 S 30", [one]) == {0: ("supported", [])}


@pytest.mark.parametrize("claim,evidence,why", [
    ("DR補助金は、1申請60万円である。", "国のDR補助金は、1申請上限60万円である。", "上限"), ("SonicMoEは2.62倍速い。", "SonicMoEは最大2.62倍速い。", "上限"),
    ("DER補助金は、1申請上限60万円である。", "国のDR補助金は、1申請上限60万円である。", "DER"), ("H200で2倍速い。", "H100で2倍速い。", "200"),
    ("DR補助金は、1申請上限60万円である。", "国のDR補助金は、1申請上限60万円である。", ""), ("実績は3〜5年である。", "日本での実績長い（10年以上）短め（3〜5年の製品が多い）", ""),
    ("都内の住宅に設置する蓄電池に10万円を助成する。", "都内の住宅に設置する場合に限り、10万円を助成します。", "限り"), ("遅延を30%減らす。", "It reduces latency by 30% on average.", "平均"),
    ("都内の住宅に設置する場合は10万円を助成する。", "都内の住宅に設置する場合に限り、10万円を助成します。", ""), ("価格は60万円である。", "価格は60万円で、最大60万円の補助がある。", ""), ("コストの目標は1万円/kWhである。", "コストを 1 万 円 /kWh とする目標である。", ""),
    ("2026年2月に障害が起きた。", "The outage happened in February 2026.", ""), ("2026年3月に障害が起きた。", "The outage happened in February 2026.", "3月"),
    ("最大100万トークンを扱える。", "It supports contexts of up to one million tokens.", ""), ("最大200万トークンを扱える。", "It supports contexts of up to one million tokens.", "200万"),
    ("請求書は1件あたり2.78ドルで処理される。", "Invoices are processed at $2.78 each.", ""), ("補助金は初期実効容量1kWhあたり3.45万円である。", "補助金の基準額は、初期実効容量で3.45万円/kWhである。", ""),
    ("補助金は初期実効容量2kWhあたり3.45万円である。", "補助金の基準額は、初期実効容量で3.45万円/kWhである。", "2k"),
    ("単価は、2022年度が13.9万円、2023年度が12.1万円である。", "2022→2023年度の単価は、13.9→12.1万円/kWhと下げ幅が大きい。", ""), ("単価は、2022年度が14.9万円である。", "2022→2023年度の単価は、13.9→12.1万円/kWhである。", "14.9")])
def test_supported_is_lowered_when_a_limit_is_dropped_or_a_name_is_unknown(claim, evidence, why):
    """LLM が見落とした種類の誤り（2026-12-25 の実測: 変えた主張 63 件中 5〜6 件を支持と誤った。落とした限りと条件・資料に無い名前が 4 件）を、決まりで拾う。正しい言い方は下げない。"""
    shelf = Shelf([{"title": "資料", "source": "web", "snippet": evidence}])
    verdict, reason = rj.after(claim, "supported", [(1, 1)], shelf)
    assert (verdict, bool(why)) == (("partially_supported", True) if why else ("supported", False)) and why in reason


def test_stopping_the_research_leaves_no_check_running():
    """利用者が途中でやめたら、照合の呼び出しも止まる（1 台のモデルを、要らない照合が使い続けない）。"""
    from app.workflows import deep_research as dr
    from app.workflows import research_broad as rb

    judging, asked = asyncio.Event(), []

    async def llm(messages, *, max_tokens, response_format=None):
        if "根拠の検査係" not in messages[0]["content"]:
            return "\n".join(f"{n}.1 {reworded(int(n))[0]}" for n in re.findall(r"(?m)^\[(\d+)\] \(", messages[-1]["content"]))
        asked.append(1)
        judging.set()
        await asyncio.sleep(0.05)
        return ""

    async def go():
        plan = dr.DeepPlan(objective="o", sub_questions=["価格", "発売の年"], search_queries=["価格", "発売"])
        checker = rc.Checker(SOURCES, llm)
        work = asyncio.ensure_future(rb.write("価格", plan, SOURCES, dr.DeepAssessment(), [], llm, clock=rb.Clock(0, 0), full_chars=900, max_context_chars=99_000, checker=checker,
                                              groups=[rb.Group("価格", list(range(1, len(SOURCES) + 1, 2))), rb.Group("発売の年", list(range(2, len(SOURCES) + 1, 2)))]))
        await judging.wait()
        work.cancel()
        await asyncio.gather(work, return_exceptions=True)
        await asyncio.sleep(0.12)
        assert work.cancelled() and len(asked) == 1 and not checker._running and checker.lane.free == 1

    run(go())


def test_a_remark_about_the_sentence_is_not_a_condition():
    """根拠: 照合の返事の「約という言葉が抜けている」が、そのまま報告の括弧に入った（2026-12-25、ベクトルの問いの実物）。評価: 感想だけなら元の文のまま足さず、値の付いた部分は残す。"""
    claim = "遅延は pgvector が 5ms、Qdrant が 3ms であった。"
    assert rj.mended(claim, "約という言葉が抜けている") == rj.mended(claim, "比較対象の記載なし") == ""
    assert rj.mended(claim, "負荷の低いとき、約という言葉が抜けている") == "遅延は pgvector が 5ms、Qdrant が 3ms であった（負荷の低いとき）。"


# ---- 1 つの会社・医院だけの話 ----
# 根拠: 伏せた採点の 2 回目（2026-12-25、60 文）。新しい版で「一部だけ正しい」33 文のうち、いちばん多かった型。医院の料金表・ある会社の失敗・記事の試算を、だれにでも当てはまる話として書いた。
CLINIC = "当院では、初診の方の予約を受け付けています。当院の診療は予約制です。"


@pytest.mark.parametrize("claim,page,at,want", [
    ("点眼の費用は、年間約3〜6万円である。", f"点眼の費用は、年間約3〜6万円です。{CLINIC}", 1, "ある医院の料金"),
    ("初年度は165,000円である。", "公開例では、初年度は165,000円です。", 1, "公開例"),
    ("問題を放置した結果、離職が増えた。", "### 事例4: 人間関係に踏み込まない\n\nある中小企業では、制度だけを増やしました。\n問題を放置した結果、離職が増えました。", 3, "ある企業の事例"),
    ("3か月後に使っていたのは5名だった。", "## 事例① 目的が曖昧なまま導入\n\n結果: 3か月後に使っていたのは5名でした。", 2, "ある事例の話"),
    ("年間の効果は約18万円である。", "## 費用の試算\n\n年間の効果は約18万円です。", 2, "試算"),
    # ここから下は足さない
    ("善光会では、記録の時間が76%減った。", "## 事例1：記録の時間を76%減らした ── 善光会\n\n記録の時間は76%減りました。", 2, ""),      # だれの話かが書いてある
    ("記録の時間は半分になった。", "## 導入の成功事例7選\n\n記録の時間は半分になりました。", 2, ""),      # 見出しは、いくつもの事例の題
    ("2040年までに約20GWを導入する目標である。", "## 需要の試算\n\n2040年までに約20GWを導入する目標です。", 2, ""),      # 国の目標は試算ではない
    ("攻撃は前年比で約1.4倍に増えた。", "## 失敗の事例\n\nある企業では、メールから侵入されました。\n警察庁によると、攻撃は前年比で約1.4倍に増えています。", 3, ""),      # 例の後ろの、別の資料の話
    ("寿命は8〜15年程度である。", "寿命は8〜15年程度で、あるメーカーでは次のように説明しています。", 1, ""),      # 例は、値の後ろから始まる
])
def test_a_story_of_one_company_or_clinic_says_so(claim, page, at, want):
    """評価: 見出しと前後の文から、1 つだけの話だと分かる文に、そう書き足す。だれの話かが書いてある文・全体の統計・国の目標には足さない（保存した報告の 6,006 文に当てて、外れが出なくなるまで絞った型）。"""
    shelf = Shelf([{"title": "資料", "source": "web", "snippet": page}])
    points = [(1, s) for s in range(1, len(shelf.sentences(1)) + 1) if rj.rm.normal(claim)[:4] in rj.rm.normal(shelf.text(1, s))] or [(1, at)]
    got = "" if rj.CASED.search(claim) else rj.one_case(claim, points[-1:], shelf)
    assert got == want


def test_the_note_of_one_clinic_is_added_after_the_check_and_kept_in_the_conclusion():
    """評価: 確かめた後に足すので、照合の回数は増えない。「当院」は読み手に分かる言い方にする。行をつないだ結論が落としたら足し直し、別の資料も同じ事を言っていたら外す。"""
    page = f"点眼の費用は、年間約3〜6万円です。当院では、8歳前後から始める方が多くなっています。{CLINIC}" + "詳しくは受付でお尋ねください。" * 5
    judge = Judge()
    sources = [{"title": "目薬の料金", "url": "https://a.test/1", "source": "web", "snippet": page}, {"title": "学会の指針", "url": "https://b.test/2", "source": "web", "snippet": "点眼の費用は、年間約3〜6万円です。" + "指針の詳しい説明は本文にあります。" * 5}]
    checker = rc.Checker(sources, judge)

    async def go():
        rows = checker.add("費用", [("点眼の費用は、年間約3〜6万円である。", [(1, 1)]), ("当院では8歳前後から始める人が多い。", [(1, 2)])], mend=True)
        await checker.settle()
        return rows

    price, age = run(go())
    assert price["text"] == "点眼の費用は、年間約3〜6万円である（ある医院の料金）。" and age["text"] == "ある医院では8歳前後から始める人が多い。"
    assert (price["case"], age["case"], len(judge.asked)) == ("ある医院の料金", "ある医院の事例", len(set(judge.asked)))
    assert checker.compose("結論", "点眼は年間約3〜6万円で、8歳前後から始める。", [price, age])["text"] == "点眼は年間約3〜6万円で、8歳前後から始める（ある医院の料金）。"
    assert checker.compose("結論", "点眼は年間約3〜6万円である。", [price, {**age, "case": ""}])["text"] == "点眼は年間約3〜6万円である（ある医院の料金を含む）。"
    price["points"].append((2, 1))
    checker._shared(price)
    assert (price["text"], price["case"]) == ("点眼の費用は、年間約3〜6万円である。", "")


def test_a_cost_without_its_subject_gets_the_title():
    """根拠: 「費用（税込）は、適応検査が5,500円…」だけでは、何の費用か分からなかった（2 回目の採点）。評価: 題名を足すのは、題名の言葉も物の名前も文に無いときだけ。"""
    title = "近視の目薬（低濃度アトロピン点眼）の費用と続け方｜眼科"
    assert rj.nameless("費用（税込）は、適応検査が5,500円である。", "適応検査 5,500円", title) == "「近視の目薬（低濃度アトロピン点眼）の費用と続け方」より"
    assert rj.nameless("費用は、オルソケラトロジーが165,000円である。", "165,000円", title) == rj.nameless("費用は、アトロピンが5,500円である。", "5,500円", title) == rj.nameless("費用は上限の内だけで動く。", "費用は上限の内だけ", title) == ""


def test_a_word_copied_with_one_wrong_letter_is_put_right():
    """根拠: 「ほぼ半減」を「ほぼ半額」、「骨子」を「骨体」と書いた（2 回目の採点。照合の LLM は支持と答えた）。評価: 資料に無い言葉の、漢字 1 字だけの違いを直す。言い換え・送り仮名の付く語・中国語の資料は触らない。"""
    page = "問合せは、1日約10件まで減少（ほぼ半減）しました。数分で骨子が出ます。"
    assert rj.respelled("問合せがほぼ半額になり、数分で骨体が出る。", page, page) == "問合せがほぼ半減になり、数分で骨子が出る。"
    for claim, evidence in (("負荷が3倍以上異なる。", "負荷が3倍以上違います。"), ("欧氏距離を使う。", "支持欧氏距离。"), ("問合せがほぼ半額になった。", f"{page}費用は半額です。")):
        assert rj.respelled(claim, evidence, evidence) == claim


@pytest.mark.parametrize("claim,evidence,why", [
    ("取り組まない理由は、人材の不足が30.9%で1位だった。", "1位は「メリットがわからない」54.0%で、「人材が不足している」は30.9%でした。", "54.0%"),
    ("取り組まない理由の1位は、メリットがわからない（54.0%）である。", "1位は「メリットがわからない」54.0%で、「人材が不足している」は30.9%でした。", ""),
    ("灯油の費用は、1時間あたり約14.2円である。", "Cost of kerosene heat is about 14.2 yen per 1kWh of heat.", "1kWh"),
    ("灯油の熱は、1kWhあたり約14.2円である。", "Cost of kerosene heat is about 14.2 yen per 1kWh of heat.", ""),
    ("電気代は、1時間あたり約31円である。", "1時間あたりの電気代は約31円（990W × 31円/kWh）です。", ""),
])
def test_a_wrong_rank_or_a_wrong_per_unit_is_not_supported(claim, evidence, why):
    """根拠: 2 回目の採点の誤り 2 件（54.0% の答えがあるのに 30.9% を 1 位と書いた・熱 1kWh あたりの値を 1 時間あたりと書いた）。どちらも照合の LLM は支持と答えた。"""
    shelf = Shelf([{"title": "資料", "source": "web", "snippet": evidence}])
    verdict, reason = rj.after(claim, "supported", [(1, 1)], shelf)
    assert (verdict, bool(why)) == (("partially_supported", True) if why else ("supported", False)) and why in reason


@pytest.mark.parametrize("claim,lack,text", [
    ("導入費用は60万円である。", "最大60万円", "導入費用は最大60万円である。"),                                                    # 値の言い方は、値の所に
    ("応募は10倍に増えた。", "10倍以上", "応募は10倍以上に増えた。"),
    ("光熱費は年2万円減る。", "可能性がある", "光熱費は年2万円減る可能性がある。"),                                                  # 言い切りの強さは、文の終わりに
    ("離職は57%減った。", "英国の61社の調査", "離職は57%減った（英国の61社の調査）。"),                                              # 話の範囲は、括弧に
    ("離職は57%減った。", "3年後には週休2日のスタイルに戻した", ""), ("離職は57%減った。", "達成したそうです", ""),                    # 文の切れ端
    ("生産性は上がった。", "雇用は1.86%増", ""), ("離職は57%減った。", "欠勤は65%", ""),                                            # 別の値
])
def test_only_real_conditions_are_added_to_a_claim(claim, lack, text):
    """目的: 照合の返事を、値の条件や話の範囲のときだけ文に足す。
    根拠: 返事をそのまま足していた版では、伏せた採点の 4 本で足した 33 個のうち 20 個ほどが文の切れ端で、1 個は別の値（雇用の 1.86% を生産性に）を持ち込んだ（2026-12-25）。
    対象: research_judge.mended。評価: 値の言い方は値の所、可能性は文の終わり、範囲は括弧。切れ端と別の値は足さない。"""
    assert rj.mended(claim, lack) == (text if text else rj.mended(claim, lack) if rj.mended(claim, lack) in ("", claim) else "足さない")


def test_a_row_that_names_no_subject_is_found():
    """目的・根拠: 「3カ月間の治療で、標準治療と比較して有意に症状を抑えることができた」（別の薬の試験）が、問いの治療の結果として結論の先頭に載った（2026-12-25）。
    対象: research_judge.subjectless。評価: 主語の無い文だけを見つける。結論の候補（research_conclude.candidates）には入れない。"""
    from app.workflows import research_conclude as rcc

    bare = "3カ月間の治療で、標準治療と比較して有意に症状を抑えることができた。"
    named = ["舌下免疫療法は、症状を 30% 軽くする。", "厚生労働省によると、2025 年の実施は 0.9% だった。", "約 7 割の患者で効果が出る。", "費用も年 3 万円で済む。", "窓の断熱が先である。"]
    assert rj.subjectless(bare) and not any(map(rj.subjectless, named))
    rows = [{"text": t, "verdict": "supported"} for t in [bare, *named]]
    assert bare not in [r["text"] for r in rcc.candidates(rows)]


def test_a_clinic_s_price_label_is_not_put_on_an_answer_without_a_price():
    """根拠: 「3〜5 年の継続が必要である（ある医院の料金を含む）」と、料金の話でない結論に付いた（2026-12-25 の実走）。対象: Checker.compose。評価: 金額のある答えにだけ付く。"""
    checker = rc.Checker([{"title": "資料", "url": "https://a.test/", "source": "web", "snippet": "費用は月 3,000 円である。"}], None)
    row = {"id": "c1", "text": "費用は月 3,000 円で、3 年続ける。", "case": "ある医院の料金", "cited": [1], "points": [(1, 1)], "per_source": {"1": "supported"}, "verdict": "supported", "section": "費用"}
    said = lambda text: checker.compose("結論", text, [row])["text"]      # noqa: E731
    assert said("治療は 3 年続ける必要がある。") == "治療は 3 年続ける必要がある。" and "ある医院の料金" in said("費用は月 3,000 円である。")


def test_a_survey_value_says_when_it_was_taken():
    """目的: 調査や統計の値に、いつの物かを必ず付ける。
    根拠: 2019 年と 2020 年の調査が、年の無いまま今の事として並び、「廃止の理由」が食い違って見えた（2026-12-26 の伏せた採点。1 本の報告で 5 行）。
      過去の全記録 5,447 行で試し、30 行ほどに効いて、誤りは「2022年2月から9月までの間」を拾った 1 行だけだった。その形も除いた。
    対象: research_judge.undated / left_out。評価: 根拠の文か前置きの文に時期が 1 つだけあれば、その時期を返す。時期がもう書いてある行・値の無い行・時期が 2 つある文・期間の始まり・調査でない文には、何も足さない。"""
    from app.workflows import research_judge as rj
    from app.workflows.research_sentences import Shelf

    text = "\n\n".join(["観光庁が2019年に行った調査（223件が回答）では、廃止の理由は次のとおりでした。", "| 理由 | 割合 |\n| --- | --- |\n| 旅館業または特区民泊に切り替えるため | 57.8% |\n| 収益が見込めないため | 7.2% |",
                        "## ほか\n\n令和2年11月の調査では、収益が見込めないためが49.1%で最も多くなりました。", "2019年の調査では7.2%でしたが、2020年の調査では49.1%に増えています。",
                        "2022年2月から9月までの間に、施設の約4分の1が使わずに終わっていたことが調査で分かりました。", "この会社の売上は、2024年に30%増えて過去最高になりました。"])
    shelf = Shelf([{"title": "", "snippet": text}])
    at = {word: next(s for s, x in enumerate(shelf.sentences(1), 1) if word in x.text) for word in ("57.8%", "令和2年", "増えています", "4分の1", "30%")}
    said = lambda claim, word: rj.undated(claim, [(1, at[word])], shelf)
    assert said("廃止の理由は、旅館業への切り替えが57.8%で最も多い。", "57.8%") == "2019年の調査" == rj.left_out("廃止の理由は、旅館業への切り替えが57.8%で最も多い。", [(1, at["57.8%"])], shelf)[0]
    assert said("収益が見込めないためが49.1%で最も多い。", "令和2年") == "令和2年11月の調査"
    assert rj.mended("収益が見込めないためが49.1%で最も多い。", "令和2年11月の調査") == "収益が見込めないためが49.1%で最も多い（令和2年11月の調査）。"
    assert not said("2019年は、旅館業への切り替えが57.8%で最も多い。", "57.8%") and not said("廃止の理由は、旅館業への切り替えが最も多い。", "57.8%")
    assert not said("収益が見込めないためが49.1%に増えた。", "増えています") and not said("施設の約4分の1が使わずに終わった。", "4分の1") and not said("売上は30%増えた。", "30%")
