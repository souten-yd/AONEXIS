"""Deep Research の修正（書けなかった章・思考の切り方・固定の計画）への評価の指摘の試験。

目的: 直したことで新しく起きる失敗を防ぐ。(1) 知らない引数を断る相手で全章が失敗しない (2) 思考や飾りだけの返事を「書けた観点」にしない
  (3) 固定の計画の理由が、計画の確認の往復でも残る (4) つながりの「確かめられない」を読み違えない (5) 書けなかった観点のある報告を、外の道具に合格と渡さない。
評価: LLM・検索・送信は偽物。送る中身・報告・記録を見る。
根拠: 2026-12-23 別のチームによる評価（aa1c6e27 に対する 8 件）。
2026-12-25: 追加検索の結果の分け合い・再照合の時間・全体の書き直し・章の続きの試験は、その段をやめたので消した
  （時間切れの数値を消さないことは test_research_quality で確かめる）。
対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_broad.py file:backend/app/models_mgmt/runtime_provider.py
  file:backend/app/models_mgmt/thinking.py file:backend/app/workflows/research_concepts.py file:backend/app/integrations/opencode/research.py
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from app.models_mgmt import runtime_provider as rp
from app.models_mgmt import thinking
from app.workflows import chat_router as cr
from app.workflows import deep_research as dr
from app.workflows import research_concepts as rcon
from tests.research_fakes import ASPECTS, FakeLlm, research

GATEWAY = "http://127.0.0.1:8765/api/v1/llm/v1"
LOCAL = "http://127.0.0.1:9/v1"
OUTSIDE = "https://api.example.test/v1"


def run(coro):
    return asyncio.run(coro)


# ---- 1. 思考を切る引数の送り先 ----

def send(monkeypatch, base, model, *, refuse=False, max_tokens=3641, allowance=8000, response_format=None):
    posts = []

    class Provider(rp.OpenAICompatibleRuntimeProvider):
        async def _post(self, request, payload):
            posts.append(payload)
            if refuse and ("chat_template_kwargs" in payload or payload["max_tokens"] > max_tokens):
                return httpx.Response(400, json={"error": {"message": "Unrecognized request argument supplied: chat_template_kwargs"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "本文"}}]})

        async def complete(self, request):
            return (await self._complete_body(request))[0]

    monkeypatch.setattr(rp, "provider_for_base_url", lambda _url: Provider())
    monkeypatch.setattr(rp, "resolve_target", lambda b, m: (b, m))
    text = run(cr._llm([{"role": "user", "content": "x"}], base, model, "", max_tokens=max_tokens, disable_thinking=True, think_allowance=allowance, response_format=response_format))
    return text, posts


@pytest.mark.parametrize("fmt", [None, {"type": "json_object"}])
@pytest.mark.parametrize("base,model,sent", [
    (LOCAL, "qwen", True), (GATEWAY, "node-model", True), (GATEWAY, "cloud:openai/gpt", False), (GATEWAY, "cloud:gemini/pro", False),
    (GATEWAY, "cloud:custom/x", False), (OUTSIDE, "gpt", False)])
def test_template_arguments_go_only_to_our_own_runtimes(monkeypatch, base, model, sent, fmt):
    _, posts = send(monkeypatch, base, model, response_format=fmt)
    assert len(posts) == 1 and ("chat_template_kwargs" in posts[0]) is sent
    assert (posts[0]["max_tokens"] == 3641) is sent                          # 思考を切れない・切れたか分からない相手には、思考の分の枠を足す


def test_registered_node_url_gets_the_arguments(monkeypatch):
    from app.models_mgmt import nodes

    monkeypatch.setattr(nodes, "validate_base_url", lambda value: value)
    monkeypatch.setattr(nodes, "list_nodes", lambda: [{"id": "n", "base_url": nodes.normalize_url("http://192.168.50.2:18080/v1"), "models": ["m"]}])
    assert thinking.template_arguments_ok("http://192.168.50.2:18080/v1", "m") and not thinking.template_arguments_ok(OUTSIDE, "m")


def test_extra_room_stays_inside_the_models_output_limit(monkeypatch):
    from app.models_mgmt import cloud

    monkeypatch.setattr(cloud, "limits_for", lambda pid, model, entry=None: {"known": (128_000, 5000)}.get(model, (None, None)))
    assert send(monkeypatch, GATEWAY, "cloud:openai/known")[1][0]["max_tokens"] == 5000
    assert send(monkeypatch, GATEWAY, "cloud:openai/known", max_tokens=9000)[1][0]["max_tokens"] == 5000
    assert send(monkeypatch, GATEWAY, "cloud:openai/unknown")[1][0]["max_tokens"] == thinking.UNKNOWN_OUTPUT_TOKENS
    assert send(monkeypatch, GATEWAY, "cloud:openai/unknown", max_tokens=12_000)[1][0]["max_tokens"] == 12_000     # 元の枠は減らさない


@pytest.mark.parametrize("base,model", [(LOCAL, "strict-server"), (OUTSIDE, "gpt")])
def test_refused_arguments_are_dropped_and_retried_once(monkeypatch, base, model):
    text, posts = send(monkeypatch, base, model, refuse=True)
    assert text == "本文" and len(posts) == 2
    assert "chat_template_kwargs" not in posts[1] and posts[1]["max_tokens"] == 3641


# ---- 2. 本文の無い返事 ----

@pytest.mark.parametrize("text", [
    "<think>まず要点を考える。長い思考。</think>", "<think>閉じない思考がここに続く", "---", "```\n```", "```mermaid\n```", "**主要な結論**", "\u200b\u200b \ufeff",
    "## 章\n\n---\n\n**見出し**\n", "<!-- x -->", "___", "思考の続きがここにある。\n</think>"])
def test_replies_without_prose_are_missing_chapters(text):
    out = research(llm=FakeLlm(chapter={ASPECTS[1]: text}))
    assert [m["title"] for m in out.research["citation_metrics"]["missing_sections"]] == [ASPECTS[1]]
    assert out.research["verification"]["status"] != "passed" and "思考" not in out.report


def test_thinking_is_removed_from_a_written_chapter():
    out = research(llm=FakeLlm(chapter={ASPECTS[1]: lambda user: f"<think>秘密の下書き</think>\n{FakeLlm()._list(user)}"}))
    assert "秘密の下書き" not in out.report and out.report.split(f"### {ASPECTS[1]}\n", 1)[1].startswith("\n- ") and out.research["citation_metrics"]["missing_sections"] == []


# ---- 3. 固定の計画の理由 ----

def deep_plan_step(monkeypatch, params, result=None, revised=None):
    from types import SimpleNamespace

    from app.workflows import chat_persist as cp

    async def deep_search(sb, progress=None, **_):
        return result

    async def revise(plan, reply, complete):
        return revised

    monkeypatch.setattr(cr, "_deep_search", deep_search)
    monkeypatch.setattr(dr, "revise_plan", revise)
    monkeypatch.setattr("app.workflows.research_keys.flag", lambda name: True)
    buf, sb = {}, cr.SearchBody(query="q", mode="deep", base_url=LOCAL, model="m")
    stopped = run(cp._deep_plan_step(SimpleNamespace(log=lambda *a, **k: None), buf, "q", params, sb, None))
    return stopped, buf, sb


PLAN = {"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["q", "q2"], "source_types": ["web"]}


def test_plan_confirmation_carries_the_reason_from_show_to_resume(monkeypatch):
    stopped, buf, _ = deep_plan_step(monkeypatch, {}, result={"plan": PLAN, "plan_fallback": "断られた"})
    assert stopped and "断られた" in buf["content"] and buf["meta"]["deep_plan"]["plan_fallback"] == "断られた"
    pending = buf["meta"]["deep_plan"]
    stopped, _, sb = deep_plan_step(monkeypatch, {"deep_pending": pending, "deep_reply": "続けて"})
    assert not stopped and sb.plan_fallback == "断られた" and sb.plan_override == PLAN
    _, buf, _ = deep_plan_step(monkeypatch, {"deep_pending": pending, "deep_reply": "検索語を直して"}, revised=None)
    assert "断られた" in buf["content"] and buf["meta"]["deep_plan"]["plan_fallback"] == "断られた"       # 直せなかったら固定のまま
    _, buf, _ = deep_plan_step(monkeypatch, {"deep_pending": pending, "deep_reply": "検索語を直して"}, revised=PLAN)
    assert "断られた" not in buf["content"] and buf["meta"]["deep_plan"]["plan_fallback"] == ""            # 利用者の指示で直した計画は固定ではない


# ---- 4. つながりの説明 ----

@pytest.mark.parametrize("text,denied", [
    ("上の層との関係は書かれていない。", True), ("この資料では、両者のつながりは述べられていない。", True), ("効率との関係は本文に示されていない。", True),
    ("効率については触れられていない。", True), ("両者の関係は不明である。", True), ("資料には具体的な記述がなく、関係を本文から確認できない。", True),
    ("本文からは確かめられないが、一般には効率を決める。", True), ("The relation is not stated in the source.", True), ("The text does not mention the link to efficiency.", True),
    ("The passage cannot confirm this connection.", True), ("Not described in the document.", True),
    ("肉眼で確認できない欠陥を検出できる。", False), ("鍵がなければ読み取れない性質を使う。", False), ("外気温が低いほど効率が下がる。", False),
    ("熱が逃げないため効率が上がる。", False), ("The compressor does not stop, so the efficiency rises.", False), ("Defects that cannot be seen by eye are found.", False)])
def test_denied_relations_are_recognised(text, denied):
    assert rcon._denies_confirmation(text) is denied


# ---- 5. 外の道具へ渡す報告・送る形 ----


def test_opencode_report_with_a_missing_chapter_does_not_pass():
    from app.integrations.opencode.research import to_report

    result = {"report": "本文", "sources": [], "research": {"citation_metrics": {"citation_coverage": 0.9, "missing_sections": [{"title": "主要分析", "reason": "空"}]}}}
    out = to_report("q", result, refused=[])
    assert out["verdict"] == "partial" and "主要分析" in json.dumps(out, ensure_ascii=False)
    result["research"]["citation_metrics"]["missing_sections"] = []
    assert to_report("q", result, refused=[])["verdict"] == "pass"


def test_response_format_keeps_only_the_known_fields_and_cleans_nested_schemas():
    dirty = {"type": "array", "uniqueItems": True, "items": {"type": "string"}}
    clean = {"type": "array", "items": {"type": "string"}}
    schema = {"$defs": {"uniqueItems": dirty}, "definitions": {"a": dirty}, "anyOf": [dirty], "allOf": [dirty], "oneOf": [dirty], "additionalProperties": dirty,
              "prefixItems": [dirty], "patternProperties": {"^x": dirty}, "properties": {"p": {"items": dirty}}}
    out = rp.normalize_response_format({"type": "json_schema", "name": "x", "schema": schema, "description": "余分"})
    assert set(out) == {"type", "json_schema"} and "uniqueItems" in out["json_schema"]["schema"]["$defs"]
    assert out["json_schema"]["schema"] == {"$defs": {"uniqueItems": clean}, "definitions": {"a": clean}, "anyOf": [clean], "allOf": [clean], "oneOf": [clean],
                                            "additionalProperties": clean, "prefixItems": [clean], "patternProperties": {"^x": clean}, "properties": {"p": {"items": clean}}}


def test_refused_schema_is_logged_once(monkeypatch, caplog):
    """出力の形を断られて緩い形で受けたことを、組ごとに 1 回だけ警告に残す（断られた理由つき）。思考の引数のせいで断られたときは、形の警告にしない。"""
    monkeypatch.setattr(rp, "_refused_formats", set())

    class Provider(rp.OpenAICompatibleRuntimeProvider):
        async def _post(self, request, payload):
            if (payload.get("response_format") or {}).get("type") == "json_schema":
                return httpx.Response(400, json={"error": {"message": "unsupported output schema"}})
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    request = rp.RuntimeChatRequest(base_url=LOCAL, model="m", messages=[], response_format={"type": "json_schema", "name": "plan", "schema": {}})
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert run(Provider()._complete_body(request))[0] == "{}"
        shown = [r.getMessage() for r in caplog.records if "出力の形" in r.getMessage()]
        assert len(shown) == 1 and "plan" in shown[0] and "unsupported output schema" in shown[0]
        send(monkeypatch, LOCAL, "strict-server", refuse=True, response_format={"type": "json_schema", "name": "other", "schema": {}})
    assert not any("other" in r.getMessage() for r in caplog.records)
