"""Deep Research の「黙って欠ける」不具合の再発防止の試験。検索・LLM・HTTP は偽物（外へ出ない）。

目的:
1. 章: 本文を書かせる呼び出しは思考を切る（切れない相手は最短の思考にし、思考の分の枠を別に足す）。本文が空の章は 1 回だけ書き直し、
   それでも空なら報告・検証の状態・進捗に「書けなかった章」と出し、passed にしない。
2. 計画: 手元のランタイムが断る語（uniqueItems など）を送らない。固定の計画に落ちたら、進捗と記録に理由が残る。
3. 照合: 使い道の無い「事実の構造化」の LLM を呼ばない。追加検索の後の再照合にも時間の上限があり、時間切れは「未照合」と出る。
4. 掘る段: 関係を本文で確かめられないつながりを「確認済み」（実線）にしない。
評価: 偽の LLM（思考だけで本文が空・400 を返す・遅い）で、上の 4 つがそれぞれ破れると落ちる。
根拠: 2026-12-23 Mac（Splash）の実測。3 本とも 6 章中の同じ 3 章が消えたのに検証は passed、計画は 3/3 で固定の検索語、事実の構造化に 364 秒、
  再照合に 358 秒（上限なし）、「関係を本文から確認できない」と書いたつながりが実線になった。
対象: file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_verify.py, file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/chat_router.py, file:backend/app/models_mgmt/runtime_provider.py, file:backend/app/models_mgmt/thinking.py
"""
import asyncio
import json

import httpx
import pytest

from app.workflows import deep_research as dr
from app.workflows import research_concepts as rcon
from app.workflows import research_verify as rv


def run(coro):
    return asyncio.run(coro)


PLAN = {"objective": "給湯機の仕組みと寒冷地の効率", "sub_questions": ["仕組み", "寒冷地の効率"], "search_queries": ["CO2 冷媒 給湯機 サイクル", "寒冷地 給湯機 COP"],
        "evaluation_criteria": ["一次情報"], "source_types": ["web", "web"], "shape": "survey"}
GOOD_ASSESS = {"answers": [{"question": n, "status": "covered", "refs": [1, 2]} for n in range(1, 9)], "gaps": [], "contradictions": [], "next_queries": []}


def title_of(messages) -> str:
    return messages[-1]["content"].split("「## ", 1)[1].split("」", 1)[0] if "「## " in messages[-1]["content"] else ""


def fake_llm(empty=(), empty_times=99, plan=PLAN, plan_error=None, calls=None):
    """empty の章は、思考だけで枠を使い切ったときと同じ「本文が空の返事」を empty_times 回返す。"""
    left = {t: empty_times for t in empty}

    async def complete(messages, *, max_tokens, response_format=None):
        name = (response_format or {}).get("name")
        title = title_of(messages) if not name else ""
        if calls is not None:
            calls.append((name or title or "text", max_tokens))
        if name == "deep_research_plan":
            if plan_error:
                raise plan_error
            return json.dumps(plan)
        if name == "deep_research_assessment":
            return json.dumps(GOOD_ASSESS)
        if name:
            return "{}"
        if not title:
            return ""
        if left.get(title, 0) > 0:
            left[title] -= 1
            return ""
        return f"## {title}\n\n{title}では、冷媒が大気の熱をくみ上げて湯を沸かすことを確かめた。[1][2][3][4][5][6]\n{dr.SECTION_COMPLETE}"
    return complete


def research(complete, **kwargs):
    events = []

    async def web(query, limit):
        return [{"title": f"資料 {i}", "url": f"https://site{i}.test/{abs(hash(query)) % 997}", "snippet": "冷媒が大気の熱をくみ上げて湯を沸かすことを確かめた。" * 20} for i in range(8)]

    async def none(*_args):
        return []

    async def fetch(url, limit):
        return ""

    out = run(dr.run_deep_research("給湯機の仕組みと寒冷地での効率", complete=complete, web_search=web, academic_search=none, page_fetch=fetch,
                                   progress=lambda phase, label, n, details: events.append((phase, label, details)), max_rounds=2,
                                   requested_source_types=["web"], verify_time_budget_s=60, **kwargs))
    return out, events


# ---- 1. 消える章 ----

