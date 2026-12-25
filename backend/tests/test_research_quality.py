"""DeepResearch の数値の根拠と文章の質（根拠の無い数値を外す・照合していない数値を分けて知らせる・品質の物差し）。

目的: 利用者「根拠がない数値は載せたくない・文章の質を高める」。検証で根拠が確認できなかった数値は、その文ごと本文から外して一覧に出す。
時間切れで照合していない数値は外さず、未照合と知らせる。
評価: 外した後に根拠の無い数値が 0・ほかの文は残る・未照合の数値を「根拠の無い数値」と数えない。
対象: file:backend/app/workflows/research_quality.py, file:backend/app/workflows/research_check.py
根拠: 2026-12-03 利用者の方針と 12/02 の実レポート（Mu-metal 25〜35 dB が 5 回以上・英字の出典の印 322 か所・根拠の無い数値）。
2026-12-25: 重なりの統合・段落の書き直し・数値の再検索・章の編集の試験は、報告を 1 行 1 事柄の一覧にして、その段をやめたので消した。
"""
from app.workflows import research_quality as rq
from tests.research_fakes import FakeLlm, checked


REPORT = """## エグゼクティブサマリー

Mu-metal は 60 Hz で 30 dB の遮蔽を示す。[1]

## 主要分析

Mu-metal は 60 Hz で 25〜35 dB の遮蔽を示すと報告されている。[1] 銅箔は 17 µm で 90 dB の遮蔽効果がある。[2] 構造は多層で、設計の自由度が高い。[2]

## 構造・機能・統合評価

Mu-metal は 60 Hz で 25〜35 dB の遮蔽を示すと報告されている。[3] 多層の積層は加工の工程が増える。[3]
"""


def test_metrics_measure_duplicates_stray_marks_and_conditions():
    m = rq.report_metrics(REPORT + "\n別の文で壊れた印を持つ。[RD] 数は 1 つの値 12 mm で測定した。\n", 3)
    assert m["duplicate_sentences"] == 1 and m["broken_citation_marks"] == 1
    assert 0 < m["cited_sentence_ratio"] < 1
    assert m["conditioned_number_ratio"] is not None


def test_numeric_ungrounded_claims_are_selected_and_counted():
    claims = [{"id": "a", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_found"},
              {"id": "b", "text": "構造は多層である。", "verdict": "not_found"},
              {"id": "c", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "supported"}]
    assert [c["id"] for c in rq.ungrounded_numeric(claims)] == ["a"]
    assert rq.report_metrics(REPORT, 3, claims)["ungrounded_numbers"] == 1
    assert rq.report_metrics(REPORT.replace("銅箔は 17 µm で 90 dB の遮蔽効果がある。[2] ", ""), 3, claims)["ungrounded_numbers"] == 0


def test_band_only_and_absence_sentences_are_not_evidence_numbers():
    assert rq.is_evidence_number("銅箔は 17 µm で 90 dB の遮蔽効果がある。")
    assert not rq.is_evidence_number("THz帯（0.2〜2.5 THz）では FTIR で測定する。")          # 帯域の説明
    assert not rq.is_evidence_number("曲げ半径 1 mm 以下の定量的データは確認できていない。")  # 不在を述べる文
    assert not rq.is_evidence_number("SE ばらつき 2 dB 以内を大面積均一性の基準とする。")      # 提案の基準値


def test_not_checked_numbers_are_not_ungrounded_but_counted_as_unchecked():
    """目的: 時間切れで照合していない数値を「根拠の無い数値」として外さない（12/04 B0）。評価: not_found は外す対象・not_checked は別に数える。"""
    claims = [{"id": "a", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_checked"},
              {"id": "b", "text": "銅箔は 17 µm で 90 dB の遮蔽効果がある。", "verdict": "not_found"}]
    assert [c["id"] for c in rq.ungrounded_numeric(claims)] == ["b"] and [c["id"] for c in rq.unchecked_numeric(claims)] == ["a"]


ITEMS = [("銅箔は 17 µm で 90 dB の遮蔽効果がある。", [1]), ("構造は多層で、設計の自由度が高い。", [1])]
SOURCES = [{"title": "Thin copper foil shielding study", "url": "https://example.org/p", "snippet": "Multilayer structure. " * 30}]


def test_ungrounded_numbers_are_removed_with_their_sentence_and_listed():
    """根拠の無い数値の文だけが消え、同じ観点のほかの文と出典は残る。書き直しは頼まない。"""
    out = checked(ITEMS, SOURCES, FakeLlm(verdict=lambda claim: "N" if "90 dB" in claim else "S"))
    body, _, result = out["report"].partition("## 検証の結果")
    assert "90 dB" not in body and "構造は多層で、設計の自由度が高い。[1]" in body
    assert "90 dB" in result and "根拠が見当たらない" in result and out["removed_numbers"] and out["quality"]["ungrounded_numbers"] == 0


def test_numbers_that_ran_out_of_time_stay_and_are_said_to_be_unchecked():
    out = checked(ITEMS, SOURCES, FakeLlm(), budget_s=0)
    assert "90 dB" in out["report"].split("## 検証の結果")[0] and out["removed_numbers"] == []
    assert out["unchecked_numbers"] == out["quality"]["unchecked_numbers"] == 1 and out["quality"]["ungrounded_numbers"] == 0 and "未照合" in out["report"]
