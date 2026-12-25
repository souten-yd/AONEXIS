"""Deep Research の「黙って欠ける」不具合の再発防止の試験。検索・LLM・HTTP は偽物（外へ出ない）。

目的:
1. 本文: 本文を書かせる呼び出しは思考を切る（切れない相手は最短の思考にし、思考の分の枠を別に足す）。
2. 計画: 手元のランタイムが断る語（uniqueItems など）を送らない。
3. 掘る段: 関係を本文で確かめられないつながりを「確認済み」（実線）にしない。
評価: 偽の LLM（400 を返す・つながりを確かめられない）で、上の 3 つがそれぞれ破れると落ちる。
根拠: 2026-12-23 Mac（Splash）の実測。3 本とも 6 章中の同じ 3 章が消えたのに検証は passed、計画は 3/3 で固定の検索語、
  「関係を本文から確認できない」と書いたつながりが実線になった。
書けなかった章と固定の計画の知らせは、流れを最後まで通して test_research_flow で確かめる。
2026-12-25: 事実の構造化と、追加検索の後の再照合の試験は、その段をやめたので消した。
対象: file:backend/app/workflows/deep_research.py, file:backend/app/workflows/research_outline.py, file:backend/app/workflows/research_concepts.py, file:backend/app/workflows/chat_router.py, file:backend/app/models_mgmt/runtime_provider.py, file:backend/app/models_mgmt/thinking.py
"""
import asyncio
import json

import httpx
import pytest

from app.workflows import deep_research as dr
from app.workflows import research_concepts as rcon
from app.workflows import research_outline as ro
from tests.research_fakes import ASPECTS, OUTLINE


def run(coro):
    return asyncio.run(coro)


# ---- 1. 思考を切る ----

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
    posts = []
    outline = run(ro.make_outline("問い", splash_like(OUTLINE, posts)))
    assert [a.name for a in outline.aspects] == ASPECTS and outline.fallback == "" and len(posts) == 1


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


# ---- 3. 掘る段 ----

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
