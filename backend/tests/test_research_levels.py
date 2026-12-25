"""調査の深さ（level）と結果の形（shape）: 古い指定の読み替えと、量の表の試験。

目的:
1. 会話・Workflow・MCP・ブラウザに残った古い指定の全部の組み合わせが、断られずに、設計の表どおりの深さと形になること。
2. 量の表が、深さ 2 段 × 形 3 つの 6 件だけで、どれも 10 分以内に収まること。明示した数（max_rounds・max_search_calls）が表より優先すること。
3. 会話・Workflow・MCP の 3 つの入口が、同じ読み替えを通って、同じ量で調査の本体を呼ぶこと。
評価: 表は設計（docs/design-research-renewal.md §2.1）の文をそのまま写した期待値と比べる。入口は、本体を呼ぶ直前の引数を捕まえて比べる（外へ出ない）。
根拠: 2026-12-25 の棚卸し。深さ 4 × 検索深度 4 × 調べ方 5 の 27 通りで、同じ問いでも入口によって量が違った。
対象: file:backend/app/workflows/research_levels.py, file:backend/app/workflows/research_budget.py, file:backend/app/workflows/chat_router.py, file:backend/app/workflows/nodes.py, file:backend/app/integrations/opencode/research.py
"""
import asyncio
import itertools

import pytest

from app.integrations.opencode import research as mcp
from app.workflows import chat_persist as cp
from app.workflows import chat_router as cr
from app.workflows import deep_research as dr
from app.workflows import nodes
from app.workflows import research_budget as rbud
from app.workflows import research_levels as rl
from tests.test_research_explicit_ledger import stub

STYLES = {"broad": ("standard", "auto"), "survey": ("standard", "auto"), "compare": ("standard", "table"), "dig": ("thorough", "graph"), "primary": ("thorough", "auto")}
DEPTHS = {"quick": "standard", "standard": "standard", "deep": "standard", "custom": "standard", "exhaustive": "thorough"}
JUNK = ("", "x", "QUICK")       # 指定なし・知らない値は、無い物として扱う


def test_every_combination_of_old_and_new_names():
    """新しい指定 → 古い調べ方 → 古い検索深度 → 既定、の順。level と shape は、欠けた方だけを古い値から補う。"""
    count = 0
    for level, shape, style, depth in itertools.product((*rl.LEVELS, *JUNK), (*rl.SHAPES, *JUNK), (*STYLES, *JUNK), (*DEPTHS, *JUNK)):
        got = rl.read(level=level, shape=shape, style=style, depth=depth)
        want_level = level if level in rl.LEVELS else STYLES[style][0] if style in STYLES else DEPTHS.get(depth, "standard")
        want_shape = shape if shape in rl.SHAPES else STYLES[style][1] if style in STYLES else "auto"
        assert got == (want_level, "auto" if want_level == "quick" else want_shape), (level, shape, style, depth)
        # 報告を作る入口: さっとは無い物として扱う（ほかは同じ）
        assert rl.read_report(level=level, shape=shape, style=style, depth=depth) == rl.read(level="" if level == "quick" else level, shape=shape, style=style, depth=depth)
        count += 1
    assert count == 6 * 6 * 8 * 8 and rl.read() == ("standard", "auto")


@pytest.mark.parametrize("mode,path,level", [("web", "web", "quick"), ("academic", "academic", "quick"), ("research", "deep", "standard"), ("deep", "deep", "standard")])
def test_chat_mode_of_old_screens(mode, path, level):
    """level の無い古い画面: mode が深さ。毎回送られてくる検索深度・調べ方・情報源は、mode=deep のときだけ見る。"""
    assert rl.read_chat(mode) == (path, (level, "auto"))
    stale = rl.read_chat(mode, sources=["academic"], style="primary", depth="exhaustive")
    assert stale == (("deep", ("thorough", "auto")) if mode == "deep" else (path, (level, "auto")))


