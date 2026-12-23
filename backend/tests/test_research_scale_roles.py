"""DeepResearch 段 5「規模と役割」（設定 dr_scale・dr_roles・dr_plan_confirm）。

目的: 問いの種類で調べる量が変わる（簡単は小さく・数値の多い技術は多く）・段ごとに別のモデルを使い、失敗なら今のモデルでやり直す・
守る資料ではローカルでないモデルを外す・計画の確認で続ける／直す／やめるが分かれる・段の名前と LLM の呼び出し数が残ること。
フラグ切（既定）では今までと同じ。
評価: 模擬の LLM・検索・取得だけ（外へは出ない）。規模の値は表どおり、役割は呼び出し先の記録で確かめる。
対象: file:backend/app/workflows/research_scale.py, file:backend/app/workflows/research_roles.py, file:backend/app/workflows/research_plan_confirm.py, file:backend/app/workflows/deep_research.py
根拠: docs/PLAN-deepresearch-product-level.md 段 5（基準値で 1 問平均 27 分・LLM 244 回。簡単な問いを小さくして時間を減らす）。
"""
import asyncio
import json

import pytest

from app.workflows import research_keys as rk
from app.workflows import research_plan_confirm as rpc
from app.workflows import research_roles
from app.workflows import research_scale as rsc
from app.workflows.deep_research import revise_plan, run_deep_research


def run(coro):
    return asyncio.run(coro)


def test_kind_and_scale_table():
    assert rsc.kind_of("MXene とは") == "simple"
    assert rsc.kind_of("電磁波シールド材の仕組みと現状について、材料ごとに詳しく説明してください") == "overview"
    assert rsc.kind_of("銅箔とアルミ箔のシールド性能の違い") == "compare"
    assert rsc.kind_of("MXene の遮蔽性能は何 dB ですか") == "numeric"
    assert rsc.kind_of("原子力発電の是非") == "controversy"
    assert rsc.kind_of("主なシールド材の一覧を教えて") == "list"
    base = (4, 24, 36)
    simple, numeric = rsc.decide("MXene とは", *base), rsc.decide("MXene の遮蔽性能は何 dB ですか", *base)
    assert (simple.rounds, simple.search_calls, simple.fetch_per_round, simple.max_sources) == (3, 12, 5, 25)
    assert (numeric.rounds, numeric.search_calls, numeric.fetch_per_round, numeric.max_sources) == (4, 24, 8, 36)   # 数値の問いでも検索・出典・周は増やさない（検索・引用を増やすと C.Acc が下がる）
    assert numeric.read_depth == 2.0 and simple.read_depth == 1.0   # 増やすのは読む深さ
    assert simple.search_calls < numeric.search_calls and simple.max_sources < numeric.max_sources
    for kind, (d_rounds, calls_x, _fetch, src_x, _depth) in rsc.SCALE_TABLE.items():
        assert d_rounds <= 0 and calls_x <= 1.0 and (src_x <= 1.0 or kind == "list")
    # 範囲の外へ出ない
    big = rsc.decide("MXene の遮蔽性能は何 dB ですか", 6, 48, 48)
    assert big.rounds == 6 and big.search_calls == 48 and big.max_sources == 48
    tiny = rsc.decide("MXene とは", 2, 8, 12)
    assert tiny.rounds == 2 and tiny.search_calls == 8 and tiny.max_sources == 12


