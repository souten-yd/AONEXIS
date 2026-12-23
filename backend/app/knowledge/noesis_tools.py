"""AI アシスタント（MCP）が Noesis（ハブ）を使う道具 3 本の中身: noesis_search・noesis_read・noesis_changes。

2026-12-01 調査（~/ControlDeck-評価/2026-12-01-Noesis活用と足りない機能の調査.md の案 A・H）: 旧 `control_deck.news_knowledge` は窓口 1 本で、返すのが
「カードの文＋記事の題」だけ。記事の id・URL・本文が無く、続きを掘れなかった。Anthropic の道具設計の指針どおり「見つける → 開く → 変化を見る」の少数の道具に直した
（旧道具はここへ吸収して消した＝同じ機能に別ルートを作らない）。

- `noesis_search`: 問い（・種類・期間・件数）→ 短い一覧。各行に ref（記事 d<id>・物 t<id>・出来事 e<id>）・日付・出どころ・題・1 行の要点。ハブの `/retrieve/seeds`（1 回）。
- `noesis_read`: ref → 中身。記事はハブの `GET /items/{id}`、物は `/things/context`、出来事は `/events/{id}`。`detail=concise|detailed` で長さを変える。
- `noesis_changes`: 物か語 → 変化（`/watch/changes`）と食い違い（`/watch/conflicts`。段 2・2026-12-02）。`view=changes|conflicts|all`（既定 all）。`metric`・`cond` を渡すと条件つきの数値（`/metrics/compare`。条件違いは平均しない）も。
  食い違い = 同じ物・同じ指標で近い時期に別の出どころの文書が別の値を述べたもの（Noesis の規則 kg.history・LLM なし）。件数＋最大 5 行で返し、どちらが正しいかは言わない。

守る資料（AGENTS.md「守るデータ」・案 H）: MCP の相手のモデルは分からない（cloud とみなす）ので、3 本とも **公開の区分だけ**（`confidential: false`）。
見張り（`/watch` の一覧）・好み・調査の記録（`/research`）・金庫の分野は **出さない**（次の段で「ローカル LLM のときだけ」を作る）。`noesis_changes` は必ず物を指定して呼び、
見張りの一覧を引かない。返す前に、行ごとに区分を見て（public 以外は落とす）`access_gate.is_protected_doc` を通す。ハブへは読む API だけ・LAN（hub_link.call）。
エラーは例外にせず `{"is_error": true, "error", "fix"}`（MCP の橋は HTTP エラーを握りつぶすので、直せる文を本文で返す）。
"""
from __future__ import annotations

import logging
import math
import re
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from app.knowledge import access_gate, protection
from app.news import hub_link, hub_route

logger = logging.getLogger("control_deck.knowledge.noesis_tools")

SEARCH_TOOL, READ_TOOL, CHANGES_TOOL = "control_deck.noesis_search", "control_deck.noesis_read", "control_deck.noesis_changes"
TOOLS = (SEARCH_TOOL, READ_TOOL, CHANGES_TOOL)

HEADERS = {"X-Requested-With": "Noesis"}
KINDS = ("article", "thing", "event", "doc")      # doc = 知識の分野の文書（公開の特許・規格・一般。2026-12-02。ref は k:<分野>/<id>）
_SEED_KIND = {"article": "document", "thing": "entity", "event": "event"}      # doc は /retrieve/seeds ではなく POST /knowledge/search
REF_RE = re.compile(r"^([dtea])(\d{1,9})$")
DOC_REF_RE = re.compile(r"^k:([a-z][a-z0-9_]{1,30})/(\d{1,9})$")
_REF_PREFIX = {"article": "d", "thing": "t", "event": "e"}
LIMIT_DEFAULT, LIMIT_MAX = 8, 20
SEARCH_CHARS_MAX = 3_000
READ_CHARS = {"concise": 2_500, "detailed": 8_000}
BODY_CHARS = {"concise": 0, "detailed": 4_000}
CHANGES_CHARS_MAX = 4_000
NUMBERS_CHARS_MAX = 1_500
CONFLICT_LINES = 5          # 食い違いの行の上限（組ごとに 1 行）
CONFLICT_LINE_CHARS = 220
VIEWS = ("all", "changes", "conflicts")
CALL_TIMEOUT = 8.0
_CARD_REL_LABEL = {"upper": "上位", "lower": "下位", "peers": "仲間", "uses": "使う", "used_by": "使われる", "replaces": "置き換える", "replaced_by": "置き換えられる",
                   "contradicts": "矛盾", "other": "その他"}
_SEED_NAME_VIAS = ("name_exact", "alias_exact", "in_query")
_REL_RE = re.compile(r"^(\d{1,4})([dhw])$")


_ARTICLE_IDS: "OrderedDict[tuple[str, int], int]" = OrderedDict()      # d<文書 id> → 記事 id（ハブの GET /items/{記事 id} は記事の id で読む。検索の結果が持つ article_id を覚える）
_ARTICLE_IDS_MAX = 4000


