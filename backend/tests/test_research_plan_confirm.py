"""Deep Research の計画の確認（設定 dr_plan_confirm。既定は切）と、やめた設定の扱い。

目的: 計画の確認で続ける／直す／やめるが分かれ、続きは計画を作ったときの深さと形で調べること。段の名前と LLM の呼び出し数が残ること。
やめた設定（段ごとのモデル・規模など）を、古い画面が送ってきても断らず、保存しないこと。
評価: 模擬の LLM・検索・取得だけ（外へは出ない）。
対象: file:backend/app/workflows/research_plan_confirm.py, file:backend/app/workflows/chat_persist.py, file:backend/app/workflows/research_keys.py
根拠: docs/design-research-renewal.md §2.1。規模（dr_scale）と段ごとのモデル（dr_roles）、計画の前のブレスト（dr_intent）の試験は、機能をやめたので外した（2026-12-25）。
"""
import asyncio
import json

from app.workflows import research_keys as rk
from app.workflows import research_plan_confirm as rpc
from app.workflows.deep_research import revise_plan
from tests.research_fakes import QUERIES, FakeLlm, research


def run(coro):
    return asyncio.run(coro)


def test_plan_only_stops_after_plan_and_override_skips_planning():
    """目的: 計画の確認では計画だけを作って止まり（検索は 0 回）、続きは確かめた計画の検索語をそのまま使って計画を作り直さない。"""
    first = research("MXene とは", plan_only=True)
    assert first.result["mode"] == "deep_plan" and set(QUERIES) <= set(first.result["plan"]["search_queries"])
    assert first.web.queries == [] and [kind for kind, _ in first.llm.calls] == ["plan"]
    plan = {"objective": "直した", "sub_questions": ["a", "b"], "search_queries": ["edited1", "edited2"], "evaluation_criteria": [], "source_types": ["web"]}
    second = research("MXene とは", plan_override=plan)
    assert second.llm.of("plan") == [] and {"edited1", "edited2"} <= set(second.web.queries)
    assert second.research["plan"]["search_queries"] == ["edited1", "edited2"]
    assert second.research["stage_log"][-1]["llm_calls"] <= second.research["llm"]["calls"]


def test_assumptions_are_shown_in_the_confirmation_edited_and_open_the_report():
    """目的: 計画に置いた前提は、確認の画面に出て、直せて、続きの調査の計画と報告の冒頭に残る。前の版の計画が持つ「聞きたいこと」も今までどおり見せる。"""
    planned = research(llm=FakeLlm(outline={"premises": ["予算 15 万円"]}), plan_only=True).result["plan"]
    assert planned["intent"]["assumptions"] == ["予算 15 万円"]
    planned["intent"].update(questions=["寒冷地か"], concepts=["APF"])
    text = rpc.render("q", planned, None)
    assert "**前提**" in text and "予算 15 万円" in text and "**聞きたいこと**" in text and "寒冷地か" in text
    seen = {}

    async def complete(messages, *, max_tokens=0, response_format=None):
        seen["schema"] = response_format["schema"]
        return json.dumps({**{k: v for k, v in planned.items() if k != "intent"}, "assumptions": ["予算 20 万円"]})

    revised = run(revise_plan(planned, "予算は 20 万円", complete))
    assert "assumptions" in seen["schema"]["properties"] and revised["intent"]["assumptions"] == ["予算 20 万円"] and revised["intent"]["concepts"] == ["APF"]
    out = research(plan_override=revised)
    assert out.llm.of("plan") == [] and out.report.startswith("## 前提") and "予算 20 万円" in out.report[:200] and "予算 15 万円" not in out.report


def test_plan_confirm_reply_classification_and_render():
    assert rpc.classify_reply("続けて") == "go" and rpc.classify_reply("OK") == "go" and rpc.classify_reply("この計画で進めて") == "go"
    assert rpc.classify_reply("やめて") == "cancel" and rpc.classify_reply("キャンセル") == "cancel"
    assert rpc.classify_reply("GitHub の実装例も調べて") == "edit"
    assert rpc.classify_reply("続けてこの検索語を足して: 銅箔の厚みと遮蔽の関係についての論文を探す" * 2) == "edit"
    text = rpc.render("q", {"objective": "o", "sub_questions": ["s1"], "search_queries": ["a"], "query_purposes": ["概観"], "source_types": ["web"]})
    assert "続けて" in text and "a（概観）" in text
    meta = json.dumps({"deep_plan": {"status": "awaiting", "query": "q", "plan": {"objective": "o"}}})
    assert rpc.pending_from_meta(meta)["query"] == "q"
    assert rpc.pending_from_meta(json.dumps({"deep_plan": {"status": "canceled", "query": "q", "plan": {}}})) is None
    assert rpc.pending_from_meta("壊れ") is None and rpc.pending_from_meta(None) is None


def test_revise_plan_returns_none_on_failure():
    async def bad(messages, **kw):
        return "not json"

    plan = {"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y"]}
    assert run(revise_plan(plan, "z を足して", bad)) is None

    async def good(messages, **kw):
        assert "z を足して" in messages[-1]["content"]
        return json.dumps({"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y", "z"], "evaluation_criteria": [], "source_types": ["web"]})

    assert run(revise_plan(plan, "z を足して", good))["search_queries"] == ["x", "y", "z"]


