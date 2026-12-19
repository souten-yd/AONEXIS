"""Deep Research の調べ方（比べる・掘る・検証）の実走（2026-12-19）で見つかった不具合の再発防止の試験。検索・LLM は偽物（外へ出ない）。

目的:
1. 比べる表: 問いが名指しした対象は、洗い出し・埋まり具合によらず必ず行に入る。表から外す対象は理由が表に残る。不明の枠は理由（note）が残る。
   原典の持ち主の場所は、洗い出しで拾った無関係の論文などより先に読まれる。
2. 掘る段: 既定の深さが 2 段・概念 6 件で、実際に 2 段目へ降りる。検索は一般の Web に絞り、英語の学術用語の検索を足し、報道の資料を後回しにする。
3. 検証: 内容の誤りが無く検証の道具（LLM）の失敗が多いだけのときは「重大な誤りの疑い」と書かない。照合の返事の枠が思考で尽きても、やり直しで枠を広げる。
根拠: 実走 ~/ControlDeck-評価/DeepResearch-物差し/runs/2026-12-19-調べ方-*。問い「Qdrant・Milvus・Weaviate・pgvector など」の表の行が Qdrant・LanceDB・Marqo・Vald になり、
  名指しの 3 つが「埋まらない」ことを理由に外れた。掘る段は既定 1 段・報道（PR TIMES・日経）だけ。3 問とも冒頭が「重大な誤りの疑い」だったが blocker は LLM の失敗の多さだけだった。
対象: file:backend/app/workflows/research_compare.py, file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/research_verify.py, file:backend/app/workflows/research_keys.py
"""
import asyncio
import json

from app.workflows import research_compare as rc
from app.workflows import research_concepts as rcon
from app.workflows import research_keys as rk
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


QUERY = "自分で運用できるオープンソースのベクトルデータベース（Qdrant・Milvus・Weaviate・pgvector など）を比較して。ライセンスと索引の方式を表で"


# ---- 1. 名指し ----

def test_guess_named_reads_the_parenthesis_list_and_named_in_query_rejects_invented_names():
    assert rc.guess_named(QUERY) == ["Qdrant", "Milvus", "Weaviate", "pgvector"]       # 「など」は落とす
    assert rc.guess_named("東芝・ダイキン・富士通ゼネラルなど各社のエアコンを比べて") == []    # 括弧が無ければ規則では拾わない（LLM に任せる）
    assert rc.named_in_query(QUERY, ["Qdrant", "幻DB", "pgvector", "Qdrant"]) == ["Qdrant", "pgvector"]   # 問いに無い名前は外し、重複は 1 つ


def test_ensure_named_adds_missing_and_puts_named_first():
    pool = [{"title": "Weaviate とは", "snippet": "ベクトル DB", "url": "https://x.test/w"}]
    ents = [{"name": "LanceDB", "aliases": [], "evidence": [pool[0]]}, {"name": "pgvector (PostgreSQL)", "aliases": [], "evidence": [pool[0]]}]
    out = rc.ensure_named(ents, ["Qdrant", "Weaviate", "pgvector"], pool, 4)
    assert [e["name"] for e in out] == ["Qdrant", "Weaviate", "pgvector (PostgreSQL)", "LanceDB"]      # 名指しが先・名指しの数は上限より多くても全部
    assert out[1]["evidence"] == pool and all(e.get("named") for e in out[:3]) and not out[3].get("named")


