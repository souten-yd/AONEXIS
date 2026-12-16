"""欄ごとの検索の索引（2026-12-02 利用者「揺らぎ・概要検索・請求項・内容の検索、高速化は徹底」）。unified_search の「idx」の道。

既存の chunks_fts（2-gram・本文の断片）は変えない。ここは **前もって作る別の索引**（SQLite の別ファイル。FTS5 の trigram）で、
資料（特許・規格・一般・論文）の欄（番号・題名・訳題・要約・請求項〔請求項ごと〕・課題・解決手段・効果・適用範囲・本文）を 1 行ずつ持つ。
- 揺らぎ: 索引と問いの **同じ関数 fold**（NFKC・小文字・ひらがな→カタカナ・語末の長音の除去〔サーバー/サーバ〕・英語の簡単な語形そろえ）。
  打ち間違いは、語が当たらなかったとき trigram の重なり（0.6 以上）で拾う。同義語は辞書（data/search-synonyms.json の groups。先に引く）。
- 欄の指定（fields）と重み・当たった請求項の番号。問いの AND・OR・"句"・-除外。
- 更新: 文書の updated が変われば作り直す（冪等・文書ごと）。検索のたびに調べず、短い間隔（REFRESH_S）で。
- 重い処理は検索のときにしない（索引の引きは数 ms〜数十 ms）。
"""
from __future__ import annotations

import json
import logging
import math
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

from app.knowledge import store
from app.knowledge.kanjivar import to_shinjitai
from app.knowledge.textproc import compact_cjk

logger = logging.getLogger("control_deck.knowledge.search_index")

FIELDS = ("number", "title", "abstract", "claims", "problem", "solution", "effects", "body", "scope")
_FIELD_NAME = {"title_ja": "title"}
WEIGHTS = {"number": 5.0, "title": 3.0, "abstract": 2.0, "claims": 2.0, "problem": 1.5, "solution": 1.5, "effects": 1.5, "scope": 1.5, "body": 1.0}
REFRESH_S = 30.0
MIN_COVER = 0.5          # 自然な文の問いで、語の重みの半分以上が当たった文書だけ（弱い当たりで種類が混ざらないように）
MIN_COVER_BODY = 0.75    # 本文だけに当たった文書は 4 分の 3 以上
FUZZY_MIN = 0.6
index_path: Path | None = None
synonyms_path: Path = Path(__file__).with_name("search_synonyms.json")
_lock = threading.Lock()
_state = {"checked": 0.0}
_syn: dict[str, list[str]] = {}
_syn_loaded = False

