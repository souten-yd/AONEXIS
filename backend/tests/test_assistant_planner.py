"""目的: アシスタントの依頼の振り分け（チャットか調べものか・深さ）が、ルールと LLM の計画で正しく決まり、画面とサーバーで一致すること。
評価: ルールで決まる依頼は LLM に回さず正しく決まり深さも付く。Web と論文は 1 つの計画に結合する。LLM の計画は構造化 JSON から検証され、不正ならチャットに戻る。調べものは重複 URL を 1 つにまとめる。画面とサーバーが同じ語の表を読む。
対象: feature:assistant, file:backend/app/workflows/assistant_planner.py
"""
import asyncio

from tests.conftest import CSRF_HEADERS


def test_rule_plan_combines_web_and_academic():
    from app.workflows.assistant_planner import rule_plan

    plan = rule_plan("最新のLLM論文とWebニュースを横断して比較して")
    assert plan is not None
    assert plan.mode == "research"
    # 発言の文をそのまま検索語にしない（検索語は依頼の理解の段が作る）
    assert plan.steps == []
    assert plan.decided_by == "rule"


def test_llm_plan_uses_structured_json(monkeypatch):
    import app.workflows.assistant_planner as planner

    async def fake_llm(*args, **kwargs):
        assert kwargs["disable_thinking"] is True
        assert kwargs["temperature"] == 0
        assert kwargs["response_format"]["type"] == "json_schema"
        return '```json\n{"mode":"research","reason":"比較調査", "steps":[' \
               '{"tool":"web","query":"製品の現状"},{"tool":"academic","query":"関連研究"}],"max_iterations":3}\n```'

    monkeypatch.setattr(planner, "_llm", fake_llm)
    plan = asyncio.run(planner.decide("製品の実績と研究上の評価をまとめて", "http://local/v1", "test"))
    assert plan.mode == "research"
    assert plan.decided_by == "llm"
    assert len(plan.steps) == 2


def test_invalid_llm_plan_falls_back_to_chat(monkeypatch):
    import app.workflows.assistant_planner as planner

    async def fake_llm(*args, **kwargs):
        return "JSONではありません"

    monkeypatch.setattr(planner, "_llm", fake_llm)
    plan = asyncio.run(planner.decide("どの方法が良さそうか考えて", "http://local/v1", "test"))
    assert plan.mode == "chat"
    assert plan.decided_by == "fallback"


def test_route_api_returns_validated_plan(admin_client, monkeypatch):
    import app.workflows.assistant_planner as planner

    async def fake_decide(content, base_url, model, api_key="", context=""):
        return planner.AssistantPlan(mode="web", reason="現在情報", decided_by="llm")

    monkeypatch.setattr(planner, "decide", fake_decide)
    response = admin_client.post(
        "/api/v1/chat/route", json={"content": "調べて", "model": "test"}, headers=CSRF_HEADERS,
    )
    assert response.status_code == 200
    assert response.json()["mode"] == "web"
    assert response.json()["decided_by"] == "llm"


def test_send_rejects_mismatched_plan(admin_client):
    conv_id = admin_client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    response = admin_client.post(
        f"/api/v1/chat/conversations/{conv_id}/send",
        json={
            "content": "調査", "mode": "web",
            "plan": {"mode": "academic", "reason": "論文", "steps": [], "max_iterations": 1},
        },
        headers=CSRF_HEADERS,
    )
    assert response.status_code == 422


