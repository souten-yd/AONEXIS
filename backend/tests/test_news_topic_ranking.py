"""目的: News の「話題のランキング」の読み取り（news/noesis_view.ranking・event_articles と /api/v1/news/noesis/ranking・events/{id}）の試験。外へ通信しない（hub_route.read を偽物に差し替える）。
  ①Noesis の GET /events/ranking へ並べ方・分野・期間・件数 20・offset をそのまま渡す（範囲外の並べ方・期間は既定に戻す）②非公開の行・壊れた行は落とし、URL は安全なものだけ
  ③出来事の記事の一覧は /events/{id} を読むだけ（書かない）④読めないときは ok=false と理由 ⑤ログインが要る。
評価: 偽物のハブに届いた要求（メソッド・道・引数）と、返した形を見る。
対象: file:backend/app/news/noesis_view.py, api:GET /news/noesis/ranking, api:GET /news/noesis/events/{event_id}
根拠: 2026-12-13 利用者「News の内容を読み切れない。上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソートして表示」。"""
from __future__ import annotations

import pytest

from app.news import hub_link, hub_route
from app.news import noesis_view as nv

RANK = {"items": [
    {"id": 7, "rep_id": 70, "title": "広い話題", "title_original": "wide", "summary": "要約", "n_articles": 6, "n_sources": 5, "has_primary": True, "first_at": "2026-12-12T01:00:00",
     "last_at": "2026-12-13T01:00:00", "url": "https://example.com/a", "source": "S", "field": {"id": "ai", "name": "AI", "color": "#6ea8ff"}, "entities": ["OpenAI"], "n_24h": 4, "n_prev_24h": 1},
    {"id": 8, "title": "秘", "sensitivity": "confidential", "n_articles": 2, "n_sources": 2},
    {"id": 9, "title": "悪い URL", "url": "javascript:alert(1)", "n_articles": 2, "n_sources": 2, "field": None},
    {"title": "id なし"}],
    "fields": [{"id": "ai", "name": "AI", "color": "#6ea8ff"}], "has_more": True}
EVENT = {"id": 7, "title": "広い話題", "summary": "まとめ", "n_articles": 2, "n_sources": 2, "first_at": "a", "last_at": "b",
         "articles": [{"id": 70, "title": "A", "source": "S", "published_at": "2026-12-12T01:00:00", "url": "https://example.com/a", "is_rep": True, "origin_label": "報道"},
                      {"id": 71, "title": "B", "source": "T", "published_at": "2026-12-12T02:00:00", "url": "ftp://bad", "sensitivity": "confidential"}]}


@pytest.fixture
def hub(monkeypatch):
    nv.reset()
    calls = []

    def read(method, path, **kw):
        calls.append((method, path, kw))
        reply = {"/events/ranking": RANK, "/events/7": EVENT}.get(path)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(hub_route, "read", read)
    monkeypatch.setattr(hub_route, "read_other_groups", lambda *a, **k: [])
    return calls


def test_ranking_passes_options_drops_private_and_bad_rows(hub):
    out = nv.ranking("sources", "ai", 30, 20)
    assert hub == [("GET", "/events/ranking", {"headers": nv.HEADERS, "timeout": nv.TIMEOUT, "params": {"sort": "sources", "days": 30, "limit": 20, "offset": 20, "field": "ai"}})]
    assert [r["id"] for r in out["items"]] == [7, 9] and out["items"][0]["field"]["name"] == "AI" and out["items"][1]["url"] == "" and out["has_more"] is True
    assert out["items"][0]["n_24h"] == 4 and out["fields"][0]["id"] == "ai"
    nv.ranking("bogus", "", 3)
    assert hub[-1][2]["params"] == {"sort": "size", "days": 7, "limit": 20, "offset": 0}      # 範囲外は既定へ・分野なしは渡さない
    assert all(m == "GET" for m, _, _ in hub)


def test_event_articles_reads_only_public_and_safe(hub):
    ev = nv.event_articles(7)["event"]
    assert [a["id"] for a in ev["articles"]] == [70] and ev["articles"][0]["is_rep"] and hub[0][1] == "/events/7"


def test_unavailable_and_api(admin_client, monkeypatch, hub):
    r = admin_client.get("/api/v1/news/noesis/ranking?sort=surge&days=1&field=ai").json()
    assert r["ok"] is True and r["sort"] == "surge" and hub[-1][2]["params"]["sort"] == "surge"
    assert admin_client.get("/api/v1/news/noesis/ranking?sort=zzz").status_code == 422
    assert admin_client.get("/api/v1/news/noesis/events/7").json()["ok"] is True

    def down(*a, **k):
        raise hub_link.HubError("届きません", 0)

    monkeypatch.setattr(hub_route, "read", down)
    assert admin_client.get("/api/v1/news/noesis/ranking").json()["reason"] == "unreachable"
    admin_client.cookies.clear()
    for path in ("ranking", "events/7"):
        assert admin_client.get(f"/api/v1/news/noesis/{path}").status_code == 401
