"""公開データ API の直接利用（data_api）。

目的:
- URL の形で GitHub（repo・blob・issue・PR）・OpenAlex（works・authors）・e-Gov 法令検索だけを判定し、それ以外は対象にしないこと。
- 固定の応答の見本から本文へ変換できること（README・issue のコメントの上位と件数の上限・Wikipedia の見出しと脚注の除去・
  OpenAlex の抄録の再構成・arXiv の Atom）。
- 上限（コメント件数・応答の大きさ）、失敗の扱い（403/429 は止めて理由を返し HTML へ戻らない／404 は HTML へ戻る／
  内部アドレスは止める／XML の宣言は読まない）。
- `fetch.collect` が前段で data_api を使い（fetch_method="data_api"）、`data_api=False` や対象外の URL では使わないこと。
根拠: docs/HANDOFF-web-collector.md「W2 で最初にやること」（GitHub README の見出し・OpenAlex の 403・Wikipedia REST）。外へは通信しない。
"""
from __future__ import annotations

import asyncio
import base64
import json

import pytest

from app.web_collector import data_api as da
from app.web_collector import egress, fetch


def run(coro):
    return asyncio.run(coro)


def fake(routes: dict, calls: list | None = None):
    async def get(url, headers, max_bytes):
        if calls is not None:
            calls.append(url)
        for prefix, value in routes.items():
            if url.startswith(prefix):
                if isinstance(value, da.Resp):
                    return value
                return da.Resp(200, value if isinstance(value, bytes) else json.dumps(value).encode(), {})
        return da.Resp(404, b"{}", {})
    return get


@pytest.mark.parametrize("url,kind", [
    ("https://github.com/ggml-org/llama.cpp", "github"),
    ("https://github.com/ggml-org/llama.cpp/issues/7", "github"),
    ("https://github.com/o/r/pull/3", "github"),
    ("https://github.com/o/r/blob/main/docs/a.md", "github"),
    ("https://openalex.org/works/W123456", "openalex_work"),
    ("https://openalex.org/A5023888391", "openalex_author"),
    ("https://laws.e-gov.go.jp/law/425AC0000000027", "egov_law"),
    ("https://laws.e-gov.go.jp/law/425AC0000000027/20261001_507AC0000000087#Mp-At_2", "egov_law"),
    ("https://elaws.e-gov.go.jp/document?lawid=425AC0000000027", "egov_law"),
])
def test_match_supported(url, kind):
    assert da.match(url)[0] == kind


@pytest.mark.parametrize("url", [
    "https://github.com/orgs/x/people", "https://github.com/ggml-org", "https://github.com/o/r/actions", "https://github.com/search?q=a",
    "https://ja.wikipedia.org/wiki/%E7%AA%92%E5%8C%96", "https://arxiv.org/abs/2401.01234v2", "https://evil.test/wiki/x", "https://wikipedia.org.evil.test/wiki/x",
    "https://openalex.org/works?filter=a", "https://arxiv.org/pdf/2401.01234", "https://example.com/", "ftp://github.com/o/r",
    "https://github.com:8443/o/r", "https://laws.e-gov.go.jp/", "https://laws.e-gov.go.jp/law/../x", "https://elaws.e-gov.go.jp/document?lawid=a/b",
])
def test_match_rejects_others(url):
    assert da.match(url) is None


def test_github_repo_readme_keeps_headings_and_meta():
    get = fake({"https://api.github.com/repos/o/r/readme": da.Resp(200, "# 題\n## 使い方\n[docs](docs/a.md)".encode()),
                "https://api.github.com/repos/o/r": {"full_name": "o/r", "description": "説明", "stargazers_count": 5, "language": "C++",
                                                     "pushed_at": "2026-11-20T00:00:00Z", "default_branch": "main"}})
    doc = run(da.github_document("o", "r", "", get))
    assert "★5" in doc.text and "更新 2026-11-20" in doc.text and "## 使い方" in doc.text
    assert doc.links == [{"text": "docs", "url": "https://github.com/o/r/blob/main/docs/a.md"}]


