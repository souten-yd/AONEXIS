"""目的: 資料の「訳す」「要約する」（knowledge/doc_translate.py）と、ニュースの英語の見出しの「訳す」（news/translate.py）の試験。LLM・ハブは全部モック。

守ること:
- 判定シートを読むだけ: meta.policy の local_llm=False・ai_use=prohibited は断る。守る資料（local_llm=True・cloud_llm=no）は手元の LLM で訳せ、
  使った道は local_only=True の要求だけ（クラウドの経路が無い）。
- 長い本文は塊ごとに順に返し（ストリーム）、結果は文書の meta に出どころつきで覚える。2 回目は LLM を呼ばない。
- 英語でない範囲は訳さない・範囲が文書の外・長すぎるときは断る。要約も覚え、原文が変われば作り直す。
- ニュース: 覚え→Noesis の訳→手元の LLM の順。lookup_only は LLM を呼ばない。日本語の文は訳さない。
根拠: 2026-12-02 利用者「英語文の翻訳とか要約とかはできないか」（News と資料の画面）。扱いは判定シート（meta.policy）どおり。
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import data_dir

EN = ("The inverter comprises a switching element and a controller configured to reduce loss. " * 6 + "\n\n") * 8


@pytest.fixture(autouse=True)
def fresh():
    from app.knowledge import storage, store

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    storage.config_path().unlink(missing_ok=True)
    storage._cache = None
    store._schema_ready.clear()
    yield


def _local(monkeypatch):
    from app.addon_runtime import ai
    from app.patents import service

    sent: list = []

    class Target:
        base_url, model, gateway_managed = "http://127.0.0.1:9/v1", "local-gguf", True

    async def local_target():
        return Target()

    async def complete(target, request, http_request, require_provenance=False):
        sent.append(request)
        return ("インバータは、スイッチング素子と損失を減らす制御部を備える。" if "訳" in request.messages[-1]["content"][:12] else "要約: インバータの公報。"), None

    monkeypatch.setattr(service, "resolve_local_target", local_target)
    monkeypatch.setattr(ai, "_complete_with_host_admission", complete)
    return sent


def _doc(policy: dict | None, body: str = EN, ai_use: str = "allowed") -> str:
    from app.knowledge import store

    store.create_collection("lit", shard="patents", kind="patent")
    meta = {"policy": policy} if policy else {}
    d = store.add_document("lit", [store.NewChunk(body[:200])], ext_id="us-1", body=body, title="Patent", meta=meta, ai_use=ai_use)
    return f"patents:{d['doc_id']}"


async def _collect(ref, start=0, end=None):
    from app.knowledge import doc_translate

    return [row async for row in doc_translate.translate_stream(ref, start, end, None)]


PROTECTED_OK = {"protected": True, "sensitivity": "confidential", "ai_use": "local_only", "local_llm": True, "cloud_llm": "no", "kind": "patent", "shard": "patents"}


def test_streams_chunks_saves_to_meta_and_second_time_skips_llm(monkeypatch):
    from app.knowledge import documents

    sent = _local(monkeypatch)
    ref = _doc(None)
    rows = asyncio.run(_collect(ref))
    chunks = [r for r in rows if "ja" in r]
    assert len(chunks) >= 2 and rows[-1] == {"done": True, "chunks": len(chunks)}
    assert [c["i"] for c in chunks] == list(range(1, len(chunks) + 1)) and all(c["model"] == "local-gguf" and c["at"] for c in chunks)
    assert len(sent) == len(chunks) and all(r.local_only for r in sent)
    meta = documents.get_document(ref)["meta"]["translations_ja"]
    assert len(meta) >= 1 and all(v["model"] == "local-gguf" for v in meta.values())
    again = asyncio.run(_collect(ref))
    assert len(sent) == len(chunks) and all(r["cached"] for r in again if "ja" in r)


def test_protected_doc_is_translated_locally_only(monkeypatch):
    sent = _local(monkeypatch)
    ref = _doc(PROTECTED_OK, ai_use="local_only")
    asyncio.run(_collect(ref, 0, 300))
    assert sent and all(r.local_only for r in sent)
    assert not any(r.base_url.startswith("https") for r in sent)


def test_policy_denies_when_sheet_says_no(monkeypatch):
    from app.knowledge import doc_translate

    _local(monkeypatch)
    from app.knowledge import policy_sheet

    # 判定シートの版の印のある決定（v2）だけが「保存済みの決定」として読まれる。印の無い手書きの値は列から読み替えられる
    ref = _doc({**PROTECTED_OK, "local_llm": False, "sheet": policy_sheet.SHEET_VERSION}, ai_use="local_only")
    with pytest.raises(doc_translate.DocTranslateError, match="利用条件"):
        asyncio.run(_collect(ref))
    ref2 = _doc_prohibited()
    with pytest.raises(doc_translate.DocTranslateError):
        asyncio.run(_collect(ref2))


def _doc_prohibited() -> str:
    from app.knowledge import store

    store.create_collection("std", shard="standards", kind="general")
    d = store.add_document("std", [store.NewChunk("x")], ext_id="s-1", body=EN, title="Std", ai_use="prohibited")
    return f"standards:{d['doc_id']}"


def test_range_errors_and_non_english(monkeypatch):
    from app.knowledge import doc_translate

    _local(monkeypatch)
    ref = _doc(None, body="これは日本語の文章です。" * 30)
    with pytest.raises(doc_translate.DocTranslateError, match="英語"):
        asyncio.run(_collect(ref))
    ref = _doc_en2()
    with pytest.raises(doc_translate.DocTranslateError, match="範囲"):
        asyncio.run(_collect(ref, 10_000_000, None))


def _doc_en2() -> str:
    from app.knowledge import store

    store.create_collection("lit2", shard="general", kind="general")
    d = store.add_document("lit2", [store.NewChunk(EN[:100])], ext_id="e-2", body=EN, title="T")
    return f"general:{d['doc_id']}"


def test_summary_is_remembered_and_rebuilt_when_source_changes(monkeypatch):
    from app.knowledge import doc_translate, documents

    sent = _local(monkeypatch)
    ref = _doc(None)
    a = asyncio.run(doc_translate.summarize(ref, 0, 500, None))
    b = asyncio.run(doc_translate.summarize(ref, 0, 500, None))
    assert a["cached"] is False and b["cached"] is True and len(sent) == 1 and b["model"] == "local-gguf"
    assert "0-500" in documents.get_document(ref)["meta"]["summaries_ja"]
    c = asyncio.run(doc_translate.summarize(ref, 0, 500, None, force=True))
    assert c["cached"] is False and len(sent) == 2


def test_sections_find_pages_and_headings():
    from app.knowledge import doc_translate

    text = "Abstract\n" + "a" * 60 + "\n\nClaims\n" + "b" * 60 + "\fSecond page " + "c" * 60
    labels = [s["label"] for s in doc_translate.sections(text)]
    assert "p.1" in labels and "p.2" in labels and "Abstract" in labels and "Claims" in labels


# ---- ニュース ----

def test_news_translate_order_cache_noesis_then_llm(client, monkeypatch):
    from app.news import hub_route, reader, translate
    from tests.test_news import add

    calls: list[list[str]] = []

    async def fake(texts):
        calls.append(list(texts))
        return {n: f"訳:{t[:10]}" for n, t in enumerate(texts, 1)}, "cpu-model"

    monkeypatch.setattr(reader, "translate_short", fake)
    hub_item = add("https://x.test/h", title="Hub headline in English", summary="s")
    from app.news import db as news_db
    from app.news.db import NewsItem

    with news_db.session() as db:
        db.get(NewsItem, hub_item).hub_id = 77
        db.commit()
    monkeypatch.setattr(hub_route, "read", lambda m, p, **kw: {"title_ja": "ハブの訳", "summary_ja": ""})
    rows = [{"text": "Hub headline in English", "item_id": hub_item, "field": "title"},
            {"text": "Plain English headline here"}, {"text": "日本語の見出しです"}]
    got = asyncio.run(translate.translate(rows, lookup_only=True))
    assert got[0]["ja"] == "ハブの訳" and got[0]["origin"] == "Noesis" and got[1]["ja"] == "" and calls == []
    got = asyncio.run(translate.translate(rows))
    assert got[1]["ja"].startswith("訳:") and got[1]["origin"] == "cpu-model" and got[2]["ja"] == "" and calls == [["Plain English headline here"]]
    again = asyncio.run(translate.translate(rows))
    assert again[1]["ja"] == got[1]["ja"] and len(calls) == 1


def test_is_english_counts_the_same_as_one_char_at_a_time():
    """目的: 英語かの判定を速い数え方にしても、1 字ずつ数えた結果と同じ。根拠: 2026-12-26 の計測で translate-info の大半がこの判定だった。
    対象: file:backend/app/knowledge/doc_translate.py"""
    import random
    import re

    from app.knowledge import doc_translate

    def slow(t: str) -> bool:
        letters, ja = len(re.findall(r"[A-Za-z]", t)), len(re.findall(r"[぀-ヿ一-鿿]", t))
        return letters >= 20 and letters > ja * 2

    rnd = random.Random(0)
    alphabet = "aZ9 .,\n-éあア漢。Ａ"
    for _ in range(3000):
        weights = [rnd.random() ** 3 for _ in alphabet]
        t = "".join(rnd.choices(alphabet, weights, k=rnd.randrange(0, 90)))
        assert doc_translate.is_english(t) == slow(t), t