def test_empty_chapter_is_reported_everywhere_and_never_passed():
    calls = []
    out, events = research(fake_llm(empty=("主要分析", "矛盾と不確実性"), calls=calls))
    metrics, verification = out["research"]["citation_metrics"], out["research"]["verification"]
    assert [m["title"] for m in metrics["missing_sections"]] == ["主要分析", "矛盾と不確実性"] and all(m["reason"] for m in metrics["missing_sections"])
    assert metrics["completed_sections"] == 4 and metrics["possibly_truncated_sections"] == []
    assert "書けなかった章" in out["report"][:400] and "## 主要分析" in out["report"]             # 冒頭と、章の場所の両方
    assert verification["status"] != "passed" and any(b["kind"] == "missing_sections" for b in verification["blockers"])
    assert "重大な誤りの疑い" not in out["report"]                                               # 欠けた章は、誤りが見つかったことではない
    assert not any("書けません" in c["text"] for c in verification["claims"])                    # 知らせの文を主張として数えない
    shown = [d for _, label, d in events if d.get("sections_missing")]
    assert shown and shown[-1]["sections_missing"] == ["主要分析", "矛盾と不確実性"] and shown[-1]["research_progress"]["completed"] == 4
    tries = [tokens for name, tokens in calls if name == "主要分析"]
    assert len(tries) == 2 and tries[1] > tries[0]                                                # 書き直しは 1 回・枠を広げて。空の返事の「続き」は頼まない


def test_chapter_empty_once_is_rewritten_and_not_reported():
    out, events = research(fake_llm(empty=("主要分析",), empty_times=1))
    assert out["research"]["citation_metrics"]["missing_sections"] == [] and "書けなかった章" not in out["report"]
    assert out["research"]["citation_metrics"]["completed_sections"] == 6 and out["research"]["verification"]["status"] == "passed"
    assert not any(d.get("sections_missing") for _, _, d in events)


def test_heading_only_chapter_counts_as_missing_and_all_missing_is_an_error():
    plan = dr.DeepPlan(objective="o", sub_questions=["a", "b"], search_queries=["q", "q2"])
    sources = [{"title": "s", "url": "https://x.test", "source": "web", "snippet": "本文"}]

    async def heading_only(messages, *, max_tokens, response_format=None):
        title = title_of(messages)
        return f"## {title}\n\n{dr.SECTION_COMPLETE}" if title in ("主要分析", "") else f"## {title}\n\n本文を書いた。[1]\n{dr.SECTION_COMPLETE}"

    _, metrics = run(dr._synthesize("q", plan, sources, dr.DeepAssessment(), [], heading_only, edit_pass=False))
    assert [m["title"] for m in metrics["missing_sections"]] == ["主要分析"]

    async def nothing(messages, *, max_tokens, response_format=None):
        return ""

    with pytest.raises(RuntimeError):
        run(dr._synthesize("q", plan, sources, dr.DeepAssessment(), [], nothing, edit_pass=False))


def test_research_writes_with_thinking_off(monkeypatch):
    """調査の LLM の呼び出しは、JSON だけでなく本文を書かせるときも思考を切り、切れない相手のための枠を渡す。"""
    from app.workflows import chat_router as cr
    from app.workflows import engine

    seen, got = [], {}

    async def fake(messages, *args, **kwargs):
        seen.append(kwargs)
        return "本文"

    async def capture(query, *, complete, **kwargs):
        got["text"] = await complete([{"role": "user", "content": "書く"}], max_tokens=3641)
        await complete([{"role": "user", "content": "計画"}], max_tokens=1400, response_format={"type": "json_object"})
        return {"mode": "deep_plan", "plan": {}, "sources": [], "report": ""}

    monkeypatch.setattr(engine, "_load_secrets", lambda: {})
    monkeypatch.setattr(cr, "_llm", fake)
    monkeypatch.setattr(dr, "run_deep_research", capture)
    run(cr._deep_search(cr.SearchBody(query="q", mode="deep", base_url="http://127.0.0.1:9/v1", model="m", plan_only=True)))
    assert got["text"] == "本文" and len(seen) == 2
    assert all(k["disable_thinking"] is True and k["think_allowance"] > 0 for k in seen) and seen[0]["max_tokens"] == 3641


@pytest.mark.parametrize("forced,model,arguments,tokens", [
    ("", "m", {"enable_thinking": False}, 1000), ("budget", "cloud:openai/m", None, 1800), ("effort", "m", {"enable_thinking": False, "reasoning_effort": "low"}, 1800)])