def test_research_combines_sources_and_deduplicates(monkeypatch):
    """research は、依頼の理解 → 検索 → 本文 → 論文を 1 つの流れで集め、同じ URL を 1 つにまとめる。"""
    import app.workflows.chat_persist as chat
    from app.workflows import external_search, research_intent as ri, research_tools

    async def fake_understand(query, recent, base_url, model, **kwargs):
        return ri.Intent(goal="g", subjects=["x"], aspects=[ri.Aspect("観点1", ["x usage"])], simple=True)

    async def fake_searx(query, limit, time_range, pageno):
        return [{"title": "共通資料", "url": "https://example.test/shared", "snippet": "x の Web側"},
                {"title": "最新情報", "url": "https://example.test/web", "snippet": "x の新しい情報"}]

    async def fake_read(url, focus="", max_chars=3500, **kwargs):
        return {"ok": True, "url": url, "title": "t", "date": "", "text": "x の本文", "links": [], "total_chars": 5, "truncated": False}

    async def fake_academic(query, limit):
        return {"results": [
            {"title": "共通資料", "url": "https://example.test/shared", "snippet": "論文側", "source": "OpenAlex"},
            {"title": "研究結果", "url": "https://example.test/paper", "snippet": "x の検証結果", "source": "arXiv"}]}

    async def no_rank(*a, **k):
        return None

    monkeypatch.setattr(ri, "understand", fake_understand)
    monkeypatch.setattr(research_tools, "searx_for", lambda params, b, m: fake_searx)
    monkeypatch.setattr(research_tools, "read_page", fake_read)
    monkeypatch.setattr(research_tools, "rerank_scores", no_rank)
    monkeypatch.setattr(ri, "select_results", lambda aspect, subjects, results, keep, **k: _async(results[:keep]))
    monkeypatch.setattr(external_search, "federated", fake_academic)
    monkeypatch.setattr(chat, "_register_conversation_sources",
                        lambda _c, sources: [dict(source, reference_id=f"R{i:X}") for i, source in enumerate(sources, 1)])

    class FakeJob:
        def __init__(self):
            self.events = []

        def log(self, message, **data):
            self.events.append((message, data))

    job, buf = FakeJob(), {"meta": {"progress": []}}
    history = asyncio.run(chat._server_research(job, buf, "conversation", "x について調べて",
                                                {"base_url": "http://local/v1", "model": "m"}, None))
    urls = [s["url"] for s in buf["meta"]["sources"]]
    assert sorted(urls) == sorted(set(urls)) and len(urls) == 3
    assert "[R1]" in history[0]["content"] and "今日は" in history[0]["content"]
    assert any(m == "progress" and "調べること" in d["label"] for m, d in job.events)   # 調査の進みに「調べること」を出す


async def _async(value):
    return value


def _routing_cases():
    import json
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures" / "assistant_routing_cases.json").read_text(encoding="utf-8"))


def test_rule_plan_matches_routing_cases_and_sets_depth():
    """ルールで決まるべき依頼はルールで正しく決まる（LLM に回してチャットにしない）。"""
    from app.workflows.assistant_planner import rule_plan
    from app.workflows.research_levels import MODE_LEVEL

    wrong = []
    for case in _routing_cases():
        plan = rule_plan(case["q"])
        if not case["rule"]:
            continue
        if plan is None or plan.mode != case["mode"]:
            wrong.append((case["q"], plan.mode if plan else None, case["mode"]))
        elif plan.depth != MODE_LEVEL.get(case["mode"]):
            wrong.append((case["q"], f"depth={plan.depth}", case["mode"]))
    assert not wrong, wrong


def test_frontend_and_backend_share_the_routing_words():
    """画面とサーバーが同じ語の表を読む（ずれると判定が食い違う）。"""
    from pathlib import Path

    from app.workflows import assistant_planner as planner

    assert planner._WORDS_PATH.is_file()
    words = planner.routing_words()
    assert "調べて" in words["search"] and "論文" in words["academic"]
    ts = (Path(planner._WORDS_PATH).parent / "assistantMode.ts").read_text(encoding="utf-8")
    assert 'from "./routingWords.json"' in ts


def test_llm_plan_can_choose_deep(monkeypatch):
    import app.workflows.assistant_planner as planner

    async def fake_llm(*args, **kwargs):
        assert "deep" in kwargs["response_format"]["schema"]["properties"]["mode"]["enum"]
        return '{"mode":"deep","reason":"網羅的な比較","steps":[],"max_iterations":3}'

    monkeypatch.setattr(planner, "_llm", fake_llm)
    plan = asyncio.run(planner.decide("電気自動車の市場と研究の進展をまとめたい", "http://local/v1", "test"))
    assert plan.mode == "deep" and plan.depth == "standard" and plan.decided_by == "llm"


# 宛先を指定しない送信の既定の宛先（ゲートウェイ）が、登録モデルのある既定のランタイムへ解決される状態で試験する（conftest.py）
import pytest  # noqa: E402

pytestmark = pytest.mark.usefixtures("registered_default_model")
