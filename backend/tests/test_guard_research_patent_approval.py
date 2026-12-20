"""目的: 配線の統廃合 第 1 段（守り）S1・S2（2026-12-20）の再現と直しの試験。

根拠: ~/ControlDeck-評価/配線の統廃合-20261220/A-assistant.md の S1・S2。
- S1: 案件の本文を貼った（ロックされていない）会話で、LLM が検索語・URL へ案件の未公開文章を写しても、Web 検索・ページ取得・
  学術検索・Deep の検索が外へ出ていた（patents/egress.check は特許の道具にしか掛かっていなかった）。入口（security/query_guard）で止める。
  止めたときは日本語の理由を返し、監査 egress.query_blocked に長さだけを残す（語の値は残さない）。秘密の会話は従来どおり先に止まる。
- S2: 特許検索の承認は、モデルが付ける引数 approved ではなく、画面のカードを利用者が押してサーバーが持つ 1 回きりの印で決める。
  別の語・別の会話・使用済み・時間切れ・秘密の会話では使えない。承認・拒否・使用は監査に残す。
対象: route:ext-research-search, route:ext-github-research, route:mcp-patent, file:backend/app/security/query_guard.py, file:backend/app/workflows/patent_approval.py, api:POST /api/v1/chat/conversations/{conv_id}/patent-approval
"""
from __future__ import annotations

import asyncio
import json
import shutil
import time

import pytest

from app.config import data_dir
from app.security import offline, query_guard
from tests.conftest import CSRF_HEADERS

SENT = "冷却ファンの回転数を温度に応じて制御する制御部を備えること"[:30]
CLAIM = f"【請求項１】{SENT}を特徴とする電源装置。"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store
    from app.patents import watch

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    watch._ready.clear()
    query_guard._recent.clear()
    yield
    query_guard._recent.clear()


@pytest.fixture()
def case():
    from app.patents import store as pstore

    c = pstore.create_case("未公開の案件")
    pstore.save_claims(c["id"], CLAIM)
    return c["id"]


@pytest.fixture()
def audits(monkeypatch):
    """監査の記録を集める（query_guard が呼ぶ audit.record を差し替え）。"""
    logged: list[tuple[str, dict]] = []
    from app.audit import service as audit

    monkeypatch.setattr(audit, "record", lambda db, action, **kw: logged.append((action, kw)))
    return logged


def _no_network(monkeypatch):
    from app.workflows import research_tools

    async def boom(*a, **k):
        pytest.fail("案件の写しなのに外へ出た")

    monkeypatch.setattr(research_tools, "_get", boom)
    return research_tools


# ---- S1 ----

def test_s1_chat_web_search_with_copied_claim_is_blocked_before_network(monkeypatch, case, audits):
    rt = _no_network(monkeypatch)
    searx_calls = []

    async def searx(*a, **k):
        searx_calls.append(a)
        return []

    call = {"name": "web_search", "arguments": json.dumps({"query": f"{SENT} 先行技術"})}
    text, record, found = run(rt.run_search_tool(call, searx=searx, register=lambda x: x, max_chars=4000))
    assert record["error"] == "blocked" and found == [] and not searx_calls
    assert "未公開の文章" in text and "言い換え" in text                       # 利用者・モデルに分かる日本語の理由
    action, kw = audits[0]
    assert action == "egress.query_blocked" and kw["result"] == "denied"
    assert SENT not in json.dumps(kw["metadata"], ensure_ascii=False)          # 語の値は監査に書かない
    assert kw["metadata"]["query_chars"] == len(f"{SENT} 先行技術") and kw["metadata"]["what"] == "Web 検索"


def test_s1_keywords_still_pass(monkeypatch, case, audits):
    rt = _no_network(monkeypatch)
    async def searx(*a, **k):
        return [{"title": "t", "url": "https://example.org/", "snippet": "s"}]

    async def register(rows):
        return [{**r, "reference_id": "W1"} for r in rows]

    call = {"name": "web_search", "arguments": json.dumps({"query": "冷却ファン 回転数 制御"})}
    text, record, _ = run(rt.run_search_tool(call, searx=searx, register=register, max_chars=4000))
    assert "error" not in record and not audits


