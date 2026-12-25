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
    対象: Shelf.place・lines・block。評価: 上の段の見出しも付く。ページの題名（1 つだけの一番上の段）は付けない。表の行には、値ごとに列の名前が付く（元の文は変えない）。同じ所が続けば 1 度だけ。"""
    shelf = rs.Shelf([{"title": "料金", "source": "web", "snippet": FEES}])
    at = {s: x.text for s, x in enumerate(shelf.sentences(1), 1)}
    year = next(s for s, text in at.items() if "121,000" in text)
    once = next(s for s, text in at.items() if "一括払い" in text)
    assert shelf.place(1, year) == "レッドライト治療 ＞ 初年度のお支払い目安"
    assert shelf.told(1, once).endswith("| 初年度合計: 270,600 円 |") and shelf.text(1, once) == at[once] and "初年度合計" not in at[once]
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


CARDS = """## 3 つの治療

角膜を矯正するレンズ（夜間）

方法

就寝中に特殊な形のレンズを装用して角膜の形を一時的に平らに矯正する

抑制効果の目安

装用 2 年で約 32〜63% 抑制（日本近視学会の情報）

費用の目安

初期含め年 15〜20 万円前後

日中のソフトレンズ

方法

日中に使い捨てレンズを装用して遠くを見る力と近視の抑制を両立させる方法

注意点

自分で付け外しができることが前提で、低年齢では難しいことがある

抑制効果の目安

装用 3 年で約 59% 抑制

費用の目安

月 1 万円前後