def test_github_issue_comments_are_top_and_capped():
    comments = [{"body": f"c{i}", "user": {"login": "u"}, "reactions": {"total_count": i}} for i in range(40)]
    get = fake({"https://api.github.com/repos/o/r/issues/7/comments": comments,
                "https://api.github.com/repos/o/r/issues/7": {"state": "open", "comments": 40, "title": "t", "body": "本文", "labels": [{"name": "bug"}],
                                                                "pull_request": {}}})
    doc = run(da.github_document("o", "r", "issues/7", get))
    assert doc.kind == "github_pull" and doc.text.count("\n- (") == da.COMMENTS_MAX and "c39" in doc.text and "c0 " not in doc.text and "全 40 件" in doc.text


def test_github_blob_binary_and_truncation():
    get = fake({"https://raw.githubusercontent.com/o/r/main/a.bin": da.Resp(200, b"\x00\x01"),
                "https://raw.githubusercontent.com/o/r/main/a.md": da.Resp(200, b"# a", truncated=True)})
    with pytest.raises(da.DataApiError):
        run(da.github_document("o", "r", "blob/main/a.bin", get))
    doc = run(da.github_document("o", "r", "blob/main/a.md", get))
    assert doc.text == "# a" and doc.warnings


def test_rate_limit_and_not_found_are_distinguished():
    limited = fake({"https://api.github.com/": da.Resp(403, b"{}", {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "123"})})
    got = run(da.fetch("https://github.com/o/r", get=limited))
    assert got["status"] == "blocked" and "残り 0" in got["error"] and "回避しません" in got["error"]
    assert run(da.fetch("https://github.com/o/r", get=fake({})))["status"] == "fallback"
    assert run(da.fetch("https://example.com/", get=fake({}))) is None


WORK = {"id": "https://openalex.org/W1", "display_name": "GaN の高速スイッチング", "publication_year": 2025, "doi": "https://doi.org/10.1/x",
        "cited_by_count": 12, "authorships": [{"author": {"display_name": f"著者{i}"}} for i in range(40)],
        "abstract_inverted_index": {"GaN": [0, 4], "devices": [1], "switch": [2], "fast.": [3], "Loss": [5]}}


def test_openalex_work_rebuilds_abstract():
    assert da.abstract_from_index(WORK["abstract_inverted_index"]) == "GaN devices switch fast. GaN Loss"
    assert da.abstract_from_index(None) == "" and da.abstract_from_index({"a": "bad"}) == ""
    doc = run(da.openalex_document("openalex_work", "W1", fake({"https://api.openalex.org/works/W1": WORK})))
    assert "GaN devices switch fast." in doc.text and "被引用数: 12" in doc.text and "全 40 名" in doc.text and "## 抄録" in doc.text


def test_openalex_author_survives_works_failure_but_stops_on_429():
    author = {"id": "https://openalex.org/A1", "display_name": "山田", "works_count": 3, "cited_by_count": 9, "summary_stats": {"h_index": 2}}
    doc = run(da.openalex_document("openalex_author", "A1", fake({"https://api.openalex.org/authors/A1": author})))
    assert "h指数: 2" in doc.text
    limited = fake({"https://api.openalex.org/authors/A1": author, "https://api.openalex.org/works?": da.Resp(429, b"{}")})
    with pytest.raises(da.DataApiError) as err:
        run(da.openalex_document("openalex_author", "A1", limited))
    assert err.value.stop


def test_http_get_rejects_internal_address_and_foreign_redirect():
    policy = egress.Policy(resolver_override={"api.github.com": ["10.0.0.5"]})
    with pytest.raises(da.DataApiError) as err:
        run(da.http_get("https://api.github.com/repos/o/r", {}, 1000, policy=policy))
    assert err.value.stop and err.value.status == "security_rejected"
    assert da._allowed_host("api.github.com") and not da._allowed_host("evil.test") and not da._allowed_host("ja.wikipedia.org")