def test_chat_level_decides_the_path_and_papers_only_is_a_source_choice():
    for mode, level, sources in itertools.product(("web", "academic", "research", "deep"), rl.LEVELS, (None, ["web", "academic"], ["academic"])):
        path, choice = rl.read_chat(mode, sources=sources, level=level, shape="table", style="dig", depth="exhaustive")
        assert choice == (level, "auto" if level == "quick" else "table")
        papers = mode == "academic" or (mode != "web" and sources == ["academic"])       # 報告の情報源を学術だけにしていても、さっと（web）は Web を調べる
        assert path == ("deep" if level != "quick" else "academic" if papers else "web")


def test_table_has_six_rows_within_ten_minutes():
    assert set(rbud.TABLE) == set(itertools.product(rl.REPORT_LEVELS, rl.SHAPES))
    for (level, shape), b in rbud.TABLE.items():
        assert (b.level, b.shape) == (level, shape) and not b.local
        assert 0 < b.shape_s + b.verify_s < b.limit_s <= 600 and b.calls <= rbud.MAX_CALLS
        assert bool(b.entities) == (shape == "table")                       # 表の段は、表を選んだときだけ
        assert bool(b.concepts) == (shape == "graph")                       # 図も同じ（とことん＋自動で作るのはやめた）
    quick, deep = rbud.choose("standard"), rbud.choose("thorough")
    assert quick.limit_s == 300 and deep.calls > quick.calls and deep.papers > quick.papers and deep.full_chars > quick.full_chars and deep.rounds > quick.rounds


def test_local_research_reads_more_of_fewer_sources_without_a_time_limit():
    """手元のコード・守る資料・秘密の会話: 資料は少なく長いので、1 件から多めに読む。外のページは読まず、全体の時間の上限も置かない。表・図は、手元の資料の文から組むだけなので、選べば作る。"""
    b = rbud.choose("standard", "table", local=True)
    assert (b.rounds, b.calls, b.sources, b.fetch, b.papers, b.full_chars, b.verify_s, b.limit_s, b.local) == (2, 28, 40, 0, 0, 2_000, 0, 0, True)
    assert (b.shape, b.entities, b.concepts) == ("table", rbud.choose("standard", "table").entities, 0) and rbud.record(b)["local"] is True and rbud.record(rbud.choose("standard"))["local"] is False
    deep = rbud.choose("thorough", local=True)
    assert (deep.rounds, deep.calls, deep.full_chars) == (3, 48, 4_000)


def test_explicit_numbers_win_over_the_table():
    """#1230: 明示した上限を超えない。表より増やしたときは、時間で切られて効かないことの無いよう、上限を 10 分に広げる。"""
    for b in (*rbud.TABLE.values(), *rbud.LOCAL.values()):
        assert rbud.with_numbers(b) == b
        less, more = rbud.with_numbers(b, rounds=1, calls=1), rbud.with_numbers(b, calls=72)
        assert (less.rounds, less.calls, less.limit_s) == (1, 1, b.limit_s)
        assert more.calls == 72 and more.limit_s == (0 if not b.limit_s else 600)


def test_every_choice_tells_time_and_what_it_fits_in_both_languages():
    """選ぶ前に、時間の目安と向く問いが 1 行で分かる（前の「広く浅く」の文の決まりを、全部の深さへ広げた）。"""
    for note, english in (text[1:] for text in rbud.LEVEL_TEXT.values()):
        assert any(unit in note for unit in ("秒", "分")) and note.endswith("に") and len(note) <= 45
        assert (" s." in english or "min." in english) and "For " in english
    assert list(rbud.LEVEL_TEXT) == list(rl.LEVELS) and list(rbud.SHAPE_TEXT) == list(rl.SHAPES)
    assert all(rbud.detail(b) in rbud.render_ts() for b in rbud.TABLE.values())


# ---- 入口 ----

def _budgets(monkeypatch):
    """調査の本体を呼ぶ直前の引数を集める（調べない）。"""
    stub(monkeypatch)
    got = []

    async def catch(query, **kw):
        got.append(kw)
        return {"report": "", "sources": [], "research": {}}

    monkeypatch.setattr(dr, "run_deep_research", catch)
    return got


BASE = {"llm_base_url": "http://127.0.0.1:9/v1", "llm_model": "synthetic", "topic": "Synthetic"}


@pytest.mark.parametrize("given,want", [({}, ("standard", "auto")), ({"depth": "exhaustive"}, ("thorough", "auto")), ({"depth": "deep"}, ("standard", "auto")),
                                        ({"level": "thorough", "shape": "graph", "depth": "quick"}, ("thorough", "graph"))])
