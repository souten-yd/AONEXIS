"""資料の質の印（research_source_quality）と、学術だけを選んだ調査の試験。

目的: 資料を一次資料・二次・低いに分けること。要約と結論の文だけに、単独の出典の印を付けること。利用者が学術だけを選んだら、論文だけを引き、Web を引かないこと。
根拠: docs/PLAN-deepresearch-product-level.md 段 2（OSS 4・5、コミュニティ 3・8・9、製品 5）。模擬だけを使い、外へは出ない。
2026-12-25: 下見の検索・目的つきの検索語・学術の検索を問いの語で外すこと・関連の順の並べ直しの試験は、古い流れと一緒にやめたので消した
（docs/design-research-renewal.md。日本語と英語の両方で探すことは test_research_gather で確かめる）。
"""
from app.workflows import external_search as ext
from app.workflows import research_source_quality as q
from tests.research_fakes import FakeLlm, name_of, outside, page_text, research


def test_classify_primary_secondary_low():
    assert q.classify({"url": "https://arxiv.org/abs/1", "title": "x"}) == "primary"
    assert q.classify({"url": "https://docs.vendor.com/a", "title": "x"}) == "primary"
    assert q.classify({"url": "https://www.nist.gov/a", "title": "x"}) == "primary"
    assert q.classify({"url": "https://medium.com/x", "title": "x"}) == "low"
    assert q.classify({"url": "https://blog.example.com/p", "title": "Top 10 best widgets 2026"}) == "low"
    assert q.classify({"url": "https://news.example.com/p", "title": "Widget launched"}) == "secondary"
    assert q.classify({"url": "https://news.example.com/x?utm_source=a", "title": "x"}) == "low"


def test_mark_single_source_only_in_key_sections_and_only_when_one_organisation():
    sources = [{"url": "https://a.example.com/1"}, {"url": "https://b.example.com/2"}, {"url": "https://other.org/3"}]
    report = ("## エグゼクティブサマリー\n\n同じ組織だけが支持する。[1][2]独立した 2 組織が支持する。[1][3]引用の無い文。\n\n"
              "## 主要分析\n\n本文の単独の主張。[1]\n")
    out, flagged = q.mark_single_source(report, sources)
    assert out.count(q.SINGLE_MARK) == 1 and len(flagged) == 1 and flagged[0]["cited"] == [1, 2]
    assert "本文の単独の主張。[1]\n" in out                  # 要約・結論以外は触らない


def test_user_selected_academic_only_searches_papers_and_never_the_web(monkeypatch):
    """目的: 利用者が学術だけを選んだら、問いの語からは学術と分からなくても、論文の検索だけを使う（Web は 0 回）。"""
    async def search(source, query, limit, **_kw):
        return [{"title": f"Software effort estimation {source} {i}", "url": f"https://{source}.test/{name_of(query)}{i}", "source": source, "snippet": page_text(f"{query}{i}")} for i in range(3)]

    monkeypatch.setattr(ext, "search", search)
    out = research("Empirical studies comparing cross-company and within-company software effort and Web cost estimation",
                   llm=FakeLlm(outline={"en": ["software effort estimation cross-company", "within-company cost estimation"], "phrases": ["software effort"]}),
                   web_search=outside, requested_source_types=["academic"])
    assert out.research["plan"]["source_types"] == ["academic"]
    assert out.result["sources"] and {row["source"] for row in out.result["sources"]} <= {"openalex", "arxiv", "europepmc"}