def test_s1_every_external_entry_is_covered(monkeypatch, case, audits):
    from app.workflows import external_search, research_tools as rt

    _no_network(monkeypatch)
    with pytest.raises(offline.ExternalResearchBlocked):
        run(rt.engine_search("duckduckgo", SENT, 5))                                 # Web 検索ノード・調査の実体
    with pytest.raises(offline.ExternalResearchBlocked):
        run(rt.search_web(SENT, ["github.com"], searx=None))                         # site 指定（Reddit・GitHub などの API）
    with pytest.raises(offline.ExternalResearchBlocked):
        run(rt.read_page(f"https://example.org/?q={SENT}"))                          # ページ取得（URL に写した場合）
    with pytest.raises(offline.ExternalResearchBlocked):
        run(external_search.search("arxiv", SENT, 5))                                # 学術検索（Deep の学術源）
    assert {a for a, _ in audits} == {"egress.query_blocked"}


def test_s1_federated_reports_errors_not_results(monkeypatch, case):
    from app.workflows import external_search

    out = run(external_search.federated(SENT, 5, ["arxiv"]))
    assert out["results"] == [] and "arxiv" in out["errors"]


def test_s1_github_returns_error_text(monkeypatch, case):
    from app.workflows import github_research

    out = run(github_research.inspect_repository("o", "r", SENT))
    assert out["sources"] == [] and "未公開の文章" in out["errors"][0]


def test_s1_confidential_conversation_stops_first_without_case_lookup(monkeypatch, case, audits):
    monkeypatch.setattr(query_guard, "_inspect", lambda *a: pytest.fail("秘密の会話は案件の検査より先に止まる"))
    with offline.confidential_scope():
        with pytest.raises(offline.ExternalResearchBlocked) as exc:
            run(query_guard.aensure_query_allowed(SENT, "Web 検索"))
    assert offline.NOTICE in str(exc.value) and not audits


def test_s1_no_cases_is_free(monkeypatch):
    run(query_guard.aensure_query_allowed("何でもない普通の検索語 " * 5, "Web 検索"))


def test_s1_audit_names_the_actor(monkeypatch, case):
    from app.audit import service as audit

    seen = {}
    monkeypatch.setattr(audit, "record", lambda db, action, **kw: seen.update(action=action, **kw))
    with query_guard.actor(None, "conv-x"):
        with pytest.raises(offline.ExternalResearchBlocked):
            run(query_guard.aensure_query_allowed(SENT, "Web 検索"))
    assert seen["resource_id"] == "conv-x" and seen["resource_type"] == "egress"


# ---- S2 ----

def _conv(client, confidential=False):
    from app.database import SessionLocal
    from app.models import ChatMessage, Conversation, User
    from sqlalchemy import select

    conv = client.post("/api/v1/chat/conversations", headers=CSRF_HEADERS).json()["id"]
    with SessionLocal() as db:
        uid = db.execute(select(User.id).where(User.username == "admin")).scalar_one()
        c = db.get(Conversation, conv)
        c.owner_user_id = uid
        db.commit()
    return conv, uid


def _assistant_message(conv: str, card: dict, status="completed") -> str:
    from app.database import SessionLocal
    from app.models import ChatMessage

    mid = ("pa" + conv)[:30]
    with SessionLocal() as db:
        db.add(ChatMessage(id=mid, conversation_id=conv, role="assistant", content="", status=status,
                           meta_json=json.dumps({"patent_approvals": [card]}, ensure_ascii=False)))
        db.commit()
    return mid


def _search_via_chat(conv, uid, args, monkeypatch):
    from app.knowledge import patent_tools
    from app.workflows import chat_tools

    sent = []

    def hits(query, limit):
        sent.append(query)
        return []

    monkeypatch.setattr(patent_tools.sources, "search_hits", hits)
    out = run(chat_tools.run_patent({"name": "patent_search", "arguments": json.dumps(args)}, consumer="local",
                                    conv_id=conv, owner_user_id=uid))
    return out, sent


def test_s2_model_cannot_approve_itself(admin_client, monkeypatch, audits):
    conv, uid = _conv(admin_client)
    (text, record), sent = _search_via_chat(conv, uid, {"query": "無線給電 コイル", "approved": True}, monkeypatch)
    assert sent == []                                                   # approved=true を書いても外へ出ない
    assert record["error"] == "approval_required" and record["approval_card"]["status"] == "pending"
    assert "カード" in text
    assert any(a == "patent.search_tool" and kw["metadata"]["approved"] is False and kw["metadata"]["via"] == "chat" for a, kw in audits)
    assert "無線給電" not in json.dumps([kw["metadata"] for _, kw in audits], ensure_ascii=False)


