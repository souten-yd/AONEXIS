"""News の画面を「Noesis の窓」にするための読み取り（2026-12-02 利用者「NEWS 画面も Noesis と協調できるように大改修して。地図とかも見たい」）。

News の画面（frontend/src/features/news/noesis/）が出す Noesis の中身を、ここ 1 か所で読む:
今週の流れ（/station）・見張りの物と変化と食い違い（/watch・/watch/changes・/watch/conflicts）・知識の地図（/things/map/overview）・
話題のランキング（/events/ranking）・出来事 1 件の記事（/events/{id}）・記事 1 件（/items/{id}）・物 1 件（/things/context と /entities/{id}）・検索（/retrieve/seeds）。

## 決まり
- **読むだけ**。通信の道は増やさない: 呼ぶのは常に `hub_route.read`（→ `hub_link.call`。ルートマップ ext-news-hub-link）。書く API・POST の副作用のある API は呼ばない
  （POST は Noesis が「読むだけ」と決めている /things/context・/retrieve/seeds の 2 つだけ）。
- **公開の区分だけ**: どの要求も confidential=false。応答の中の非公開の行（sensitivity が public でない）は落とす（noesis_tools.public_row と同じ判定）。
- **LLM・クラウドへは渡さない**: 画面に出すだけ。
- **つながっていない・遅い・写しが遅れている**ときは例外を画面へ投げず、`{"ok": False, "reason": ..., "message": ...}` を返す（画面は手元の記事で動き続ける）。
  状態は `status()`（hub_route.snapshot を、画面の 1 行にまとめる）。
- **地図は重い**（点 1 万・1.4MB 前後）: Noesis が付ける ETag を覚え、次からは If-None-Match で聞く（変わっていなければ Noesis は本文を送らない＝304）。
  こちらも gzip を 1 回だけ作って持ち、ブラウザへは ETag つきで返す（同じなら 304）。点・線は**そのまま**渡す（間引かない＝点の数は Noesis の画面と同じ）。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import threading
import time

from app.knowledge import noesis_tools
from app.news import hub_link, hub_route, sources

logger = logging.getLogger("control_deck.news.noesis_view")

HEADERS = noesis_tools.HEADERS
TIMEOUT = 8.0
MAP_TIMEOUT = 30.0            # 地図は初回だけ大きい（QNAP が計算して 1.4MB 前後を返す）
MAP_REVALIDATE_SECONDS = 20.0  # この間は Noesis へ聞き直さず手元の写しを返す（タブの切り替えのたびに聞かない）
SEARCH_LIMIT = 24
TIMELINE_MAX = 12
PUBLIC = "false"

_map_lock = threading.Lock()
_map_cache: dict[str, dict] = {}      # 読む先（つなぎ先の id か ""）→ {"etag": Noesis の ETag, "data": JSON の bytes, "gz": gzip, "tag": こちらの ETag, "at": 読んだ時刻, "nodes": 点の数}


class Unavailable(Exception):
    """Noesis から読めなかった（画面には理由と短い文を返す）。"""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason, self.message = reason, message


def _fail(exc: hub_link.HubError) -> Unavailable:
    if exc.status == 409:
        return Unavailable("not_linked", "Noesis とつながっていません")
    if exc.status in (401, 403):
        return Unavailable("denied", "Noesis が認証を断りました（設定でつなぎ直してください）")
    if exc.status in (404, 405):
        return Unavailable("unsupported", "この Noesis はまだその機能を持っていません（Noesis の更新が要ります）")
    if exc.status == 0:
        return Unavailable("unreachable", "Noesis に届きません")
    return Unavailable("error", exc.message[:200])


def _read(method: str, path: str, *, timeout: float = TIMEOUT, **kw):
    try:
        return hub_route.read(method, path, headers=HEADERS, timeout=timeout, **kw)
    except hub_link.HubError as exc:
        raise _fail(exc) from None


def guard(fn, *args, **kwargs) -> dict:
    """読めなかったときも 200 で理由を返す（画面は手元の記事で動き続ける）。"""
    try:
        return {"ok": True, **fn(*args, **kwargs)}
    except Unavailable as exc:
        return {"ok": False, "reason": exc.reason, "message": exc.message}


def _public(row: object) -> bool:
    return isinstance(row, dict) and noesis_tools.public_row(row)


def _s(value: object, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


# ---- つながりの状態（画面の札 1 つ） ----

def status() -> dict:
    """News の見出しの札: つながっているか・どこから読んでいるか・写しの遅れ・遅さ。hub_route.snapshot と同期の記録から作る（通信しない）。
    state: off（つないでいない）・unverified（指紋の確認待ち）・ok・lagging（写しが遅れていて正本を読んでいる）・slow（続けて遅い）・down（届かない）。"""
    links = hub_link.load_links()
    if not any(hub_link.linked(s) for s in links):
        return {"state": "off", "linked": False, "label": "Noesis 未接続", "detail": "設定 → ニュース → Noesis でつなぐと、変化・食い違い・地図が見られます", "links": [], "open_url": ""}
    if not any(hub_link.ready(s) for s in links):
        return {"state": "unverified", "linked": True, "label": "Noesis 確認待ち", "detail": "指紋の確認が済んでいません（設定 → ニュース → Noesis）", "links": [], "open_url": ""}
    snap = hub_route.snapshot()
    rows = []
    for row in snap["links"]:
        if not row["verified"] or row["group"] != "main":
            continue
        stat = row["stat"]
        rows.append({"id": row["id"], "name": row["name"] or row["url"], "url": row["url"], "role": row["role_label"], "machine": row["machine"], "is_primary": row["is_primary"],
                     "is_local": row["is_local"], "reachable": row["reachable"], "lag": row["lag"], "slow": stat["slow_streak"] >= hub_route.SLOW_STREAK,
                     "last_ms": stat["last_ms"] if stat["n"] else None, "reads_first": row["id"] == snap["read_first"]})
    primary = next((r for r in rows if r["is_primary"]), None)
    first = next((r for r in rows if r["reads_first"]), None) or primary or (rows[0] if rows else None)
    sync = hub_link.load()["sync"]
    down = [r for r in rows if r["reachable"] is False]
    lagging = [r for r in rows if r["lag"] is not None and r["lag"] > hub_route.LAG_MAX]
    def who(r: dict | None) -> str:
        """機械の名前（QNAP・Linux）を先に。つないだときの名前は 2 台とも「ControlDeck」のことがあり、区別が付かない（2026-12-02）。"""
        if r is None:
            return "—"
        m = r.get("machine") or ""
        return f"{m} の Noesis" if m else r["name"]

    if rows and len(down) == len(rows) or (len(rows) <= 1 and (sync.get("reachable") is False or int(sync.get("failures") or 0) >= 2)):
        state, label, detail = "down", "Noesis に届きません", "手元に同期した記事を出しています。変化・食い違い・地図は、つながると戻ります"
    elif lagging:
        state, label = "lagging", "写しが遅れています"
        detail = f"写し（{who(lagging[0])}）が正本より {lagging[0]['lag']:,} 件遅れているので、正本（{who(primary)}）を読んでいます"
    elif first is not None and first["slow"]:
        state, label, detail = "slow", "Noesis が遅いです", f"{who(first)} への読みが続けて遅いです（直近 {first['last_ms']:.0f} ms）。もう一方へも投げています"
    else:
        state, label = "ok", "Noesis"
        detail = f"{first['name']}（{first['role']}）から読んでいます" if first else "つながっています"
        if down:
            detail += f"。{down[0]['name']} には届いていません"
    return {"state": state, "linked": True, "label": label, "detail": detail, "links": rows, "read_from": first["name"] if first else "", "read_role": first["role"] if first else "",
            "read_reason": snap["read_reason"], "open_url": (first or {}).get("url", ""), "last_sync_at": sync.get("last_ok_at") or "", "sync_error": _s(sync.get("last_error"), 160)}


# ---- 今週の流れ（分野ごと） ----

def today() -> dict:
    """Noesis のニュースステーション（分野ごとの「今週の流れ」とトップのカード）。カードは分野ごとに 4 枚まで。"""
    reply = _read("GET", "/station")
    fields = []
    for f in (reply.get("fields") or []) if isinstance(reply, dict) else []:
        if not isinstance(f, dict):
            continue
        cards = []
        for c in [c for c in (f.get("cards") or []) if isinstance(c, dict)][:4]:      # 壊れた札は数に入れない
            ids = [int(i) for i in (c.get("article_ids") or []) if isinstance(i, int)]
            cards.append({"key": _s(c.get("key"), 80), "headline": _s(c.get("headline") or c.get("title"), 200), "summary": _s(c.get("summary"), 400), "date": _s(c.get("date"), 10),
                          "last_at": _s(c.get("last_at"), 40), "n_sources": int(c.get("n_sources") or 0), "n_articles": int(c.get("n_articles") or 0), "event_id": c.get("event_id"),
                          "has_primary": bool(c.get("has_primary")), "watched": bool(c.get("watched")), "source": _s(c.get("source"), 80), "article_id": ids[0] if ids else None,
                          "things": [{"id": int(t["id"]), "name": _s(t.get("name"), 80), "type": _s(t.get("type"), 20)} for t in (c.get("things") or [])[:4] if isinstance(t, dict) and t.get("id")]})
        if not cards and not f.get("flow"):
            continue
        fields.append({"id": _s(f.get("id"), 40), "name": _s(f.get("name"), 40), "color": _s(f.get("color"), 20), "flow": _s(f.get("flow"), 900), "cards": cards,
                       "generated_at": _s(f.get("generated_at"), 40), "fallback": bool(f.get("fallback"))})
    return {"week": _s(reply.get("week"), 10) if isinstance(reply, dict) else "", "fields": fields, "running": bool(isinstance(reply, dict) and reply.get("running"))}


# ---- 見張りの物・変化・食い違い ----

def _change_lines(item: dict) -> list[dict]:
    """変化 1 件ぶんを、画面の行（種類の札・文・日付・記事の id）に平らにする。"""
    out: list[dict] = []
    for p in item.get("change_points") or []:
        if isinstance(p, dict):
            out.append({"kind": "point", "text": _s(p.get("line"), 200), "at": "", "direction": p.get("direction") if p.get("direction") in ("up", "down") else ""})
    for m in item.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        prev = f"（前 {m['previous']:g}" + (f"・{m['pct']:+g}%" if isinstance(m.get("pct"), (int, float)) else "") + "）" if isinstance(m.get("previous"), (int, float)) else ""
        value = f"{m['value']:g}" if isinstance(m.get("value"), (int, float)) else _s(m.get("value"), 30)
        out.append({"kind": "metric", "text": _s(f"{m.get('metric') or '数値'}{'（' + str(m['cond']) + '）' if m.get('cond') else ''}: {value}{m.get('unit') or ''}{prev}", 200), "at": _s(m.get("at"), 10)})
    for v in item.get("versions") or []:
        if isinstance(v, dict):
            out.append({"kind": "version", "text": _s(f"{v.get('title') or ''} {v.get('version') or ''}", 200), "at": _s(v.get("at"), 10), "doc": v.get("doc")})
    for c in item.get("claims") or []:
        if isinstance(c, dict):
            out.append({"kind": "claim", "text": _s(c.get("text"), 200) + (f" = {_s(c.get('value'), 40)}" if c.get("value") else ""), "at": _s(c.get("at"), 10), "doc": c.get("doc"), "grounded": bool(c.get("grounded"))})
    for r in item.get("relations") or []:
        if isinstance(r, dict):
            out.append({"kind": "relation", "text": _s(f"{r.get('subject') or ''} → {r.get('object') or ''}（{r.get('type') or ''}）", 200), "at": _s(r.get("at"), 10)})
    for e in item.get("events") or []:
        if isinstance(e, dict):
            out.append({"kind": "event", "text": _s(e.get("title"), 200), "at": _s(e.get("last_at"), 10), "event_id": e.get("id"), "n_articles": int(e.get("n_articles") or 0)})
    return out


def watch() -> dict:
    """見張りの物ぜんぶの変化と食い違い。見張りの一覧を引く（thing を省く）ので、管理の権限の API だけが呼ぶ（noesis_watch と同じ扱い）。
    古い Noesis（食い違いの API が無い）でも変化は返し、conflicts_supported を False にする。"""
    listing = _read("GET", "/watch")
    changes = _read("GET", "/watch/changes", params={"format": "json", "confidential": PUBLIC})
    supported = True
    try:
        conflicts = hub_route.read("GET", "/watch/conflicts", headers=HEADERS, timeout=TIMEOUT, params={"format": "json", "confidential": PUBLIC})
    except hub_link.HubError as exc:
        if exc.status not in (404, 405):
            raise _fail(exc) from None
        conflicts, supported = {}, False
    conf_by: dict[int, dict] = {}
    for it in (conflicts.get("items") or []) if isinstance(conflicts, dict) else []:
        thing = it.get("thing") if isinstance(it, dict) else None
        if not _public(thing) or not thing.get("id"):
            continue
        groups = [{"metric": _s(g.get("metric") or g.get("kind") or "値", 60), "n": int(g.get("n") or len(g.get("entries") or [])), "last_at": _s(g.get("last_at"), 10),
                   "entries": [{"value": _s(e.get("value"), 60), "at": _s(e.get("at"), 10), "title": _s(e.get("title"), 100), "text": _s(e.get("text"), 120), "doc": e.get("doc")}
                               for e in (g.get("entries") or [])[:4] if isinstance(e, dict)]}
                  for g in (it.get("groups") or []) if isinstance(g, dict)]
        conf_by[int(thing["id"])] = {"groups": groups, "n_groups": int(it.get("n_groups") or len(groups))}
    things: dict[int, dict] = {}
    for w in (listing.get("items") or []) if isinstance(listing, dict) else []:
        ent = w.get("entity") if isinstance(w, dict) else None
        if _public(ent) and ent.get("id"):
            things[int(ent["id"])] = {"id": int(ent["id"]), "name": _s(ent.get("name"), 100), "type": _s(ent.get("type"), 20), "since": _s(w.get("seen_at") or w.get("created_at"), 40),
                                      "quiet": True, "lines": [], "conflicts": [], "n_conflicts": 0}
    for it in (changes.get("items") or []) if isinstance(changes, dict) else []:
        thing = it.get("thing") if isinstance(it, dict) else None
        if not _public(thing) or not thing.get("id"):
            continue
        row = things.setdefault(int(thing["id"]), {"id": int(thing["id"]), "name": _s(thing.get("name"), 100), "type": _s(thing.get("type"), 20), "since": "", "quiet": True, "lines": [], "conflicts": [], "n_conflicts": 0})
        row.update(since=_s(it.get("since"), 40) or row["since"], quiet=bool(it.get("quiet")), lines=_change_lines(it)[:12])
    for tid, c in conf_by.items():
        if tid in things:
            things[tid].update(conflicts=c["groups"], n_conflicts=c["n_groups"])
    rows = sorted(things.values(), key=lambda r: (-(r["n_conflicts"]), r["quiet"], -len(r["lines"]), r["name"]))
    return {"things": rows, "n_things": len(rows), "n_changed": sum(1 for r in rows if not r["quiet"]), "n_conflicts": sum(r["n_conflicts"] for r in rows),
            "conflicts_supported": supported, "generated_at": _s(changes.get("generated_at"), 40) if isinstance(changes, dict) else ""}


# ---- 話題のランキング（2026-12-13 利用者「上位人気もしくは記事が多い議題を 20 件ずつ、カテゴリなど指定に応じて再ソート」。Noesis の GET /events/ranking・LLM なし） ----

RANK_SORTS = ("size", "sources", "surge", "recent", "importance")
RANK_DAYS = (1, 7, 30)
RANK_LIMIT = 20


def ranking(sort: str = "size", field: str = "", days: int = 7, offset: int = 0, limit: int = RANK_LIMIT) -> dict:
    """出来事を並べ方（size 記事が多い・sources 出どころが多い・surge 直近 24 時間の伸び・recent 新しい・importance 重要度の点〔おすすめの元。上位 200 件まで〕）・分野（Noesis のステーションの分野 id）・期間で並べ直した上位。"""
    sort = sort if sort in RANK_SORTS else "size"
    days = days if days in RANK_DAYS else 7
    params = {"sort": sort, "days": days, "limit": max(1, min(int(limit), 200)), "offset": max(0, int(offset))}
    if field:
        params["field"] = _s(field, 30)
    reply = _read("GET", "/events/ranking", params=params)
    if not isinstance(reply, dict):
        raise Unavailable("error", "Noesis の返事の形が違います")
    rows = []
    for r in reply.get("items") or []:
        if not isinstance(r, dict) or not r.get("id") or not _public(r):
            continue
        f = r.get("field") if isinstance(r.get("field"), dict) else None
        rows.append({"id": int(r["id"]), "rep_id": int(r.get("rep_id") or 0), "title": _s(r.get("title"), 300), "title_original": _s(r.get("title_original"), 300), "summary": _s(r.get("summary"), 200),
                     "n_articles": int(r.get("n_articles") or 0), "n_sources": int(r.get("n_sources") or 0), "has_primary": bool(r.get("has_primary")),
                     "first_at": _s(r.get("first_at"), 40), "last_at": _s(r.get("last_at"), 40), "url": sources.safe_url(r.get("url")) or "", "source": _s(r.get("source"), 80),
                     "field": {"id": _s(f.get("id"), 30), "name": _s(f.get("name"), 40), "color": _s(f.get("color"), 20)} if f else None,
                     "entities": [_s(x, 40) for x in (r.get("entities") or [])[:3]],
                     "n_24h": int(r["n_24h"]) if r.get("n_24h") is not None else None, "n_prev_24h": int(r["n_prev_24h"]) if r.get("n_prev_24h") is not None else None,
                     "importance": float(r["importance"]) if isinstance(r.get("importance"), (int, float)) else None,
                     "parts": {str(k): float(v) for k, v in r["parts"].items() if isinstance(v, (int, float))} if isinstance(r.get("parts"), dict) else None})
    fields = [{"id": _s(f.get("id"), 30), "name": _s(f.get("name"), 40), "color": _s(f.get("color"), 20)} for f in (reply.get("fields") or []) if isinstance(f, dict) and f.get("id")]
    return {"items": rows, "fields": fields, "sort": sort, "days": days, "field": _s(field, 30), "has_more": bool(reply.get("has_more")), "offset": params["offset"]}


def seen(items: list[dict]) -> dict:
    """話題の画面で表示した・開いたを Noesis の news_actions へまとめて送る（POST /events/seen。つないだ鍵・1 回 100 件まで）。送るのは出来事・記事の id と view/open の印だけ（題・関心の文は送らない）。"""
    clean = []
    for r in items[:100]:
        if not isinstance(r, dict) or r.get("action") not in ("view", "open"):
            continue
        key = "event_id" if r.get("event_id") else "article_id" if r.get("article_id") else ""
        if key and isinstance(r[key], int) and r[key] > 0:
            clean.append({key: r[key], "action": r["action"]})
    if not clean:
        return {"recorded": 0, "skipped": 0}
    try:
        reply = hub_link.call("POST", "/events/seen", json_body={"items": clean}, timeout=TIMEOUT)
    except hub_link.HubError as exc:
        raise _fail(exc) from None
    return {"recorded": int(reply.get("recorded") or 0), "skipped": int(reply.get("skipped") or 0)} if isinstance(reply, dict) else {"recorded": 0, "skipped": 0}


def event_articles(event_id: int) -> dict:
    """出来事 1 件の記事の一覧（時刻順・最大 60）。行を押すと既存の記事の板が開く。"""
    ev = _read("GET", f"/events/{int(event_id)}")
    if not _public(ev):
        raise Unavailable("unsupported", "その出来事は見つかりません")
    arts = [{"id": int(a["id"]), "title": _s(a.get("title"), 300), "source": _s(a.get("source"), 80), "published_at": _s(a.get("published_at"), 40), "url": sources.safe_url(a.get("url")) or "",
             "is_rep": bool(a.get("is_rep")), "origin_label": _s(a.get("origin_label"), 30)}
            for a in (ev.get("articles") or [])[:60] if isinstance(a, dict) and a.get("id") and _public(a)]
    return {"event": {"id": int(ev.get("id") or event_id), "title": _s(ev.get("title"), 300), "summary": _s(ev.get("summary"), 600), "n_articles": int(ev.get("n_articles") or 0),
                      "n_sources": int(ev.get("n_sources") or 0), "first_at": _s(ev.get("first_at"), 40), "last_at": _s(ev.get("last_at"), 40), "articles": arts}}


# ---- 記事・物 ----

def item(article_id: int) -> dict:
    """記事 1 件（訳・原文・要点・関係する物・出来事）。本文は 6,000 字まで。"""
    it = _read("GET", f"/items/{int(article_id)}", params={"body": "true", "max_chars": 6000, "confidential": PUBLIC})
    if not _public(it):
        raise Unavailable("unsupported", "その記事は見つかりません")
    ents = [{"id": int(e["id"]), "name": _s(e.get("name"), 100), "type": _s(e.get("type"), 20)} for e in (it.get("entities") or [])[:12] if isinstance(e, dict) and e.get("id")]
    return {"item": {"id": int(it.get("id") or article_id), "title": _s(it.get("title"), 400), "title_ja": _s(it.get("title_ja"), 400), "url": sources.safe_url(it.get("url")) or "",
                     "source": _s(it.get("source"), 120), "kind": _s(it.get("kind"), 20), "published_at": _s(it.get("published_at"), 40), "lang": _s(it.get("lang"), 8),
                     "summary": str(it.get("summary") or "")[:2000], "summary_ja": str(it.get("summary_ja") or "")[:2000], "gist": str(it.get("gist") or "")[:800],
                     "body": str(it.get("body") or "")[:6000], "truncated": bool(it.get("truncated")), "topics": [_s(t, 40) for t in (it.get("topics") or [])[:10] if isinstance(t, str)],
                     "entities": ents, "events": [{"id": int(e["id"]), "title": _s(e.get("title"), 200)} for e in (it.get("events") or [])[:5] if isinstance(e, dict) and e.get("id")],
                     "claims": [{"id": c.get("id"), "text": _s(c.get("text"), 240)} for c in (it.get("claims") or [])[:8] if isinstance(c, dict)]}}


def thing(entity_id: int) -> dict:
    """物 1 件のカード（定義・関係・主張・数値・変化点）と、最近の記事（年表の頭）。"""
    reply = _read("POST", "/things/context", json_body={"ids": [int(entity_id)], "max_relations": 8, "max_facts": 6, "format": "json", "confidential": False})
    cards = [c for c in (reply.get("items") or []) if _public(c)] if isinstance(reply, dict) else []
    if not cards:
        raise Unavailable("unsupported", "その物は見つかりません")
    card = cards[0]
    relations = []
    for group, rows in (card.get("relations") or {}).items():
        label = noesis_tools._CARD_REL_LABEL.get(group, group)  # noqa: SLF001 - 道具と同じ言い方にする
        for r in (rows or [])[:8]:
            if isinstance(r, dict) and (r.get("id") or r.get("name")):
                relations.append({"group": label, "id": r.get("id"), "name": _s(r.get("name"), 100), "type": _s(r.get("type"), 20)})
            elif isinstance(r, str):
                relations.append({"group": label, "id": None, "name": _s(r, 100), "type": ""})
    timeline: list[dict] = []
    try:
        ent = hub_route.read("GET", f"/entities/{int(entity_id)}", headers=HEADERS, timeout=TIMEOUT)
        for t in (ent.get("timeline") or [])[:TIMELINE_MAX] if isinstance(ent, dict) else []:
            if isinstance(t, dict) and t.get("id"):
                timeline.append({"id": int(t["id"]), "title": _s(t.get("title"), 240), "source": _s(t.get("source"), 80), "published_at": _s(t.get("published_at"), 40)})
    except hub_link.HubError:      # 年表は飾り。読めなくてもカードは出す
        logger.debug("物の年表を読めませんでした", exc_info=True)
    facts = [_s(f.get("text") if isinstance(f, dict) else f, 240) for f in (card.get("facts") or [])[:6]]
    metrics = [_s(m.get("line") or m.get("text") or f"{m.get('metric', '')}: {m.get('value', '')}{m.get('unit', '')}" if isinstance(m, dict) else m, 200) for m in (card.get("metrics") or [])[:5]]
    return {"thing": {"id": int(card.get("id") or entity_id), "name": _s(card.get("name"), 100), "type": _s(card.get("type"), 20), "status": _s(card.get("status"), 20),
                      "definition": str(card.get("definition") or "")[:1200], "aliases": [_s(a, 60) for a in (card.get("aliases") or [])[:6]], "updated": _s(card.get("updated"), 40),
                      "source_count": int(card.get("source_count") or 0), "relations": relations[:24], "facts": [f for f in facts if f], "metrics": [m for m in metrics if m],
                      "change_points": [_s(p, 200) for p in (card.get("change_points") or [])[:4]], "open_questions": [_s(q, 200) for q in (card.get("open_questions") or [])[:3]],
                      "timeline": timeline}}


# ---- 検索（出どころの札つき） ----

def search(query: str, limit: int = SEARCH_LIMIT) -> dict:
    """Noesis を探す（道具 noesis_search と同じ道 POST /retrieve/seeds）。行ごとに出どころ（どの Noesis か）と種類（記事・物・出来事）を付ける。別の組の Noesis も並べる。"""
    query = " ".join(str(query or "").split())[:200]
    if not query:
        return {"rows": [], "sources": []}
    body = {"q": query, "kinds": ["document", "entity", "event"], "limit": max(1, min(int(limit), 40)), "confidential": False, "budget_ms": 3000}
    started = time.monotonic()
    snap = hub_route.snapshot()
    names = {r["id"]: (r["name"] or r["url"]) for r in snap["links"]}
    main = names.get(snap["read_first"]) or names.get(snap["write_to"]) or "Noesis"
    rows = _seed_rows(_read("POST", "/retrieve/seeds", json_body=body), main)
    sources = [main]
    for link, other, failure in hub_route.read_other_groups("POST", "/retrieve/seeds", json_body=body, headers=HEADERS, timeout=TIMEOUT):
        if failure is None and isinstance(other, dict):
            label = link.get("name") or link.get("url") or "Noesis"
            rows += _seed_rows(other, label, link["id"])
            sources.append(label)
    rows.sort(key=lambda r: -r["score"])
    return {"rows": rows[:limit], "sources": sources, "elapsed_ms": round((time.monotonic() - started) * 1000, 1)}


def _seed_rows(reply: object, origin: str, link_id: str = "") -> list[dict]:
    out = []
    for it in (reply.get("items") or []) if isinstance(reply, dict) else []:
        if not _public(it):
            continue
        kind, score = it.get("kind"), float(it.get("score") or 0)
        base = {"origin": origin, "link": link_id, "score": score}
        if kind == "document" and (it.get("article_id") or it.get("id")):
            out.append({**base, "kind": "article", "id": int(it.get("article_id") or 0), "doc": it.get("id"), "title": _s(it.get("title") or it.get("text"), 200), "source": _s(it.get("source"), 80),
                        "date": _s(it.get("published_at"), 10), "point": _s(it.get("snippet") or it.get("text") or it.get("summary"), 220)})
        elif kind == "entity" and it.get("id"):
            out.append({**base, "kind": "thing", "id": int(it["id"]), "title": _s(it.get("name") or it.get("text"), 120), "source": _s(it.get("type"), 20), "date": _s(it.get("last_seen"), 10),
                        "point": f"記事 {int(it.get('article_count') or 0)} 件"})
        elif kind == "event" and it.get("id"):
            out.append({**base, "kind": "event", "id": int(it["id"]), "title": _s(it.get("title") or it.get("text"), 200), "source": "", "date": _s(it.get("last_at") or it.get("published_at"), 10),
                        "point": f"記事 {int(it.get('n_articles') or 0)}・出どころ {int(it.get('n_sources') or 0)}"})
    return out


# ---- 知識の地図（重い。ETag と gzip を持つ） ----

def map_overview(if_none_match: str = "", accept_gzip: bool = True) -> tuple[int, bytes, dict]:
    """Noesis の全体の地図（GET /things/map/overview）を**そのまま**返す（点・線を間引かない）。返すのは (HTTP の状態, 本文, ヘッダ)。
    手元に写しがあれば If-None-Match で聞き（変わっていなければ Noesis は本文を送らない）、ブラウザにも ETag で 304 を返す。
    Noesis に届かないときは、手元の写しがあればそれを返す（X-Noesis-Stale: 1）。無ければ Unavailable。"""
    with _map_lock:
        kept = _map_cache.get("main")
        fresh = kept is not None and time.monotonic() - kept["at"] < MAP_REVALIDATE_SECONDS
    stale = False
    if not fresh:
        head = dict(HEADERS)
        if kept is not None and kept["etag"]:
            head["If-None-Match"] = kept["etag"]
        try:
            response = hub_route.read("GET", "/things/map/overview", headers=head, timeout=MAP_TIMEOUT, raw=True, hedge=False)
            data = response.content
            kept = {"etag": response.headers.get("etag", ""), "data": data, "gz": gzip.compress(data, 6, mtime=0), "tag": '"' + hashlib.sha256(data).hexdigest()[:32] + '"',
                    "at": time.monotonic(), "nodes": _count_nodes(data)}
            with _map_lock:
                _map_cache["main"] = kept
        except hub_link.HubError as exc:
            if exc.status == 304 and kept is not None:      # 変わっていない: 手元の写しをそのまま使う（hub_link は 3xx を HubError にする）
                kept["at"] = time.monotonic()
            elif kept is not None and exc.status not in (401, 403, 409):
                stale = True                                 # 届かない・遅い: 手元の写しで見せる
            else:
                raise _fail(exc) from None
    assert kept is not None
    headers = {"ETag": kept["tag"], "Cache-Control": "private, no-cache", "Vary": "Accept-Encoding", "X-Noesis-Nodes": str(kept["nodes"])}
    if stale:
        headers["X-Noesis-Stale"] = "1"
    if if_none_match and kept["tag"] in [t.strip() for t in if_none_match.split(",")]:
        return 304, b"", headers
    if accept_gzip:
        return 200, kept["gz"], {**headers, "Content-Encoding": "gzip"}
    return 200, kept["data"], headers


def _count_nodes(data: bytes) -> int:
    try:
        return len(json.loads(data).get("nodes") or [])
    except (ValueError, AttributeError):
        return 0


# ---- 知識グラフの周り（コンパニオン機器の地図が使う。読むだけ・公開の区分だけ） ----

GRAPH_LIMIT = 40


def graph_neighbors(entity_id: int, limit: int = GRAPH_LIMIT) -> dict:
    """物 1 つの 1 段の周り（POST /graph/neighbors。Noesis が読むだけと決めた API）。中心・近い物・辺（非公開は落とす）。"""
    reply = _read("POST", "/graph/neighbors", json_body={"ids": [int(entity_id)], "depth": 1, "limit": max(1, min(int(limit), 200)), "order": "weight", "confidential": False})
    seeds = [n for n in (reply.get("seeds") or []) if _public(n)] if isinstance(reply, dict) else []
    if not seeds:
        raise Unavailable("unsupported", "その物は見つかりません")
    nodes, edges = {}, []
    for level in (reply.get("levels") or []):
        for n in level.get("nodes") or []:
            if _public(n) and n.get("id"):
                nodes[int(n["id"])] = {"id": int(n["id"]), "name": _s(n.get("name"), 100), "type": _s(n.get("type"), 20), "article_count": int(n.get("article_count") or 0)}
        edges += [e for e in (level.get("edges") or []) if _public(e)]
    c = seeds[0]
    return {"center": {"id": int(c["id"]), "name": _s(c.get("name"), 100), "type": _s(c.get("type"), 20), "article_count": int(c.get("article_count") or 0)},
            "nodes": list(nodes.values()), "edges": [{"source": int(e["source"]), "target": int(e["target"]), "type": _s(e.get("type"), 20), "confidence": float(e.get("confidence") or 0),
                                                      "evidence_count": int(e.get("evidence_count") or 0)} for e in edges if e.get("source") and e.get("target")]}


def graph_seeds(limit: int = 12) -> list[dict]:
    """地図の入り口の候補（関係をもつ物のうち記事の多い順。GET /graph/seeds）。"""
    reply = _read("GET", "/graph/seeds", params={"limit": max(1, min(int(limit), 200)), "confidential": "false"})
    return [{"id": int(n["id"]), "name": _s(n.get("name"), 100), "type": _s(n.get("type"), 20)} for n in (reply.get("items") or []) if _public(n) and n.get("id")] if isinstance(reply, dict) else []


def find_thing(name: str) -> dict | None:
    """名前から物を 1 つ探す（POST /retrieve/seeds の物だけ。名前が完全に合うものを先に）。"""
    name = _s(name, 100)
    if not name:
        return None
    reply = _read("POST", "/retrieve/seeds", json_body={"q": name, "kinds": ["entity"], "limit": 8, "confidential": False, "budget_ms": 3000})
    rows = [r for r in _seed_rows(reply, "") if r["kind"] == "thing"]
    if not rows:
        return None
    pick = next((r for r in rows if r["title"].casefold() == name.casefold()), rows[0])
    return {"id": pick["id"], "name": pick["title"], "type": pick["source"]}


def reset() -> None:
    """試験用: 地図の写しを捨てる。"""
    with _map_lock:
        _map_cache.clear()