"""


def test_a_card_of_short_lines_is_handed_over_with_its_name():
    """目的: 名前・方法・効果・費用を短い行で縦に並べた所の値に、名前の行を付けて渡す。
    根拠: 名前のある文が字数の枠から落ち、ソフトレンズの「3 年で約 59%」を、上に見えていた別の治療の値として書いた（2026-12-25 の実物）。
    対象: pick。評価: 値の文を選んだら、句点で終わっていない前の文も入る。言い切った文の後の文には、前の文を足さない。"""
    own = rs.split(CARDS + "この治療は、毎年の検査がいる治療です。長く続けることが大切な治療です。" * 9)
    value = next(i for i, x in enumerate(own, 1) if "59%" in x.text)
    name = next(i for i, x in enumerate(own, 1) if "日中のソフトレンズ" in x.text)
    assert name < value and {name, value} <= set(rs.pick(own, "装用 3 年で約 59% 抑制", 330))
    plain = rs.split("最初の文は、ここで句点を付けて言い切っているので、後ろの文とは別の話として、別々に扱うことができます。\n\n二つ目の文には、59% という値が書いてあり、こちらも句点を付けて、ここで言い切っています。")
    assert len(plain) == 2 and rs.pick(plain, "59%", len(plain[1].text)) == [2]


def test_a_row_of_a_price_table_is_found_by_its_heading_and_columns():
    """目的: 料金表の行を、費用の観点に渡す。
    根拠: 「| オルソケラトロジー | 5,500円 | 165,000円 |」には「費用」の語が無いので、周りの説明の文に負けて渡らなかった（2026-12-25 の実物）。
    対象: Shelf.block。評価: 字数の枠が狭くても、表の行が入る。"""
    talk = "\n\n".join(f"費用のことは、受診したときに係の者が詳しくご案内しますので、気軽に聞いてください（その {i}）。" for i in range(12))
    page = f"## 案内\n\n{talk}\n\n## 治療ごとの費用\n\n| 治療 | 初年度 | 2 年目以降 |\n| --- | --- | --- |\n| 夜のレンズ（検査と診察とケア用品とサポートの全部を含む合計の額で、税込み） | 165,000円 | 5,500円 |\n| 目薬（検査と診察とサポートの全部を含む合計の額で、税込み。薬の量で変わる） | 30,000円 | 30,000円 |\n"
    shown = rs.Shelf([{"title": "", "source": "web", "snippet": page}]).block(1, "治療ごとの費用", 300)
    assert "165,000円" in shown and "初年度: 165,000円 | 2 年目以降: 5,500円 |" in shown


def test_every_value_of_a_table_row_is_named_by_its_own_column():
    """目的: 1 つの文に表の行が 2 つ入っていても、どの値がどの列かを数えずに分かるようにする。
    根拠: 「目薬 | 5,500円 | 約 30,000円」の 5,500 円（検査代）を、初年度の費用として書いた（2026-12-25 の実物）。
    対象: Shelf.told。評価: 列の数の合う行だけに名前を付ける。空の値・見出しの行・区切り線は出さない。列の数が違う行と、表でない縦棒はそのまま。"""
    table = "| 治療 | 検査 | 初年度 |\n| --- | --- | --- |\n| レンズ | 5,500円 | 165,000円 |\n| 目薬 | 5,500円 | 約 30,000円 |\n| 赤い光 | | 270,600円 |\n| 合計だけ | 1円 |\n"
    shelf = rs.Shelf([{"title": "", "snippet": table}, {"title": "", "snippet": "型は str | None | int のどれかで、これは表ではありません。説明の文が続きます。"}])
    told = " ".join(shelf.told(1, s) for s in range(1, len(shelf.sentences(1)) + 1))
    assert "| レンズ | 検査: 5,500円 | 初年度: 165,000円 |" in told and "| 目薬 | 検査: 5,500円 | 初年度: 約 30,000円 |" in told and "| 赤い光 | 初年度: 270,600円 |" in told
    assert "---" not in told and "| 合計だけ | 1円 |" in told and shelf.told(2, 1) == shelf.text(2, 1)


def test_the_search_engine_is_not_shown_as_the_author():
    """目的: 検索エンジンの名前を、調べた人の名前として書かせない。
    根拠: 「DuckDuckGoの研究では、生産性が 40% 向上した」と 8 か所に書かれ、伏せた採点で 2 文が誤りになった（2026-12-25）。
    対象: research_sentences.publisher・Shelf.block。評価: 書き手には資料のサイト名を見せる。URL の無い資料（手元の文書）は、これまでどおり出どころの名前。"""
    page = {"title": "週休3日制の試行", "url": "https://www.example.org/a", "source": "DuckDuckGo", "snippet": "週休3日制の試行では、離職が 57% 減った。"}
    assert rs.publisher(page) == "example.org" and rs.publisher({"url": "local:memo.md", "source": "RAG"}) == "RAG" and rs.publisher({}) == ""
    assert "DuckDuckGo" not in (block := rs.Shelf([page]).block(1, "離職", 400)) and "(example.org" in block


def test_sentences_without_figures_can_be_borrowed_when_a_topic_is_thin():
    """目的・根拠: 検索が外れた観点（行が 3 未満）を、集めた資料の全部から引き直す。理由や条件には値が無いので、値のある文だけを見ると引けない（2026-12-25 の「やめた会社の理由」）。
    対象: Shelf.across の valued。評価: 既定は値のある文だけ。valued=False なら値の無い文も出る。"""
    shelf = rs.Shelf([{"title": "事例", "url": "https://a.test/", "snippet": "休みを増やす制度をやめた理由は、取引先からの連絡に応えられなくなったことである。\n休みを増やす制度の試行は 2023 年に 12 社で行われた。"}])
    spoken = lambda **kw: " ".join(shelf.text(*p) for p in shelf.across([1], "休みを増やす制度 やめた理由", 800, 3, **kw))      # noqa: E731
    assert "取引先" not in spoken() and "取引先" in spoken(valued=False)


def test_the_sentences_next_to_a_picked_one_go_with_it():
    """目的: 値の条件や断りが隣の文に書いてあるとき、書き手に一緒に見せる。
    根拠: 点の高い文だけを飛び飛びに渡していたら、「39 秒が 13 秒になる」の次の「これは計算例で、実測ではない」が見えず、実測として書いた。
      伏せた採点の 4 回目で、間違いの多くがこの形だった（2026-12-25）。
    対象: pick・Shelf.beside・Shelf.lines。評価: 前後の文が一緒に選ばれ、見出しの向こうは連れて来ない。間を飛ばした所に「…」が入る。字数の枠は守る。"""
    filler = "この段落では、背景となる事柄を順番に説明しており、値は出てこない文が続いている。"
    text = "\n\n".join(["## 速さ", filler, "読み込みの時間は、条件をそろえて比べると 39 秒が 13 秒になる。", "ただし、これは平均の待ち時間から求めた計算例で、測った値ではないと著者は書いている。", *[f"{i} 番目の補足。{filler}" for i in range(8)],
                        "## 別の話", f"別の話の始め。{filler}"])
    shelf = rs.Shelf([{"title": "", "source": "web", "snippet": text}])
    own = shelf.sentences(1)
    value = next(i for i, x in enumerate(own, 1) if "39 秒" in x.text)
    room = sum(len(own[value - 1 + d].text) for d in (-1, 0, 1)) + 5
    assert rs.pick(own, "読み込みの時間", room) == [value - 1, value, value + 1]
    assert rs.pick(own, "読み込みの時間", len(own[value - 1].text)) == [value]
    last = next(i for i, x in enumerate(own, 1) if x.text.startswith("7 番目"))
    assert (1, last + 1) not in shelf.beside([(1, last)], 9_999) and own[last].text.startswith("## 別の話")
    assert shelf.beside([(1, value)], 0) == [(1, value)] and shelf.beside([(1, value)], 9_999) == [(1, value - 1), (1, value), (1, value + 1)]
    assert "…" in shelf.lines([(1, value), (1, value + 3)]) and "…" not in shelf.lines([(1, value), (1, value + 1)])
    table = rs.Shelf([{"title": "", "snippet": FEES}])
    row = next(s for s, x in enumerate(table.sentences(1), 1) if "一括払い" in x.text)
    assert table.beside([(1, row)], 9_999) == [(1, row - 1), (1, row)]      # 表の行には、表の始め（列の名前のある所）だけ


def test_what_the_list_below_is_about_comes_with_its_rows():
    """目的: 表や箇条書きの行を、どこの・いつの・どんな前提の話かと一緒に見せる。
    根拠: 「東京都墨田区では、2026 年 4 月より以下のような条例改正を…」の下の 1 行だけが渡り、全国の旅館業の義務として書いた。2019 年の調査の表は時期が、
      試算の表は 1 泊の単価が落ちた（2026-12-26 の伏せた採点）。
    対象: Shelf.lead・Shelf.lines・pick。評価: 前置きの文が〔 〕に入り、見出しを越えない。表の行には、表の始めの 2 つが付く。前置きの文も並ぶときは、2 度は書かない。"""
    text = ("## 規制\n\n例えば、東京都墨田区では、2026年4月より以下のような条例改正を開始しています。\n\n【旅館業】営業中に、施設内もしくは規則に定める場所へ従事者を常駐させることが義務化\n\n"
            "## 収支\n\n営業を続けるには、近くの施設との競争に勝てるだけの特色が要ると言われています。\n\n"
            + "| 項目 | 民泊新法 | 旅館業 |\n| --- | --- | --- |\n" + "\n".join(f"| {name}（この試算で使う、都市部の平均的な物件の値） | {i}6,000円の場合 | {i}8,000円の場合 |" for i, name in enumerate(("1泊単価", "稼働率", "清掃費", "代行費", "年間売上"), 1)))
    shelf = rs.Shelf([{"title": "", "snippet": text}])
    at = {word: next(s for s, x in enumerate(shelf.sentences(1), 1) if word in x.text) for word in ("以下の", "常駐", "競争", "1泊単価", "年間売上")}
    assert shelf.lead(1, at["常駐"]) == at["以下の"] and not shelf.lead(1, at["競争"])
    assert "東京都墨田区" in "".join(shelf.lines([(1, at["常駐"])])) and "\n".join(shelf.lines([(1, at["以下の"]), (1, at["常駐"])])).count("墨田区") == 1
    assert (1, at["1泊単価"]) in shelf.beside([(1, at["年間売上"])], 9_999)
