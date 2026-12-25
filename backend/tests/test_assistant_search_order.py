"""AI の文脈の検索（context.search_and_build）の並べ方の試験。

目的: AI アシスタント・Nexarch のリーダー・特許の AI 支援が使う検索が、Knowledge の画面の串刺し検索と同じ式（unified_search.score_pool）で
  並べ直されること。並べ直しは順番を変えるだけで、関所で外れた資料を戻したり、番号が一致した文書を下げたりしないこと。
根拠: 2026-12-26 利用者「検索の効率化」。同じ 53 問で、AI の道だけ MRR が 0.16 低かった（並べ直しが無かった）。直して R@5 0.73→0.85・MRR 0.60→0.70。
対象: file:backend/app/knowledge/context.py, file:backend/app/knowledge/unified_search.py, file:backend/app/knowledge/documents.py
"""
from __future__ import annotations

import asyncio
import shutil

import pytest

from app.config import data_dir

QUESTION = "放熱 フィン"


@pytest.fixture(autouse=True)
def corpus(monkeypatch):
    from app.knowledge import context, federated, store, unified_search as U

    shutil.rmtree(data_dir() / "knowledge", ignore_errors=True)
    store._schema_ready.clear()
    for cache in (U._embed_cache, U._result_cache, U._noesis_late):
        cache.clear()
    U._rows_cache.update(at=0.0, rows={}, stamp=None)

    async def no_vector(question):
        return None, ""

    monkeypatch.setattr(context, "query_vector", no_vector)
    monkeypatch.setattr(federated, "enabled", lambda: False)
    store.create_collection("pub", shard="general", sensitivity="public")
    store.create_collection("closed", shard="general", sensitivity="confidential")
    refs = {}
    for name, col, text, ai_use in (("many", "pub", "放熱 フィン 放熱 フィン 放熱 フィン", "allowed"), ("answer", "pub", "放熱 フィン の間隔の決め方の説明", "allowed"),
                                    ("third", "pub", "筐体の設計の全体の話。電源・配線・塗装・寸法・組み立ての順に述べ、終わりに放熱と フィン にも触れる", "allowed"),
                                    ("secret", "closed", "放熱 フィン の間隔の決め方", "local_only")):
        out = store.add_document(col, [store.NewChunk(text)], title=f"{name} の資料", body=text, ai_use=ai_use, sensitivity="public" if col == "pub" else "confidential")
        refs[name] = f"general:{out['doc_id']}"
    yield refs
    store._schema_ready.clear()


def _run(monkeypatch, best: str, **kw):
    """並べ直しの部品を、best を一番・third を次にするものへ差し替えて引く。(文書の並び, 並べ直しに渡った文)。"""
    from app.knowledge import context
    from app.workflows import research_tools

    seen: list[str] = []

    async def scores(question, texts, keep):
        seen.extend(texts)
        return [1.0 if best in t else 0.5 if "third" in t else 0.0 for t in texts]

    monkeypatch.setattr(research_tools, "rerank_scores", scores)
    built, _ = asyncio.run(context.search_and_build(kw.pop("question", QUESTION), budget_chars=20000, **kw))
    return [s["ref"] for s in built.sources], seen


@pytest.mark.parametrize("best", ["many", "answer"])
def test_reranker_decides_the_order(monkeypatch, corpus, best):
    refs, seen = _run(monkeypatch, best, consumer="cloud")
    assert refs[0] == corpus[best] and set(refs) == {corpus["many"], corpus["answer"], corpus["third"]}
    assert len(seen) == 3


def test_rerank_never_sees_or_returns_what_the_gate_removed(monkeypatch, corpus):
    refs, seen = _run(monkeypatch, "secret", consumer="cloud")
    assert corpus["secret"] not in refs and not any("secret" in t for t in seen)
    refs, _ = _run(monkeypatch, "secret", consumer="local", exclude_protected=True)
    assert corpus["secret"] not in refs


def test_exact_number_stays_first(monkeypatch, corpus):
    from app.knowledge import store

    std = store.add_document("pub", [store.NewChunk("静電気放電 放熱 フィン")], title="IEC 61000-4-2", body="静電気放電 放熱 フィン", ai_use="allowed", sensitivity="public")
    refs, seen = _run(monkeypatch, "answer", consumer="cloud", question="IEC 61000-4-2 放熱 フィン")
    assert refs[0] == f"general:{std['doc_id']}" and not any("61000" in t for t in seen)


def test_fulltext_only_does_not_call_the_reranker(monkeypatch, corpus):
    refs, seen = _run(monkeypatch, "answer", consumer="cloud", lexical_only=True)
    assert len(refs) == 3 and seen == []


def test_noesis_is_asked_while_the_local_search_runs(monkeypatch, corpus):
    """Noesis の答えを待つ時間を、手元の検索の時間に重ねる。番号は手元の資料の続きから振る。"""
    from app.knowledge import documents, unified_search as U

    started: list[str] = []
    real = documents.search_documents

    async def rows(question, **_):
        started.append("noesis")
        return [{"noesis_ref": "noesis:doc:1", "title": "外の資料", "excerpt": "放熱の話"}]

    def local(*args, **kwargs):
        started.append("local")
        return real(*args, **kwargs)

    monkeypatch.setattr(U, "noesis_rows", rows)
    monkeypatch.setattr(documents, "search_documents", local)
    from app.knowledge import context

    built, _ = asyncio.run(context.search_and_build(QUESTION, consumer="cloud", budget_chars=20000))
    assert started == ["noesis", "local"]
    assert [s["label"] for s in built.sources] == ["D1", "D2", "D3", "D4"] and built.sources[-1]["ref"] == "noesis:doc:1"