class Harness:
    def __init__(self, fail_models=()):
        self.calls: list[tuple[str, str]] = []      # (モデル, 段)
        self.fail = set(fail_models)
        self.fetched = []
        self.searches = 0

    def make(self, model):
        async def complete(messages, *, max_tokens, response_format=None):
            name = (response_format or {}).get("name") or "text"
            self.calls.append((model, name))
            if model in self.fail:
                raise RuntimeError("model down")
            if name == "deep_research_plan":
                return json.dumps({"objective": "x", "sub_questions": ["a", "b"], "search_queries": ["q1", "q2"], "evaluation_criteria": [], "source_types": ["web"]})
            if name == "deep_research_assessment":
                return json.dumps({"answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 9)], "gaps": [], "contradictions": [], "next_queries": []})
            return "## 章\n\n本文。[1]\n<!-- CONTROLDECK_SECTION_COMPLETE -->"
        return complete

    async def web(self, query, limit):
        self.searches += 1
        return [{"title": f"W{i}", "url": f"https://w{i}.test/{query}", "snippet": "要約 " * 80} for i in range(12)]

    async def academic(self, query, limit):
        return []

    async def fetch(self, url, limit):
        self.fetched.append(url)
        return "本文 " * 100


def _run(h, query, **kw):
    return run(run_deep_research(query, complete=h.make("main"), web_search=h.web, academic_search=h.academic, page_fetch=h.fetch,
                                 verify=False, max_rounds=4, max_search_calls=24, **kw))


def test_scale_off_is_unchanged_and_on_changes_amount():
    off = Harness()
    r_off = _run(off, "MXene とは")
    assert r_off["research"]["scale"] is None
    assert len(off.fetched) == 16                                 # 8 件 × 2 周
    on = Harness()
    r_on = _run(on, "MXene とは", scale_mode=True)
    assert r_on["research"]["scale"]["kind"] == "simple"
    assert len(on.fetched) == 10 and len(on.fetched) < len(off.fetched)   # 1 周 5 件 × 2 周                                # 簡単な問いは読む資料が少ない
    phases = [x["phase"] for x in r_on["research"]["stage_log"]]
    assert phases[0] == "scale" and "plan_ready" in phases and "synthesize" in phases
    assert r_on["research"]["llm"]["calls"] > 0 and r_on["research"]["stage_log"][-1]["llm_calls"] <= r_on["research"]["llm"]["calls"]


def test_roles_route_calls_to_the_chosen_models_and_fall_back():
    h = Harness()
    stats: dict = {}
    main = h.make("main")
    roles = {"search": research_roles.with_fallback(h.make("fast"), main, stats, "search"),
             "write": research_roles.with_fallback(h.make("writer"), main, stats, "write")}
    r = _run(h, "MXene とは", roles=roles)
    by_model = {}
    for model, name in h.calls:
        by_model.setdefault(model, set()).add(name)
    assert by_model["fast"] == {"deep_research_plan", "deep_research_assessment"}      # 検索の語の生成は fast
    assert by_model["writer"] == {"text"} or "text" in by_model["writer"]              # 執筆は writer
    assert "deep_research_plan" not in by_model.get("main", set())
    assert r["research"]["llm"]["by_role"]["search"] >= 2 and r["research"]["llm"]["by_role"]["write"] >= 6
    assert r["research"]["llm"]["roles"] == {"search": True, "extract": False, "verify": False, "write": True}
    # 指定モデルが落ちたら今のモデルでやり直し、調査は止まらない
    h2 = Harness(fail_models={"fast"})
    stats2: dict = {}
    r2 = _run(h2, "MXene とは", roles={"search": research_roles.with_fallback(h2.make("fast"), h2.make("main"), stats2, "search")})
    assert r2["report"] and stats2["fallbacks"]["search"] >= 2


def test_usable_roles_drop_non_local_for_protected(monkeypatch):
    from app.knowledge import protection

    monkeypatch.setattr("app.knowledge.access_gate.is_local_endpoint", lambda base, model: model.startswith("local"))
    cfg = {"search": "local-fast", "extract": "cloud:x", "verify": "", "write": "main"}
    ok, notes = research_roles.usable_roles(cfg, "http://gw/v1", "main", local_only=True)
    assert ok == {"search": "local-fast"} and len(notes) == 1 and "extract" in notes[0]
    ok2, notes2 = research_roles.usable_roles(cfg, "http://gw/v1", "main", local_only=False)
    assert ok2 == {"search": "local-fast", "extract": "cloud:x"} and notes2 == []   # 同じ名前（write=main）と空は今のモデル


def test_roles_settings_validate_and_default(monkeypatch, tmp_path):
    monkeypatch.setattr(rk, "data_dir", lambda: tmp_path)
    assert rk.roles() == {"search": "", "extract": "", "verify": "", "write": ""}
    rk.set_roles({"search": "Sly-Radiance:fast", "write": "Qwen4"})
    assert rk.roles()["search"] == "Sly-Radiance:fast" and rk.roles()["write"] == "Qwen4"
    for bad in ({"search": "a;rm -rf /"}, {"nope": "x"}):
        with pytest.raises(rk.ResearchKeyError):
            rk.set_roles(bad)
    assert not rk.flag("dr_roles") and not rk.flag("dr_scale") and not rk.flag("dr_plan_confirm")   # 既定は切
    rk.reset_limits()
    assert rk.roles()["search"] == "Sly-Radiance:fast"      # 調べる量の初期化は役割を消さない
    rk.reset_roles()
    assert rk.roles()["search"] == ""


def test_plan_only_stops_after_plan_and_override_skips_planning():
    h = Harness()
    r = _run(h, "MXene とは", plan_only=True, scale_mode=True)
    assert r["mode"] == "deep_plan" and r["plan"]["search_queries"] == ["q1", "q2"] and r["scale"]["kind"] == "simple"
    assert h.searches == 0 and [n for _, n in h.calls] == ["deep_research_plan"]
    h2 = Harness()
    plan = {"objective": "直した", "sub_questions": ["a", "b"], "search_queries": ["edited1", "edited2"], "evaluation_criteria": [], "source_types": ["web"]}
    r2 = _run(h2, "MXene とは", plan_override=plan)
    assert "deep_research_plan" not in [n for _, n in h2.calls]            # 計画は作り直さない
    assert r2["research"]["plan"]["search_queries"] == ["edited1", "edited2"]


def test_plan_confirm_reply_classification_and_render():
    assert rpc.classify_reply("続けて") == "go" and rpc.classify_reply("OK") == "go" and rpc.classify_reply("この計画で進めて") == "go"
    assert rpc.classify_reply("やめて") == "cancel" and rpc.classify_reply("キャンセル") == "cancel"
    assert rpc.classify_reply("GitHub の実装例も調べて") == "edit"
    assert rpc.classify_reply("続けてこの検索語を足して: 銅箔の厚みと遮蔽の関係についての論文を探す" * 2) == "edit"
    text = rpc.render("q", {"objective": "o", "sub_questions": ["s1"], "search_queries": ["a"], "query_purposes": ["概観"], "source_types": ["web"]},
                      {"kind": "simple", "rounds": 3, "search_calls": 12, "fetch_per_round": 5, "max_sources": 25})
    assert "続けて" in text and "a（概観）" in text and "simple" in text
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


def test_settings_api_saves_roles_and_flags(admin_client):
    from tests.test_research_forums import API as FAPI, CSRF_HEADERS   # 既存の設定 API の試験と同じ入口

    keys = {k["id"]: k for k in admin_client.get(FAPI).json()["keys"]}
    assert {f["name"] for f in keys["research:roles"]["fields"]} == {"role_search", "role_extract", "role_verify", "role_write"}
    assert {"dr_scale", "dr_roles", "dr_plan_confirm"} <= {f["name"] for f in keys["research:limits"]["fields"]}
    r = admin_client.put(f"{FAPI}/research:roles", json={"values": {"role_search": "Sly-Radiance", "role_write": "Qwen4"}}, headers=CSRF_HEADERS)
    assert r.status_code == 200 and {k["id"]: k for k in r.json()["keys"]}["research:roles"]["configured"]
    assert admin_client.put(f"{FAPI}/research:roles", json={"values": {"role_write": "a;b"}}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put(f"{FAPI}/research:roles", json={"values": {"nope": "x"}}, headers=CSRF_HEADERS).status_code == 422
    assert admin_client.put(f"{FAPI}/research:limits", json={"values": {"dr_scale": "1"}}, headers=CSRF_HEADERS).status_code == 200
    r = admin_client.delete(f"{FAPI}/research:roles", headers=CSRF_HEADERS)
    assert not {k["id"]: k for k in r.json()["keys"]}["research:roles"]["configured"]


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
                "scale": {"kind": "numeric", "rounds": 5, "search_calls": 36, "fetch_per_round": 10, "max_sources": 45}}

    async def fake_llm(messages, *a, **kw):
        return json.dumps({"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["x", "y", "GitHub 実装例"], "evaluation_criteria": [], "source_types": ["web", "github"]})

    monkeypatch.setattr(cr, "_deep_search", fake_deep)
    monkeypatch.setattr(cr, "_llm", fake_llm)
    sb = cr.SearchBody(query=params.get("deep_reply") or "MXene の遮蔽性能は何 dB")
    buf = {"content": "", "meta": {}}
    stopped = run(cp._deep_plan_step(_Job(), buf, "MXene の遮蔽性能は何 dB", params, sb, None))
    return stopped, buf, sb


def test_chat_flow_off_shows_plan_then_go_edit_cancel(monkeypatch):
    searched = []
    # 切（既定）: 何も止めない
    stopped, buf, _ = _step(monkeypatch, {}, flag=False, searched=searched)
    assert not stopped and searched == []
    # 入・1 回目: 計画だけ作って見せる
    stopped, buf, sb = _step(monkeypatch, {}, searched=searched)
    assert stopped and searched == [("MXene の遮蔽性能は何 dB", True)]
    assert buf["meta"]["mode"] == "deep_plan" and buf["meta"]["deep_plan"]["status"] == "awaiting" and "続けて" in buf["content"] and "numeric" in buf["content"]
    pending = {"query": "MXene の遮蔽性能は何 dB", "plan": buf["meta"]["deep_plan"]["plan"]}
    # 続ける: 止めずに、確認済みの計画と元の問いで調査へ
    stopped, buf2, sb2 = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "続けて"}, searched=searched)
    assert not stopped and sb2.plan_override == pending["plan"] and sb2.query == pending["query"] and buf2["meta"]["deep_query"] == pending["query"]
    # 直す: 計画を直してもう一度見せる（調査はしない）
    n = len(searched)
    stopped, buf3, _ = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "GitHub の実装例も調べて"}, searched=searched)
    assert stopped and len(searched) == n and "GitHub 実装例" in buf3["content"] and buf3["meta"]["deep_plan"]["status"] == "awaiting"
    # やめる
    stopped, buf4, _ = _step(monkeypatch, {"deep_pending": pending, "deep_reply": "やめて"}, searched=searched)
    assert stopped and buf4["meta"]["deep_plan"]["status"] == "canceled" and rpc.pending_from_meta(json.dumps(buf4["meta"])) is None