def test_law_text_comes_from_the_official_api():
    """目的: e-Gov 法令検索のページを、公式の法令 API から条文の Markdown にすること。
    根拠: 画面は JavaScript だけで、HTML の取得では 0 字だった（2026-12-25 の実測）。応答の形は同じ日の実物に合わせた見本。
    評価: 章は見出し、条・項・号は番号付きの行、表は | の行になり、目次とふりがなは入らない。形が違うときは HTML の取得へ戻る。"""
    xml = """<Law><LawNum>令和八年法律第一号</LawNum><LawBody><LawTitle>試験法</LawTitle><TOC><TOCLabel>目次</TOCLabel></TOC>
<MainProvision><Chapter><ChapterTitle>第一章　総則</ChapterTitle><Article><ArticleCaption>（目的）</ArticleCaption><ArticleTitle>第一条</ArticleTitle>
<Paragraph><ParagraphNum/><ParagraphSentence><Sentence>この法律は、<Ruby>跨<Rt>こ</Rt></Ruby>線橋を定める。</Sentence></ParagraphSentence>
<Item><ItemTitle>一</ItemTitle><ItemSentence><Column><Sentence>壁</Sentence></Column><Column><Sentence>外壁をいう。</Sentence></Column></ItemSentence>
<Subitem1><Subitem1Title>イ</Subitem1Title><Subitem1Sentence><Sentence>れんが</Sentence></Subitem1Sentence></Subitem1></Item></Paragraph>
<Paragraph><ParagraphNum>２</ParagraphNum><ParagraphSentence><Sentence>次の項。</Sentence></ParagraphSentence></Paragraph></Article></Chapter></MainProvision>
<AppdxTable><AppdxTableTitle>別表</AppdxTableTitle><TableStruct><Table><TableRow><TableColumn><Sentence>用途</Sentence></TableColumn>
<TableColumn><Sentence>面積</Sentence></TableColumn></TableRow></Table></TableStruct></AppdxTable></LawBody></Law>"""
    body = {"law_info": {"law_num": "令和八年法律第一号", "promulgation_date": "2026-01-01"},
            "revision_info": {"law_title": "試験法", "amendment_enforcement_date": "2026-04-01", "amendment_law_title": None},
            "law_full_text": base64.b64encode(xml.encode()).decode()}
    calls = []
    out = run(da.fetch("https://laws.e-gov.go.jp/law/508AC0000000001", get=fake({"https://laws.e-gov.go.jp/api/2/law_data/508AC0000000001": body}, calls)))
    assert out["status"] == "success" and out["title"] == "試験法" and out["metadata"]["date"] == "2026-04-01" and len(calls) == 1
    text = out["markdown"]
    for line in ("### 第一章 総則", "第一条（目的）　この法律は、跨線橋を定める。", "- 一　壁 外壁をいう。", "  - イ　れんが", "２　次の項。",
                 "## 別表", "| 用途 | 面積 |"):
        assert line in text.splitlines(), (line, text)
    assert "目次" not in text and "こ線" not in text
    broken = run(da.fetch("https://laws.e-gov.go.jp/law/508AC0000000001", get=fake({"https://laws.e-gov.go.jp/api": {**body, "law_full_text": "PGE+"}})))
    assert broken["status"] == "fallback"
    refused = run(da.fetch("https://laws.e-gov.go.jp/law/508AC0000000001", get=fake({"https://laws.e-gov.go.jp/api": da.Resp(429, b"", {})})))
    assert refused["status"] == "blocked"


def test_collect_uses_data_api_before_html(monkeypatch):
    calls = []

    async def fake_fetch(url, **kw):
        calls.append(url)
        return {"status": "success", "kind": "github", "title": "o/r README", "markdown": "# o/r\n## 使い方", "links": [], "language": "",
                "warnings": [], "metadata": {}, "extractor": "data_api:github_repo", "http_status": 200}

    monkeypatch.setattr(da, "fetch", fake_fetch)
    page = run(fetch.collect("https://github.com/o/r"))
    assert page["status"] == "success" and page["fetch_method"] == "data_api" and page["markdown"].startswith("# o/r")
    run(fetch.collect("https://127.0.0.1:1/x", data_api=False))
    assert calls == ["https://github.com/o/r"]


def test_collect_stops_on_blocked_and_never_falls_back(monkeypatch):
    async def blocked(url, **kw):
        return {"status": "blocked", "error": "GitHub の API が断りました HTTP 403", "http_status": 403, "kind": "github"}

    monkeypatch.setattr(da, "fetch", blocked)
    page = run(fetch.collect("https://github.com/o/r"))
    assert page["status"] == "blocked" and page["fetch_method"] == "data_api" and "403" in page["error"] and not page["markdown"]
