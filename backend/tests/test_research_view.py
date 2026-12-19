"""Deep Research の「調査の形」を画面に渡す写し（research_view）と、チャットから渡す調べ方・直した前提の試験。

目的: 調査の結果から発言の meta.shape（使った調べ方と勧め・置いた前提・表・つながり）を作り、出典を会話の引用番号とホストで持つこと。
不明の値は不明の印だけにし（値・抜き書きを作らない）、出典未確認のつながりに引用番号を付けないこと。自動は勧めるだけであること。
利用者が直した前提が、ブレストの置いた前提より優先され、計画への入力と報告の冒頭に出ること。計画ができた時点で調べ方を画面へ知らせること。
根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。
  画面が無く、利用者が調べ方を選べず、結果も文章の中の表と図でしか見られなかった。設計 docs/design-research-shape.md §7。検索・LLM は偽物（外へ出ない）。
対象: file:backend/app/workflows/research_view.py, file:backend/app/workflows/chat_persist.py, route:ext-research-search
"""
import asyncio

from app.workflows import chat_persist as cp
from app.workflows import chat_router as cr
from app.workflows import research_view as rv
from app.workflows.deep_research import run_deep_research
from tests import test_research_brainstorm as tb
from tests import test_research_compare as tc
from tests import test_research_concepts as tn
from tests.test_research_search_stage import _harness


def _registered(out):
    return [{**s, "reference_id": f"R{i}"} for i, s in enumerate(out["sources"], 1)]


def test_comparison_view_has_reference_ids_hosts_quotes_and_unknown_marks():
    out = tc._deep(style="compare")
    shape = rv.build("家庭用エアコンを比べて", out, _registered(out))
    assert shape["style"] == "compare" and shape["reason"] == "explicit" and shape["suggested"] == "" and shape["label"] == "比べる"
    table = shape["comparison"]
    assert [r["name"] for r in table["rows"]] == ["東芝", "ダイキン"] and table["total"] == 2 * len(table["attributes"])
    cell = table["rows"][0]["cells"]["APF"]
    n = out["comparison"]["sources"][out["comparison"]["cells"]["東芝"]["APF"]["source_key"]]["n"]
    assert cell["value"] == "7.2" and cell["ref"] == f"R{n}" and cell["host"] == "toshiba.test" and cell["quote"] and cell["as_of"]
    unknown = [c for r in table["rows"] for c in r["cells"].values() if c.get("unknown")]
    assert len(unknown) == table["unknown"] and all(c["unknown"] is True and c["note"] for c in unknown)   # 不明の理由（note）が付く
    assert shape["graph"] is None


def test_graph_view_links_carry_relation_source_and_facts():
    out = tn._deep(style="dig")
    shape = rv.build("q", out, _registered(out))
    node = shape["graph"]["nodes"][0]
    assert shape["style"] == "dig" and shape["graph"]["root"] and node["name"] == "ジョセフソン接合" and node["level"] == 1
    link = node["link"]
    assert link["label"] and link["sentence"] and link["explanation"]
    assert (link["ref"].startswith("R") and link["quote"] and link["host"] == "edu.test") if link["supported"] else (link["ref"] == "" and link["quote"] == "")
    assert node["facts"] and all(f["label"] and f["quote"] and f["ref"].startswith("R") for f in node["facts"])
    assert shape["comparison"] is None


def test_unsupported_link_has_no_citation():
    graph = {"root": "根", "nodes": [{"name": "a", "level": 1, "parent": "根", "why": "", "facts": []}],
             "edges": [{"from": "根", "to": "a", "relation": "uses", "explanation": "説明", "supported": False, "key": "", "quote": "作り話"}]}
    link = rv.graph_view(graph, {}, [])["nodes"][0]["link"]
    assert not link["supported"] and link["ref"] == "" and link["quote"] == "" and link["sentence"] == "根はaを使う"


def test_auto_only_suggests_and_plain_run_has_no_table_or_graph():
    out = tc._deep()
    shape = rv.build("q", out, _registered(out))
    assert shape["style"] == "survey" and shape["suggested"] == "compare" and shape["suggested_label"] == "比べる" and shape["comparison"] is None
    assert rv.style_view(None)["style"] == "survey" and rv.style_view({"style": "x", "reason": "suggested_dig"})["suggested"] == "dig"
    prot = tc._deep(style="compare", allowed=False)
    assert rv.build("q", prot, [])["skipped"]["compare"] == "protected"


def _deep_fixed(intent, assumptions, plan_only=False):
    inputs, calls, events = [], [], []
    base, _w, academic, fetch = _harness(inputs)
    inner = tb.make(calls)

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        if (response_format or {}).get("name", "").startswith("research_intent"):
            return await inner(messages, max_tokens=max_tokens, response_format=response_format)
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out = asyncio.run(run_deep_research("家庭用エアコンを比べて", complete=complete, web_search=tb.searcher([]), academic_search=academic, page_fetch=fetch,
                                        verify=False, intent_mode=intent, assumptions=assumptions, plan_only=plan_only,
                                        progress=lambda phase, label, n, details: events.append((phase, details))))
    return out, inputs, events


def test_fixed_assumptions_replace_brainstormed_ones_in_plan_and_report():
    out, inputs, events = _deep_fixed(True, ["  20 畳の居間・北海道 ", ""])
    assert "20 畳の居間・北海道" in inputs[0][0] and "6〜8 畳の寝室・関東" not in inputs[0][0]
    assert out["research"]["plan"]["intent"]["assumptions"] == ["20 畳の居間・北海道"] and out["research"]["plan"]["intent"]["criteria"]
    assert out["report"].startswith("## 前提") and "20 畳の居間・北海道" in out["report"][:300]
    assert rv.build("q", out, [])["assumptions"] == ["20 畳の居間・北海道"]
    style = [d for p, d in events if p == "style"]
    assert style and style[0]["style"]["style"] == "survey" and style[0]["research_progress"]["stage"] == "strategy"
    assert [p for p, _ in events].index("style") < [p for p, _ in events].index("plan_ready")


def test_fixed_assumptions_work_without_brainstorm_and_plan_only_returns_budget():
    out, inputs, _e = _deep_fixed(False, ["予算は 20 万円"])
    assert "利用者が確認した前提" in inputs[0][0] and out["report"].startswith("## 前提") and "予算は 20 万円" in out["report"][:200]
    planned, _i, _e2 = _deep_fixed(False, [], plan_only=True)
    assert planned["mode"] == "deep_plan" and rv.style_view(planned["budget"])["style"] == "survey"


def test_send_body_carries_style_and_assumptions_to_search_body():
    body = cp.SendBody(content="q", deep_style="dig", deep_assumptions=["a"])
    assert body.deep_style == "dig" and cp.SendBody(content="q").deep_style == ""
    for bad in ({"deep_style": "x"}, {"deep_assumptions": ["a"] * 6}, {"deep_assumptions": ["a" * 201]}):
        try:
            cp.SendBody(content="q", **bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    sb = cr.SearchBody(query="q", style="compare", assumptions=["a"])
    assert sb.style == "compare" and sb.assumptions == ["a"]


def test_frontend_style_table_is_generated_from_the_budget_table():
    """画面の「調べ方」の選択は、表から作った 1 つの定義だけを読む。表を変えたら `python -m app.workflows.research_budget --write` で作り直す。"""
    from pathlib import Path

    from app.workflows import research_budget as rbud

    path = Path(__file__).resolve().parents[2] / rbud.TS_PATH
    assert path.read_text(encoding="utf-8") == rbud.render_ts()
