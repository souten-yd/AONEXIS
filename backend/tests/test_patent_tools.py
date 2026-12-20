"""目的: AI アシスタント・MCP の特許の道具 2 本（patent_get・patent_search。app/knowledge/patent_tools.py）の試験。取得・検索は差し替え（本物の外へは出ない）。

根拠: 2026-12-02 Google Patents の取得（web_collector/patent_pages・knowledge/sources の gpatents）を AI の道具にした。守ること:
- 語で探すのは利用者の承認（approved=true）が要る。承認なしは外へ送らず、承認を求める文を返す。
- 秘密の会話では番号の取得も語の検索も外へ出ない。案件の未公開の文章を写した語は承認があっても止める（patents/egress.check）。
- 番号で取るときは、既にナレッジにあれば取りに行かない。無ければ取得（差し替え）→取り込み→読む。結果は短く（独立請求項は最大 3 件・検索は最大 5 行）。
- MCP は cloud 扱いで守る資料を返さず、一覧にも出る。
"""
from __future__ import annotations

import asyncio

import pytest

from app.knowledge import patent_tools as pt
from app.security import offline

BODY = ("# US1234567B2 Wireless charger\n\n## 要約 Abstract\nA charger aligns a coil.\n\n## 請求項 Claims（3）\n"
        "1. A charger comprising a coil and a sensor.\n2. The charger of claim 1, wherein the sensor is optical.\n3. A method of charging comprising aligning a coil.\n")
DOC = {"title": "US1234567B2 Wireless charger", "url": "https://patents.google.com/patent/US1234567B2/en",
       "meta": {"biblio": {"applicants": ["ACME"], "publication_date": "2020-01-01"}, "problem": "位置ずれで効率が落ちる。", "solution": "コイルを光で合わせる。"},
       "body": BODY}


def run(coro):
    return asyncio.run(coro)


def test_tool_definitions_approval_arg_is_only_on_mcp_search():
    # チャットの道具にはモデルが付ける承認の引数が無い（承認は画面のカード・2026-12-20 S2）。MCP は従来どおり引数 approved
    names = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in pt.chat_tool_definitions()}
    assert set(names) == {"patent_get", "patent_search"} and "approved" not in names["patent_search"] and "approved" not in names["patent_get"]
    assert [t["name"] for t in pt.mcp_tool_definitions()] == ["control_deck.patent_get", "control_deck.patent_search"]
    mcp = {t["name"]: t["inputSchema"]["properties"] for t in pt.mcp_tool_definitions()}
    assert "approved" in mcp["control_deck.patent_search"]


def test_search_requires_approval_and_does_not_hit_network(monkeypatch):
    monkeypatch.setattr(pt.sources, "search_hits", lambda *a: pytest.fail("承認なしで外へ出た"))
    text, rec = run(pt.search("無線給電 コイル", approved=False, consumer="local"))
    assert rec["error"] == "approval_required" and "無線給電 コイル" in text and "approved=true" in text


def test_search_refused_in_confidential_conversation(monkeypatch):
    monkeypatch.setattr(pt.sources, "search_hits", lambda *a: pytest.fail("秘密の会話で外へ出た"))
    with offline.confidential_scope():
        text, rec = run(pt.search("無線給電", approved=True, consumer="local"))
    assert rec["error"] == "confidential"


def test_search_blocks_copied_unpublished_text(monkeypatch):
    monkeypatch.setattr(pt.sources, "search_hits", lambda *a: pytest.fail("止めるはずの語が外へ出た"))
    from app.patents import egress

    def blocked(query, case_id):
        raise egress.QueryBlocked("未公開の文章の写しです", overlap="x", suggestion=None, case_id=None)

    monkeypatch.setattr(egress, "check", blocked)
    text, rec = run(pt.search("あ" * 30, approved=True, consumer="local"))
    assert rec["error"] == "blocked" and "言い換え" in text


