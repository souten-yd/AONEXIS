"""DeepResearch の数値の根拠と文章の質（根拠の無い数値を外す・書き直しで数値を増やさない・再検索の配分・重複の統合・品質の物差し）。

目的: 利用者「根拠がない数値は載せたくない・弾くと文章がおかしくなる場合は見直す・文章の質を高める」。検証で根拠が確認できなかった数値は
再検索し、それでも無ければ本文から外す。外して文が崩れる段落は書き直し、書き直しで新しい数値が増えないことを決定論で確かめる。
評価: 外した後に根拠の無い数値が 0・書き直しが数値を足したら採らず文ごと消す・数値の再検索が先に予算を使う・同じ事実は 1 か所だけ残る。
対象: file:backend/app/workflows/research_quality.py, file:backend/app/workflows/research_verify.py, file:backend/app/workflows/deep_research.py
根拠: 2026-12-03 利用者の方針と 12/02 の実レポート（Mu-metal 25〜35 dB が 5 回以上・英字の出典の印 322 か所・根拠の無い数値）。
"""
import asyncio
import json

from app.workflows import research_quality as rq
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


REPORT = """## エグゼクティブサマリー

Mu-metal は 60 Hz で 30 dB の遮蔽を示す。[1]

## 主要分析

Mu-metal は 60 Hz で 25〜35 dB の遮蔽を示すと報告されている。[1] 銅箔は 17 µm で 90 dB の遮蔽効果がある。[2] 構造は多層で、設計の自由度が高い。[2]

## 構造・機能・統合評価

Mu-metal は 60 Hz で 25〜35 dB の遮蔽を示すと報告されている。[3] 多層の積層は加工の工程が増える。[3]
"""


def test_duplicates_are_merged_outside_summary_and_citations_move():
    out, dups = rq.dedupe_report(REPORT)
    assert len(dups) == 1 and dups[0]["section"] == "構造・機能・統合評価"
    assert out.count("25〜35 dB") == 1
    assert "[3]" in out.split("## 構造")[0] or "[1][3]" in out   # 消した文の出典は残す側へ移る
    assert "30 dB" in out   # サマリーの再掲は消さない


def test_metrics_measure_duplicates_stray_marks_and_conditions():
    m = rq.report_metrics(REPORT + "\n別の文で壊れた印を持つ。[RD] 数は 1 つの値 12 mm で測定した。\n", 3)
    assert m["duplicate_sentences"] == 1 and m["broken_citation_marks"] == 1
    assert 0 < m["cited_sentence_ratio"] < 1
    assert m["conditioned_number_ratio"] is not None


def test_check_rewrite_rejects_new_numbers_and_leftover_removed_numbers():
    old = "銅箔は 90 dB の遮蔽がある。[2] 構造は多層である。[2]"
    assert rq.check_rewrite(old, "構造は多層である。[2]", {90.0}) == []
    assert rq.check_rewrite(old, "銅箔は 95 dB の遮蔽がある。[2]", {90.0})        # 新しい数値
    assert rq.check_rewrite(old, "銅箔は 90 dB の遮蔽がある。[2]", {90.0})        # 外す数値が残る
    assert rq.check_rewrite(old, "構造は多層である。[2][9]", {90.0})              # 新しい出典の印


def _target(text):
    return {"id": "c1", "text": text, "verdict": "not_found", "reasons": ["本文に見当たらない"], "researched": ["q1"]}


def test_strip_numbers_deletes_only_the_sentence_and_never_asks_an_llm():
    """根拠の無い数値の文だけが消え、同じ段落のほかの文と出典は残る。
    以前は段落を LLM に書き直させていた（試験名 …rewrites_when_valid…）。2026-12-25 の依頼で、全体・段落の書き直しをやめて文ごとの決まりに替えたので、
    「書き直しが通ったとき」の期待は無くなった。数値が残らない・ほかの文が残る、という元の期待は変えていない。"""
    report = "## 主要分析\n\n銅箔は 17 µm で 90 dB の遮蔽効果がある。[2] 構造は多層で、設計の自由度が高い。[2]\n"
    out, removed = rq.strip_numbers(report, [_target("銅箔は 17 µm で 90 dB の遮蔽効果がある。")])
    assert "90 dB" not in out and "構造は多層で、設計の自由度が高い。[2]" in out and "## 主要分析" in out
    assert removed[0]["method"] == "delete" and removed[0]["researched"] == ["q1"] and any("90" in n for n in removed[0]["numbers"])
    assert rq.strip_numbers(report, [_target("アルミ箔は 5 µm で 20 dB である。")]) == (report, [])      # 本文に無い主張は、何も変えない