def test_models_that_cannot_stop_thinking_get_the_shortest_and_extra_room(monkeypatch, forced, model, arguments, tokens):
    from app.models_mgmt import runtime_provider as rp
    from app.models_mgmt import thinking
    from app.workflows import chat_router as cr

    sent = []

    class Provider:
        async def complete(self, request):
            sent.append(request)
            return "本文"

    monkeypatch.setattr(thinking, "forced", lambda base_url, model: forced)
    monkeypatch.setattr(rp, "provider_for_base_url", lambda _url: Provider())
    monkeypatch.setattr(rp, "resolve_target", lambda base, model: (base, model))
    run(cr._llm([{"role": "user", "content": "x"}], "http://127.0.0.1:9/v1", model, "", max_tokens=1000, disable_thinking=True, think_allowance=800))
    payload = rp.OpenAICompatibleRuntimeProvider()._payload(sent[0], stream=False)
    assert payload["max_tokens"] == tokens and payload.get("chat_template_kwargs") == arguments


def test_forced_thinking_is_read_from_the_model(monkeypatch):
    from app.models_mgmt import gguf_tensors, llama, thinking

    monkeypatch.setattr(llama, "list_instances", lambda: [{"alias": "glimmer", "model_path": "/m/glimmer.gguf"}, {"alias": "qwen", "model_path": "/m/qwen.gguf"}])
    monkeypatch.setattr(gguf_tensors, "effort_only_template", lambda path: "glimmer" in path)
    assert thinking.forced("http://127.0.0.1:9/v1", "glimmer") == "effort"
    assert thinking.forced("http://127.0.0.1:9/v1", "qwen") == ""
    assert thinking.forced("http://127.0.0.1:9/v1", "cloud:openrouter/deepseek/x") == "budget"


# ---- 2. 計画 ----

def splash_like(answer: dict, posts: list):
    """strict の schema に、文法で守れない語があると 400 を返す（Splash 1.9 の unenforced_keywords と同じ断り方）。schema なしの返事は形が合わない。"""
    from app.models_mgmt import runtime_provider as rp

    class Provider(rp.OpenAICompatibleRuntimeProvider):
        async def _post(self, request, payload):
            posts.append(payload)
            fmt = payload.get("response_format") or {}
            if "uniqueItems" in json.dumps(fmt):
                return httpx.Response(400, json={"error": {"message": "unsupported output schema: uniqueItems at #/x is not enforced by the output grammar"}})
            body = json.dumps(answer if fmt.get("type") == "json_schema" else {"計画": "形が合わない"})
            return httpx.Response(200, json={"choices": [{"message": {"content": body}}]})

    async def complete(messages, *, max_tokens, response_format=None):
        request = rp.RuntimeChatRequest(base_url="http://127.0.0.1:9/v1", model="m", messages=messages, max_tokens=max_tokens, response_format=response_format)
        return (await Provider()._complete_body(request))[0]
    return complete


def test_plan_is_accepted_by_a_runtime_that_refuses_unenforceable_keywords():
    posts, problems = [], []
    plan = run(dr._make_plan("問い", splash_like(PLAN, posts), problems=problems))
    assert plan.search_queries == PLAN["search_queries"] and not problems and len(posts) == 1
    assert plan.source_types == ["web"]                                                           # 重複はコードで除く


def test_unenforceable_keywords_are_dropped_in_one_place_but_property_names_are_kept():
    from app.models_mgmt.runtime_provider import normalize_response_format

    schema = {"type": "object", "required": ["not", "tags"], "properties": {
        "not": {"type": "string"}, "contains": {"type": "string", "maxLength": 9},
        "tags": {"type": "array", "uniqueItems": True, "contains": {"const": "a"}, "minContains": 1, "maxItems": 3,
                 "items": {"type": "object", "properties": {"if": {"type": "integer"}}, "if": {"required": ["if"]}, "then": {}, "else": {}}}},
        "enum": [{"uniqueItems": True}]}
    before = json.dumps(schema)
    for value in ({"type": "json_schema", "name": "x", "schema": schema}, {"type": "json_schema", "json_schema": {"name": "x", "schema": schema, "strict": True}}):
        out = normalize_response_format(value)["json_schema"]["schema"]
        assert set(out["properties"]) == {"not", "contains", "tags"} and out["enum"] == [{"uniqueItems": True}]
        assert out["properties"]["tags"] == {"type": "array", "maxItems": 3, "items": {"type": "object", "properties": {"if": {"type": "integer"}}}}
    assert json.dumps(schema) == before                                                          # 元の schema は書き換えない
    loose = {"type": "json_schema", "json_schema": {"name": "x", "schema": schema, "strict": False}}
    assert normalize_response_format(loose) == loose                                             # strict でなければ、どのランタイムも断らない


