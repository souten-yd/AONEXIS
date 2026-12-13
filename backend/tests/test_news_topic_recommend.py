"""目的: 話題の「おすすめ」（news/topic_rank.py・GET /news/noesis/ranking?sort=recommend・POST /news/noesis/seen・prefs の関心の文）の試験。外へ通信しない（Noesis の読み・書きと埋め込みは偽物）。
  ①関心に近い出来事が上がる（点 = 重要度 ×（床 + 近さ））②同じ話は重複を除く（MMR）・1 つの分野が上限の 4 割を超えない（足りなければ越える）③1 日の上限 20 件で続きなし
  ④「なぜ今これか」の 1 行は点の内訳から（N 社・24 時間の伸び・一次情報・関心: ○○。LLM を使わない）⑤埋め込みが使えなければ重要度と文字の近さで出す
  ⑥読んだ記録（開いた出来事）が関心に効き、減衰する ⑦表示・開いたの記録は Noesis へ id と印だけ送る（題・関心の文は送らない）⑧関心の文の検査。
評価: 返った並び・why の文字・偽物のハブに届いた本文。
対象: file:backend/app/news/topic_rank.py, file:backend/app/news/prefs.py, api:GET /news/noesis/ranking, api:POST /news/noesis/seen
根拠: 2026-12-13 利用者「ようは読むべきニュースを抽出してほしい」（調査 ControlDeck-評価/2026-12-13-読むべきニュースの抽出/調査.md）・「語の表で切り替えない」。"""
from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from app.news import hub_link, noesis_view, prefs, topic_rank
from app.news.sources import ConfigError
from tests.conftest import CSRF_HEADERS

TOPICS = ["llm", "gpu", "game", "politics", "sport"]


async def fake_embed(texts):
    """語の入った分だけ立つ小さなベクトル（意味の近さの代わり）。"""
    out = []
    for t in texts:
        v = np.full(len(TOPICS) + 1, 0.05, dtype=np.float32)
        for i, k in enumerate(TOPICS):
            if k in t.lower():
                v[i] = 1.0
        v[-1] = (hash(t) % 7) / 100      # 同じ文なら同じ
        out.append(v)
    return out


def row(i, title, field, imp, sources=10, **kw):
    return {"id": i, "title": title, "title_original": "", "summary": "", "importance": imp, "parts": kw.get("parts", {}), "n_sources": sources, "n_24h": kw.get("n24", 0), "n_prev_24h": kw.get("p24", 0),
            "field": {"id": field, "name": field}}


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    topic_rank._vecs.clear()  # noqa: SLF001
    monkeypatch.setattr(topic_rank, "_reads_path", lambda: tmp_path / "reads.json")


def run(coro):
    return asyncio.run(coro)


def test_interest_lifts_related_and_why_line_comes_from_parts():
    rows = [row(1, "politics news a", "politics", 10, parts={}), row(2, "llm release", "tech", 6, sources=5, n24=20, p24=2, parts={"primary": 1.5}), row(3, "game trailer", "games", 8)]
    it = run(topic_rank.interest("llm と gpu。ゲーム以外", [], fake_embed))
    ivec, segs = it.vec, it.segs
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    out = topic_rank.rerank(rows, vecs, ivec, segs)
    assert out[0]["id"] == 2                      # 重要度は低いが関心に近い
    assert "5 社が報道" in out[0]["why"] and "24 時間で +18" in out[0]["why"] and "一次情報あり" in out[0]["why"]
    none = topic_rank.rerank(rows, vecs, None, [])
    assert [r["id"] for r in none] == [1, 3, 2] and "関心" not in none[0]["why"]      # 関心が無ければ重要度の順


def test_duplicates_removed_field_cap_and_daily_limit():
    rows = [row(i, f"politics story number {i}", "politics", 20 - i * 0.1) for i in range(30)] + [row(100 + i, f"game item {i}", "games", 5 - i * 0.1) for i in range(10)]
    rows.append(row(200, "politics story number 0", "politics", 19))      # 同じ題の別の出来事
    out = topic_rank.rerank(rows, None, None, [], limit=10)      # 文字の近さ（埋め込みなし）で試す
    assert len(out) == 10
    assert sum(1 for r in out if r["field"]["id"] == "politics") <= 4      # 分野の偏り（上限 10 件の 4 割）
    assert 200 not in [r["id"] for r in out]                                 # 同じ話は落とす
    few = topic_rank.rerank(rows[:3], None, None, [], limit=10)
    assert len(few) == 3                                                   # 足りなければ越える・あるだけ出す


def test_without_embeddings_falls_back_to_importance_and_char_similarity():
    rows = [row(1, "ローカル LLM の量子化が進む", "ai", 10), row(2, "ローカル LLM の量子化が進む（続報）", "ai", 9.5), row(3, "株価が反発した", "markets", 5)]
    out = topic_rank.rerank(rows, None, None, [], limit=2)
    assert [r["id"] for r in out] == [1, 3]