def test_numeric_ungrounded_claims_are_selected_and_counted():
    claims = [{"id": "a", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_found"},
              {"id": "b", "text": "構造は多層である。", "verdict": "not_found"},
              {"id": "c", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "supported"}]
    assert [c["id"] for c in rq.ungrounded_numeric(claims)] == ["a"]
    assert rq.report_metrics(REPORT, 3, claims)["ungrounded_numbers"] == 1
    assert rq.report_metrics(REPORT.replace("銅箔は 17 µm で 90 dB の遮蔽効果がある。[2] ", ""), 3, claims)["ungrounded_numbers"] == 0


def test_numeric_queries_use_numbers_title_and_doi_and_direct_urls():
    sources = [{"title": "Shielding of thin copper foils - Journal", "url": "https://doi.org/10.1000/abc.123", "snippet": ""}]
    claim = {"text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "cited": [1]}
    qs = rv.numeric_queries(claim, sources)
    assert qs[0].startswith("17 µm 90 dB") and any("10.1000/abc.123" in q for q in qs)
    urls = rv.direct_urls(claim, sources)
    assert any("doi.org" in u for u in urls) and any("europepmc" in u for u in urls) and any("arxiv" in u for u in urls)


def test_followup_gives_numeric_claims_the_budget_first():
    report = ("## 主要分析\n\n設計では構造が多層であることが重要である。[1] 銅箔は 17 µm で 90 dB の遮蔽効果がある。[1]\n")
    sources = [{"title": "Thin copper foil shielding study", "url": "https://example.org/p", "snippet": "x" * 300}]
    asked: list[str] = []

    async def search(q):
        asked.append(q)
        return []

    ledger = rv.BudgetLedger(10)
    ledger.alloc.update(gap_fill=1, contradiction=0)
    ledger.used = {k: 0 for k in ledger.used}
    for k in ("overview", "quantitative", "origin"):
        ledger.alloc[k] = 0
    run(rv.verify_report(report, sources, complete=None, ledger=ledger, search=search))
    assert asked and "17 µm" in asked[0]   # 1 件しか使えない予算は、数値の主張が使う


def test_verify_report_removes_ungrounded_number_and_lists_it():
    report = "## 主要分析\n\n銅箔は 17 µm で 90 dB の遮蔽効果がある。[1] 構造は多層で、設計の自由度が高い。[1]\n"
    sources = [{"title": "Thin copper foil shielding study", "url": "https://example.org/p", "snippet": "Multilayer structure. " * 30}]
    out = run(rv.verify_report(report, sources, complete=None))
    body = out["report"].split("## 検証の結果")[0]
    assert "90 dB" not in body and "多層" in body
    assert "外した数値" in out["report"] and out["removed_numbers"]
    assert out["quality"]["ungrounded_numbers"] == 0


def test_band_only_and_absence_sentences_are_not_evidence_numbers():
    assert rq.is_evidence_number("銅箔は 17 µm で 90 dB の遮蔽効果がある。")
    assert not rq.is_evidence_number("THz帯（0.2〜2.5 THz）では FTIR で測定する。")          # 帯域の説明
    assert not rq.is_evidence_number("曲げ半径 1 mm 以下の定量的データは確認できていない。")  # 不在を述べる文
    assert not rq.is_evidence_number("SE ばらつき 2 dB 以内を大面積均一性の基準とする。")      # 提案の基準値


def test_edit_sections_rejects_dropped_citations():
    """目的: 最後の編集が出典の印を落とした章は採らない（出典つきの文の割合が下がるのを防ぐ・12/03 の評価）。"""
    import asyncio
    import json

    from app.workflows import research_quality as rq

    part = "## 主要分析\n\n" + "銅箔の遮蔽は帯域で効果が大きいと報告されている[1]。アルミ箔も同様の傾向を示す[2]。" * 12 + "\n"

    async def complete(messages, **kw):
        return json.dumps({"text": part.replace("[2]", "").strip()})

    out, stat = asyncio.run(rq.edit_sections(part, complete, asyncio.Semaphore(1)))
    assert stat["rejected"] == 1 and stat["edited"] == 0
    assert "[2]" in out


def test_not_checked_numbers_are_not_ungrounded_but_counted_as_unchecked():
    """目的: 時間切れで照合していない数値を「根拠の無い数値」として外さない（12/04 B0）。評価: not_found は外す対象・not_checked は別に数える。"""
    claims = [{"id": "a", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_checked"},
              {"id": "b", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_found"}]
    assert [c["id"] for c in rq.ungrounded_numeric(claims)] == ["b"] and [c["id"] for c in rq.unchecked_numeric(claims)] == ["a"]
