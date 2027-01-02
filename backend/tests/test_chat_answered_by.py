"""会話の返事を、どの機械のどのモデルが作ったか。待っている間は、どの機械の何を待っているか。

目的:
(1) 「自動」の依頼が別の機械へ回ったとき、返事にその機械とモデルが残る。この機械・クラウドと取り違えない
(2) 分からない事は書かない（クラウド・外の URL・ミラーの上流）。ファイルの場所は出さない
(3) 別の機械の順番待ちを「モデルを起動中」と言わない
評価: 模擬の推論 PC（本物の HTTP）へ回した応答の見出しと、決まった応答を返す通信で、残る記録と待ちの文を見る。
対象: file:backend/app/models_mgmt/runtime_provider.py, file:backend/app/models_mgmt/model_wait.py, file:backend/app/workflows/chat_persist.py, file:backend/app/main.py,
  api:POST /api/v1/llm/v1/chat/completions
根拠: 2026-12-28 の評価。推論 PC が答えていても見出しは Mac のモデル名のままで、推論 PC の順番待ちが「モデルを起動中」と出た。docs/distributed-work.md。
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest

from app.models_mgmt import gateway, model_wait, node_router, nodes, runtime_provider
from app.workflows import chat_persist
from tests.test_auto_spread import _ask, _goes, pair  # noqa: F401 - fixture
from tests.test_inference_nodes import mocks  # noqa: F401 - fixture
from tests.test_pc_llm_from_mac import _send, no_local_models, peers  # noqa: F401 - fixture

ENGINE = "http://127.0.0.1:18099/v1"


def test_the_gateway_names_the_machine_that_answered(pair, admin_client):  # noqa: F811
    free, _peer = pair
    free["free"] = 0
    began = time.time()
    assert _send(admin_client, model="auto").headers[runtime_provider.ANSWERED_BY] == "pc"
    # ホームは、動いている「自動」の作業を、この記録の機械に描く（home/work.placed）
    assert {node_router.answering(usage, model, began) for usage, model in node_router._answers} == {"pc"}


@pytest.mark.parametrize("base, model, named, said, expected", [
    ("", "auto", "pc", "pc-main", {"machine": "推論 PC", "model": "pc-main", "away": True, "auto": True}),
    ("", "auto", "", "mac-main", {"machine": "この機械", "model": "mac-main", "away": False, "auto": True}),
    ("", "auto", "pc", "/srv/models/secret.gguf", {"machine": "推論 PC", "model": "", "away": True, "auto": True}),
    (ENGINE, "mac-main", "", "/srv/models/secret.gguf", {"machine": "この機械", "model": "mac-main", "away": False, "auto": False}),
    ("", "cloud:openrouter/big", "", "big", None),
    ("https://llm.example.com/v1", "big", "pc", "big", None),
])
def test_a_reply_keeps_only_what_the_answer_says(pair, monkeypatch, base, model, named, said, expected):  # noqa: F811
    row = {"model": said, "choices": [{"delta": {"content": "はい"}}]}
    real = httpx.AsyncClient
    monkeypatch.setattr(runtime_provider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(lambda _: httpx.Response(
        200, headers={runtime_provider.ANSWERED_BY: named} if named else {}, text=f"data: {json.dumps(row)}\n\ndata: [DONE]\n\n"))))
    monkeypatch.setattr(runtime_provider, "check_destination", lambda request: None)
    request = runtime_provider.RuntimeChatRequest(base_url=base or gateway.base_url(), model=model, messages=[{"role": "user", "content": "こんにちは"}])

    async def read() -> None:
        async for _chunk in runtime_provider.OpenAICompatibleRuntimeProvider()._stream_impl(request, asyncio.Event()):
            pass

    asyncio.run(read())
    assert (chat_persist._answered(request, model) if request.answered_by else None) == expected


def test_another_runtime_on_this_machine_is_here(monkeypatch):
    """評価: この機械の中の別の実行環境（loopback に登録した物）が答えても、「別の機械」とは出さない。"""
    monkeypatch.setattr(nodes, "get", lambda node_id: {"id": node_id, "name": "Splash", "base_url": "http://127.0.0.1:9/v1"})
    monkeypatch.setattr(nodes, "on_this_machine", lambda node: True)
    answered = chat_persist._answered(SimpleNamespace(answered_by="splash", answered_model="m"), "auto")
    assert answered == {"machine": nodes.self_name(), "model": "m", "away": False, "auto": True}


def test_a_mirror_does_not_guess(monkeypatch):
    """評価: ミラーの上流は、この機械にも名前の分かる機械にも数えない。"""
    monkeypatch.setattr(gateway, "upstream_base", lambda: ENGINE)
    request = runtime_provider.RuntimeChatRequest(base_url=ENGINE, model="auto", messages=[])
    runtime_provider._note_answer(request, httpx.Response(200, headers={runtime_provider.ANSWERED_BY: "pc"}))
    assert request.answered_by == request.answered_model == ""


def test_waiting_for_the_other_machine_is_not_called_starting(pair):  # noqa: F811
    free, _peer = pair
    talk = _ask("作業")["messages"]

    def now() -> dict:
        return asyncio.run(model_wait.current(gateway.base_url(), "auto", talk))

    free.update(free=0, loaded=False)
    assert now()["phase"] == "waiting"                                           # 行き先が決まる前
    assert _goes(_ask("作業")) == ["pc", "local"]
    assert now() == {"phase": "prefill", "detail": "推論 PC で読み込み中（プリフィル）"}
    state = nodes.state("pc")
    state.slots_busy_remote = nodes.slots_total(nodes.get("pc"))
    assert now() == {"phase": "waiting", "detail": "推論 PC の応答を待っています"}
    state.inflight = nodes.slots_total(nodes.get("pc")) + 1
    assert now()["phase"] == "queued" and "推論 PC の順番待ち" in now()["detail"]