def test_s2_card_press_gives_one_time_approval_bound_to_query(admin_client, monkeypatch):
    conv, uid = _conv(admin_client)
    (_, record), _ = _search_via_chat(conv, uid, {"query": "無線給電 コイル"}, monkeypatch)
    card = record["approval_card"]
    mid = _assistant_message(conv, card)
    url = f"/api/v1/chat/conversations/{conv}/patent-approval"
    body = {"message_id": mid, "approval_id": card["id"], "decision": "approve"}
    assert admin_client.post(url, json=body, headers=CSRF_HEADERS).json() == {"status": "approved"}
    # 別の語では使えない
    (_, other), sent = _search_via_chat(conv, uid, {"query": "別の語"}, monkeypatch)
    assert sent == [] and other["error"] == "approval_required"
    # 同じ語（空白・全角の揺れは許す）で 1 回だけ使える
    (_, ok), sent = _search_via_chat(conv, uid, {"query": "無線給電　コイル"}, monkeypatch)
    assert sent == ["無線給電　コイル"] and ok.get("count") == 0 and "error" not in ok
    (_, again), sent = _search_via_chat(conv, uid, {"query": "無線給電 コイル"}, monkeypatch)
    assert sent == [] and again["error"] == "approval_required"        # 使用済み
    # 二度押しは通らない
    assert admin_client.post(url, json=body, headers=CSRF_HEADERS).status_code == 409


def test_s2_other_conversation_and_expiry_and_reject_do_not_work(admin_client, monkeypatch):
    conv, uid = _conv(admin_client)
    other, _ = _conv(admin_client)
    card = {"id": "c1", "query": "無線給電", "status": "approved", "at": time.time()}
    _assistant_message(conv, card)
    (_, rec), sent = _search_via_chat(other, uid, {"query": "無線給電"}, monkeypatch)
    assert sent == [] and rec["error"] == "approval_required"           # 別の会話では使えない
    conv2, _ = _conv(admin_client)
    _assistant_message(conv2, {**card, "at": time.time() - 7 * 3600})
    (_, rec), sent = _search_via_chat(conv2, uid, {"query": "無線給電"}, monkeypatch)
    assert sent == [] and rec["error"] == "approval_required"           # 時間切れ
    conv3, _ = _conv(admin_client)
    mid = _assistant_message(conv3, {**card, "status": "pending"})
    r = admin_client.post(f"/api/v1/chat/conversations/{conv3}/patent-approval",
                          json={"message_id": mid, "approval_id": "c1", "decision": "reject"}, headers=CSRF_HEADERS)
    assert r.json() == {"status": "rejected"}
    (_, rec), sent = _search_via_chat(conv3, uid, {"query": "無線給電"}, monkeypatch)
    assert sent == [] and rec["error"] == "approval_required"


def test_s2_cannot_press_while_generating_or_in_confidential_or_foreign(admin_client):
    from app.database import SessionLocal
    from app.models import Conversation
    from datetime import datetime, timezone

    conv, _ = _conv(admin_client)
    mid = _assistant_message(conv, {"id": "c1", "query": "q", "status": "pending", "at": time.time()}, status="generating")
    url = f"/api/v1/chat/conversations/{conv}/patent-approval"
    body = {"message_id": mid, "approval_id": "c1", "decision": "approve"}
    assert admin_client.post(url, json=body, headers=CSRF_HEADERS).status_code == 409
    with SessionLocal() as db:
        db.get(Conversation, conv).confidential_at = datetime.now(timezone.utc)
        db.commit()
    assert admin_client.post(url, json=body, headers=CSRF_HEADERS).status_code == 409
    assert admin_client.post("/api/v1/chat/conversations/nonexistent/patent-approval", json=body, headers=CSRF_HEADERS).status_code == 404


def test_s2_blocked_text_is_refused_before_asking_for_approval(admin_client, monkeypatch, case):
    conv, uid = _conv(admin_client)
    (text, record), sent = _search_via_chat(conv, uid, {"query": SENT}, monkeypatch)
    assert record["error"] == "blocked" and "approval_card" not in record and sent == []


def test_s2_press_is_audited_without_words(admin_client, monkeypatch, audits):
    conv, uid = _conv(admin_client)
    mid = _assistant_message(conv, {"id": "c1", "query": "無線給電", "status": "pending", "at": time.time()})
    admin_client.post(f"/api/v1/chat/conversations/{conv}/patent-approval",
                      json={"message_id": mid, "approval_id": "c1", "decision": "approve"}, headers=CSRF_HEADERS)
    action, kw = next((a, k) for a, k in audits if a == "patent.search_approval")
    assert kw["metadata"] == {"decision": "approve", "query_chars": 4}


def test_s2_orphan_pending_card_expires():
    from app.workflows import patent_approval

    meta = {"patent_approvals": [{"id": "a", "status": "pending"}, {"id": "b", "status": "used"}]}
    assert patent_approval.expire_pending(meta) is True
    assert [i["status"] for i in meta["patent_approvals"]] == ["expired", "used"]
