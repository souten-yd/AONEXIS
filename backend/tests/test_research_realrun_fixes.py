"""報告の冒頭の注意書き（検証の結果の言い方）の試験。LLM は使わない。

目的: 内容の誤りが無く、検証の道具（LLM）の失敗が多いだけのときは「重大な誤りの疑い」と書かない。
根拠: 2026-12-19 の実走。3 問とも冒頭が「重大な誤りの疑い」だったが、止めた理由は LLM の失敗の多さだけだった。
対象: file:backend/app/workflows/research_verify.py
評価: 理由が LLM の失敗だけなら誤りと書かず、内容の誤りが 1 つでもあれば書く。
2026-12-25: 同じ実走で見つけた、表の名指しの対象と掘る段の試験は、その段を作り替えたので test_research_compare・test_research_concepts に移した。
"""
from app.workflows import research_verify as rv


def test_banner_says_serious_error_only_for_content_blockers():
    infra = [{"kind": "llm_fallback_many", "detail": "x"}]
    assert "重大な誤り" not in rv.review_banner(infra) and "誤りが見つかったわけではありません" in rv.review_banner(infra)
    for kind in ("contradicted", "fabricated_citation", "numeric_conflict", "contradicted_many"):
        assert "重大な誤りの疑い" in rv.review_banner(infra + [{"kind": kind, "detail": "y"}])
