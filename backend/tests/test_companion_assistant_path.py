"""コンパニオン機器の会話が、AI アシスタントの会話の本体（chat_persist._start_send → _run_chat_job）を通ること。

目的:
- 機器で天気を聞くと、アシスタントと同じ Web 検索の道具（web_search）が配られ、呼ばれて使われる（「調べられない」と返らない）。
- 道具の表で狭めない・機器だけ緩めない: 渡る道具はアシスタントの自動の会話と同じ。ファイル・端末などはアシスタントの会話にも無い。
- 秘密の印の会話は、アシスタントと同じく Web の道具を渡さない（検索語に秘密の文が混ざる道そのものが無い）。
- 行き先は手元の LLM（offline.local_target）で、機器の発言もアシスタントの会話に保存される（画面で同じ会話が読める）。
評価: 模擬の LLM（道具を呼ぶ）・模擬の検索。実モデル・実検索は呼ばない。
対象: route:companion-device-api, route:companion-device-web, file:backend/app/companion/talk.py
根拠: 2026-12-05 利用者「時計で天気を聞くと『調べられない』と返る」「AIアシスタントと同等のきのうをもたせたい」。
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from app.companion import talk
from app.database import SessionLocal
from app.models import ChatMessage, CompanionDevice, Conversation, utcnow
from tests.test_companion import _auth, _pair, _reset  # noqa: F401


@pytest.fixture()
def assistant_body(monkeypatch):
    """模擬の LLM（天気を聞かれたら web_search を呼び、結果を読んで答える）と模擬の検索。呼び出しを記録する。"""
    import app.workflows.chat_persist as cp
    from app.models_mgmt.runtime_provider import RuntimeChunk
    from app.security import chat_local, offline
    from app.workflows import research_tools

    seen = {"tools": [], "targets": [], "searches": []}

    class FakeProvider:
        tools_verified = True

        async def stream_chat(self, request, request_id=None):
            seen["tools"].append([t["function"]["name"] for t in (request.tools or [])])
            seen["confidential"] = getattr(request, "confidential", False)
            if request.tools and not any(m.get("role") == "tool" for m in request.messages) \
                    and any(t["function"]["name"] == "web_search" for t in request.tools):
                yield RuntimeChunk("tool_call", tool_calls=[{"id": "c1", "name": "web_search",
                                                             "arguments": json.dumps({"query": "東京 天気 今日"})}])
                return
            tool = next((m for m in request.messages if m.get("role") == "tool"), None)
            yield RuntimeChunk("content", content="東京は晴れです。" if tool else "調べられません。")

        async def cancel(self, request_id):
            return False

    async def fake_search(call, *, searx, register, max_chars, **kw):
        seen["searches"].append(json.loads(call["arguments"])["query"])
        return "[R1] 東京の天気: 晴れ（模擬）", {"name": "web_search", "query": "x"}, []

    async def fake_ctx(base_url, model):
        return 8192

    def local_target(base_url, model):
        seen["targets"].append((base_url, model))
        return "http://127.0.0.1:9/v1", "local-m"

    monkeypatch.setattr("app.models_mgmt.runtime_provider.provider_for_base_url", lambda base: FakeProvider())
    monkeypatch.setattr(cp, "_context_max", fake_ctx)
    monkeypatch.setattr(research_tools, "run_search_tool", fake_search)
    monkeypatch.setattr(offline, "local_target", local_target)
    monkeypatch.setattr(chat_local, "target", local_target)
    monkeypatch.setattr(chat_local, "registered", lambda base, model: (base, model) == ("http://127.0.0.1:9/v1", "local-m"))
    monkeypatch.setattr(chat_local, "serving", lambda base, model: (base, model) == ("http://127.0.0.1:9/v1", "local-m"))
    monkeypatch.setattr(talk, "tts_ready", lambda: False)
    return seen


def test_weather_question_uses_the_assistant_web_search_and_is_saved_in_the_conversation(admin_client, assistant_body):
    paired = _pair(admin_client)
    r = admin_client.post("/api/v1/companion/device/ask", json={"text": "今日の東京の天気は"}, headers=_auth(paired["key"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "done" and "晴れ" in body["reply"] and "調べられません" not in body["reply"]
    assert assistant_body["searches"] == ["東京 天気 今日"]                       # Web 検索が使われた
    assert "web_search" in assistant_body["tools"][0] and "read_page" in assistant_body["tools"][0]
    assert assistant_body["targets"] and assistant_body["targets"][0][0]         # 行き先は local_target を通る
    with SessionLocal() as db:
        conv = db.get(Conversation, db.get(CompanionDevice, paired["device_id"]).conversation_id)
        rows = db.execute(select(ChatMessage).where(ChatMessage.conversation_id == conv.id).order_by(ChatMessage.created_at)).scalars().all()
        assert conv.title.startswith("機器") or conv.title
        assert [m.role for m in rows] == ["user", "assistant"] and "晴れ" in rows[1].content   # アシスタントの画面で読める


def test_secret_conversation_gets_no_web_tools_like_the_assistant(admin_client, assistant_body):
    """秘密の会話はアシスタントと同じく Web の道具を渡さない（機器だけ緩めない）。検索は 1 回も走らない。"""
    paired = _pair(admin_client)
    key = paired["key"]
    admin_client.post("/api/v1/companion/device/ask", json={"text": "こんにちは"}, headers=_auth(key))
    with SessionLocal() as db:
        db.get(Conversation, db.get(CompanionDevice, paired["device_id"]).conversation_id).confidential_at = utcnow()
        db.commit()
    assistant_body["tools"].clear()
    assistant_body["searches"].clear()
    r = admin_client.post("/api/v1/companion/device/ask", json={"text": "今日の東京の天気は"}, headers=_auth(key))
    assert r.status_code == 200, r.text
    offered = {name for names in assistant_body["tools"] for name in names}
    assert not offered & {"web_search", "read_page", "huggingface_models", "hand_off_to_opencode"}
    assert assistant_body["searches"] == [] and assistant_body["confidential"] is True


def test_secret_conversation_without_verified_model_is_not_sent(admin_client, assistant_body, monkeypatch):
    from app.security import chat_local, offline

    paired = _pair(admin_client)
    key = paired["key"]
    admin_client.post("/api/v1/companion/device/ask", json={"text": "こんにちは"}, headers=_auth(key))
    with SessionLocal() as db:
        db.get(Conversation, db.get(CompanionDevice, paired["device_id"]).conversation_id).confidential_at = utcnow()
        db.commit()
    assistant_body["tools"].clear()
    assistant_body["searches"].clear()

    def unavailable(*_):
        raise offline.LocalModelUnavailable(offline.NO_LOCAL_MODEL)

    monkeypatch.setattr(chat_local, "target", unavailable)
    result = admin_client.post("/api/v1/companion/device/ask", json={"text": "秘密の資料"}, headers=_auth(key))
    assert result.status_code == 409 and not assistant_body["tools"] and not assistant_body["searches"]


def test_watch_reply_drops_citation_marks_and_reference_list():
    """時計では出典の印（[R1]・[K2] など）と末尾の参考文献・URL を表示も読み上げもしない（利用者 2026-12-05）。"""
    from app.companion import talk

    text = ("東京は晴れです[R1]。最高気温は 14 度【R2】、夜は冷えます [R1, R3]。詳しくは https://example.com/a を。\n\n"
            "参考文献:\n[R1] 気象庁 — https://www.jma.go.jp\n[R2] tenki.jp")
    out = talk.clean_reply(text)
    assert "R1" not in out and "R2" not in out and "R3" not in out
    assert "http" not in out and "参考文献" not in out
    assert out.startswith("東京は晴れです。最高気温は 14 度、夜は冷えます。")
    assert talk.clean_reply("K2 という名前の山があります。") == "K2 という名前の山があります。"
