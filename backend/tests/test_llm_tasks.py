"""「AI を使う作業」の入切の表（models_mgmt/llm_tasks.py）。

目的: (1) 用途を切ると、ゲートウェイの入口・内部の生成の入口・Add-on 用 AI のどれも、理由つきの 403 で断る。ほかの用途は止めない
(2) まとめて止めると、自動の作業（まとめ・下ごしらえ・一言要約・仕事・翻訳）と Noesis だけが止まり、会話は止まらず、個別の入切は変わらない
(3) ニュースの作業の入切・モデルは news/settings.json の値そのもの（二重に持たない）。知らない id が混じれば何も変えない
(4) 埋め込みは用途の切では止まらない
根拠: 2026-12-23 利用者「LLM を使う作業については入り切りをまとめて設定できるようにして」。
対象: feature:ai-gateway, api:PUT /api/v1/models/ai-tasks, file:backend/app/models_mgmt/llm_tasks.py, file:backend/app/models_mgmt/gateway.py, file:backend/app/models_mgmt/runtime_provider.py
評価: 値は手で決めた少数の組。生成そのものは呼ばない（入口で断られることを見る）。
"""
from __future__ import annotations

import asyncio
from datetime import datetime

import pytest

from app.models_mgmt import llm_tasks, usage_placement
from app.models_mgmt.runtime_provider import OpenAICompatibleRuntimeProvider, RuntimeChatRequest, RuntimeProviderError
from app.news import digest, gist, llm, prep, settings

CSRF = {"X-Requested-With": "ControlDeck"}


@pytest.fixture(autouse=True)
def _clean():
    """data_dir は試験の間で共通なので、触る設定を前後で消す（ほかの試験に切を残さない）。"""
    paths = [llm_tasks._path(), settings._path()]      # noqa: SLF001
    for path in paths:
        path.unlink(missing_ok=True)
    yield
    for path in paths:
        path.unlink(missing_ok=True)


def test_defaults_everything_on_and_no_header(admin_client):
    view = admin_client.get("/api/v1/models/ai-tasks").json()
    assert view["paused"] is False and all(u["enabled"] for u in view["usages"])
    assert [t["id"] for u in view["usages"] if u["id"] == "news" for t in u["tasks"]] == ["news_digest_daily", "news_digest_weekly", "news_prep", "news_gist", "noesis_jobs"]
    assert usage_placement.header_for_current() == {}      # 何も切っていなければ、今までどおり名乗らない


def test_usage_off_refuses_at_every_door_and_only_that_usage(admin_client):
    assert admin_client.put("/api/v1/models/ai-tasks", json={"usages": {"opencode": False, "news": False}}, headers=CSRF).status_code == 200
    from app.models_mgmt import gateway

    gateway.get_api_key(create=True)
    head = {"Authorization": f"Bearer {gateway.get_api_key()}"}
    body = {"model": "nothing", "messages": [{"role": "user", "content": "x"}]}
    r = admin_client.post("/api/v1/llm/v1/chat/completions", json=body, headers={**head, "X-Control-Deck-Client": "opencode"})
    assert r.status_code == 403 and "切になっています" in r.json()["detail"]
    r = admin_client.post("/api/v1/llm/v1/chat/completions", json=body, headers={**head, "X-LLM-Usage": "assistant"})
    assert r.status_code != 403      # ほかの用途は通る（モデルが無いので、その先で失敗する）
    # 内部の生成
    async def ask(client):
        await OpenAICompatibleRuntimeProvider().complete(RuntimeChatRequest(base_url="http://127.0.0.1:9", model="m", messages=[], client=client))
    with pytest.raises(RuntimeProviderError, match="切になっています") as err:
        asyncio.run(ask("news"))
    assert err.value.status == 403
    with pytest.raises(llm.LlmNotAllowed, match="切になっています"):
        llm.check_allowed("auto")
    assert usage_placement.header_for_current() != {}      # 切があるときは名乗る（ゲートウェイの入口で見分ける）


