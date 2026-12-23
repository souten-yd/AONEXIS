"""Deep Research の修正（書けなかった章・思考の切り方・再照合・固定の計画）への評価の指摘の試験。

目的: 直したことで新しく起きる失敗を防ぐ。(1) 知らない引数を断る相手で全章が失敗しない (2) 同じ文献を引く主張に検索の結果を分け合い、正しい数値を消さない
  (3) 思考や飾りだけの返事を「書けた章」にしない (4) 照合が時間切れの数値を消さない (5) 固定の計画の理由が最後まで残る
  (6) 欠けた章の知らせが、書き直しで消えも誤って残りもしない (7) つながりの「確かめられない」を読み違えない (8) 途中まで書けた章を捨てない。
評価: LLM・検索・送信は偽物。送る中身・報告・記録を見る。
根拠: 2026-12-23 別のチームによる評価（aa1c6e27 に対する 8 件）。
対象: file:backend/app/workflows/deep_research.py file:backend/app/workflows/research_verify.py file:backend/app/models_mgmt/runtime_provider.py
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
from app.workflows import research_verify as rv
from tests.test_research_lost_chapters import fake_llm, research, slow_recheck_case, title_of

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


# ---- 2. 検索の結果の分け合い ----

PAPER = "Measured results. The composite film reached 44 dB shielding effectiveness. The copper foil reached 61 dB shielding effectiveness. " * 5


@pytest.mark.parametrize("url,snippet", [("https://doi.org/10.1234/film", "Abstract only."), ("https://journal.test/a", "Abstract only. doi:10.1234/film")])
def test_claims_citing_the_same_paper_share_what_was_found(url, snippet):
    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if (response_format or {}).get("name") != "claim_judge_batch":
            return ""
        out = []
        for row in [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]:
            value = "44 dB" if "44" in row else "61 dB"
            quote = next((s for s in ("The composite film reached 44 dB shielding effectiveness", "The copper foil reached 61 dB shielding effectiveness") if value in s and s in user), "")
            out.append({"id": int(row.split(".")[0]), "verdict": "supported" if quote else "not_found", "quote": quote, "missing_conditions": [], "reason": "x"})
        return json.dumps({"results": out})

    fetched = []

    async def fetch(u):
        fetched.append(u)
        return PAPER if "doi.org" in u else ""

    async def search(q):
        return []

    report = "この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]\n\nこの銅箔は 61 dB の遮蔽を示すことが確かめられた。[1]"
    out = run(rv.verify_report(report, [{"title": "Shielding of films and foils", "url": url, "snippet": snippet}], complete=complete,
                               ledger=rv.BudgetLedger(48), search=search, fetch=fetch, time_budget_s=60))
    assert [c["verdict"] for c in out["claims"]] == ["supported", "supported"] and out["removed_numbers"] == []
    assert "44 dB" in out["report"] and "61 dB" in out["report"]
    assert len(fetched) == len(set(fetched))                                 # 同じ URL は 1 回だけ取る


def verify_two(report, sources, *, search, fetch=None, budget=60, ledger=None):
    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if (response_format or {}).get("name") != "claim_judge_batch":
            return ""
        rows = [ln for ln in user.split("主張（番号つき）:\n")[1].splitlines() if ln[:1].isdigit() and ". " in ln]
        hit = "The composite film reached 44 dB" in user
        return json.dumps({"results": [{"id": int(r.split(".")[0]), "verdict": "supported" if hit else "not_found", "quote": "The composite film reached 44 dB shielding effectiveness" if hit else "",
                                        "missing_conditions": [], "reason": "x"} for r in rows]})

    return run(rv.verify_report(report, sources, complete=complete, ledger=ledger or rv.BudgetLedger(48), search=search, fetch=fetch, time_budget_s=budget))


def test_the_same_query_is_searched_once_and_shared(monkeypatch):
    asked = []

    async def search(q):
        asked.append(q)
        return [{"title": "paper", "url": "https://paper.test/1", "snippet": PAPER}]

    monkeypatch.setattr(rv, "numeric_queries", lambda claim, sources: ["film shielding 44 dB"])
    out = verify_two("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]\n\n薄い膜でも 44 dB の遮蔽が得られることが確かめられた。[2]",
                     [{"title": "a", "url": "https://a.test", "snippet": "Unrelated text. " * 40}, {"title": "b", "url": "https://b.test", "snippet": "Unrelated text. " * 40}], search=search)
    assert asked == ["film shielding 44 dB"] and [c["verdict"] for c in out["claims"]] == ["supported", "supported"] and out["removed_numbers"] == []


def test_a_claim_without_search_budget_uses_what_its_paper_mate_found(monkeypatch):
    """回数の予算が 1 回だけでも、同じ出典を引く主張には、見つけた資料を渡す。"""
    asked = []

    async def search(q):
        asked.append(q)
        return [{"title": "paper", "url": "https://paper.test/1", "snippet": PAPER}]

    ledger = rv.BudgetLedger(48)
    ledger.alloc = {**dict.fromkeys(ledger.alloc, 0), "gap_fill": 1}
    out = verify_two("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]\n\n薄い膜でも 44 dB の遮蔽が得られることが確かめられた。[1]",
                     [{"title": "a", "url": "https://a.test", "snippet": "Unrelated text. " * 40}], search=search, ledger=ledger)
    assert len(asked) == 1 and [c["verdict"] for c in out["claims"]] == ["supported", "supported"]


def test_numbers_are_kept_when_the_followup_search_was_cut_by_time():
    async def stuck(q):
        await asyncio.sleep(30)

    source = [{"title": "a", "url": "https://a.test", "snippet": "Unrelated text. " * 40}]
    out = verify_two("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]", source, search=stuck, budget=0.4)
    assert "44 dB" in out["report"].split("## 検証の結果")[0] and out["removed_numbers"] == [] and out["stats"]["followup"]["not_searched"] == 1

    async def nothing(q):
        return []

    out = verify_two("この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]", source, search=nothing)          # 最後まで探して無ければ、これまでどおり外す
    assert "44 dB" not in out["report"].split("## 検証の結果")[0] and len(out["removed_numbers"]) == 1


# ---- 3. 本文の無い返事 ----

@pytest.mark.parametrize("text", [
    "<think>まず要点を考える。長い思考。</think>", "<think>閉じない思考がここに続く", "---", "```\n```", "```mermaid\n```", "**主要な結論**", "\u200b\u200b \ufeff",
    "## 章\n\n---\n\n**見出し**\n", "<!-- x -->", "___"])
def test_replies_without_prose_are_missing_chapters(text):
    def reply(messages):
        return text

    out, _ = research(fake_llm_with({"主要分析": reply}))
    assert [m["title"] for m in out["research"]["citation_metrics"]["missing_sections"]] == ["主要分析"]
    assert out["research"]["verification"]["status"] != "passed"


def fake_llm_with(replies: dict):
    """指定した章だけ、返事を差し替える。"""
    base = fake_llm()

    async def complete(messages, *, max_tokens, response_format=None):
        title = title_of(messages) if response_format is None else ""
        if title in replies:
            return replies[title](messages)
        return await base(messages, max_tokens=max_tokens, response_format=response_format)
    return complete


def test_thinking_is_removed_from_a_written_chapter():
    out, _ = research(fake_llm_with({"主要分析": lambda _m: f"<think>秘密の下書き</think>\n## 主要分析\n\n本文を書いた。[1]\n{dr.SECTION_COMPLETE}"}))
    assert "秘密の下書き" not in out["report"] and "本文を書いた。" in out["report"] and out["research"]["citation_metrics"]["missing_sections"] == []


# ---- 4. 時間切れの数値 ----

def test_numbers_whose_recheck_timed_out_stay_in_the_report():
    out, _, _ = slow_recheck_case(slow=0.5, report="この複合膜は 44 dB の遮蔽を示すことが確かめられた。[1]")
    assert out["stats"]["recheck"]["not_checked"] == 1
    assert "44 dB" in out["report"].split("## 検証の結果")[0] and out["removed_numbers"] == [] and out["unchecked_numbers"] == 1
    assert "未照合の数値" in out["report"]


def test_recheck_gets_a_share_even_when_the_first_pass_used_the_budget(monkeypatch):
    """最初の照合が予算を使い切っても、再照合は予算の 1/4 を使える。"""
    limits = []
    real = rv.judge_all

    async def judge(*args, **kwargs):
        limits.append(kwargs.get("time_budget_s"))
        out = await real(*args, **kwargs)
        if len(limits) == 1:
            kwargs["stats"]["seconds"] = 999.0
        return out

    monkeypatch.setattr(rv, "judge_all", judge)
    slow_recheck_case(slow=0, budget=40)
    assert limits == [40, 10.0]


# ---- 5. 固定の計画の理由 ----

def test_fixed_plan_reason_is_in_the_finished_report():
    out, _ = research(fake_llm(plan_error=RuntimeError("断られた")))
    assert "固定の検索語で調べました" in out["report"][:300] and "断られた" in out["report"][:300]
    assert "固定の検索語で調べました" not in research(fake_llm())[0]["report"]


def test_reason_survives_the_plan_confirmation():
    from app.workflows import research_plan_confirm as rpc

    out, _ = research(fake_llm(), plan_override={"objective": "o", "sub_questions": ["a", "b"], "search_queries": ["q", "q2"]}, plan_fallback="断られた")
    assert out["research"]["plan_fallback"] == "断られた" and "断られた" in out["report"][:300]
    record = {"deep_plan": {"status": "awaiting", "query": "q", "plan": {"objective": "o"}, "plan_fallback": "断られた"}}
    assert rpc.pending_from_meta(json.dumps(record))["plan_fallback"] == "断られた"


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


# ---- 6. 欠けた章の知らせ ----

MISSING = [{"title": "主要分析", "reason": "空"}]
BODY = "給湯機は大気の熱を冷媒でくみ上げ、圧縮して高温にし、その熱で水を温める。外気が下がるほど汲み上げられる熱は減り、霜取りの運転も増える。" * 3


@pytest.mark.parametrize("section,still", [
    (f"## 主要分析\n\n{BODY}", False), (f"## 3. 主要分析\n\n{BODY}", False), (f"## 第3章 主要分析\n\n{BODY}", False), (f"### **主要分析**\n\n{BODY}", False),
    ("## 主要分析\n\n冷媒が熱を運ぶ。[2]", False), ("## 主要分析\n\n本文なし。", True), ("## 3. 主要分析\n\n（省略）", True), ("", True)])
def test_missing_notice_follows_what_the_rewrite_did(section, still):
    report, left = dr._keep_missing_notices(f"## 要約\n\n要約です。[1]\n\n{section}\n\n## 結論\n\n結論です。[1]", MISSING)
    assert bool(left) is still and (dr.MISSING_MARK in report) is still
    assert report.count("主要分析") == 1 and "結論です。" in report


def test_rewrite_that_drops_the_notice_gets_it_back():
    """全体の書き直し（引用の足りない報告を直す段）が知らせを消しても、報告に戻る。"""
    base = fake_llm(empty=("主要分析",))
    plan = dr.DeepPlan(objective="o", sub_questions=["a", "b"], search_queries=["q", "q2"])
    sources = [{"title": f"s{i}", "url": f"https://x{i}.test", "source": "web", "snippet": "本文"} for i in range(12)]
    rewrites = []

    async def complete(messages, *, max_tokens, response_format=None):
        user = messages[-1]["content"]
        if response_format is None and title_of(messages) == "" and dr.MISSING_MARK in user:
            rewrites.append(1)
            return "\n\n".join(f"## {t}\n\n{BODY}[{i + 1}]" for i, t in enumerate(("エグゼクティブサマリー", "調査範囲と方法", "構造・機能・統合評価", "矛盾と不確実性", "結論と次の行動"))) * 3
        if response_format is None and title_of(messages) not in ("", "主要分析"):
            return f"## {title_of(messages)}\n\n{BODY}\n{dr.SECTION_COMPLETE}"
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    report, metrics = run(dr._synthesize("q", plan, sources, dr.DeepAssessment(), [], complete, edit_pass=False))
    assert rewrites and metrics["revised"] and dr.MISSING_MARK in report and [m["title"] for m in metrics["missing_sections"]] == ["主要分析"]


# ---- 7. つながりの説明 ----

@pytest.mark.parametrize("text,denied", [
    ("上の層との関係は書かれていない。", True), ("この資料では、両者のつながりは述べられていない。", True), ("効率との関係は本文に示されていない。", True),
    ("効率については触れられていない。", True), ("両者の関係は不明である。", True), ("資料には具体的な記述がなく、関係を本文から確認できない。", True),
    ("本文からは確かめられないが、一般には効率を決める。", True), ("The relation is not stated in the source.", True), ("The text does not mention the link to efficiency.", True),
    ("The passage cannot confirm this connection.", True), ("Not described in the document.", True),
    ("肉眼で確認できない欠陥を検出できる。", False), ("鍵がなければ読み取れない性質を使う。", False), ("外気温が低いほど効率が下がる。", False),
    ("熱が逃げないため効率が上がる。", False), ("The compressor does not stop, so the efficiency rises.", False), ("Defects that cannot be seen by eye are found.", False)])
def test_denied_relations_are_recognised(text, denied):
    assert rcon._denies_confirmation(text) is denied


# ---- 8. 途中までの章・理由・書き出し ----

def test_failed_continuation_keeps_what_was_written():
    base = fake_llm_with({"主要分析": lambda _m: "## 主要分析\n\n途中まで書いた大事な本文です。[1]"})

    async def cut(messages, *, max_tokens, response_format=None):
        if messages[-1]["content"].startswith("直前の章が"):
            raise RuntimeError("接続が切れた")
        return await base(messages, max_tokens=max_tokens, response_format=response_format)

    out, _ = research(cut)
    metrics = out["research"]["citation_metrics"]
    assert "途中まで書いた大事な本文です。" in out["report"] and metrics["missing_sections"] == [] and metrics["possibly_truncated_sections"] == ["主要分析"]


def test_failed_chapter_says_why():
    def down(_messages):
        raise RuntimeError("HTTP 503 混雑しています")

    out, _ = research(fake_llm_with({"主要分析": down}))
    assert "混雑しています" in out["research"]["citation_metrics"]["missing_sections"][0]["reason"]


def test_opencode_report_with_a_missing_chapter_does_not_pass():
    from app.integrations.opencode.research import to_report

    result = {"report": "本文", "sources": [], "research": {"citation_metrics": {"citation_coverage": 0.9, "missing_sections": MISSING}}}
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
