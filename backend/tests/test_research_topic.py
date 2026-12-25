"""問いの中心の事柄が、検索語から落ちないこと。

目的: 観点の検索語が対象の名前と一般の語だけになり、問いと関係の薄い資料を集めるのを防ぐ。
根拠: 介護の人手不足の問いで、検索語が「介護施設 対策 効果 統計」「介護 施策 継続困難 理由」になり、転倒の予防・サービス提供の拒否の資料で 2 つの章が埋まった（2026-12-25 の実物）。
対象: app/workflows/research_outline.py の topic_of・with_topic・complete_outline。
評価: 抜けた検索語には足し、ほかに中身のある検索語・もう書いてある検索語・中心の事柄が取れない問いは変えない。
"""
from app.workflows import research_outline as ro

QUESTION = "介護施設の人手不足に効いた取り組みは何か。効果の数字と続かなかった理由"


def test_a_query_that_lost_the_topic_gets_it_back():
    """目的・根拠: 上の実物の計画をそのまま使う。対象: complete_outline。評価: 中身の無い 2 つだけが変わる。"""
    rows = {"施策ごとの効果": "介護施設 対策 効果 統計", "継続失敗の理由": "介護 施策 継続困難 理由", "ICT活用": "介護 ICT 導入 効果",
            "外国人材活用": "介護 外国人労働者 導入 成功", "採用": "介護施設 人手不足 採用"}
    out = ro.complete_outline(QUESTION, {"aspects": [{"name": n, "query": q} for n, q in rows.items()], "ja": ["介護施設 人手不足 取り組み 効果"]})
    assert [a.query for a in out.aspects][:5] == ["介護施設 人手不足 対策 効果 統計", "介護 人手不足 施策 継続困難 理由", "介護 ICT 導入 効果", "介護 外国人労働者 導入 成功", "介護施設 人手不足 採用"]


def test_the_topic_is_read_from_the_head_of_the_question():
    """目的: 中心の事柄の取り方。根拠: 「種類」「費用」のような一般の語を足しても、検索は良くならない。対象: topic_of・with_topic。評価: 一般の語と英字の名前の問いでは空、「の」が続けば最後の語。"""
    assert ro.topic_of("帯状疱疹ワクチンの種類ごとの効果と費用の違い") == ro.topic_of("Rust と Go のどちらを選ぶか") == ([], "")
    heads, topic = ro.topic_of("地方の路線バスの運転手不足を減らした自治体の例")
    assert (heads, topic) == (["地方", "路線バス"], "運転手不足")
    assert ro.with_topic("路線バス 対策 効果", heads, topic) == "路線バス 運転手不足 対策 効果"
    assert ro.with_topic("路線バス 運転手 待遇", heads, topic) == "路線バス 運転手 待遇"      # もう一部が書いてある
    assert ro.with_topic("bus driver shortage", heads, topic) == "bus driver shortage"