def test_fixed_plan_is_shown_and_recorded_with_the_reason():
    out, events = research(fake_llm(plan_error=RuntimeError("unsupported output schema: uniqueItems")))
    shown = [(label, d) for phase, label, d in events if phase == "plan_fallback"]
    assert len(shown) == 1 and "固定の検索語" in shown[0][0] and "uniqueItems" in shown[0][0] and shown[0][1]["research_progress"]["stage"] == "strategy"
    assert "uniqueItems" in out["research"]["plan_fallback"] and any("固定の検索語" in x for x in out["research"]["coverage_limits"])
    good, events = research(fake_llm())
    assert good["research"]["plan_fallback"] == "" and not any(p == "plan_fallback" for p, _, _ in events)
    broken, _ = research(fake_llm(plan={"objective": "o"}))
    assert "search_queries" in broken["research"]["plan_fallback"]                                 # 形が合わないときは、欠けた項目が分かる


def test_fixed_plan_is_told_when_the_plan_is_confirmed():
    from app.workflows import research_plan_confirm as rpc

    out, _ = research(fake_llm(plan_error=RuntimeError("断られた")), plan_only=True)
    assert "断られた" in out["plan_fallback"] and "固定の検索語" in rpc.render("q", out["plan"], None, out["plan_fallback"])
    assert "固定の検索語" not in rpc.render("q", out["plan"], None)


# ---- 3. 照合 ----

def test_no_llm_call_for_facts_nobody_reads():
    names = []

    async def complete(messages, *, max_tokens, response_format=None):
        names.append((response_format or {}).get("name"))
        return "{}"

    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The film reached 44 dB shielding effectiveness in the test. " * 6}]
    out = run(rv.verify_report("この複合膜は 44 dB の遮蔽効果を示す。[1]", source, complete=complete))
    assert names and "fact_extract" not in names and "facts" not in out


def slow_recheck_case(slow: float, report: str = "この複合膜は柔軟で扱いやすいことが確かめられた。[1]", budget: float = 0.4):
    """元の出典では根拠が見つからず、追加検索で見つけた資料（found）への照合だけが遅い。"""
    phases, judged = [], {"new": 0}

    async def complete(messages, *, max_tokens, response_format=None):
        name, user = (response_format or {}).get("name"), messages[-1]["content"]
        if name == "claim_judge_batch":
            rows = [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
            fresh = "found page" in user
            if fresh:
                judged["new"] += 1
                await asyncio.sleep(slow)
            quote = "found page reports the flexible film"
            return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "supported" if fresh and not slow else "not_found", "quote": quote if fresh else "",
                                            "missing_conditions": [], "reason": "x"} for r in rows]})
        return ""

    async def search(q):
        return [{"title": f"found {i}", "url": f"https://found{i}.test", "snippet": "found page reports the flexible film in the process. " * 10} for i in range(3)]

    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The old page is about something else entirely. " * 10}]
    out = run(rv.verify_report(report, source, complete=complete, ledger=rv.BudgetLedger(24), search=search, time_budget_s=budget,
                               emit=lambda phase, label, **d: phases.append((phase, label))))
    return out, phases, judged["new"]


def test_recheck_after_followup_search_has_a_time_limit_and_says_unchecked():
    out, phases, calls = slow_recheck_case(slow=0.5)
    recheck = out["stats"]["recheck"]
    assert calls == 1 and recheck["claims"] == 1 and recheck["not_checked"] == 1 and recheck["limit_s"] <= 0.4   # 3 件の資料のうち 1 件で時間切れ
    assert "未照合" in out["report"] and any(w["kind"] == "recheck_not_checked" for w in out["gate"]["warnings"])
    assert any(p == "verify_rechecked" and "未照合 1 件" in label for p, label in phases)
    assert out["claims"][0]["verdict"] == "not_found" and any("未照合" in r for r in out["claims"][0]["reasons"])   # 元の出典で確かめた結果は消さない


