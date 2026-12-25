"""Deep Research の「調査の形」を画面に渡す写し（research_view）と、直した前提の試験。

目的: 調査の結果から発言の meta.shape（使った深さと形・勧め・置いた前提・表・つながり）を作り、出典を会話の引用番号とホストで持つこと。
不明の値は不明の印だけにし（値・抜き書きを作らない）、出典未確認のつながりに引用番号を付けないこと。自動は勧めるだけであること。
利用者が直した前提が、計画への入力と報告の冒頭に出ること。計画ができた時点で深さと形を画面へ知らせること。
根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。
  画面が無く、利用者が調べ方を選べず、結果も文章の中の表と図でしか見られなかった。設計 docs/design-research-shape.md §7。検索・LLM は偽物（外へ出ない）。
対象: file:backend/app/workflows/research_view.py, route:ext-research-search
"""
from app.security import offline
from app.workflows import research_view as rv
from tests import test_research_compare as tc
from tests import test_research_concepts as tn
from tests.research_fakes import research


def _registered(out):
    return [{**s, "reference_id": f"R{i}"} for i, s in enumerate(out["sources"], 1)]


def test_comparison_view_has_reference_ids_hosts_quotes_and_unknown_marks():
    out = tc.deep("table").result
    shape = rv.build("家庭用エアコンを比べて", out, _registered(out))
    assert (shape["level"], shape["shape"]) == ("standard", "table") and shape["suggested"] == "" and shape["label"] == "しっかり・表"
    table = shape["comparison"]
    assert [r["name"] for r in table["rows"]] == ["東芝", "ダイキン"] and table["total"] == 2 * len(table["attributes"])
    cell = table["rows"][0]["cells"]["APF"]
    n = out["comparison"]["sources"][out["comparison"]["cells"]["東芝"]["APF"]["source_key"]]["n"]
    assert cell["value"] == "7.2" and cell["ref"] == f"R{n}" and cell["host"] == "toshiba.test" and cell["quote"] and cell["as_of"]
    unknown = [c for r in table["rows"] for c in r["cells"].values() if c.get("unknown")]
    assert len(unknown) == table["unknown"] and all(c["unknown"] is True and c["note"] for c in unknown)   # 不明の理由（note）が付く
    assert shape["graph"] is None


def test_graph_view_links_carry_relation_source_and_facts():
    out = tn.deep("graph").result
    shape = rv.build("q", out, _registered(out))
    node = shape["graph"]["nodes"][0]
    assert shape["shape"] == "graph" and shape["graph"]["root"] and node["name"] == "ジョセフソン接合" and node["level"] == 1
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
    out = tc.deep().result
    shape = rv.build("q", out, _registered(out))
    assert shape["shape"] == "auto" and shape["suggested"] == "table" and shape["comparison"] is None
    assert rv.level_view(None)["label"] == "しっかり" and rv.level_view({"level": "thorough", "suggested": "graph"})["suggested"] == "graph"
    with offline.confidential_scope():
        prot = tc.deep("table", allowed=False).result
    assert rv.build("q", prot, [])["skipped"]["compare"] == "protected"


def test_fixed_assumptions_are_used_by_the_plan_and_shown():
    """利用者が確かめた前提は、計画の依頼・計画・報告の冒頭・画面の写しに出る。深さと形は、計画の中身より先に画面へ知らせる。"""
    out = research("家庭用エアコンを比べて", assumptions=["  20 畳の居間・北海道 ", ""])
    asked = out.llm.of("plan")[0]
    assert "利用者が確かめた前提" in asked and "20 畳の居間・北海道" in asked
    assert out.research["plan"]["intent"]["assumptions"] == ["20 畳の居間・北海道"]
    assert out.report.startswith("## 前提") and "20 畳の居間・北海道" in out.report[:300]
    assert rv.build("q", out.result, [])["assumptions"] == ["20 畳の居間・北海道"]
    phases = [phase for phase, _, _ in out.events]
    style = next(d for phase, _, d in out.events if phase == "style")
    assert style["style"] == {"level": "standard", "shape": "auto", "suggested": "table"} and style["research_progress"]["stage"] == "strategy"
    assert phases.index("style") < phases.index("plan_ready")


def test_plan_only_returns_the_budget_for_the_view():
    planned = research("家庭用エアコンを比べて", plan_only=True).result
    assert planned["mode"] == "deep_plan" and rv.level_view(planned["budget"])["level"] == "standard"


def test_frontend_style_table_is_generated_from_the_budget_table():
    """画面の深さと形の選択は、表から作った 1 つの定義だけを読む。表を変えたら `python -m app.workflows.research_budget --write` で作り直す。"""
    from pathlib import Path

    from app.workflows import research_budget as rbud

    path = Path(__file__).resolve().parents[2] / rbud.TS_PATH
    assert path.read_text(encoding="utf-8") == rbud.render_ts()