def test_reads_shift_interest_and_decay():
    texts = [("llm tuning guide", 1.0)]
    b = run(topic_rank.interest("game", [], fake_embed))
    base, n0 = b.vec, b.reads
    reads = [{"id": 1, "text": "llm tuning guide", "at": 1_000_000.0 - 3600}] * 40
    m = run(topic_rank.interest("game", reads, fake_embed, now=1_000_000.0))
    mixed, n = m.vec, m.reads
    llm = run(topic_rank.vectors(["llm"], fake_embed))[0]
    assert n == 40 and float(np.dot(mixed, llm)) > float(np.dot(base, llm)) and n0 == 0
    now = 1_000_000.0
    fresh_llm = [{"id": i, "text": "llm tuning guide", "at": now - 3600} for i in range(20)] + [{"id": 50 + i, "text": "game news", "at": now - 86400 * 200} for i in range(20)]
    fresh_game = [{"id": i, "text": "game news", "at": now - 3600} for i in range(20)] + [{"id": 50 + i, "text": "llm tuning guide", "at": now - 86400 * 200} for i in range(20)]
    a = run(topic_rank.interest("politics", fresh_llm, fake_embed, now=now)).vec
    b = run(topic_rank.interest("politics", fresh_game, fake_embed, now=now)).vec
    assert float(np.dot(a, llm)) > float(np.dot(b, llm))      # 古い記録は減衰して、最近の記録が効く
    del texts


def test_api_recommend_and_seen(admin_client, monkeypatch):
    base = {"items": [dict(row(i, f"llm topic {i}" if i % 2 else f"politics {i}", "ai" if i % 2 else "politics", 10 - i * 0.1), title_original="", summary="", rep_id=i, has_primary=False, first_at="", last_at="", url="", source="", entities=[])
                      for i in range(1, 31)], "fields": [{"id": "ai", "name": "AI", "color": ""}], "sort": "importance", "days": 1, "field": "", "has_more": True, "offset": 0}
    calls = []
    monkeypatch.setattr(noesis_view, "ranking", lambda *a, **k: (calls.append(a) or base))
    monkeypatch.setattr(topic_rank, "rag_embed", fake_embed)
    s = admin_client.put("/api/v1/news/prefs", json={"taste": {"interest_text": "llm"}}, headers=CSRF_HEADERS).json()
    assert s["taste"]["interest_text"] == "llm"
    r = admin_client.get("/api/v1/news/noesis/ranking?sort=recommend&days=1").json()
    assert r["ok"] and len(r["items"]) == 20 and r["has_more"] is False and r["interest"] == {"text": True, "reads": 0, "negatives": 0, "embedding": True}
    assert calls[0][0] == "importance" and calls[0][4] == 200 and r["items"][0]["title"].startswith("llm")      # Noesis へは重要度の上位 200 件を頼む・関心に近いものが先
    sent = []

    def post(method, path, **kw):
        sent.append((method, path, kw["json_body"]))
        return {"recorded": 2, "skipped": 0}

    monkeypatch.setattr(hub_link, "call", post)
    out = admin_client.post("/api/v1/news/noesis/seen", json={"items": [{"event_id": 5, "action": "view"}, {"event_id": 6, "action": "open", "text": "llm 秘密の題"}, {"article_id": 9, "action": "open"}, {"event_id": 7, "action": "like"}]}, headers=CSRF_HEADERS).json()
    assert out["ok"] and sent[0][:2] == ("POST", "/events/seen")
    assert sent[0][2] == {"items": [{"event_id": 5, "action": "view"}, {"event_id": 6, "action": "open"}, {"article_id": 9, "action": "open"}]}      # id と印だけ（題・text・like は送らない）
    assert "秘密" not in json.dumps(sent, ensure_ascii=False) and topic_rank.load_reads()[0]["text"] == "llm 秘密の題"      # 題は手元の関心の計算にだけ
    admin_client.cookies.clear()
    assert admin_client.get("/api/v1/news/noesis/ranking?sort=recommend").status_code == 401
    assert admin_client.post("/api/v1/news/noesis/seen", json={"items": []}, headers=CSRF_HEADERS).status_code == 401


def test_interest_text_validated():
    assert prefs.normalize({"taste": {"interest_text": "  ローカル LLM\n セキュリティ "}})["taste"]["interest_text"].startswith("ローカル")
    with pytest.raises(ConfigError):
        prefs.normalize({"taste": {"interest_text": "あ" * 1300}})
    assert prefs.normalize({})["taste"]["interest_text"] == ""


def test_negative_interest_lines_lower_the_score():
    """要らないもの（「要らない: ○○」の行）に近い出来事は点が下がる。書式は設定の文の約束（語の表ではなく、埋め込みの近さで割り引く）。"""
    want, neg = topic_rank.split_interest("llm と gpu\n要らない: game の告知、sport")
    assert want == "llm と gpu" and neg == ["game の告知", "sport"]
    rows = [row(1, "game trailer", "games", 10), row(2, "llm tips", "ai", 9)]
    it = run(topic_rank.interest("llm\n要らない: game", [], fake_embed))
    assert len(it.neg) == 1
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    plain = topic_rank.rerank(rows, vecs, None, [])
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, neg=it.neg)
    assert plain[0]["id"] == 1 and out[0]["id"] == 2 and out[0]["score"] > out[1]["score"]