def test_time_limited_recheck_finishes_claims_one_by_one():
    """各主張は自分のために探した資料とだけ照合し、時間切れでも先に進んだ主張には判定が付く（全資料を見終わるまで 1 件も決まらない形にしない。
    2026-12-23 の実測: 9 件 × 新しい資料 24 件を 45 秒で切ると 9 件すべてが未照合になった）。"""
    seen: list[int] = []

    async def complete(messages, *, max_tokens, response_format=None):
        if (response_format or {}).get("name") != "claim_judge_batch":
            return ""
        user = messages[-1]["content"]
        rows = [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
        if "found page" in user:
            seen.append(len(rows))
            await asyncio.sleep(0.1)
        return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "not_found", "quote": "", "missing_conditions": [], "reason": "x"} for r in rows]})

    async def search(q):
        key = len(q) * 1000 + sum(map(ord, q))
        return [{"title": f"found {key}-{i}", "url": f"https://found-{key}-{i}.test", "snippet": "found page reports something in the process. " * 10} for i in range(2)]

    source = [{"title": "film", "url": "https://doi.org/b", "snippet": "The old page is about something else entirely. " * 10}]
    report = "\n\n".join(f"この{name}は柔軟で扱いやすいことが確かめられた。[1]" for name in ("複合膜", "銅の配線", "高分子の基板", "炭素の繊維", "酸化物の粒子"))
    out = run(rv.verify_report(report, source, complete=complete, ledger=rv.BudgetLedger(48), search=search, time_budget_s=0.35))
    recheck = out["stats"]["recheck"]
    assert recheck["claims"] == 5 and 0 < recheck["not_checked"] < 5
    assert set(seen) == {1}      # ほかの主張のために探した資料へは送らない


def test_fast_recheck_still_rescues_the_claim():
    out, phases, calls = slow_recheck_case(slow=0)
    assert out["claims"][0]["verdict"] == "supported" and out["stats"]["recheck"]["not_checked"] == 0
    assert not any(w["kind"] == "recheck_not_checked" for w in out["gate"]["warnings"])


# ---- 4. 掘る段 ----

def dig(link: dict, facts=True):
    async def web(query, limit, categories="", engines=""):
        return [{"title": "とは 入門 解説", "url": "https://edu.test/a", "snippet": "x"}]

    async def fetch(url, limit):
        return "熱機関の効率やカルノーの原理など多くの重要な応用を持つ。温度差が大きいほど仕事が増える。" * 6

    async def complete(messages, *, max_tokens=0, response_format=None, temperature=None):
        if response_format["name"] == "research_concepts_pick":
            return json.dumps({"root": "給湯機の効率", "concepts": [{"name": "熱力学の限界", "en": "", "why": "x"}]})
        fact = {"kind": "mechanism", "text": "温度差で仕事が増える", "source": 1, "quote": "温度差が大きいほど仕事が増える"}
        return json.dumps({"facts": [fact] if facts else [], "children": [],
                           "link": {"related": True, "relation": "uses", "source": 1, "quote": "カルノーの原理など多くの重要な応用を持つ", **link}})

    return run(rcon.run_dig("給湯機の効率", complete=complete, web_search=web, academic_search=None, page_fetch=fetch, depth=1))


DENIED = "資料には具体的な記述がなく、上の層「給湯機の効率」との関係を本文から確認できない。"


@pytest.mark.parametrize("link,supported", [
    ({"stated": True, "explanation": "給湯機の効率は熱力学の限界で上限が決まる。"}, True),
    ({"explanation": "給湯機の効率は熱力学の限界で上限が決まる。"}, True),              # 印の無い古い形の返事は、今までどおり抜き書きで決める
    ({"stated": False, "explanation": "給湯機の効率は熱力学の限界で上限が決まる。"}, False),
    ({"stated": True, "explanation": DENIED}, False),                                      # 抜き書きが本文にあっても、説明が「確認できない」なら確認済みにしない
])
def test_a_link_is_confirmed_only_when_the_relation_is(link, supported):
    res = dig(link)
    edge = res["graph"]["edges"][0]
    assert edge["supported"] is supported and bool(edge["quote"]) is supported
    assert ("-->" in rcon.render_mermaid(res["graph"])) is supported and ("（出典未確認）" in rcon.render_markdown(res["graph"], {edge["key"]: 1}, 1)) is not supported


def test_concept_without_facts_or_confirmed_link_is_left_out_and_recorded():
    res = dig({"stated": True, "explanation": DENIED}, facts=False)
    assert res["graph"] is None and res["stats"]["unconfirmed"] == ["熱力学の限界"]
