"""目的: 話題の「おすすめ」（news/topic_rank.py・GET /news/noesis/ranking?sort=recommend・POST /news/noesis/seen・prefs の関心の文）の試験。外へ通信しない（Noesis の読み・書きと埋め込みは偽物）。
  ①関心に近い出来事が上がる（点 = 重要度 ×（床 + 近さ））②同じ話は重複を除く（MMR）・1 つの分野が上限の 4 割を超えない（足りなければ越える）③1 日の上限 20 件で続きなし
  ④「なぜ今これか」の 1 行は点の内訳から（N 社・24 時間の伸び・一次情報・関心: ○○。LLM を使わない）⑤埋め込みが使えなければ重要度と文字の近さで出す
  ⑥読んだ記録（開いた出来事）が関心に効き、減衰する ⑦表示・開いたの記録は Noesis へ id と印だけ送る（題・関心の文は送らない）⑧関心の文の検査
  ⑨2 つに分ける（あなたに＝関心との近さが閾値以上だけ・件数は可変で 0 件もある／世の中の大きな話題＝関心に関係なく重要度の上位 5 件・あなたにと重ならない）
  ⑩「要らない」の行のほうが近い出来事は「あなたに」から外す ⑪「関心: ○○」は最も近い関心の行の見出し（行が単位。括弧の中の「、」では切らない）。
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


YOU = {"you_min": 0.6, "dup_sim": 1.01}      # 試験の偽の埋め込みでの「あなたに」の閾値（本番は 0.74・bge-m3）。偽のベクトルは似すぎるので重複落としは切る（重複の試験だけ別に）


def ids(out, section):
    return [r["id"] for r in out if r["section"] == section]


def test_interest_lifts_related_and_why_line_comes_from_parts():
    rows = [row(1, "politics news a", "politics", 10, parts={}), row(2, "llm release", "tech", 6, sources=5, n24=20, p24=2, parts={"primary": 1.5}), row(3, "game trailer", "games", 8)]
    it = run(topic_rank.interest("llm と gpu。ゲーム以外", [], fake_embed))
    ivec, segs = it.vec, it.segs
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    out = topic_rank.rerank(rows, vecs, ivec, segs, tune=YOU)
    assert ids(out, "you") == [2]                  # 重要度は低いが関心に近いものだけが「あなたに」
    you = out[0]
    assert "5 社が報道" in you["why"] and "24 時間で +18" in you["why"] and "一次情報あり" in you["why"] and "関心: llm と gpu" in you["why"]
    assert ids(out, "big") == [1, 3]               # 大きな話題は関心に関係なく重要度の順・「あなたに」と重ならない
    assert all("関心" not in r["why"] for r in out if r["section"] == "big")
    none = topic_rank.rerank(rows, vecs, None, [])
    assert ids(none, "you") == [] and ids(none, "big") == [1, 3, 2] and "関心" not in none[0]["why"]      # 関心が無ければ「あなたに」は 0 件・大きな話題は重要度の順


def test_you_is_not_padded_when_few_match_and_big_is_five():
    rows = [row(i, f"politics story {i}", "politics", 20 - i) for i in range(1, 11)] + [row(50, "llm tuning", "tech", 3)]
    it = run(topic_rank.interest("llm", [], fake_embed))
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, tune=YOU)
    assert ids(out, "you") == [50]                  # 合うのは 1 件だけ。20 件まで埋めない
    assert ids(out, "big") == [1, 2, 3, 4, 5]       # 大きな話題は重要度の上位 5 件
    zero = topic_rank.rerank(rows[:10], vecs[:10], it.vec, it.segs, tune=YOU)
    assert ids(zero, "you") == [] and len(ids(zero, "big")) == 5      # 合うものが無い日は 0 件


def test_duplicates_removed_field_cap_and_daily_limit():
    """「あなたに」の中の重複除去・分野の枠・上限（偽の埋め込みで全部が関心に合うことにして調べる）。"""
    rows = [row(i, f"llm politics story number {i}", "politics", 20 - i * 0.1) for i in range(30)] + [row(100 + i, f"llm game item {i}", "games", 5 - i * 0.1) for i in range(10)]
    rows.append(row(200, "llm politics story number 0", "politics", 19))      # 同じ題の別の出来事
    it = run(topic_rank.interest("llm", [], fake_embed))
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, limit=10, tune={"you_min": 0.0, "dup_sim": 1.01})
    you = [r for r in out if r["section"] == "you"]
    assert len(you) == 10
    assert max(sum(1 for r in you[:8] if r["field"]["id"] == f) for f in ("politics", "games")) <= 4      # 分野の偏り（上限 10 件の 4 割。2 分野なので先頭 8 件は 4 件ずつ）
    few = topic_rank.rerank(rows[:3], vecs[:3], it.vec, it.segs, limit=10, tune={"you_min": 0.0, "dup_sim": 1.01})
    assert len(ids(few, "you")) == 3                                        # 足りなければ越える・あるだけ出す
    words = ["alpha reactor", "bravo harvest", "charlie summit", "delta tariff", "echo vaccine", "foxtrot election", "golf eclipse"]
    distinct = [row(i, w, "world", 20 - i) for i, w in enumerate(words)] + [row(99, "alpha reactor", "world", 19.5)]      # 99 は 0 と同じ題の別の出来事
    plain = topic_rank.rerank(distinct, None, None, [], limit=10)           # 埋め込みなし: 文字の近さで同じ話を落とす（大きな話題だけ）
    assert ids(plain, "you") == [] and ids(plain, "big") == [0, 1, 2, 3, 4]


def test_without_embeddings_falls_back_to_importance_and_char_similarity():
    rows = [row(1, "ローカル LLM の量子化が進む", "ai", 10), row(2, "ローカル LLM の量子化が進む！", "ai", 9.5), row(3, "株価が反発した", "markets", 5)]
    out = topic_rank.rerank(rows, None, None, [], limit=2)
    assert ids(out, "big") == [1, 3]      # 続報（同じ話）は大きな話題から落とす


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
    monkeypatch.setitem(topic_rank.TUNE, "you_min", 0.6)
    monkeypatch.setitem(topic_rank.TUNE, "dup_sim", 1.01)
    s = admin_client.put("/api/v1/news/prefs", json={"taste": {"interest_text": "llm"}}, headers=CSRF_HEADERS).json()
    assert s["taste"]["interest_text"] == "llm"
    r = admin_client.get("/api/v1/news/noesis/ranking?sort=recommend&days=1").json()
    assert r["ok"] and r["has_more"] is False and r["interest"] == {"text": True, "reads": 0, "negatives": 0, "embedding": True}
    assert r["counts"] == {"you": 15, "big": 5} and len(r["items"]) == 20 and [x["section"] for x in r["items"]] == ["you"] * 15 + ["big"] * 5      # llm の 15 件（上限 20 以下）＋ 大きな話題 5 件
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
    assert topic_rank.split_interest("llm\n要らない: ゲームの発表・株価（日足・週足）・芸能")[1] == ["ゲームの発表", "株価（日足・週足）", "芸能"]      # 括弧の中の「・」では切らない
    rows = [row(1, "game trailer", "games", 10), row(2, "llm tips", "ai", 9)]
    it = run(topic_rank.interest("llm\n要らない: game", [], fake_embed))
    assert len(it.neg) == 1
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    plain = topic_rank.rerank(rows, vecs, None, [])
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, neg=it.neg, tune=YOU)
    assert plain[0]["id"] == 1 and ids(out, "you") == [2]
    assert out[0]["score"] > [r for r in out if r["id"] == 1][0]["score"]


def test_closer_to_negative_than_interest_is_dropped_from_you():
    """要らない行との近さが関心の行との近さより大きい出来事は、閾値を超えていても「あなたに」へ入れない（点を下げるだけではない）。"""
    rows = [row(1, "game trailer", "games", 10), row(2, "llm tips", "ai", 9)]      # 1 は要らない（game）のほうに近い
    it = run(topic_rank.interest("llm\n要らない: game", [], fake_embed))
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    keep = topic_rank.rerank(rows, vecs, it.vec, it.segs, tune={"you_min": 0.0, "neg_margin": 5.0, "dup_sim": 1.01})
    assert ids(keep, "you") == [1, 2] or ids(keep, "you") == [2, 1]
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, neg=it.neg, tune={"you_min": 0.0, "neg_margin": 0.0, "dup_sim": 1.01})
    assert ids(out, "you") == [2] and 1 in ids(out, "big")      # 外れたものも、大きな話題には出うる


def test_why_label_is_the_closest_interest_line():
    """「関心: ○○」は、関心の文の行のうち最も近い行の見出し（括弧の前・「・」の区切りまで）。行の中の「、」の節も見出しの候補。"""
    text = "ローカル LLM の使い方・日本語の LLM（GGUF・量子化）\nAI の大きな動き（OpenAI、規制）\n組み込み機器（Raspberry Pi）、データセンターと電力"
    segs = topic_rank.interest_segments(text)
    assert segs[0].startswith("ローカル LLM") and "データセンターと電力" in segs and "組み込み機器（Raspberry Pi）、データセンターと電力" in segs
    assert not any(s == "規制）" or s == "OpenAI" for s in segs)      # 括弧の中の「、」では切らない
    assert topic_rank.segment_label(segs[0]) == "ローカル LLM の使い方"
    assert topic_rank.segment_label("パワーエレクトロニクス・モータ制御・ロボット・流体と電磁気のシミュレーション") == "パワーエレクトロニクス・モータ制御"
    one = topic_rank.interest_segments("llm と gpu（a、b）。ゲーム以外")      # 1 行だけなら括弧の外の「、」「。」で切る
    assert one == ["llm と gpu（a、b）", "ゲーム以外"]
    rows = [row(1, "gpu card", "tech", 5)]
    it = run(topic_rank.interest("llm の話\ngpu の話", [], fake_embed))
    vecs = run(topic_rank.vectors([topic_rank.row_text(r) for r in rows], fake_embed))
    out = topic_rank.rerank(rows, vecs, it.vec, it.segs, tune=YOU)
    assert out[0]["section"] == "you" and out[0]["why"].endswith("関心: gpu の話")