_KATA_LONG = re.compile(r"(?<=[ァ-ヴ])ー+(?=$|[^ァ-ヴー])")
_EN_SUFFIX = (("ational", "ate"), ("ization", "ize"), ("ies", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", ""))


def _stem(word: str) -> str:
    if len(word) <= 4 or word.endswith("ss"):
        return word
    for suf, rep in _EN_SUFFIX:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            return word[:-len(suf)] + rep
    return word


def fold(text: str) -> str:
    """表記ゆれをそろえる（索引と問いで同じ関数）。NFKC・小文字・ひらがな→カタカナ・語末の長音を落とす・英語の語形（複数形・ing・ed）。"""
    t = to_shinjitai(unicodedata.normalize("NFKC", str(text or ""))).lower()
    t = compact_cjk(t)
    t = "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in t)
    t = _KATA_LONG.sub("", t)
    t = re.sub(r"[a-z]{4,}", lambda m: _stem(m.group(0)), t)
    return re.sub(r"\s+", " ", t).strip()


def _path() -> Path:
    if index_path is not None:
        return index_path
    from app.config import data_dir

    return data_dir() / "knowledge" / "search-index.sqlite3"


def connect() -> sqlite3.Connection:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS docs(ref TEXT PRIMARY KEY, type TEXT NOT NULL, updated REAL NOT NULL);"
        "CREATE TABLE IF NOT EXISTS fx(id INTEGER PRIMARY KEY, ref TEXT NOT NULL, field TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0,"
        " indep INTEGER NOT NULL DEFAULT 0, text TEXT NOT NULL, orig TEXT NOT NULL DEFAULT '');"
        "CREATE INDEX IF NOT EXISTS ix_fx_ref ON fx(ref);"
        "CREATE VIRTUAL TABLE IF NOT EXISTS ff USING fts5(text, content='fx', content_rowid='id', tokenize='trigram');"
        "CREATE TABLE IF NOT EXISTS nx(id INTEGER PRIMARY KEY, kind TEXT, source TEXT, title TEXT, url TEXT, published TEXT, user_id INTEGER, shown TEXT, text TEXT NOT NULL, has_ja INTEGER NOT NULL DEFAULT 0);"
        "CREATE VIRTUAL TABLE IF NOT EXISTS nf USING fts5(text, content='nx', content_rowid='id', tokenize='trigram');"
        "CREATE TABLE IF NOT EXISTS nstamp(k INTEGER PRIMARY KEY CHECK(k=1), maxid INTEGER, n INTEGER, ja INTEGER);")
    return conn


def _claims(meta: dict) -> list[tuple[int, bool, str]]:
    out = []
    for c in meta.get("claims") or []:
        if isinstance(c, dict) and str(c.get("text") or "").strip():
            out.append((int(c.get("n") or len(out) + 1), bool(c.get("independent")), str(c["text"])))
    return out


def _doc_rows(shard: str, conn, d, rows_view: dict) -> list[tuple[str, int, int, str, str]]:
    meta = {}
    try:
        meta = json.loads(d["meta"] or "{}")
    except (ValueError, TypeError):
        pass
    ref = f"{shard}:{d['id']}"
    v = rows_view.get(ref) or {}
    out: list[tuple[str, int, int, str, str]] = []

    def add(field, text, n=0, indep=0):
        if isinstance(text, str) and text.strip():
            out.append((field, n, indep, fold(text), text))

    ids = [r[0] for r in conn.execute("SELECT CASE WHEN raw<>'' THEN raw ELSE value END FROM identifiers WHERE doc_id=? AND own=1", (d["id"],))]
    add("number", " ".join([v.get("number") or "", *ids]))
    aliases = [d["title"] or "", v.get("title") or "", v.get("title_ja") or ""]
    if v.get("category") == "book" and meta.get("book_display_title"):
        book = meta.get("book")
        for original in (book.get("title") if isinstance(book, dict) else None, meta.get("title_ja")):
            if isinstance(original, str):
                aliases.append(original)
    add("title", " ".join(dict.fromkeys(aliases)))
    add("abstract", meta.get("summary"))
    for key in ("problem", "solution", "effects", "scope"):
        add(key, meta.get(key))
    for n, indep, text in _claims(meta):
        add("claims", text, n, int(indep))
    for r in conn.execute("SELECT idx, text FROM chunks WHERE doc_id=? ORDER BY idx", (d["id"],)):
        add("body", r["text"], int(r["idx"]))
    return out


def refresh(rows_view: dict, *, force: bool = False) -> dict:
    """索引を文書の updated に合わせる（変わった文書だけ作り直す・消えた文書は消す）。冪等。{added, removed}。"""
    now = time.monotonic()
    where = str(_path())
    if not force and _state.get("path") == where and now - _state["checked"] < REFRESH_S:
        return {"added": 0, "removed": 0, "skipped": True}
    with _lock:
        conn = connect()
        added = removed = 0
        try:
            have = {r["ref"]: r["updated"] for r in conn.execute("SELECT ref, updated FROM docs")}
            live: set[str] = set()
            for shard in ("patents", "standards", "general"):
                if not store.shard_path(shard).exists():
                    continue
                src = store.connect(shard)
                try:
                    skip = {r["id"] for r in src.execute("SELECT id FROM collections WHERE kind IN ('conversation', 'trash')")}
                    for d in src.execute("SELECT id, collection_id, title, meta, updated FROM documents"):
                        if d["collection_id"] in skip:
                            continue
                        ref = f"{shard}:{d['id']}"
                        live.add(ref)
                        if have.get(ref) == d["updated"]:
                            continue
                        _drop(conn, ref)
                        for field, n, indep, text, orig in _doc_rows(shard, src, d, rows_view):
                            cur = conn.execute("INSERT INTO fx(ref, field, n, indep, text, orig) VALUES(?,?,?,?,?,?)", (ref, field, n, indep, text, orig))
                            conn.execute("INSERT INTO ff(rowid, text) VALUES(?,?)", (cur.lastrowid, text))
                        typ = (rows_view.get(ref) or {}).get("category") or "general"
                        conn.execute("INSERT OR REPLACE INTO docs(ref, type, updated) VALUES(?,?,?)", (ref, typ, d["updated"]))
                        added += 1
                finally:
                    src.close()
            for ref in set(have) - live:
                _drop(conn, ref)
                removed += 1
            conn.commit()
        finally:
            conn.close()
        _state["checked"] = now
        _state["path"] = where
    return {"added": added, "removed": removed}


# ---- 更新の呼び口（取り込みの後段）----
# 取り込み（intake.write・ニュースの取り込み）が書いたあとに after_write を呼ぶ。少し待って（まとめて）差分だけ更新する。
# 検索のときは ensure（軽い印の比べだけ。作ったことがなければ 1 回だけ作る）。重い更新は検索の道に載せない。
_pending: dict[str, threading.Timer] = {}
_built = {"docs": "", "news": ""}      # 最後に作った（索引のファイル, 印）
DEBOUNCE_S = 2.0


def after_write(shard: str) -> None:
    kind = "news" if shard == "news" else "docs"
    with _lock:
        if kind in _pending:
            return
        timer = threading.Timer(DEBOUNCE_S, _run_pending, args=(kind,))
        timer.daemon = True
        _pending[kind] = timer
        timer.start()


def _run_pending(kind: str) -> None:
    with _lock:
        _pending.pop(kind, None)
    try:
        if kind == "news":
            from app.news import db as news_db

            refresh_news(news_db.path(), force=True)
            from app.knowledge import unified_search

            _built["news"] = f"{_path()}|{unified_search._stamp_of('news')}"
        else:
            from app.knowledge import unified_search

            refresh(unified_search.rows_by_ref(), force=True)
            _built["docs"] = f"{_path()}|{unified_search._stamp_of('docs')}"
    except Exception as exc:  # noqa: BLE001 - 更新に失敗しても取り込みは止めない（次の検索で作り直す）
        logger.warning("検索の索引の更新に失敗しました（%s）: %s", kind, exc)
        _built[kind] = ""


def ensure(kind: str, stamp: str, build) -> None:
    """検索のときの確認。索引のファイルと印（分野の DB の更新時刻）が作ったときと同じなら何もしない。違えば差分の更新（取り込みの後段が先に済ませているのが普通）。"""
    key = f"{_path()}|{stamp}"
    if _built[kind] == key or kind in _pending:
        return
    build()
    _built[kind] = key


def _drop(conn, ref: str) -> None:
    for r in conn.execute("SELECT id, text FROM fx WHERE ref=?", (ref,)).fetchall():
        conn.execute("INSERT INTO ff(ff, rowid, text) VALUES('delete', ?, ?)", (r["id"], r["text"]))
    conn.execute("DELETE FROM fx WHERE ref=?", (ref,))
    conn.execute("DELETE FROM docs WHERE ref=?", (ref,))


# ---- 問い ----

def synonyms() -> dict[str, list[str]]:
    """同義語の辞書（折りたたんだ語 → 言い換えの語）。groups の各組は互いに言い換え。"""
    global _syn_loaded
    if not _syn_loaded:
        _syn_loaded = True
        try:
            data = json.loads(synonyms_path.read_text(encoding="utf-8"))
            for group in data.get("groups", []):
                folded = [fold(g) for g in group if isinstance(g, str) and g.strip()]
                for g in folded:
                    _syn.setdefault(g, [])
                    _syn[g] += [x for x in folded if x != g and x not in _syn[g]]
        except (OSError, ValueError):
            pass
    return _syn


_RUN = re.compile(r"[一-龥々]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9][A-Za-z0-9.\-/]*|[ぁ-ん]{4,}")


def parse(q: str, use_synonyms: bool = True) -> dict:
    """{explicit, must:[[alt…]…], opt:[[alt…]…], not:[term…]}。alt は折りたたみ済みの語（同義語を含む）。
    明示（"句"・-語・OR・AND）があれば must（すべて）。なければ文を語に分けて opt（当たった割合で並べる）。"""
    q = unicodedata.normalize("NFKC", q or "")
    parts = re.findall(r'-?"[^"]+"|\S+', q)
    explicit = any(p.startswith('"') or (p.startswith("-") and len(p) > 1) or p in ("OR", "AND", "or") for p in parts)
    syn = synonyms() if use_synonyms else {}

    def expand(term: str) -> list[str]:
        f = fold(term)
        return [f, *syn.get(f, [])] if f else []

    out = {"explicit": explicit, "must": [], "opt": [], "not": []}
    if explicit:
        pending = False
        for p in parts:
            if p in ("OR", "or"):
                pending = True
                continue
            if p == "AND":
                continue
            neg = p.startswith("-") and len(p) > 1
            body = p[1:] if neg else p
            body = body.strip('"')
            alts = expand(body)
            if not alts:
                continue
            if neg:
                out["not"].append(alts[0])
            elif pending and out["must"]:
                out["must"][-1] += alts
            else:
                out["must"].append(alts)
            pending = False
        return out
    seen: set[str] = set()
    for p in parts:
        found = _RUN.findall(p) if re.search(r"[぀-ヿ一-龥]", p) else [p]
        for t in found:
            f = fold(t)
            if f and f not in seen and len(f) >= 2:
                seen.add(f)
                out["opt"].append(expand(t))
    out["opt"] = out["opt"][:8]
    return out


def g_fields(per_group, ref) -> set[str]:
    out: set[str] = set()
    for g in per_group:
        if ref in g:
            out |= set(g[ref]["fields"])
    return out


def _trigrams(t: str) -> set[str]:
    return {t[i:i + 3] for i in range(len(t) - 2)}


def _hits(conn, term: str, fields: tuple[str, ...], fuzzy: bool) -> list[tuple[str, str, int, int, float]]:
    """語 → [(ref, field, n, indep, 一致の強さ)]。3 文字以上は FTS（trigram）、2 文字は instr。当たらなければ打ち間違いの許容。"""
    marks = ",".join("?" * len(fields))
    if len(term) >= 3:
        phrase = '"' + term.replace('"', '""') + '"'
        rows = conn.execute(f"SELECT fx.ref, fx.field, fx.n, fx.indep FROM ff JOIN fx ON fx.id=ff.rowid WHERE ff MATCH ? AND fx.field IN ({marks})",
                            (phrase, *fields)).fetchall()
    else:
        rows = conn.execute(f"SELECT ref, field, n, indep FROM fx WHERE instr(text, ?)>0 AND field IN ({marks})", (term, *fields)).fetchall()
    out = [(r["ref"], r["field"], r["n"], r["indep"], 1.0) for r in rows]
    if not out and fuzzy and len(term) >= 4:
        grams = _trigrams(term)
        counts: dict[int, int] = {}
        for g in grams:
            for r in conn.execute("SELECT ff.rowid AS id FROM ff WHERE ff MATCH ?", ('"' + g.replace('"', '""') + '"',)):
                counts[r["id"]] = counts.get(r["id"], 0) + 1
        keep = [i for i, c in counts.items() if c / len(grams) >= FUZZY_MIN]
        for i in range(0, len(keep), 400):
            part = keep[i:i + 400]
            for r in conn.execute(f"SELECT ref, field, n, indep FROM fx WHERE id IN ({','.join('?' * len(part))}) AND field IN ({marks})", (*part, *fields)):
                out.append((r["ref"], r["field"], r["n"], r["indep"], 0.6))
    return out


def search(q: str, *, fields: tuple[str, ...] | None = None, claims: str = "all", limit: int = 30, types: set[str] | None = None,
           fuzzy: bool = True) -> list[dict]:
    """欄の索引を引く。戻りは [{ref, score, fields:[…], claims:[番号…], field, n}]（良い順）。claims は independent か all。"""
    fields = tuple(f for f in (fields or FIELDS) if f in FIELDS) or FIELDS
    spec = parse(q)
    groups = spec["must"] if spec["explicit"] else spec["opt"]
    if not groups:
        return []
    conn = connect()
    try:
        ndocs = max(1, conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
        per_group: list[dict[str, dict]] = []
        for alts in groups:
            best: dict[str, dict] = {}
            for term in alts:
                for ref, field, n, indep, strength in _hits(conn, term, fields, fuzzy):
                    if field == "claims" and claims == "independent" and not indep:
                        continue
                    w = WEIGHTS[field] * strength * (1.3 if field == "claims" and indep else 1.0)
                    cur = best.setdefault(ref, {"w": 0.0, "fields": {}, "claims": set(), "field": field, "n": n, "top": 0.0})
                    cur["fields"][field] = max(cur["fields"].get(field, 0.0), w)
                    if field == "claims":
                        cur["claims"].add(n)
                    if w > cur["top"]:
                        cur["top"], cur["field"], cur["n"] = w, field, n
            for cur in best.values():
                top = max(cur["fields"].values())
                cur["w"] = top + 0.2 * (sum(cur["fields"].values()) - top)
            per_group.append(best)
        idf = [math.log(1 + ndocs / (1 + len(g))) for g in per_group]
        total = sum(idf) or 1.0
        refs = set().union(*[set(g) for g in per_group])
        if spec["explicit"]:
            refs = set.intersection(*[set(g) for g in per_group]) if per_group else set()
            for term in spec["not"]:
                refs -= {h[0] for h in _hits(conn, term, fields, False)}
        out = []
        for ref in refs:
            score = sum(idf[i] * g[ref]["w"] for i, g in enumerate(per_group) if ref in g)
            cover = sum(idf[i] for i, g in enumerate(per_group) if ref in g) / total
            if not spec["explicit"] and (cover < MIN_COVER or (cover < MIN_COVER_BODY and set(g_fields(per_group, ref)) <= {"body"})):
                continue
            fl: dict[str, float] = {}
            cl: set[int] = set()
            top = (0.0, "", 0)
            for g in per_group:
                if ref in g:
                    for f, w in g[ref]["fields"].items():
                        fl[f] = max(fl.get(f, 0.0), w)
                    cl |= g[ref]["claims"]
                    if g[ref]["top"] > top[0]:
                        top = (g[ref]["top"], g[ref]["field"], g[ref]["n"])
            out.append({"ref": ref, "score": round(score * (0.5 + 0.5 * cover), 4), "fields": sorted(fl, key=lambda f: -fl[f]),
                        "claims": sorted(cl), "field": top[1], "n": top[2]})
        if types:
            allowed = {r["ref"] for r in conn.execute("SELECT ref FROM docs WHERE type IN (%s)" % ",".join("?" * len(types)), tuple(types))}
            out = [o for o in out if o["ref"] in allowed]
        out.sort(key=lambda o: (-o["score"], o["ref"]))
        return out[:limit]
    finally:
        conn.close()


def field_text(ref: str, field: str, n: int) -> str:
    """当たった欄の元の文（抜粋の元）。"""
    conn = connect()
    try:
        r = conn.execute("SELECT orig FROM fx WHERE ref=? AND field=? AND n=?", (ref, field, n)).fetchone()
        return r["orig"] if r else ""
    finally:
        conn.close()


# ---- ニュース（news_items の題・抜粋・話題・一言・日本語訳 summary_ja）----

_NEWS_STATE = {"checked": 0.0, "path": ""}


def refresh_news(news_db_path, *, force: bool = False) -> dict:
    """ニュースの索引を news_items に合わせる。新しい行（id が大きい）は足し、訳 summary_ja が増えた・消えたときは作り直す（冪等）。"""
    now = time.monotonic()
    where = str(_path()) + "|" + str(news_db_path)
    if not force and _NEWS_STATE["path"] == where and now - _NEWS_STATE["checked"] < REFRESH_S:
        return {"skipped": True}
    if not Path(news_db_path).exists():
        return {"missing": True}
    src = sqlite3.connect(f"file:{news_db_path}?mode=ro", uri=True, timeout=5)
    src.row_factory = sqlite3.Row
    with _lock:
        conn = connect()
        try:
            n, ja, maxid = src.execute("SELECT COUNT(*), COALESCE(SUM(summary_ja<>''),0), COALESCE(MAX(id),0) FROM news_items").fetchone()
            st = conn.execute("SELECT maxid FROM nstamp WHERE k=1").fetchone()
            added = 0
            rebuild = st is None
            if rebuild:
                conn.execute("INSERT INTO nf(nf) VALUES('delete-all')")
                conn.execute("DELETE FROM nx")
            last = 0 if rebuild else st["maxid"]

            def put(r) -> None:
                shown = r["summary_ja"] or r["summary"] or ""
                text = fold(" ".join([r["title"] or "", r["summary"] or "", r["summary_ja"] or "", r["topics"] or "", r["gist"] or ""]))
                old = conn.execute("SELECT text FROM nx WHERE id=?", (r["id"],)).fetchone()
                if old is not None:
                    conn.execute("INSERT INTO nf(nf, rowid, text) VALUES('delete', ?, ?)", (r["id"], old["text"]))
                conn.execute("INSERT OR REPLACE INTO nx(id, kind, source, title, url, published, user_id, shown, text, has_ja) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (r["id"], r["kind"], r["source"], r["title"], r["url"], str(r["published_at"] or "")[:19], r["user_id"], shown[:400], text,
                              1 if r["summary_ja"] else 0))
                conn.execute("INSERT INTO nf(rowid, text) VALUES(?,?)", (r["id"], text))

            cols = "id, kind, source, title, url, summary, summary_ja, topics, gist, published_at, user_id"
            for r in src.execute(f"SELECT {cols} FROM news_items WHERE id>? ORDER BY id", (last,)):
                put(r)
                added += 1
            if not rebuild:      # 後から訳（summary_ja）が付いた記事だけ作り直す（全部は作り直さない）
                have = {r[0] for r in conn.execute("SELECT id FROM nx WHERE has_ja=1")}
                late = [r["id"] for r in src.execute("SELECT id FROM news_items WHERE summary_ja<>'' AND id<=?", (last,)) if r["id"] not in have]
                for i in range(0, len(late), 400):
                    part = late[i:i + 400]
                    for r in src.execute(f"SELECT {cols} FROM news_items WHERE id IN ({','.join('?' * len(part))})", part):
                        put(r)
                        added += 1
            conn.execute("INSERT OR REPLACE INTO nstamp(k, maxid, n, ja) VALUES(1,?,?,?)", (maxid, n, ja))
            conn.commit()
        finally:
            conn.close()
            src.close()
        _NEWS_STATE.update(checked=now, path=where)
    return {"added": added, "rebuilt": rebuild}


def news_search(q: str, user_id: int | None, *, limit: int = 30) -> list[dict]:
    """語の半分以上が当たった記事を、当たった語の数（希な語を重く）・新しさの順に。戻りは news_items の行の形（url・title・source・published_at・summary…）。"""
    spec = parse(q, use_synonyms=False)      # 同義語の辞書はニュースへは使わない（評価: ニュースの Recall が下がる）
    groups = spec["must"] if spec["explicit"] else spec["opt"]
    if not groups:
        return []
    conn = connect()
    try:
        per: list[set[int]] = []
        for alts in groups:
            ids: set[int] = set()
            for term in alts:
                if len(term) >= 3:
                    ids |= {r[0] for r in conn.execute("SELECT rowid FROM nf WHERE nf MATCH ?", ('"' + term.replace('"', '""') + '"',))}
                elif len(term) == 2:
                    ids |= {r[0] for r in conn.execute("SELECT id FROM nx WHERE instr(text, ?)>0", (term,))}
            per.append(ids)
        total = len(per)
        need = total if spec["explicit"] else max(1, -(-total // 2))
        weight = [math.log(1 + 40000 / (1 + len(i))) for i in per]
        score: dict[int, float] = {}
        count: dict[int, int] = {}
        for w, ids in zip(weight, per):
            for i in ids:
                score[i] = score.get(i, 0.0) + w
                count[i] = count.get(i, 0) + 1
        keep = [i for i, c in count.items() if c >= need]
        keep.sort(key=lambda i: -score[i])
        keep = keep[:400]
        rows = []
        for i in range(0, len(keep), 400):
            part = keep[i:i + 400]
            rows += conn.execute(f"SELECT * FROM nx WHERE id IN ({','.join('?' * len(part))})", part).fetchall()
        rows = [r for r in rows if r["user_id"] is None or r["user_id"] == user_id]
        rows.sort(key=lambda r: (-round(score[r["id"]], 1), -(int((r["published"] or "0")[:10].replace("-", "") or 0))))
        return [{"id": r["id"], "kind": r["kind"], "source": r["source"], "title": r["title"], "url": r["url"], "published_at": r["published"],
                 "summary": r["shown"], "summary_ja": "", "hits": count[r["id"]]} for r in rows[:limit]]
    finally:
        conn.close()