def _remember(doc_id: int, article_id: object, source: str = "") -> None:
    try:
        aid = int(article_id)
    except (TypeError, ValueError):
        return
    _ARTICLE_IDS[(source, doc_id)] = aid
    _ARTICLE_IDS.move_to_end((source, doc_id))
    while len(_ARTICLE_IDS) > _ARTICLE_IDS_MAX:
        _ARTICLE_IDS.popitem(last=False)


class ToolInputError(Exception):
    """入力の誤り。直し方を含む文で返す（道具の本文に載せる）。"""

    def __init__(self, error: str, fix: str) -> None:
        super().__init__(error)
        self.error, self.fix = error, fix


def error_result(error: str, fix: str) -> dict:
    return {"is_error": True, "error": error, "fix": fix}


def _hub(method: str, path: str, *, source: str | None = None, **kwargs):
    # 読むだけ: 近い方（手元の写し）を既定に、遅いときだけ両方へ（news/hub_route.read）。hub_link.call は呼び出しのたびに引く（試験はこれを偽物のハブに差し替える）
    return hub_route.read(method, path, source=source, headers=HEADERS, timeout=CALL_TIMEOUT, **kwargs)


def _clip(text: object, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


def _day(value: object) -> str:
    return str(value or "")[:10]


def public_row(row: dict) -> bool:
    """公開だけ通す。区分が public でない・守る資料の検査（protection）に引っかかる行は落とす。区分の欄が無い行（物のカードなど）は公開として扱う（ハブは confidential:false で答える）。"""
    sensitivity = str(row.get("sensitivity") or "public")
    if sensitivity != "public":
        return False
    return not access_gate.is_protected_doc({"sensitivity": sensitivity, "ai_use": str(row.get("ai_use") or "allowed")})


# ---- 入力の読み取り ----

def parse_when(value: object, name: str) -> datetime | None:
    """期間の指定。`7d`・`12h`・`2w`（今から遡る）・日付・ISO の日時。空は None。読めなければ ToolInputError（正しい例つき）。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    now = datetime.now(timezone.utc)
    m = _REL_RE.fullmatch(raw)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return now - (timedelta(hours=n) if unit == "h" else timedelta(days=n * (7 if unit == "w" else 1)))
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ToolInputError(f"{name} を読めません: {raw!r}", f"{name} は 7d（7 日前から）・12h・2w・2026-11-20・2026-11-20T00:00:00Z のどれかで渡してください") from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def split_source(ref: object) -> tuple[str, str]:
    """別の組の Noesis の ref（n-xxxxxxxx:d123）を (つなぎ先 id, d123) に分ける。無ければ ("", ref)。"""
    text = str(ref or "").strip()
    head, sep, tail = text.partition(":")
    return (head, tail) if sep and re.fullmatch(r"n-[0-9a-f]{8}", head) else ("", text)


def parse_ref(ref: object) -> tuple[str, int]:
    text = str(ref or "").strip()
    m = REF_RE.fullmatch(text.lower())
    if not m:
        raise ToolInputError(f"ref の形が違います: {text!r}", "ref は noesis_search が返す d123（記事）・t45（物）・e6（出来事）の形（a45 は noesis_read の出来事に出る記事）。例: d12345。まず noesis_search で探してください")
    return m.group(1), int(m.group(2))


# ---- noesis_search ----

def _snippet(item: dict) -> str:
    """一致した所の抜粋。題と同じ文なら出さない（行が長くなるだけ）。"""
    snippet = _clip((item.get("position") or {}).get("snippet") or "", 90)
    title = _clip(item.get("title"), 90)
    return "" if not snippet or title.startswith(snippet[:30]) or snippet.startswith(title[:30]) else snippet


def _search_rows(items: list[dict], kinds: tuple[str, ...], limit: int, source: str = "") -> tuple[list[dict], int]:
    """種の候補（種類ごと・点数の大きい順）→ 表示の行。主張は根拠の記事の行の「要点」にする（記事の行が無ければ主張から作る）。非公開の行は落として数える。"""
    rows: list[dict] = []
    seen_refs: dict[str, dict] = {}
    withheld = 0
    claims = []
    for it in items:
        if not public_row(it):
            withheld += 1
            continue
        kind = it.get("kind")
        if kind == "claim":
            claims.append(it)
            continue
        if kind == "document" and (it.get("id") or it.get("article_id")):
            if it.get("id"):
                _remember(int(it["id"]), it.get("article_id"), source)
            row = {"ref": f"d{int(it['id'])}" if it.get("id") else f"a{int(it['article_id'])}", "kind": "article", "date": _day(it.get("published_at")), "source": str(it.get("source") or ""), "title": _clip(it.get("title"), 140),
                   "point": _snippet(it), "score": float(it.get("score") or 0)}
        elif kind == "entity" and it.get("id"):
            row = {"ref": f"t{int(it['id'])}", "kind": "thing", "date": _day(it.get("last_seen")), "source": "", "title": _clip(it.get("name"), 100),
                   "point": f"{it.get('type', '')}・記事 {int(it.get('article_count') or 0)} 件", "score": float(it.get("score") or 0)}
        elif kind == "event" and it.get("id"):
            row = {"ref": f"e{int(it['id'])}", "kind": "event", "date": _day(it.get("last_at") or it.get("published_at")), "source": "", "title": _clip(it.get("title"), 140),
                   "point": f"記事 {int(it.get('n_articles') or 0)}・出どころ {int(it.get('n_sources') or 0)}" + ("・一次情報あり" if it.get("has_primary") else ""),
                   "score": float(it.get("score") or 0)}
        else:
            continue
        rows.append(row)
        seen_refs[row["ref"]] = row
    if "article" in kinds:
        for it in claims:
            doc = next((d for d in it.get("documents") or [] if d.get("id")), None)
            if doc is None:
                continue
            ref = f"d{int(doc['id'])}"
            if len(it.get("documents") or []) == 1:
                _remember(int(doc["id"]), it.get("article_id"), source)
            text = _clip(it.get("text"), 110)
            if ref in seen_refs:
                seen_refs[ref]["point"] = text      # 主張は記事の「1 行の要点」に使う（スニペットより意味が通る）
            else:
                row = {"ref": ref, "kind": "article", "date": _day(doc.get("published_at")), "source": str(doc.get("source") or ""), "title": _clip(doc.get("title"), 140),
                       "point": text, "score": float(it.get("score") or 0) * 0.9}
                rows.append(row)
                seen_refs[ref] = row
    per = max(2, math.ceil(limit / max(1, len(kinds))))
    picked: list[dict] = []
    count: dict[str, int] = {}
    for row in sorted(rows, key=lambda r: (-r["score"], r["ref"])):
        if count.get(row["kind"], 0) >= per:
            continue
        count[row["kind"]] = count.get(row["kind"], 0) + 1
        picked.append(row)
    if source:      # 別の組の Noesis の行は ref の頭に出どころを付ける（noesis_read・noesis_changes がその Noesis へ読みに行く）
        for row in picked:
            row["ref"] = f"{source}:{row['ref']}"
    return picked[:limit], withheld


_RUN = re.compile(r"[一-龥々]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9][A-Za-z0-9.\-]*")
_TERM_KEEP = 8
_TERMS_MAX = 8


def doc_terms(query: str) -> str:
    """知識の分野の検索へ渡す語。Noesis は問いを空白で区切って語ごとに引く（日本語の 1 文は 1 語＝文ごと隣り合う必要があり当たらない）ので、
    空白の無い長い日本語は、漢字・カタカナ・英数字の連なりに分けて渡す（短い語はそのまま）。助詞などの平仮名は落ちる。"""
    out: list[str] = []
    for tok in " ".join(str(query or "").split()).split(" "):
        for t in ([tok] if len(tok) <= _TERM_KEEP else _RUN.findall(tok)):
            if t and t not in out:
                out.append(t)
    return " ".join(out[:_TERMS_MAX]) or str(query or "")[:200]


def doc_visible(d: dict, consumer: str = "cloud") -> bool:
    """Noesis の文書の行を consumer に渡してよいか。cloud（MCP・クラウドのモデル）は公開・AI 利用可だけ（今までどおり）。
    human（画面）・local（手元の LLM だけが読む道）は、公開の分野の ai_use=local_only（非営利の公開講座など。家の中だけ）も通す。
    区分が public でないものは誰にも通さない（Noesis の金庫は連携の鍵の範囲の外で、ここへは来ない）。prohibited は human だけ（2026-12-20）。
    根拠: documents.allowed_for と同じ consumer の決まり・2026-12-13 利用者「講座は推奨から順に全部入れて」（入れた講座を家の中の道で引けるように）。"""
    # 区分は公開の行だけ（Noesis の金庫は連携の鍵の範囲の外）。出してよいかは資料の関所 access_gate の 1 か所（2026-12-20）
    doc = {"sensitivity": str(d.get("sensitivity") or "public"), "ai_use": str(d.get("ai_use") or "allowed"), "collection": ""}
    return doc["sensitivity"] == "public" and access_gate.allowed(doc, consumer)


def interleave_by_shard(hits: list) -> list:
    """Noesis の /knowledge/search は分野ごとの順位を分野の順（一般→論文→…→ソフトウェア→技術）につないで返す。分野をまたぐ並びは関連の順ではないので、
    各分野の 1 位・2 位…を交互に並べ直す（後ろの分野が頭の数件から毎回落ちない）。2026-12-13: 技術の分野の講座が、ソフトウェアの 20 件の後ろで切られていた。"""
    groups: dict[str, list] = {}
    for h in hits:
        groups.setdefault(str(h.get("shard") or "") if isinstance(h, dict) else "", []).append(h)
    out: list = []
    for rank in range(max((len(g) for g in groups.values()), default=0)):
        out += [g[rank] for g in groups.values() if rank < len(g)]
    return out


def doc_rows(query: str, limit: int, *, deep: bool = True, consumer: str = "cloud") -> tuple[list[dict], int]:
    """知識の分野（公開の特許・規格・一般・論文…）の文書を探す（Noesis の POST /knowledge/search。公開の範囲だけ）。(行, 落とした数)。
    行は ref=k:<分野>/<id>・ident（識別子。ControlDeck の移行は controldeck:…）・分野・点数（順位から。この検索は点数を返さない）・ai_use。
    consumer（既定 cloud）で通す範囲が変わる（doc_visible）。"""
    reply = _hub("POST", "/knowledge/search", json_body={"q": doc_terms(query)[:200], "deep": deep, "limit": max(1, min(int(limit), 50))})
    rows, withheld = [], 0
    for i, hit in enumerate(interleave_by_shard(reply.get("hits") or [])):
        d = hit.get("doc") if isinstance(hit, dict) else None
        if not isinstance(d, dict) or not d.get("id") or not hit.get("shard"):
            continue
        if not doc_visible(d, consumer):
            withheld += 1
            continue
        snippet = _clip(hit.get("snippet") or d.get("abstract") or "", 110)
        rows.append({"ref": f"k:{hit['shard']}/{int(d['id'])}", "kind": "doc", "date": _day(d.get("published_at")), "source": str(hit["shard"]), "title": _clip(d.get("title"), 140),
                     "point": snippet if snippet and not _clip(d.get("title"), 140).startswith(snippet[:30]) else "", "score": round(1.0 / (1 + i), 4), "ident": str(d.get("ident") or ""),
                     "shard": str(hit["shard"]), "doc_kind": str(d.get("kind") or ""), "ai_use": str(d.get("ai_use") or "allowed")})
    return rows, withheld


def _search_line(row: dict) -> str:
    head = " ".join(x for x in (row["ref"], row["date"], row["source"]) if x)
    return f"{head} | {row['title']}" + (f" — {row['point']}" if row["point"] else "")


def search(query: str, *, kinds: list[str] | None = None, since: str = "", until: str = "", limit: int = LIMIT_DEFAULT, raw: bool = False, consumer: str = "cloud") -> dict:
    started = time.monotonic()
    query = " ".join(str(query or "").split())
    if not query or len(query) > 500:
        raise ToolInputError("query が空か長すぎます", "query は 1〜500 文字。例: llama.cpp の最近のリリース")
    chosen = tuple(k for k in (kinds or KINDS))
    bad = [k for k in chosen if k not in KINDS]
    if bad:
        raise ToolInputError(f"kinds に未知の種類があります: {bad}", f"kinds は {list(KINDS)} から選びます（article=記事・thing=物・event=出来事）。省くと全部")
    limit = max(1, min(int(limit), LIMIT_MAX))
    lo, hi = parse_when(since, "since"), parse_when(until, "until")
    want = [_SEED_KIND[k] for k in chosen if k in _SEED_KIND] + (["claim"] if "article" in chosen else [])
    body: dict = {"q": query, "kinds": want, "limit": limit, "confidential": False, "budget_ms": 3000}
    if lo:
        body["since"] = _iso(lo)
    if hi:
        body["until"] = _iso(hi)
    rows, withheld, reply = [], 0, {}
    if want:      # 記事・物・出来事（ニュースの知識）。doc だけを求めたときは引かない
        reply = _hub("POST", "/retrieve/seeds", json_body=body)
        rows, withheld = _search_rows(reply.get("items", []), chosen, limit)
        for link, other, failure in hub_route.read_other_groups("POST", "/retrieve/seeds", json_body=body, headers=HEADERS, timeout=CALL_TIMEOUT):
            if failure is not None or not isinstance(other, dict):      # 別の情報源が答えなくても、正本の組の結果は返す
                continue
            extra_rows, extra_withheld = _search_rows(other.get("items", []), chosen, limit, link["id"])
            rows += extra_rows
            withheld += extra_withheld
    if "doc" in chosen:
        try:
            drows, dwith = doc_rows(query, math.ceil(limit / max(1, len(chosen))) + 1, consumer=consumer)
            rows += drows[:max(2, math.ceil(limit / max(1, len(chosen))))]
            withheld += dwith
        except hub_link.HubError as exc:      # 知識の分野が答えなくても（古い Noesis など）、ニュースの結果は返す
            if not want:
                raise
            logger.info("Noesis の知識の分野の検索に失敗しました: %s", exc.message)
    if len(rows) > limit:
        rows = sorted(rows, key=lambda r: -r["score"])[:limit]
    text = "\n".join(_search_line(r) for r in rows)
    truncated = len(text) > SEARCH_CHARS_MAX
    out = {"count": len(rows), "text": text[:SEARCH_CHARS_MAX] if rows else "", "truncated": bool(truncated or reply.get("truncated"))}
    if raw:      # 横断検索（knowledge/federated）が行を使う。道具の応答には載せない
        out["rows"] = [{k: r[k] for k in ("ref", "kind", "title", "point", "score", "source", "date", "ident", "ai_use") if k in r} for r in rows]
    if not rows:
        out["text"] = "見つかりませんでした。"
        out["fix"] = "語を減らす・別の言い方（英語と日本語の両方）にする・期間（since）を広げる・kinds を省く、のどれかで再検索してください"
    else:
        out["next"] = "行頭の ref を noesis_read に渡すと中身（記事は本文の頭・物はカード・出来事は記事の一覧・k: は特許・規格などの文書の要約と項目）を読めます。変化は noesis_changes"
    if withheld:
        out["withheld"] = withheld
    out["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    return out


# ---- noesis_read ----

def card_text(card: dict, *, relations: int, facts: int) -> str:
    lines = [f"# {card.get('name', '')} (t{card.get('id')}) — {card.get('type', '')}・{card.get('status', '')}"]
    if card.get("definition"):
        lines.append(_clip(card["definition"], 300))
    if card.get("aliases"):
        lines.append("別名: " + "、".join(str(a) for a in card["aliases"][:6]))
    for key, rows in (card.get("relations") or {}).items():
        lines.append(f"{_CARD_REL_LABEL.get(key, key)}: " + "、".join(f"{r.get('name')}" + (f"(t{r['id']})" if r.get("id") else "") for r in rows[:relations]))
    shown = [f for f in card.get("facts", []) if f.get("text")][:facts]
    if shown:
        lines.append("主張: " + " / ".join(_clip(f["text"], 100) + (f" <{(f.get('src_label') or [''])[0]}>" if f.get("src_label") else "") for f in shown))
    for key, label in (("change_points", "変化"), ("opposing", "反対の見方"), ("open_questions", "未解決")):
        if card.get(key):
            lines.append(f"{label}: " + " / ".join(_clip(x, 100) for x in card[key][:3]))
    return "\n".join(lines)


def _article_text(item: dict, detail: str, lang: str = "ja") -> str:
    concise = detail == "concise"
    title = (item.get("title") or "") if lang == "orig" else (item.get("title_ja") or item.get("title") or "")
    lines = [f"# {_clip(title, 200)} ({item.get('ref') or 'd' + str(item.get('id'))})",
             " ・ ".join(x for x in (str(item.get("source") or ""), _day(item.get("published_at")), str(item.get("kind") or ""), str(item.get("lang") or "")) if x),
             f"URL: {item.get('url', '')}"]
    summary = (item.get("summary") or item.get("summary_ja") or "") if lang == "orig" else (item.get("summary_ja") or item.get("summary") or "")
    if summary:
        lines.append("要約: " + _clip(summary, 500 if concise else 1200))
    if item.get("gist") and not concise:
        lines.append("要点: " + _clip(item["gist"], 400))
    if item.get("topics"):
        lines.append("話題: " + "、".join(str(t) for t in item["topics"][:8]))
    if item.get("entities"):
        lines.append("物: " + "、".join(f"{e.get('name')}(t{e.get('id')})" for e in item["entities"][:8 if concise else 16]))
    if item.get("events"):
        lines.append("出来事: " + " / ".join(f"{_clip(e.get('title'), 80)}(e{e.get('id')})" for e in item["events"][:3]))
    claims = [c for c in item.get("claims", []) if c.get("text")][:3 if concise else 8]
    if claims:
        lines.append("主張:\n" + "\n".join(f"- {_clip(c['text'], 140)}" + (f"（{_day(c.get('stated_at'))}）" if c.get("stated_at") else "") for c in claims))
    if item.get("dup_of"):
        lines.append(f"同じ内容の記事: d{item['dup_of']}")
    if item.get("body") and (not concise or item.get("offset")):
        got = item.get("body_lang") or "orig"
        label = "本文（日本語訳・機械翻訳）" if got == "ja" else "本文（原文）" + ("。日本語の訳はまだありません" if lang == "ja" and (item.get("lang") or "") not in ("ja", "") else "")
        start = int(item.get("offset") or 0)
        lines.append(f"{label} {start}〜{start + len(str(item['body']))} / {item.get('body_chars')} 文字:\n" + str(item["body"]))
        if item.get("next_offset"):
            lines.append(f"…続きは noesis_read に ref={item.get('ref')}・lang={lang}・offset={item['next_offset']} を渡す")
        elif item.get("truncated"):
            lines.append("…（途中まで。続きは URL）")
    return "\n".join(lines)


def _event_text(ev: dict, detail: str) -> str:
    concise = detail == "concise"
    lines = [f"# {_clip(ev.get('title'), 200)} (e{ev.get('id')})",
             f"記事 {ev.get('n_articles', 0)}・出どころ {ev.get('n_sources', 0)}" + ("・一次情報あり" if ev.get("has_primary") else "") + f"・{_day(ev.get('first_at'))} 〜 {_day(ev.get('last_at'))}"]
    if ev.get("summary"):
        lines.append("要約: " + _clip(ev["summary"], 600))
    if ev.get("entities"):
        lines.append("物: " + "、".join(f"{e.get('name')}(t{e.get('id')})" for e in ev["entities"][:8]))
    if ev.get("origins"):
        lines.append("出どころの種類: " + "、".join(f"{o.get('label')} {o.get('n')}" for o in ev["origins"][:6]))
    arts = [a for a in ev.get("articles", []) if public_row(a)]
    shown = arts[: 6 if concise else 20]
    if shown:
        lines.append("記事（古い順）:")
        lines += [f"- {'a' + str(a['id']) + ' ' if a.get('id') else ''}{_day(a.get('published_at'))} {a.get('source', '')} | {_clip(a.get('title'), 100)} | {a.get('url', '')}" for a in shown]
        if len(arts) > len(shown):
            lines.append(f"…ほか {len(arts) - len(shown)} 件（detail=detailed で増やせます）")
    return "\n".join(lines)


def read(ref: str, *, detail: str = "concise", lang: str = "ja", offset: int = 0) -> dict:
    started = time.monotonic()
    if detail not in READ_CHARS:
        raise ToolInputError(f"detail が違います: {detail!r}", "detail は concise（短い・既定）か detailed（長い）です")
    if lang not in ("ja", "orig"):
        raise ToolInputError(f"lang が違います: {lang!r}", "lang は ja（日本語。訳があれば訳文・既定）か orig（原文）です")
    offset = int(offset or 0)
    if offset < 0 or offset > 5_000_000:
        raise ToolInputError(f"offset が範囲外です: {offset}", "offset は 0 以上。前回の応答の next_offset を渡してください")
    source, ref = split_source(ref)
    dm = DOC_REF_RE.fullmatch(str(ref).strip().lower())
    if dm:
        return _read_doc(dm.group(1), int(dm.group(2)), detail, started)
    kind, number = parse_ref(ref)
    limit = READ_CHARS[detail]
    shown_ref = (f"{source}:" if source else "") + f"{kind}{number}"
    if kind in ("d", "a"):
        article_id = number if kind == "a" else _ARTICLE_IDS.get((source, number))
        if article_id is None:
            return error_result(f"d{number} の記事 id が分かりません（d の番号は、検索の結果から読む必要があります）", "もう一度 noesis_search で探し、その結果の行頭の ref（d…）をそのまま noesis_read に渡してください")
        try:
            with_body = detail == "detailed" or offset > 0      # offset を渡したら本文のページ送り（concise でも本文を返す）
            item = _hub("GET", f"/items/{article_id}", source=source or None, params={"body": "true" if with_body else "false", "max_chars": BODY_CHARS["detailed"] if with_body else 1,
                                                                                      "lang": lang, "offset": offset, "confidential": "false"})
        except hub_link.HubError as exc:
            if exc.status == 404:
                return error_result(f"{kind}{number} が見つかりません（公開でない記事も 404 になります）", "ref は noesis_search が返した d<数字> を使ってください。ハブが古く記事 1 件の API（GET /items/{記事 id}）がまだ無いこともあります")
            raise
        if not public_row(item):
            return error_result(f"d{number} は公開の記事ではないので、ここでは読めません", "ほかの記事を noesis_search で探してください")
        text = _article_text(item, detail, lang)
        extra = {"url": item.get("url", ""), "title": (item.get("title") if lang == "orig" else item.get("title_ja") or item.get("title")) or "", "lang": lang,
                 "body_lang": item.get("body_lang") or "orig", "next_offset": item.get("next_offset")}
        shown_ref = str(item.get("ref") or shown_ref)
    elif kind == "t":
        per = {"concise": (5, 3), "detailed": (12, 8)}[detail]
        reply = _hub("POST", "/things/context", source=source or None, json_body={"ids": [number], "max_relations": per[0], "max_facts": per[1], "format": "json", "confidential": False})
        cards = [c for c in reply.get("items", []) if public_row(c)]
        if not cards:
            return error_result(f"t{number} という物は見つかりません（公開の記録に無い）", "ref は noesis_search が返した t<数字> を使ってください")
        text = card_text(cards[0], relations=per[0], facts=per[1])
        extra = {"title": cards[0].get("name", "")}
    else:
        ev = _hub("GET", f"/events/{number}", source=source or None)
        if not public_row(ev):
            return error_result(f"e{number} は公開の出来事ではないので、ここでは読めません", "ほかの出来事を noesis_search で探してください")
        text = _event_text(ev, detail)
        extra = {"title": ev.get("title", "")}
    truncated = len(text) > limit
    return {"ref": shown_ref, "detail": detail, **extra, "text": text[:limit], "truncated": truncated, "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
            **({"next": "続きは detail=detailed（長い版）。変化は noesis_changes に物の ref を渡す"} if detail == "concise" else {})}


_DOC_LABELS = (("pub_number", "公報番号"), ("doc_number", "規格番号"), ("publisher", "発行"), ("revision", "改訂"), ("assignees", "出願人"), ("inventors", "発明者"), ("pub_date", "公開日"),
               ("issue_date", "発行日"), ("section", "大分類"), ("cpc", "CPC"), ("summary", "要約"), ("problem", "課題"), ("solution", "解決手段"), ("effects", "効果"), ("scope", "適用範囲"))


def _read_doc(shard: str, number: int, detail: str, started: float) -> dict:
    """知識の分野の文書 1 件（公開のものだけ）。題・識別子・要約と共通の項目（meta.controldeck.doc）。detailed は本文の頭も。"""
    try:
        reply = _hub("GET", f"/knowledge/documents/{shard}/{number}", params={"body": "true" if detail == "detailed" else "false"})
    except hub_link.HubError as exc:
        if exc.status in (403, 404):
            return error_result(f"k:{shard}/{number} が見つかりません（公開でない文書は読めません）", "ref は noesis_search が返した k:<分野>/<数字> を使ってください")
        raise
    d = reply.get("doc") if isinstance(reply.get("doc"), dict) else reply
    if not public_row(d) or str(d.get("ai_use") or "allowed") != "allowed":
        return error_result(f"k:{shard}/{number} は公開で AI に使ってよい文書ではないので、ここでは読めません", "ほかの文書を noesis_search で探してください")
    fields = ((d.get("meta") or {}).get("controldeck") or {}).get("doc") or {}
    lines = [f"# {d.get('title', '')}（{d.get('ident', '')}）"]
    for key, label in _DOC_LABELS:
        v = fields.get(key)
        if v:
            lines.append(f"{label}: {'・'.join(map(str, v[:6])) if isinstance(v, list) else v}")
    if not fields.get("summary") and d.get("abstract"):
        lines.append(f"要旨: {d['abstract']}")
    text = "\n".join(lines)
    body = str(d.get("body") or "")
    if detail == "detailed" and body:
        text += "\n\n" + body[:BODY_CHARS["detailed"]]
    limit = READ_CHARS[detail]
    return {"ref": f"k:{shard}/{number}", "detail": detail, "title": d.get("title", ""), "url": d.get("url", ""), "text": text[:limit], "truncated": len(text) > limit,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1)}


# ---- noesis_changes ----

def _resolve_thing(spec: str, source: str = "") -> tuple[int, str]:
    """物の指定（t<id>・数字・名前）→ (id, 名前)。名前は /retrieve/seeds で物を探して、名前・別名で当たったものを優先する。"""
    text = " ".join(str(spec or "").split())
    if not text or len(text) > 200:
        raise ToolInputError("thing が空か長すぎます", "thing は物の ref（t6）か名前（llama.cpp）。例: llama.cpp")
    m = re.fullmatch(r"[tT]?(\d{1,9})", text)
    if m:
        return int(m.group(1)), text
    if REF_RE.fullmatch(text.lower()) and text.lower()[0] in "dea":
        raise ToolInputError(f"{text} は記事・出来事の ref です。変化を引けるのは物（t<数字>）か物の名前です", "noesis_read で物の ref（t…）を確かめるか、物の名前（例: llama.cpp）を渡してください")
    reply = _hub("POST", "/retrieve/seeds", source=source or None, json_body={"q": text, "kinds": ["entity"], "limit": 5, "confidential": False, "budget_ms": 3000})
    ents = [i for i in reply.get("items", []) if i.get("kind") == "entity" and i.get("id") and public_row(i)]
    if not ents:
        raise ToolInputError(f"「{text}」という物は見つかりません", "noesis_search（kinds=[\"thing\"]）で名前を確かめてから、t<数字> で渡してください")
    named = [i for i in ents if (i.get("match") or {}).get("via") in _SEED_NAME_VIAS]
    # 名前そのものが一致する物を先に（「Pixel Watch 5」を問うと、問いの中に出る短い名前「Pixel」が先に当たっていた＝別の物の変化・食い違いを返してしまう。2026-12-02 実測）。
    # 無ければ名前の長い方（より具体的な物）を先に。
    exact = [i for i in ents if _fold_name(i.get("name")) == _fold_name(text)]
    pool = exact or sorted(named, key=lambda i: -len(str(i.get("name") or ""))) or ents
    best = pool[0]
    return int(best["id"]), str(best.get("name") or text)


def conflict_lines(reply: dict) -> tuple[int, list[str]]:
    """ハブの /watch/conflicts（json）→ (組の数, 最大 CONFLICT_LINES 行)。1 行 = 1 組「指標: 値（日付・題）⇔ 値（日付・題）」。新しい組が先。どちらが正しいかは書かない。"""
    groups = [g for it in (reply.get("items") or []) for g in it.get("groups") or []]
    total = sum(int(it.get("n_groups") or len(it.get("groups") or [])) for it in (reply.get("items") or []))
    groups.sort(key=lambda g: str(g.get("last_at") or ""), reverse=True)
    lines = []
    for g in groups[:CONFLICT_LINES]:
        vals = " ⇔ ".join(f"{_clip(e.get('value'), 30)}（{_day(e.get('at'))}・{_clip(e.get('title'), 50)}）" for e in (g.get("entries") or [])[:3])
        lines.append(_clip(f"{g.get('metric') or g.get('kind') or '値'}: {vals}", CONFLICT_LINE_CHARS))
    return max(total, len(groups)), lines


def _conflicts(entity_id: int, lo: datetime | None, source: str) -> dict:
    """物の食い違い（件数＋最大 5 行）。古いハブ（API が無い）・読めないときは変化の結果を壊さず、理由だけ返す。"""
    params = {"thing": str(entity_id), "format": "json", "confidential": "false"}
    if lo:
        params["since"] = _iso(lo)
    try:
        reply = _hub("GET", "/watch/conflicts", source=source or None, params=params)
    except hub_link.HubError as exc:
        if exc.status in (404, 405):
            return {"conflicts_count": 0, "conflicts": "", "conflicts_note": "ハブがまだ食い違いの API（/watch/conflicts）を持っていません（Noesis の更新が要ります）"}
        raise
    count, lines = conflict_lines(reply if isinstance(reply, dict) else {})
    out = {"conflicts_count": count, "conflicts": "\n".join(lines) if lines else "食い違いはありません。"}
    if count > len(lines):
        out["conflicts_note"] = f"ほか {count - len(lines)} 組（since を絞ると減ります）"
    return out


def _fold_name(value: object) -> str:
    import unicodedata

    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def changes(thing: str, *, since: str = "", metric: str = "", cond: str = "", view: str = "all") -> dict:
    started = time.monotonic()
    if view not in VIEWS:
        raise ToolInputError(f"view が違います: {view!r}", f"view は {list(VIEWS)} のどれか。all=変化と食い違い（既定）・changes=変化だけ・conflicts=食い違いだけ")
    lo = parse_when(since, "since")
    source, thing = split_source(thing)
    entity_id, name = _resolve_thing(thing, source)
    # 必ず物を指定して引く（thing を省くと見張りの一覧になる＝何を追っているかが出てしまうので、この道具は省かない）
    out = {"thing": f"t{entity_id}", "name": name}
    if view != "conflicts":
        params = {"thing": str(entity_id), "format": "text", "confidential": "false"}
        if lo:
            params["since"] = _iso(lo)
        reply = _hub("GET", "/watch/changes", source=source or None, params=params, raw=True)
        text = reply.text if hasattr(reply, "text") else str(reply)
        out.update(text=text[:CHANGES_CHARS_MAX], truncated=len(text) > CHANGES_CHARS_MAX)
    if view != "changes":
        out.update(_conflicts(entity_id, lo, source))
    if metric.strip() or cond.strip():
        cparams = {"thing": str(entity_id), "format": "text", "confidential": "false"}
        if metric.strip():
            cparams["metric"] = metric.strip()[:60]
        if cond.strip():
            cparams["cond"] = cond.strip()[:200]
        numbers = _hub("GET", "/metrics/compare", source=source or None, params=cparams, raw=True)
        ntext = numbers.text if hasattr(numbers, "text") else str(numbers)
        out["numbers"] = ntext[:NUMBERS_CHARS_MAX]
        out["numbers_note"] = "条件の違う数値は平均・比較しない。条件（cond 例: hw:R9700,quant:Q4_K_M）をそろえて読む"
    out["next"] = "気になる出来事・物は ref（e…・t…）を noesis_read へ。記事の ref は noesis_search で"
    out["elapsed_ms"] = round((time.monotonic() - started) * 1000, 1)
    return out


# ---- 呼び出しの共通の入口（MCP の橋から） ----

def run(tool: str, arguments: dict) -> dict:
    """3 本の道具の実行（同期）。入力・ハブの誤りは `{"is_error": true, "error", "fix"}` で返す（例外にしない）。"""
    allowed = {SEARCH_TOOL: {"query", "kinds", "since", "until", "limit"}, READ_TOOL: {"ref", "detail", "lang", "offset"}, CHANGES_TOOL: {"thing", "since", "metric", "cond", "view"}}
    if tool not in allowed:
        return error_result(f"未知の道具: {tool}", f"使える道具は {list(TOOLS)}")
    unknown = sorted(set(arguments) - allowed[tool])
    if unknown:
        return error_result(f"未知の引数があります: {unknown}", f"この道具の引数は {sorted(allowed[tool])} だけです")
    if not hub_link.ready():
        return error_result("Noesis（ハブ）につながっていません", "設定のニュースでハブとつなぐと使えます。つながるまでは Web 検索や knowledge_search を使ってください")
    try:
        if tool == SEARCH_TOOL:
            if "query" not in arguments:
                raise ToolInputError("query がありません", "query（探す内容）を渡してください。例: {\"query\": \"llama.cpp の最近のリリース\"}")
            kinds = arguments.get("kinds")
            if kinds is not None and not isinstance(kinds, list):
                raise ToolInputError("kinds は配列です", "例: [\"article\", \"event\"]")
            return search(arguments["query"], kinds=kinds, since=arguments.get("since", ""), until=arguments.get("until", ""), limit=arguments.get("limit", LIMIT_DEFAULT))
        if tool == READ_TOOL:
            if "ref" not in arguments:
                raise ToolInputError("ref がありません", "noesis_search が返した ref（d123・t45・e6）を渡してください")
            return read(arguments["ref"], detail=arguments.get("detail", "concise"), lang=str(arguments.get("lang") or "ja"), offset=arguments.get("offset") or 0)
        if "thing" not in arguments:
            raise ToolInputError("thing がありません", "物の ref（t6）か名前（llama.cpp）を渡してください")
        return changes(arguments["thing"], since=arguments.get("since", ""), metric=str(arguments.get("metric") or ""), cond=str(arguments.get("cond") or ""), view=str(arguments.get("view") or "all"))
    except ToolInputError as exc:
        return error_result(exc.error, exc.fix)
    except (TypeError, ValueError):
        return error_result("引数の型が違います", "limit は整数・それ以外は文字列で渡してください")
    except hub_link.HubError as exc:
        logger.info("Noesis の道具が失敗しました（%s）: %s", tool, exc.message)
        fix = {404: "ref・物の名前がハブにありません。noesis_search で探し直してください",
               401: "ハブとのつなぎが切れています。設定のニュースでつなぎ直してください", 403: "この区分はこの道具では読めません（公開だけ）"}.get(exc.status, "少し待ってもう一度。続くときはハブ（Noesis）の状態を確かめてください")
        return error_result(exc.message, fix)