def _compare_complete(pages_for: dict[str, str]):
    """洗い出しは Qdrant と LanceDB だけを返す LLM（名指しの Milvus・Weaviate・pgvector を落とす）。抜き取りは本文に書かれた値だけを返す。"""
    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        sysmsg, user = messages[0]["content"], messages[-1]["content"]
        if sysmsg == rc.SCOPE_SYSTEM:
            return json.dumps({"kind": "ベクトル DB", "unit": "製品", "unit_reason": "x", "constraint": "", "paired": False, "one_per_parent": False,
                               "named": ["Qdrant", "Milvus", "Weaviate", "pgvector", "幻DB"], "queries": ["ベクトルデータベース 比較"]})
        if sysmsg.startswith("検索結果の一覧から"):
            return json.dumps({"entities": [{"name": "Qdrant", "aliases": [], "evidence": [1]}, {"name": "LanceDB", "aliases": [], "evidence": [1]}]})
        if sysmsg.startswith("候補の一覧から"):
            return json.dumps({"entities": [{"name": "Qdrant", "aliases": [], "evidence": [1]}, {"name": "LanceDB", "aliases": [], "evidence": [2]}]})
        if sysmsg == rc.ATTR_SYSTEM:
            return json.dumps({"attributes": [{"name": "ライセンス", "unit": "", "compare": "text"}, {"name": "索引の方式", "unit": "", "compare": "text"}],
                               "include_date_price": False})
        if sysmsg == rc.OWNER_SYSTEM:
            return json.dumps({"items": []})
        if sysmsg == rc.EXTRACT_SYSTEM:
            name = user.split("対象: ")[1].split("\n")[0]
            if name == "Qdrant":
                return json.dumps({"cells": [{"attribute": "ライセンス", "value": "Apache 2.0", "unit": "", "source": 1, "quote": "Apache 2.0 ライセンス", "as_of": ""},
                                             {"attribute": "索引の方式", "value": "HNSW", "unit": "", "source": 1, "quote": "索引は HNSW", "as_of": ""}]})
            return json.dumps({"cells": [{"attribute": "ライセンス", "value": "", "unit": "", "source": 0, "quote": "", "as_of": ""}]})
        return "要約"
    return complete


async def _web(query, limit):
    return [{"title": query[:20], "url": f"https://doc.test/{abs(hash(query)) % 997}", "snippet": "Qdrant LanceDB Milvus Weaviate pgvector の解説"}]


async def _fetch(url, limit):
    return ("Qdrant は Apache 2.0 ライセンスのベクトル DB。索引は HNSW を使う。Milvus Weaviate pgvector LanceDB との比較にも触れる。" * 6)[:limit]


def test_named_targets_stay_in_table_even_when_nothing_is_filled_and_reasons_are_kept():
    res = run(rc.run_compare(QUERY, complete=_compare_complete({}), web_search=_web, page_fetch=_fetch, today="2026-12-19", n=3))
    table = res["table"]
    assert table["entities"] == ["Qdrant", "Milvus", "Weaviate", "pgvector"]           # 名指しは全部（上限 n=3 より多くても）。問いに無い「幻DB」は入らない
    for name in ("Milvus", "Weaviate", "pgvector"):
        for cell in table["cells"][name].values():
            assert cell["value"] == rc.UNKNOWN and cell["note"]                            # 埋まらなくても「不明」と理由が残る
    assert table["cells"]["Qdrant"]["ライセンス"]["value"] == "Apache 2.0"
    md = rc.render_markdown(table, {})
    assert "不明（" in md
    assert res["stats"]["named"][:4] == ["Qdrant", "Milvus", "Weaviate", "pgvector"]


def test_sparse_unnamed_row_is_dropped_with_reason_in_table():
    res = run(rc.run_compare(QUERY, complete=_compare_complete({}), web_search=_web, page_fetch=_fetch, today="2026-12-19", n=8))
    table = res["table"]
    assert any(d["name"] == "LanceDB" and d["reason"] for d in table["dropped"])          # 名指しでない埋まらない行は外すが、理由は表に残る
    assert "表から外した対象: LanceDB" in rc.render_markdown(table, {})
    assert res["stats"]["unknown"] > 0                                                      # 外した行の不明も数える


def test_unknown_cell_reasons():
    assert rc.unknown_cell() == {"value": rc.UNKNOWN, "unit": "", "source_key": "", "quote": "", "as_of": ""}      # 理由が無ければ鍵を増やさない
    attrs = [{"name": "a", "unit": "", "compare": "text"}, {"name": "b", "unit": "", "compare": "text"}]
    cells, _ = rc.verify_cells({"a": {"value": "1", "source": 1, "quote": "本文に無い抜き書きです", "unit": ""}}, attrs, {1: "本文は別の内容"}, {1: "k"}, "2026-12-19")
    assert cells["a"]["note"] == rc.NOTE_NOT_VERIFIED and cells["b"]["note"] == rc.NOTE_NOT_STATED