def test_addon_all_off_covers_each_addon():
    llm_tasks.apply(usages={"addon": False})
    assert llm_tasks.off_reason("addon:control-deck-media-forge") and llm_tasks.off_reason("addon")
    assert llm_tasks.off_reason("assistant") == ""
    llm_tasks.apply(usages={"addon": True, "addon:one": False})
    assert llm_tasks.off_reason("addon:one") and not llm_tasks.off_reason("addon:two")


def test_opencode_off_covers_its_children():
    """OpenCode を切ると、子エージェントの依頼も断る（子を分けて数える前と同じ）。子だけを切っても、親は止めない。"""
    llm_tasks.apply(usages={"opencode": False})
    assert llm_tasks.off_reason("opencode") and llm_tasks.off_reason("subagent")
    llm_tasks.apply(usages={"opencode": True, "subagent": False})
    assert llm_tasks.off_reason("subagent") and not llm_tasks.off_reason("opencode")


def test_pause_stops_only_automatic_work_and_keeps_each_switch():
    llm_tasks.apply(paused=True, tasks={"news_gist": True})
    assert not any(llm_tasks.auto_allowed(t[0]) for t in llm_tasks.AUTO)
    assert llm_tasks.off_reason("noesis") and not llm_tasks.off_reason("assistant") and not llm_tasks.off_reason("news")      # 「今すぐ作る」は止めない
    late = datetime(2026, 12, 23, 23, 0)
    assert asyncio.run(digest.run_due(late)) == []
    item = {"id": 1, "kind": "rss", "title": "t", "summary": "s"}
    assert asyncio.run(gist.enrich([item])) == {"done": 0, "error": ""}
    assert asyncio.run(prep.run([item])) == {"done": 0, "calls": 0, "error": ""}
    assert settings.load()["digest_daily"]["enabled"] and settings.load()["llm"]["gist_enabled"]
    llm_tasks.apply(paused=False)
    assert all(llm_tasks.auto_allowed(t[0]) for t in llm_tasks.AUTO)


def test_translate_queue_waits_while_off(monkeypatch):
    from app.knowledge import translate_queue

    ran = []
    monkeypatch.setattr(translate_queue, "_pick", lambda: {"id": "q1"})

    async def run_item(item_id):
        ran.append(item_id)
    monkeypatch.setattr(translate_queue, "run_item", run_item)
    llm_tasks.apply(tasks={llm_tasks.TRANSLATE: False})
    assert asyncio.run(translate_queue.process_next()) is False and ran == []
    llm_tasks.apply(tasks={llm_tasks.TRANSLATE: True})
    assert asyncio.run(translate_queue.process_next()) is True and ran == ["q1"]


def test_news_values_live_in_news_settings_and_bad_patch_changes_nothing(admin_client):
    r = admin_client.put("/api/v1/models/ai-tasks", json={"tasks": {"news_prep": False}, "models": {"llm.digest_model": "cloud:openrouter/vendor/m:free"}}, headers=CSRF)
    assert r.status_code == 200
    assert settings.load()["llm"]["prep_enabled"] is False and settings.load()["llm"]["digest_model"] == "cloud:openrouter/vendor/m:free"
    before = llm_tasks.view()
    for bad in ({"tasks": {"nope": True}, "paused": True}, {"usages": {"nope": False}}, {"models": {"rag.enabled": "x"}}, {"models": {"llm.digest_model": "だめ な名前"}, "paused": True}, {"extra": 1}):
        assert admin_client.put("/api/v1/models/ai-tasks", json=bad, headers=CSRF).status_code == 422, bad
    assert llm_tasks.view() == before


def test_embeddings_are_not_stopped_by_a_usage_switch(monkeypatch):
    from starlette.requests import Request

    from app.models_mgmt import gateway

    llm_tasks.apply(usages={"other": False})
    request = Request({"type": "http", "headers": [], "client": ("10.0.0.9", 1), "method": "POST", "path": "/"})
    asyncio.run(gateway._gate(request, task=False))      # noqa: SLF001 - 部品（埋め込み・並べ直し）の入口
    with pytest.raises(Exception, match="切になっています"):
        asyncio.run(gateway._gate(request))      # noqa: SLF001