def test_search_returns_at_most_five_rows(monkeypatch):
    from app.patents import egress

    monkeypatch.setattr(egress, "check", lambda q, c: None)
    monkeypatch.setattr(pt, "_read", lambda n, c: None)
    sent = []
    monkeypatch.setattr(pt.sources, "search_hits", lambda q, n: sent.append((q, n)) or [{"number": f"US100000{i}B2", "title": f"T{i}"} for i in range(5)])
    text, rec = run(pt.search("charger", approved=True, consumer="local"))
    assert sent == [("charger", 5)] and rec["count"] == 5 and len([l for l in text.splitlines() if l.startswith("- ")]) == 5


def test_get_rejects_non_number():
    text, rec = run(pt.get("無線給電", consumer="local"))
    assert rec["error"] == "bad_number"


def test_get_reads_existing_without_fetch(monkeypatch):
    monkeypatch.setattr(pt.sources, "fetch", lambda *a: pytest.fail("既にあるのに取りに行った"))
    monkeypatch.setattr(pt, "_read", lambda n, c: DOC)
    text, rec = run(pt.get("US1234567B2", consumer="local"))
    assert rec["fetched"] is False and "課題: 位置ずれ" in text and "解決手段" in text and "ACME" in text
    claims = [l for l in text.splitlines() if l.startswith("- ")]
    assert len(claims) == 2 and not any("of claim 1" in c for c in claims)      # 従属の請求項 2 は入らない


def test_get_fetches_then_reads_when_missing(monkeypatch):
    state = {"doc": None, "fetched": 0}
    monkeypatch.setattr(pt, "_read", lambda n, c: state["doc"])

    def fake_fetch(source, query, limit):
        state["fetched"] += 1
        return [{"title": "US1234567B2 Wireless charger", "body": BODY}]

    async def fake_ingest(records):
        state["doc"] = DOC
        return {"added": 1}

    monkeypatch.setattr(pt.sources, "fetch", fake_fetch)
    monkeypatch.setattr(pt.sources, "ingest", fake_ingest)
    text, rec = run(pt.get("us1234567b2", consumer="local"))
    assert state["fetched"] == 1 and rec["fetched"] is True and rec["number"] == "US1234567B2" and "Wireless charger" in text


def test_get_does_not_fetch_in_confidential_conversation(monkeypatch):
    monkeypatch.setattr(pt, "_read", lambda n, c: None)
    monkeypatch.setattr(pt.sources, "fetch", lambda *a: pytest.fail("秘密の会話で外へ出た"))
    with offline.confidential_scope():
        text, rec = run(pt.get("US1234567B2", consumer="local"))
    assert rec["error"] == "confidential"


def test_get_fetch_failure_is_text_not_exception(monkeypatch):
    monkeypatch.setattr(pt, "_read", lambda n, c: None)
    monkeypatch.setattr(pt.sources, "fetch", lambda *a: [{"title": "US1234567B2（取得できません: blocked）", "body": "robots"}])
    text, rec = run(pt.get("US1234567B2", consumer="local"))
    assert rec["error"] == "fetch_failed"


def test_protected_doc_not_returned_to_cloud(monkeypatch):
    monkeypatch.setattr(pt, "_read", lambda n, c: {"protected": True})
    text, rec = run(pt.get("US1234567B2", consumer="cloud"))
    assert rec["error"] == "protected"


def test_mcp_search_without_approval_is_error_and_audited_without_words(monkeypatch):
    from app.addons import agent_mcp

    logged = []
    monkeypatch.setattr(agent_mcp.audit, "record", lambda db, action, **kw: logged.append((action, kw["metadata"])))
    monkeypatch.setattr(pt.sources, "search_hits", lambda *a: pytest.fail("承認なしで外へ出た"))
    out = run(agent_mcp._run_patent_tool("control_deck.patent_search", {"query": "秘密の語"}, None, None, None))
    assert out["is_error"] is True and "承認" in out["error"]
    assert logged == [("patent.search_tool", {"query_chars": 4, "approved": False, "error": "approval_required"})]   # 語そのものは残さない
    bad = run(agent_mcp._run_patent_tool("control_deck.patent_get", {"number": "US1234567B2", "x": 1}, None, None, None))
    assert bad["is_error"] is True