def test_workflow_and_mcp_read_the_same_way(monkeypatch, given, want):
    got = _budgets(monkeypatch)
    monkeypatch.setattr("app.workflows.research_verify.save_deep_result", lambda *a, **k: None)
    asyncio.run(nodes.node_deep_research({**BASE, **given, "sources": "web"}, {}))
    assert got[0]["budget"] == rbud.TABLE[want]
    if given.get("depth") != "exhaustive":        # MCP の depth は前から 3 つだけ
        planned = mcp.plan({"question": "q", "sources": ["web"], **given}, {"research_external": True}, project_path=None)
        assert (planned["level"], planned["shape"]) == want


def test_defaults_of_the_three_entries_are_standard_and_local_code_stays_local(monkeypatch, tmp_path):
    got = _budgets(monkeypatch)
    for planned in (mcp.plan({"question": "q"}, {"research_external": True}, project_path=tmp_path), mcp.plan({"question": "q"}, {}, project_path=tmp_path)):
        assert (planned["level"], planned["shape"]) == ("standard", "auto")
        asyncio.run(cr._deep_search(cr.SearchBody(query="q", mode="deep", level=planned["level"], shape=planned["shape"], source_types=planned["sources"],
                                                  base_url="http://127.0.0.1:9/v1", model="synthetic")))
    assert got[0]["budget"] == rbud.TABLE["standard", "auto"] and got[1]["budget"] == rbud.LOCAL["standard"]
    assert got[0]["compare_allowed"] and not got[1]["compare_allowed"]


def test_mcp_refuses_unknown_names_as_before():
    for bad in ({"depth": "exhaustive"}, {"level": "quick"}, {"shape": "list"}):
        with pytest.raises(mcp.ResearchRefused):
            mcp.plan({"question": "q", "sources": ["rag"], **bad}, {}, project_path=None)
    assert {"question", "depth", "sources", "project_dir"} < set(mcp.RESEARCH_SCHEMA["properties"])     # 前からの引数は残す


def test_bodies_accept_old_values_and_reject_only_bad_new_names():
    """前の版の画面・送信待ち・再開の記録に残った指定で、送信を断らない。新しい項目の間違いだけを断る。"""
    old = cp.SendBody(content="q", deep_depth="exhaustive", deep_style="dig", deep_assumptions=["a"])
    assert rl.read_chat("deep", style=old.deep_style, depth=old.deep_depth)[1] == ("thorough", "graph")
    for body in (cp.SendBody, cr.SearchBody):
        text = {"content": "q"} if body is cp.SendBody else {"query": "q"}
        assert body(**text, level="thorough", shape="table").level == "thorough" and body(**text).level == ""
        for bad in ({"level": "deep"}, {"shape": "x"}):
            with pytest.raises(ValueError):
                body(**text, **bad)
    for bad in ({"deep_assumptions": ["a"] * 6}, {"deep_assumptions": ["a" * 201]}):
        with pytest.raises(ValueError):
            cp.SendBody(content="q", **bad)


def test_an_abbreviation_that_differs_by_one_letter_is_marked():
    """目的: 資料が DER と書く所を DR と書いた文を、確認済みにしない。
    根拠: 同じ資料の別の所に DR があるため、「資料に無い名前」の検査を通っていた（2026-12-25 実測）。
    対象: research_judge.mistaken_short_names。評価: 1 字違いの略語だけを挙げ、複数形・両方ある文・一般の語は挙げない（記録の 2,228 文で誤って挙げた物は 0）。"""
    from app.workflows.research_judge import mistaken_short_names as wrong

    assert wrong("2026年度のDR補助金は約3.2万円である。", "国の補助金（DER等）は約3.2万円") == ["DR（根拠の文は DER）"]
    for claim, evidence in (("KPIを決めてから導入する。", "clear pre-deployment KPIs and an API"), ("GPUとCPUを使う。", "GPU を使う。CPU も使う。"),
                            ("AIの費用は下がった。", "API の費用は下がった"), ("MoEは速い。", "SMoE は速い")):
        assert wrong(claim, evidence) == []