def test_owner_pages_are_read_before_unrelated_primary_type_hosts():
    """洗い出しで拾った arXiv 論文（原典の型のホスト）が、持ち主の公式ページより先に原典の 2 枠を使い切らない。"""
    entity = {"name": "Weaviate", "aliases": [], "official": ["weaviate.io", "github.com/weaviate/weaviate"], "owner": "Weaviate", "source_type": "software",
              "evidence": [{"title": "Weaviate を含む比較", "url": "https://arxiv.org/abs/1", "snippet": "Weaviate"}, {"title": "Weaviate を含む比較 2", "url": "https://arxiv.org/abs/2", "snippet": "Weaviate"}]}
    assert rc.is_owner_url("https://weaviate.io/ja", entity["official"]) and rc.is_owner_url("https://github.com/weaviate/weaviate/releases", entity["official"])
    assert not rc.is_owner_url("https://github.com/other/repo", entity["official"]) and not rc.is_owner_url("https://arxiv.org/abs/1", entity["official"])
    assert rc.source_weight(entity, {"url": "https://weaviate.io/ja"}) > rc.source_weight(entity, {"url": "https://arxiv.org/abs/1"})
    fetched = []

    async def web(query, limit):
        return [{"title": "Weaviate 公式", "url": "https://weaviate.io/ja", "snippet": "Weaviate"}, {"title": "Weaviate docs", "url": "https://docs.weaviate.io/x", "snippet": "Weaviate"}]

    async def fetch(url, limit):
        fetched.append(url)
        return "Weaviate は BSD-3 ライセンスのオープンソースです。" * 12

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        return json.dumps({"cells": [{"attribute": "ライセンス", "value": "BSD-3", "unit": "", "source": 1, "quote": "BSD-3 ライセンス", "as_of": ""}]})

    attrs = [{"name": "ライセンス", "unit": "", "compare": "text"}]
    out = run(rc.fill_entity(entity, attrs, "比較", complete, web, fetch, "2026-12-19"))
    assert fetched and fetched[0].startswith("https://weaviate.io") and out["cells"]["ライセンス"]["value"] == "BSD-3"


# ---- 2. 掘る段 ----

def test_dig_defaults_are_two_levels_and_six_concepts_and_really_descend():
    assert rk.LIMITS["dr_dig_depth"][2] == 2 and rk.LIMITS["dr_dig_concepts"][2] == 6
    assert rcon.clamp_depth(None) == 2 and rcon.clamp_max(None) == 6
    import inspect

    from app.workflows.deep_research import run_deep_research
    sig = inspect.signature(run_deep_research).parameters
    assert sig["dig_depth"].default == 2 and sig["dig_max_concepts"].default == 6
    searched: list[tuple[str, str]] = []

    async def web(query, limit, categories="", engines=""):
        searched.append((query, engines))
        return [{"title": "とは 入門 解説", "url": f"https://edu.test/{abs(hash(query)) % 9973}", "snippet": "x"}]

    async def fetch(url, limit):
        return "固体電解質では結晶格子の中をリチウムイオンが空孔を伝って移動する。粒界の抵抗が全体の伝導度を決める。" * 8

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        name = (response_format or {}).get("name")
        if name == "research_concepts_pick":
            return json.dumps({"root": "全固体電池", "concepts": [{"name": "イオン伝導", "en": "ionic conductivity", "why": "性能"}]})
        link = {"related": True, "relation": "uses", "explanation": "上の層はこの概念を使う", "source": 1, "quote": "リチウムイオンが空孔を伝って移動する"}
        fact = {"kind": "mechanism", "text": "空孔を伝って移動する", "source": 1, "quote": "リチウムイオンが空孔を伝って移動する"}
        return json.dumps({"facts": [fact], "link": link, "children": ["粒界抵抗"] if "調べる概念: イオン伝導" in messages[-1]["content"] else []})

    res = run(rcon.run_dig("全固体電池の原理", complete=complete, web_search=web, academic_search=None, page_fetch=fetch))
    assert sorted({n["level"] for n in res["graph"]["nodes"]}) == [1, 2]                  # 既定のまま 2 段目まで降りた
    assert res["stats"]["depth"] == 2 and res["stats"]["max_concepts"] == 6
    assert all(e == "bing,yahoo" for _, e in searched)                                      # 一般の Web に絞る（ニュースを外す）
    assert any("ionic conductivity wikipedia" in q for q, _ in searched)                   # 英語の学術用語で教科書・百科に届く検索


