"""資料の本文を文に分けて番号を付ける部品の試験。

目的: 書き手が指した `[12.3]` から、資料 12 の 3 つ目の文・原文の抜粋・本文の中の位置を取り出せること。モデルの印の書き方のゆれをそろえること。
評価: 分けた文は原文の位置と一致する。折り返した行はつなぎ、見出し・表の行は分ける。数値の小数点では切らない。資料の枠に入りきらないときは、
観点の語と数値を含む文を先に選ぶ。目次・問いかけ・リンクだけの行は後回し。無い番号は空で返す（落ちない）。
根拠: 2026-12-25 の依頼「根拠の文まで指す書き方」。設計は docs/design-research-renewal.md §2.2 の 5。
対象: file:backend/app/workflows/research_sentences.py
"""
import pytest

from app.workflows import research_sentences as rs

BODY = ("# 家庭用蓄電池の価格\n\n2026年の平均価格は 11.8 kWh の機種で 214.2 万円です。\nこの額は工事費を含み、\n地域によって差があります。\n\n"
        "- 目次\n- 蓄電池とは？\n\n| 容量 | 価格 |\n| --- | --- |\n| 5kWh | 90万円から120万円くらいまで（工事費込み） |\n\nThe price fell by 3.5% in 2025. It rose again in 2026, e.g. in Tokyo.")


def test_sentences_keep_their_place_in_the_source():
    found = rs.split(BODY)
    assert found and all(BODY[s.at:s.end].strip() and s.text for s in found)
    assert [s.at for s in found] == sorted(s.at for s in found)
    texts = [s.text for s in found]
    assert any("11.8 kWh の機種で 214.2 万円です。" in t for t in texts)                    # 小数点では切らない
    assert any("工事費を含み" in t and "地域によって差" in t for t in texts)                  # 文の途中の改行はつなぐ
    assert any("3.5%" in t for t in texts) and any("90万円" in t for t in texts)


def test_quote_returns_the_original_words_and_the_place():
    shelf = rs.Shelf([{"title": "価格", "source": "web", "snippet": BODY}])
    at = next(i for i, s in enumerate(shelf.sentences(1), 1) if "214.2" in s.text)
    quote = shelf.quote(1, at)
    assert quote["n"] == 1 and quote["sentence"] == at and quote["ok"] is True and "214.2 万円" in quote["quote"]
    assert BODY[quote["at"]:].lstrip("# \n").startswith(quote["quote"][:8]) or quote["quote"][:8] in BODY[quote["at"]:quote["at"] + 80]
    assert shelf.text(1, 999) == "" and shelf.text(9, 1) == ""                             # 無い番号は空


def test_block_shows_the_sentences_that_answer_the_aspect_first():
    filler = "\n\n".join(f"この章では、制度の歴史の{i}番目の出来事について、当時の関係者の話を順に紹介していきます。" for i in range(60))
    shelf = rs.Shelf([{"title": "価格", "source": "web", "snippet": filler + "\n\n" + BODY}])
    block = shelf.block(1, "蓄電池の価格 2026年", 500)
    assert block.startswith("[1] (web) 価格") and "214.2 万円" in block and len(block) < 700
    shown = [line for line in block.splitlines() if line.startswith("[1.")]
    assert shown and all(rs.points_of(line)[0][1] > 0 for line in shown)


@pytest.mark.parametrize("written,points", [
    ("本文[12.3]。", [(12, 3)]), ("本文[12.3, 12.5]。", [(12, 3), (12, 5)]), ("本文［１２．３］。", [(12, 3)]), ("本文【12.3】。", [(12, 3)]),
    ("本文[12.3][7.1]。", [(12, 3), (7, 1)]), ("本文[12]。", [(12, 0)]), ("本文[R12]。", [(12, 0)]), ("本文[12.3-5]。", [(12, 3), (12, 4), (12, 5)])])
def test_marks_written_in_different_ways_are_read_the_same(written, points):
    assert rs.points_of(rs.tidy(written)) == points
    assert rs.unmarked(rs.tidy(written)).strip() == "本文。"


