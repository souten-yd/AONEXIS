"""呼び手の区分（security/caller_tier）と、鍵の会話で外部のモデルを選べない（R3）こと。

目的:
- 「ローカルか」の判定が caller_tier 1 か所で、この PC のランタイム・手元と確認できた home_lan のノードは local、cloud:・外部 URL・
  手元と確認できないノードは external になること（利用者の決まり 2026-12-20）。
- 鍵の会話の送信で、外部のモデルを黙って置き換えず 409 と理由で断ること。home_lan のノードのモデルは選べて、選択肢にも出ること。
  選択肢の API は鍵の会話に外部を出さず、理由を返すこと。
根拠: 2026-12-20 利用者の決まり R1・R3（~/ControlDeck-評価/配線の統廃合-20261220/設計-守る資料の関所.md）。
対象: file:backend/app/security/caller_tier.py, file:backend/app/security/chat_local.py, api:GET /api/v1/workflows/model-choices
"""
from __future__ import annotations

import asyncio

import pytest

from tests.conftest import CSRF_HEADERS

HAND = {"id": "mac", "trust": "home_lan"}
OUTSIDE = {"id": "vps", "trust": "external"}


@pytest.fixture
def nodes_env(monkeypatch):
    """ノード 2 台: 手元（home_lan・条件がそろっている）と外（手元と確認できない）。"""
    from app.models_mgmt import nodes

    table = {"http://192.168.1.20:8080/v1": HAND, "http://203.0.113.9:8080/v1": OUTSIDE}
    monkeypatch.setattr(nodes, "node_for_url", lambda url: table.get(url))
    monkeypatch.setattr(nodes, "_node_for_url", lambda url: table.get(url))
    monkeypatch.setattr(nodes, "is_hand", lambda node: node is HAND)
    return table


def test_tier_of_target_local_and_external(nodes_env):
    from app.security import caller_tier as T

    assert T.tier_of_target("http://127.0.0.1:18080/v1", "m") == T.LOCAL
    assert T.tier_of_target("http://192.168.1.20:8080/v1", "m") == T.LOCAL              # home_lan の手元のノード
    assert T.tier_of_target("http://203.0.113.9:8080/v1", "m") == T.EXTERNAL            # 手元と確認できない機械
    assert T.tier_of_target("https://api.example.invalid/v1", "gpt") == T.EXTERNAL
    assert T.tier_of_target("http://127.0.0.1:18080/v1", "cloud:openrouter/x") == T.EXTERNAL
    assert T.tier_of_actor("nexarch_cli") == T.EXTERNAL and T.tier_of_actor("mcp_external") == T.EXTERNAL
    assert T.tier_of_actor("human") == T.HUMAN and T.tier_of_actor("unknown-actor") == T.EXTERNAL
    assert T.tier_of_consumer("cloud") == T.EXTERNAL and T.tier_of_consumer("local") == T.LOCAL


def test_destination_rules_of_the_llm_exit_live_in_caller_tier(nodes_env):
    """目的: LLM の出口（check_destination）が使う宛先の区分を caller_tier へ移しても、通す・断るの境目が前と同じこと。
    根拠: 2026-12-23 判定の道を 1 か所へ寄せた（route_verify の knowledge-gate:judge-exception を 0 件に）。
    評価: 機密の宛先として通すのは「http・ポートあり・資格情報なしの loopback」と手元のノードだけ。外へ出うる宛先は秘密の会話で止まる。"""
    from app.models_mgmt import runtime_provider as rp
    from app.security import caller_tier as T
    from app.security.offline import ExternalResearchBlocked, confidential_scope

    ok, hand, outside = "http://127.0.0.1:18080/v1", "http://192.168.1.20:8080/v1", "http://203.0.113.9:8080/v1"
    assert [T.hand_url(u) for u in (ok, hand, outside)] == [True, True, False]
    assert not any(T.hand_url(u) for u in ("https://127.0.0.1:1/v1", "http://127.0.0.1/v1", "http://u:p@127.0.0.1:1/v1",
                                           "http://127.0.0.1:1/v1?x=1", "http://localhost:1/v1", "not a url"))
    assert [T.leaves_machine(u) for u in (ok, hand, "http://localhost:1/v1", outside, "https://api.example.invalid/v1", "x")] == [
        False, False, False, True, True, True]
    assert T.leaves_machine(ok, "cloud:openrouter/x")
    for url, model, refused in ((ok, "m", False), (hand, "m", False), (outside, "m", True), (ok, "cloud:x/y", True)):
        for flags in ({"confidential": True}, {"local_only": True}):
            request = rp.RuntimeChatRequest(url, model, [], **flags)
            if refused:
                with pytest.raises(rp.RuntimeProviderError):
                    rp.check_destination(request)
            else:
                rp.check_destination(request)
    with confidential_scope(), pytest.raises(ExternalResearchBlocked):
        rp.check_destination(rp.RuntimeChatRequest(outside, "m", []))