def test_retired_settings_are_accepted_and_ignored(admin_client, monkeypatch, tmp_path):
    """やめた設定は画面に出さず、古い画面・自動化が送ってきても 200 で受けて捨てる。古い設定ファイルの値も読まない。知らない名前は今までどおり断る。"""
    from tests.test_research_forums import API as FAPI, CSRF_HEADERS   # 既存の設定 API の試験と同じ入口

    monkeypatch.setattr(rk, "data_dir", lambda: tmp_path)
    (tmp_path / "research").mkdir()
    old = {"limits": {"dr_style": 2, "dr_scale": 1, "read_per_aspect": 9, "llm_parallel": 3}, "roles": {"search": "fast"}, "forums": ["forum.example.org"]}
    rk._path().write_text(json.dumps(old))     # noqa: SLF001  前の版が書いたファイル
    assert rk.limits() == {"llm_parallel": 3, "llm_reserve": 0, "verify_minutes": 20, "dr_plan_confirm": 0} and rk.extra_forums() == ["forum.example.org"]

    keys = {k["id"]: k for k in admin_client.get(FAPI).json()["keys"]}
    assert "research:roles" not in keys
    assert {f["name"] for f in keys["research:limits"]["fields"]} == set(rk.LIMITS) and {f["name"] for f in keys["research:expert"]["fields"]} == {"contact_email"}

    def put(name, values):
        return admin_client.put(f"{FAPI}/research:{name}", json={"values": values}, headers=CSRF_HEADERS)

    assert len(rk.RETIRED) == 18 and not rk.RETIRED & set(rk.LIMITS)
    assert put("limits", {**{name: "999" for name in rk.RETIRED}, "verify_minutes": "7"}).status_code == 200      # 範囲も見ない
    assert put("roles", {"role_search": "fast"}).status_code == 200 and put("expert", {"dr_oa_fetch": "9"}).status_code == 200
    assert rk.limits()["verify_minutes"] == 7 and rk._load()["limits"]["dr_style"] == 2      # noqa: SLF001  捨てた値で上書きしない
    assert put("limits", {"nope": "1"}).status_code == 422 and put("roles", {"nope": "x"}).status_code == 422
    assert admin_client.delete(f"{FAPI}/research:roles", headers=CSRF_HEADERS).status_code == 200


class _Job:
    def __init__(self):
        self.logs = []

    def log(self, kind, **kw):
        self.logs.append((kind, kw))


def _step(monkeypatch, params, flag=True, searched=None):
    """チャットの計画の確認の段（_deep_plan_step）を模擬の _deep_search で動かす。"""
    from app.workflows import chat_persist as cp
    from app.workflows import chat_router as cr

    monkeypatch.setattr(rk, "flag", lambda name: flag and name == "dr_plan_confirm")

    async def fake_deep(sb, progress=None):
        searched.append((sb.query, sb.plan_only))
        return {"mode": "deep_plan", "plan": {"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y"], "source_types": ["web"]},
                "budget": {"level": sb.level, "shape": sb.shape, "suggested": "table"}}

    async def fake_llm(messages, *a, **kw):
        return json.dumps({"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y", "GitHub 実装例"], "evaluation_criteria": [], "source_types": ["web", "github"]})

    monkeypatch.setattr(cr, "_deep_search", fake_deep)
    monkeypatch.setattr(cr, "_llm", fake_llm)
    sb = cr.SearchBody(query=params.get("deep_reply") or "MXene の遮蔽性能は何 dB", level=params.get("level", ""), shape=params.get("shape", ""))
    buf = {"content": "", "meta": {}}
    stopped = run(cp._deep_plan_step(_Job(), buf, "MXene の遮蔽性能は何 dB", params, sb, None))
    return stopped, buf, sb


def test_chat_flow_off_shows_plan_then_go_edit_cancel(monkeypatch):
    searched = []
    # 切（既定）: 何も止めない
    stopped, buf, _ = _step(monkeypatch, {}, flag=False, searched=searched)
    assert not stopped and searched == []
    # 入・1 回目: 計画だけ作って見せる
    stopped, buf, sb = _step(monkeypatch, {"level": "thorough", "shape": "auto"}, searched=searched)
    assert stopped and searched == [("MXene の遮蔽性能は何 dB", True)]
    assert buf["meta"]["mode"] == "deep_plan" and buf["meta"]["deep_plan"]["status"] == "awaiting" and "続けて" in buf["content"]
    pending = rpc.pending_from_meta(json.dumps(buf["meta"]))
    assert pending["style"]["label"] == "とことん" and pending["style"]["suggested"] == "table"
    # 続ける: 止めずに、確認済みの計画と元の問いで調査へ
    stopped, buf2, sb2 = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "続けて"}, searched=searched)
    assert not stopped and sb2.plan_override == pending["plan"] and sb2.query == pending["query"] and buf2["meta"]["deep_query"] == pending["query"]
    assert (sb2.level, sb2.shape) == ("thorough", "auto")        # 深さと形は、計画を作ったときのまま
    # 形を選び直して続ける・画面の深さが「さっと」でも報告の深さを保つ
    _, _, sb2 = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "続けて", "level": "quick", "shape": "table"}, searched=searched)
    assert (sb2.level, sb2.shape) == ("thorough", "table")
    # 前の版が残した確認待ちの計画（調べ方 style の記録）
    _, _, sb2 = _step(monkeypatch, {"deep_pending": {**pending, "style": {"style": "dig", "reason": "explicit"}}, "deep_reply": "続けて"}, searched=searched)
    assert (sb2.level, sb2.shape) == ("thorough", "graph")
    # 直す: 計画を直してもう一度見せる（調査はしない）
    n = len(searched)
    stopped, buf3, _ = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "GitHub の実装例も調べて"}, searched=searched)
    assert stopped and len(searched) == n and "GitHub 実装例" in buf3["content"] and buf3["meta"]["deep_plan"]["status"] == "awaiting"
    # やめる
    stopped, buf4, _ = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "やめて"}, searched=searched)
    assert stopped and buf4["meta"]["deep_plan"]["status"] == "canceled" and rpc.pending_from_meta(json.dumps(buf4["meta"])) is None