def test_news_and_press_sources_rank_below_textbook_sources():
    news = {"title": "全固体電池の開発に成功と発表", "url": "https://prtimes.jp/main/html/rd/p/1.html"}
    nikkei = {"title": "全固体電池 提携", "url": "https://www.nikkei.com/article/x"}
    edu = {"title": "全固体電池とは 入門", "url": "https://www.u-tokyo.ac.jp/lecture"}
    wiki = {"title": "固体電解質", "url": "https://ja.wikipedia.org/wiki/x"}
    assert min(rcon.source_score(edu), rcon.source_score(wiki)) > max(rcon.source_score(news), rcon.source_score(nikkei))


# ---- 3. 検証 ----

def test_banner_says_serious_error_only_for_content_blockers():
    infra = [{"kind": "llm_fallback_many", "detail": "x"}]
    assert "重大な誤り" not in rv.review_banner(infra) and "誤りが見つかったわけではありません" in rv.review_banner(infra)
    for kind in ("contradicted", "fabricated_citation", "numeric_conflict", "contradicted_many"):
        assert "重大な誤りの疑い" in rv.review_banner(infra + [{"kind": kind, "detail": "y"}])


def test_ask_retry_widens_the_reply_budget():
    """思考で枠を使い切った空の返事は、同じ枠でやり直しても空になる。2 回目は枠を 2 倍にする。"""
    seen = []

    async def complete(messages, *, max_tokens, response_format=None):
        seen.append(max_tokens)
        return "" if len(seen) == 1 else json.dumps({"verdict": "supported"})

    out = run(rv._ask_retry(complete, "s", "u", "claim_judge", rv.JUDGE_SCHEMA))
    assert out == {"verdict": "supported"} and seen == [rv.JUDGE_TOKENS, rv.JUDGE_TOKENS * 2] and rv.JUDGE_TOKENS >= 4000


def test_related_false_with_explanation_is_kept_and_without_is_dropped():
    """related=false でも関係の説明を書いているなら、鍵の概念を図から消さない（実走で 6 件中 4 件が消えた）。説明が空の false は別の意味の語として落とす。"""
    async def web(query, limit, categories="", engines=""):
        return [{"title": "とは 入門 解説", "url": f"https://edu.test/{abs(hash(query)) % 9973}", "snippet": "x"}]

    async def fetch(url, limit):
        return "リチウムイオンが空孔を伝って移動する。結晶中の点欠陥がイオン輸送を担う。" * 6

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        name = (response_format or {}).get("name")
        if name == "research_concepts_pick":
            return json.dumps({"root": "全固体電池", "concepts": [{"name": "イオン伝導", "en": "", "why": "x"}, {"name": "無関係の語", "en": "", "why": "x"}]})
        fact = {"kind": "mechanism", "text": "点欠陥がイオン輸送を担う", "source": 1, "quote": "結晶中の点欠陥がイオン輸送を担う"}
        if "調べる概念: イオン伝導" in messages[-1]["content"]:
            return json.dumps({"facts": [fact], "link": {"related": False, "relation": "uses", "explanation": "電池はイオン伝導を使う", "source": 1,
                                                          "quote": "結晶中の点欠陥がイオン輸送を担う"}, "children": []})
        return json.dumps({"facts": [], "link": {"related": False, "relation": "uses", "explanation": "", "source": 0, "quote": ""}, "children": []})

    res = run(rcon.run_dig("全固体電池の原理", complete=complete, web_search=web, academic_search=None, page_fetch=fetch, depth=1))
    assert [n["name"] for n in res["graph"]["nodes"]] == ["イオン伝導"] and res["graph"]["edges"][0]["supported"] is True
    assert res["stats"]["unrelated"] == ["無関係の語"]


def test_version_and_release_attributes_count_as_the_date_attribute():
    """問いが「最新版」「リリース日」を挙げたら、「発表日・年式」を重ねて足さない（同じ項目が 2〜3 列並んだ）。"""
    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        return json.dumps({"attributes": [{"name": "最新版", "unit": "", "compare": "text"}, {"name": "ライセンス", "unit": "", "compare": "text"},
                                          {"name": "価格", "unit": "円", "compare": "lower_better"}], "include_date_price": True})

    names = [a["name"] for a in run(rc.decide_attributes("q", "k", complete))]
    assert names == ["最新版", "ライセンス", "価格"]