def test_a_sentence_that_limits_the_one_before_is_handed_over_together():
    """根拠: 「平均 240.6 万円」の次の文（1 社の 22 件の値で、全国平均ではない）が渡らず、書き手も照合も条件を落とした（2026-12-25 の採点）。ページの更新日だけの文は、事業の出来事と読み違えられたので渡さない。
    評価: 字数が足りないときも、値のある文と、そのすぐ後の断りの文が一緒に選ばれる。"""
    other = "".join(f"この会社の{name}は、最寄りの駅から歩いて行ける場所にあり、見学の申し込みを受け付けています。" for name in ("本社", "支店", "倉庫", "工場", "研究所", "食堂", "売店", "寮"))
    text = other + "家庭に置く蓄電池の設置費用は、工事の費用まで含めて平均で240.6万円という結果になりました。ただし、これは自社で集めた見積もり22件の値なので、全国の平均としては扱えません。" + other + "\n\n最終更新日：2026年11月6日。"
    block = rs.Shelf([{"title": "", "url": "https://a.test/", "snippet": text}]).block(1, "蓄電池の設置費用", 120)
    assert "240.6万円" in block and "見積もり22件" in block and "最終更新日" not in block


FEES = """# 小児近視治療の費用

## オルソケラトロジー

2 年目からは、来院ごとに 5,500 円の管理費とレンズ代がかかります。

## レッドライト治療

### 初年度のお支払い目安

初年度は、機器の貸与と検査を合わせて 270,600 円から 280,500 円です。

2 年目以降は、サブスクリプションと定期検査で年間 約 121,000 円が目安です。

| 支払い方法 | 初年度合計 |
| --- | --- |
| 毎月払いにした場合（機器の貸与と検査と診察とサポートを全部含めて、税込みで計算した合計の額） | 280,500 円 |
| 一括払いにした場合（機器の貸与と検査と診察とサポートを全部含めて、税込みで計算した合計の額） | 270,600 円 |
"""


def test_a_sentence_is_shown_with_the_headings_and_columns_above_it():
    """目的: 値だけの文が、だれの・何の値かを、書き手と照合が見て分かること。
    根拠: 料金のページの「2 年目以降は年間約 121,000 円」（レッドライト治療の節）が、隣の治療の費用として結論に載り、照合も通った（2026-12-25 の伏せた採点）。
    対象: Shelf.place・lines・block。評価: 上の段の見出しも付く。ページの題名（1 つだけの一番上の段）は付けない。表の続きの行には列の名前が付く。同じ所が続けば 1 度だけ。"""
    shelf = rs.Shelf([{"title": "料金", "source": "web", "snippet": FEES}])
    at = {s: x.text for s, x in enumerate(shelf.sentences(1), 1)}
    year = next(s for s, text in at.items() if "121,000" in text)
    once = next(s for s, text in at.items() if "一括払い" in text)
    assert shelf.place(1, year) == "レッドライト治療 ＞ 初年度のお支払い目安"
    assert shelf.place(1, once).endswith("＞ 列: | 支払い方法 | 初年度合計 |")
    assert shelf.lines([(1, year), (1, year)]) == [f"〔{shelf.place(1, year)}〕", *[f"[1.{year}] {at[year]}"] * 2]
    assert "〔レッドライト治療" in shelf.block(1, "2 年目の費用", 3_000) and "〔小児近視治療の費用" not in shelf.block(1, "2 年目の費用", 3_000)
    assert shelf.place(1, 99) == "" == rs.Shelf([{"title": "", "snippet": "見出しの無い文が、ここに 1 つだけあります。長さは三十字を超えます。"}]).place(1, 1)


def test_a_figure_in_another_topic_s_source_can_be_borrowed():
    """目的: ほかの観点で集めた資料に載っている値も、使えるようにする。
    根拠: 眼鏡とコンタクトの値段が、読んだ資料に載っていたのに、費用の観点に渡していなかったので抜けた（2026-12-25 の伏せた採点）。
    対象: Shelf.across。評価: 観点に近い、値のある文だけが、1 件から 2 つまで、字数の枠の中で返る。関係の無い観点では何も返らない。"""
    shelf = rs.Shelf([{"title": "", "snippet": FEES}, {"title": "", "snippet": "近視を抑える眼鏡の費用は、フレーム代のほかに 77,000 円かかります。\n\nこの眼鏡は、6 年間の追跡でも安全に使われました。"}, {"title": "", "snippet": "費用についての詳しい説明は、受診したときにご案内します。"}])
    assert (2, 1) in shelf.across([1, 2, 3], "方法ごとの費用", 1_000) and all(n != 3 for n, _ in shelf.across([1, 2, 3], "方法ごとの費用", 1_000))
    assert shelf.across([2], "方法ごとの費用", 10) == [] == shelf.across([1, 2, 3], "量子もつれ", 1_000)