def test_closed_team_asks_caller_tier_which_models_are_outside(monkeypatch):
    """目的: Nexarch の閉じたチームが断るモデルの判定が caller_tier.outside_model の 1 か所で、種類ごとに断りの文があること。
    根拠: Zen・Go のモデルは接続先の URL を持たず、以前は teams.py が自分で名前を見ていた（route_verify の既知の例外だった）。
    評価: 3 種類とも断り、GPU の枠（member_is_local）にも数えない。手元のモデルは通る。"""
    from app.commander import teams
    from app.models_mgmt import runpod
    from app.security import caller_tier as T

    monkeypatch.setattr(runpod, "is_runpod_model", lambda m: m == "org/pod")
    kinds = {"opencode-go/glm-5.3": "zen", "cloud:openrouter/x": "cloud", "org/pod": "runpod", "qwen-local": "", "": ""}
    assert {m: T.outside_model(m) for m in kinds} == kinds
    assert set(teams.OUTSIDE_MODEL_REASONS) == {k for k in kinds.values() if k}
    for model, kind in kinds.items():
        member = {"kind": "headless", "cli": "opencode", "account": "default", "model": model}
        assert teams.member_is_local(member) is (not kind)
        if model:
            assert bool(teams.local_model_problem("opencode", "default", model)) is bool(kind)


def test_old_local_checks_are_windows_onto_caller_tier(nodes_env):
    from app.knowledge import context, protection
    from app.security import offline

    for fn in (context.is_local_model, protection.is_local_endpoint, offline.is_local_endpoint):
        assert fn("http://192.168.1.20:8080/v1", "m") is True          # home_lan は 3 つとも local（以前は offline は偽）
        assert fn("http://203.0.113.9:8080/v1", "m") is False


def test_locked_conversation_refuses_external_model_instead_of_replacing(nodes_env, monkeypatch):
    from app.security import chat_local, offline

    monkeypatch.setattr(chat_local, "target", lambda b, m: ("http://127.0.0.1:8081/v1", "local-default"))
    for base, model in (("http://127.0.0.1:1/api/v1", "cloud:openrouter/x"), ("https://api.example.invalid/v1", "gpt"),
                        ("http://203.0.113.9:8080/v1", "m")):
        with pytest.raises(offline.ExternalModelRefused) as err:
            chat_local.require_local_choice(base, model)
        assert "外部のモデルは使えません" in str(err.value)
    # home_lan は選べる（置き換えられない）。ローカルの Auto も通る
    assert chat_local.require_local_choice("http://192.168.1.20:8080/v1", "m") == ("http://127.0.0.1:8081/v1", "local-default")


def test_home_lan_node_is_a_registered_and_serving_local_for_chat(nodes_env):
    from app.security import chat_local

    assert chat_local.registered("http://192.168.1.20:8080/v1", "m") is True
    assert chat_local.serving("http://192.168.1.20:8080/v1", "m") is True
    assert chat_local.registered("http://203.0.113.9:8080/v1", "m") is False
    assert chat_local.serving("http://203.0.113.9:8080/v1", "m") is False


def test_send_to_locked_conversation_with_external_model_is_409_with_reason(admin_client, monkeypatch):
    import app.workflows.chat_persist as cp

    conv = admin_client.post("/api/v1/chat/conversations", json={"confidential": True}, headers=CSRF_HEADERS).json()["id"]
    started = []

    async def fake_start_job(*a, **kw):
        started.append(a)
        return {"job_id": "x"}

    monkeypatch.setattr(cp, "_start_job", fake_start_job)
    r = admin_client.post(f"/api/v1/chat/conversations/{conv}/send", headers=CSRF_HEADERS,
                          json={"content": "こんにちは", "mode": "chat", "base_url": "http://127.0.0.1:1/api/v1", "model": "cloud:openrouter/x"})
    assert r.status_code == 409 and "守る資料を含む会話なので、外部のモデルは使えません" in r.json()["detail"] and started == []
    r = admin_client.post("/api/v1/chat/route", headers=CSRF_HEADERS,
                          json={"content": "こんにちは", "conversation_id": conv, "base_url": "http://127.0.0.1:1/api/v1", "model": "cloud:openrouter/x"})
    assert r.status_code == 409 and "外部のモデルは使えません" in r.json()["detail"]


def test_model_choices_for_locked_conversation_hide_external_and_give_reason(admin_client, monkeypatch, nodes_env):
    from app.models_mgmt import providers
    from app.models_mgmt import cloud

    async def fake_providers(**kw):
        return [{"managed": True, "base_url": "http://127.0.0.1:8765/api/v1/llm/v1", "models": ["auto", "qwen", "mac-model", "vps-model"],
                 "external_models": []}]

    monkeypatch.setattr(providers, "list_providers", fake_providers)
    monkeypatch.setattr(cloud, "enabled_models", lambda: [{"id": "cloud:openrouter/a", "provider": "openrouter", "name": "a"}])
    from app.security import caller_tier

    monkeypatch.setattr(caller_tier, "tier_of_target",
                        lambda base, model: caller_tier.EXTERNAL if model == "vps-model" else caller_tier.LOCAL)
    data = admin_client.get("/api/v1/workflows/model-choices?secret=true").json()
    ids = [m["id"] for g in data["groups"] for m in g["models"]]
    assert "mac-model" in ids and "qwen" in ids                    # home_lan の手元のモデルは選べる
    assert "vps-model" not in ids and not any(i.startswith("cloud:") for i in ids)
    assert "外部のモデルは使えません" in data["secret_reason"] and data["hidden_external"] == 1
