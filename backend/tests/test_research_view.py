"""Deep Research の「調査の形」を画面に渡す写し（research_view）と、直した前提の試験。

目的: 調査の結果から発言の meta.shape（使った深さと形・勧め・置いた前提・表・つながり）を作り、出典を会話の引用番号とホストで持つこと。
埋まらない値は印と理由だけにし（値・抜き書きを作らない）、出典未確認のつながりに引用番号を付けないこと。自動は勧めるだけであること。
利用者が直した前提が、計画への入力と報告の冒頭に出ること。計画ができた時点で深さと形を画面へ知らせること。
根拠: 2026-12-18 利用者「エアコンの比較なら、各社の最新モデルと価格・性能を比較評価」「深く調べてつながりを示す」「一旦求めていることをブレストしてから調べる」。
  画面が無く、利用者が調べ方を選べず、結果も文章の中の表と図でしか見られなかった。設計 docs/design-research-shape.md §7。検索・LLM は偽物（外へ出ない）。
対象: file:backend/app/workflows/research_view.py, route:ext-research-search
"""
from app.security import offline
from app.workflows import research_compare as rcmp
from app.workflows import research_view as rv
from tests import test_research_compare as tc
from tests import test_research_concepts as tn
from tests.research_fakes import research


def _registered(out):
    return [{**s, "reference_id": f"R{i}"} for i, s in enumerate(out["sources"], 1)]


def test_comparison_view_has_reference_ids_hosts_quotes_and_unknown_marks():
    out = tc.deep("table").result
    shape = rv.build(tc.QUERY, out, _registered(out))
    assert (shape["level"], shape["shape"]) == ("standard", "table") and shape["suggested"] == "" and shape["label"] == "しっかり・表"
    table = shape["comparison"]
    assert [r["name"] for r in table["rows"]] == [tc.HEAT, tc.HEATER] and table["total"] == 2 * len(table["attributes"]) == 6
    cell = table["rows"][1]["cells"]["重さ"]
    n = out["comparison"]["sources"][out["comparison"]["cells"][tc.HEATER]["重さ"]["source_key"]]["n"]
    assert cell["value"] == "38kg（容量 9kg）" and cell["ref"] == f"R{n}" and cell["host"] == "a.example" and "38kg" in cell["quote"]
    unknown = [c for r in table["rows"] for c in r["cells"].values() if c.get("unknown")]
    assert len(unknown) == table["unknown"] and all(c == {"unknown": True, "note": rcmp.NOT_FOUND} for c in unknown)   # 埋まらない理由（note）が付く
    assert shape["graph"] is None


def test_graph_view_links_carry_relation_and_source():
    out = tn.deep("graph").result
    shape = rv.build("q", out, _registered(out))
    node = shape["graph"]["nodes"][0]
    assert shape["shape"] == "graph" and shape["graph"]["root"] == "ペロブスカイト太陽電池の実用化" and (node["name"], node["level"]) == ("劣化", 1)
    links = [n["link"] for n in shape["graph"]["nodes"]]
    assert node["link"]["label"] == "を妨げる物" and node["link"]["sentence"] == "劣化がペロブスカイト太陽電池の実用化を妨げる"
    assert all(k["supported"] and k["ref"].startswith("R") and k["quote"] and k["host"] == "a.example" for k in links)
    assert shape["comparison"] is None


def test_unsupported_link_has_no_citation():
    graph = {"root": "根", "nodes": [{"name": "a", "level": 1, "parent": "根", "why": "", "facts": []}],
             "edges": [{"from": "根", "to": "a", "relation": "needed_by", "explanation": "説明", "supported": False, "key": "", "quote": "作り話"}]}
    link = rv.graph_view(graph, {}, [])["nodes"][0]["link"]
    assert not link["supported"] and link["ref"] == "" and link["quote"] == "" and link["sentence"] == "aが根に要る"


def test_auto_only_suggests_and_plain_run_has_no_table_or_graph():
    out = tc.deep().result
    shape = rv.build("q", out, _registered(out))
    assert shape["shape"] == "auto" and shape["suggested"] == "table" and shape["comparison"] is None
    assert rv.level_view(None)["label"] == "しっかり" and rv.level_view({"level": "thorough", "suggested": "graph"})["suggested"] == "graph"
    with offline.confidential_scope():      # 守る資料・秘密の会話でも、手元の資料から表を作る
        kept = tc.deep("table", protected=True).result
    assert rv.build("q", kept, _registered(kept))["comparison"]["rows"] and rv.build("q", kept, [])["skipped"]["compare"] == ""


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


def test_every_value_of_a_cell_reaches_the_view_with_its_own_source():
    """目的: 1 つのマスに並べた値が、それぞれの抜き書きと出典つきで画面に届く。根拠: 表は、条件の違う値を 1 つに決めずに並べる（2026-12-25）。対象: comparison_view。
    評価: 2 つ目の値も出典の番号とホストを持つ。値が 1 つのマスには more を足さない。"""
    cell = {"value": "149,800円（機種 X1）", "unit": "", "source_key": "1", "quote": "価格: 149,800円", "as_of": ""}
    other = {"value": "89,800円（機種 Y2）", "unit": "", "source_key": "2", "quote": "価格: 89,800円", "as_of": ""}
    table = {"entities": ["A", "B"], "attributes": [{"name": "価格", "unit": "", "compare": "neutral"}], "cells": {"A": {"価格": {**cell, "more": [other]}}, "B": {"価格": cell}},
             "sources": {"1": {"n": 1, "url": "https://shop.test/"}, "2": {"n": 2, "url": "https://store.test/"}}}
    a, b = (row["cells"]["価格"] for row in rv.comparison_view(table, [{"reference_id": "R1"}, {"reference_id": "R2"}])["rows"])
    assert [(v["value"], v["ref"], v["host"], v["quote"]) for v in a["more"]] == [("89,800円（機種 Y2）", "R2", "store.test", "価格: 89,800円")]
    assert a["ref"] == "R1" and "more" not in b
