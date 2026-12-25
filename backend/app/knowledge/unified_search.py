"""資料の串刺し検索エンジン（2026-12-02 利用者「資料の串刺し検索エンジンを強化してほしい。ニュースや知財、規格などを検索したい」）。

`GET /api/v1/search` の中身。**新しい道は作らず**、既存の部品を束ねる（route_map の search-unified）:
手元の検索 store.search（FTS＋bge-m3 の埋め込み）、番号の完全一致 documents.find_by_identifier、資料の行 library.load_rows、
ニュースの DB（news_items と訳 summary_ja）、横断 federated（Noesis へ問うかの守りと重複の除き）、reranker rag._rerank。
古い入口（MCP の knowledge_search・GET /knowledge/documents の q）は中でこのエンジンの部品（候補を集める所）を呼ぶ。

流れ:
1. 番号の完全一致（表記ゆれを吸収。biblio.extract と正規化した番号の包含）は最上位。
2. 種類（news・patent・standard・paper・general）ごとに **別々に** 語（FTS）・意味（ベクトル）・項目（番号・題名・訳題・出願人・要約）を引き、種類の中で RRF で合算。
   日本語の問いは、手元の LLM で英語の語に訳して FTS に足す（fts_en）。訳は覚える。予算（TRANSLATE_BUDGET_S）内に返らなければ使わない（裏で続けて覚える）。ニュースは訳文（summary_ja）も引く。
3. Noesis（記事・物・出来事・公開の特許・規格）を 1 回問い、種類ごとの 1 本の順位として足す。**秘密（アイデア・案件・規格）が手元の上位にある・範囲にあるときは問わない**（federated.noesis_allowed）。購入した本だけなら問う。
4. 種類をまたいで合わせ、上位を reranker（ruri・GPU）で並べ直す（使えなければ飛ばす）。種類の偏りは、1 ページの中で 1 種類が占める上限で防ぐ。
5. 絞り込み（日付・発行元・出願人・大分類）と件数（facets）。

守り: 守る資料は手元の結果にだけ出る。問いの文字列はクラウドへ送らない（訳は手元の LLM だけ。Noesis は LAN の読む API）。consumer=cloud（MCP）では documents.allowed_for で守る資料・機密を外す。
"""
from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
import sqlite3
import time
import unicodedata
from dataclasses import dataclass, field

from app.knowledge import access_gate, documents, federated, library, material_kinds, search_index, search_weights, store, textproc

logger = logging.getLogger("control_deck.knowledge.unified_search")

TYPES = material_kinds.SEARCH_TYPES      # 資料の種類の語彙は material_kinds の 1 か所（講座・参照コード・ベンチマークも type。Noesis の文書は ident で 1 つの種類に決まる）
LOCAL_TYPES = material_kinds.LOCAL_SEARCH_TYPES   # book＝本（knowledge/books.py。category=book・資料集 kind=book。機密・local_only のまま）。 research＝調査（knowledge/research.py。一般の分野の文書。category=research）
SORTS = ("relevance", "newest")
SOURCES = ("local", "noesis")
RRF_K = 60
EXACT_BOOST = 10.0
POOL = 30                # 種類ごと・リストごとに取る上位の文書数
MAX_POOL_TOTAL = 400
MAX_DEPTH = 300          # 続きのページで掘る深さの上限（種類ごと・リストごと。2026-12-04「30 件しか出ない」。1 ページ目は POOL のままで速さを変えない）
MAX_POOL_DEEP = 1200     # 続きのページのときの合算の上限
RERANK_POOL = 30
NOESIS_WAIT_S = 0.4            # Noesis の待ちの上限。超えたら手元だけで先に返す（届いた分は覚えて次の同じ問いに足す）
RESULT_TTL = 60.0
EMBED_CACHE_MAX = 500
EMBED_WAIT_S = 0.35             # 意味の検索を待つ上限（問いの開始から）。超えたら語の結果だけで先に返す
RERANK_BUDGET_S = 0.7           # 並べ直しの待ちの上限（超えたら飛ばす。目標 p95 800ms）
VECTOR_ONLY_MAX_RANK = 2         # 意味の近さだけ（語・番号・題名の裏づけなし）の候補は、上位 2 位までだけ残し、点を半分にする（無関係な種類が混ざるのを防ぐ）
VECTOR_ONLY_FACTOR = 0.5
RERANK_WEIGHT = 1.0
NAME_BOOST = 1.0 / (RRF_K + 1)      # 題名が問いと同じ候補（名指し）への加点。順位 1 位ぶん。種類をまたぐ合算で、名指しの物が記事に負けないように
TRANSLATE_BUDGET_S = 0.8         # 訳がこの時間内に返らなければ使わない（数百 ms）
TRANSLATE_CACHE_MAX = 2000
SHARE_CAP = 0.5                  # 1 ページの中で 1 種類が占める上限（複数の種類に結果があるとき）
ROWS_TTL = 60.0
JA = re.compile(r"[぀-ヿ㐀-鿿]")
_RUN = re.compile(r"[一-龥々]{2,}|[ァ-ヴー]{2,}|[A-Za-z0-9][A-Za-z0-9.\-]*")
_NOESIS_DOC_TYPE = {"patents_public": "patent", "patents": "patent", "standards_public": "standard", "standards": "standard"}


class SearchError(Exception):
    pass


# ---- 訳（日本語の問い → 英語の語） ----

_translations: dict[str, str] = {}
_translate_inflight: asyncio.Task | None = None
translator = None            # async (q: str) -> str。None なら既定（手元の LLM。サーバーの中）。評価はゲートウェイの HTTP を渡す
cache_path = None            # 訳の覚え（JSON）。None なら覚えを保存しない（評価）。既定の置き場は _default_cache_path


def _default_cache_path():
    from app.config import data_dir

    return data_dir() / "knowledge" / "query-translations.json"


def _load_cache() -> None:
    if _translations or cache_path is None:
        return
    try:
        _translations.update(json.loads(cache_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass


def _remember(q: str, en: str) -> None:
    if len(_translations) >= TRANSLATE_CACHE_MAX:
        for key in list(_translations)[:TRANSLATE_CACHE_MAX // 4]:
            _translations.pop(key, None)
    _translations[q] = en
    if cache_path is not None:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(json.dumps(_translations, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass


def _norm_q(q: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", q).split())


TRANSLATE_SYSTEM = ("あなたは検索語の翻訳者です。日本語の検索の問いを、英語の特許・規格・ニュースで使われる検索語に直します。"
                    "英語の語だけを 1 行で返してください（説明・記号・引用符は付けない。固有名詞・型番・数値はそのまま）。")


async def _llm_translate(q: str) -> str:
    """既定の訳（サーバーの中・手元の LLM だけ。クラウドへは送らない。GPU の割り当ては並列 1）。"""
    from app.addon_runtime.ai import _complete_with_host_admission
    from app.models_mgmt.runtime_provider import RuntimeChatRequest
    from app.patents import service as patents_service

    target = await patents_service.resolve_local_target()
    request = RuntimeChatRequest(
        base_url=target.base_url, model=target.model, temperature=0.0, max_tokens=64, thinking=False, disable_thinking=True,
        timeout_seconds=30, local_only=True,
        messages=[{"role": "system", "content": TRANSLATE_SYSTEM}, {"role": "user", "content": q}])
    answer, _ = await _complete_with_host_admission(target, request, patents_service._JobRequest(None))
    return answer or ""


def _clean_translation(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    line = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    line = re.sub(r"^[\"'`「『]+|[\"'`」』]+$", "", line).strip()
    if JA.search(line):      # 日本語の固有名詞が混ざった訳は、日本語の部分を除いて英語の語だけ使う（捨てると英語の資料への橋が無くなる）
        line = re.sub(r"\s+", " ", JA.sub(" ", line)).strip()
        if len(re.findall(r"[A-Za-z]{2,}", line)) < 2:
            return ""
    return line[:200] if line else ""


async def _translate_job(q: str) -> str:
    fn = translator or _llm_translate
    en = _clean_translation(await fn(q))
    if en:
        _remember(q, en)
    return en


def cached_translation(q: str) -> str:
    _load_cache()
    return _translations.get(_norm_q(q), "")


async def translate_with_budget(q: str, budget_s: float = TRANSLATE_BUDGET_S, started: float | None = None) -> tuple[str, str]:
    """(英語の語, 状態)。状態: cached・fresh・skipped:slow・skipped:busy・skipped:error・off（日本語を含まない）。
    予算内に返らなければ使わず、裏で続けて覚える（次から cached）。同時に 1 つだけ（GPU を分け合う）。"""
    global _translate_inflight
    key = _norm_q(q)
    if not JA.search(key):
        return "", "off"
    hit = cached_translation(key)
    if hit:
        return hit, "cached"
    if _translate_inflight is not None and not _translate_inflight.done():
        return "", "skipped:busy"
    started = started if started is not None else time.monotonic()
    task = asyncio.ensure_future(_translate_job(key))
    _translate_inflight = task
    left = max(0.05, budget_s - (time.monotonic() - started))
    try:
        en = await asyncio.wait_for(asyncio.shield(task), timeout=left)
        return en, "fresh" if en else "skipped:error"
    except asyncio.TimeoutError:
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return "", "skipped:slow"
    except Exception as exc:  # noqa: BLE001 - 訳が使えなくても検索は続ける
        logger.info("検索語の訳が使えません: %s", type(exc).__name__)
        return "", "skipped:error"


# ---- 資料の行（手元） ----

@dataclass
class Cand:
    ref: str
    type: str
    origin: list[str] = field(default_factory=lambda: ["local"])
    ranks: dict[str, int] = field(default_factory=dict)       # リスト名 → 順位（1 始まり）
    exact: bool = False
    row: dict = field(default_factory=dict)                   # library の行（手元）か Noesis の行
    hit_text: str = ""
    noesis_ref: str = ""
    rrf: float = 0.0
    rerank: float | None = None
    final: float = 0.0
    key: str = ""
    named: bool = False               # 題名が問いとそのまま同じ（名指しの検索。物・出来事・製品名）
    locator: dict = field(default_factory=dict)               # 当たった断片の場所（手元の chunk の locator。本なら pid・koma・lines・heading）


_rows_cache: dict = {"at": 0.0, "rows": {}, "tokens": {}, "df": {}}
_names_cache: dict = {"at": 0.0, "names": {}}


def rows_by_ref() -> dict[str, dict]:
    """資料の管理に出る文書（特許・規格・論文・一般）の行。短く覚える（library.load_rows は 1 回 0.1 秒）。"""
    now = time.monotonic()
    stamp = _stamp()
    if now - _rows_cache["at"] > ROWS_TTL or not _rows_cache["rows"] or _rows_cache.get("stamp") != stamp:
        rows = {r["ref"]: r for r in library.load_rows()}
        tokens: dict[str, set] = {}
        df: dict[str, int] = {}
        for ref, r in rows.items():
            text = " ".join([r.get("number") or "", r.get("title") or "", r.get("title_ja") or "", " ".join(r.get("assignees") or []),
                             r.get("publisher") or "", r.get("summary") or ""])
            toks = set(textproc.tokens(text))
            tokens[ref] = toks
            for t in toks:
                df[t] = df.get(t, 0) + 1
        _rows_cache.update(at=now, rows=rows, tokens=tokens, df=df, stamp=stamp)
    return _rows_cache["rows"]


def collection_names(conversations: bool = False) -> dict[str, list[str]]:
    """分野ごとの、検索に使うコレクション名（会話の資料は conversations=True のときだけ）。"""
    now = time.monotonic()
    stamp = _stamp()
    if now - _names_cache["at"] > ROWS_TTL or not _names_cache["names"] or _names_cache.get("stamp") != stamp:
        out: dict[str, list[str]] = {}
        allc: dict[str, list[str]] = {}
        for c in store.list_collections():
            allc.setdefault(c["shard"], []).append(c["collection"])
            if c["kind"] != "conversation":
                out.setdefault(c["shard"], []).append(c["collection"])
        _names_cache.update(at=now, names=out, all=allc, stamp=stamp)
    return _names_cache["all"] if conversations else _names_cache["names"]


def _type_of(ref: str, rows: dict[str, dict]) -> str:
    if ref.startswith("news:"):
        return "news"
    return (rows.get(ref) or {}).get("category") or "general"   # 本（category=book）は一般から分けて book。守りは文書の方針が決める


def _norm_number(text: str) -> str:
    return re.sub(r"[^0-9A-Z]", "", unicodedata.normalize("NFKC", text or "").upper())


def exact_refs(q: str, rows: dict[str, dict]) -> list[str]:
    """番号の完全一致（特許番号・規格番号・AC 20-115D・MIL-STD-810H など。表記ゆれを吸収）。"""
    out: list[str] = []
    if textproc.has_explicit_syntax(q):
        return out
    for ref in documents.find_by_identifier(q):
        if ref in rows and ref not in out:
            out.append(ref)
    squeezed = _norm_number(q)
    if squeezed:
        for ref, row in rows.items():
            n = _norm_number(row.get("number") or "")
            bare = re.sub(r"[AB]\d?$", "", n) if re.match(r"^[A-Z]{2}\d", n) else n          # 公報番号の種別（A・B1 など）は問いに無くてもよい
            if (len(n) >= 6 and n in squeezed or len(bare) >= 8 and bare in squeezed) and ref not in out:
                out.append(ref)
    return out


def _doc_order(hits: list[dict], limit: int) -> list[tuple[str, str]]:
    """断片の順位 → 文書の順位（最初に出た断片の本文を抜粋に）。"""
    seen: dict[str, str] = {}
    for h in hits:
        if h["doc_ref"] not in seen:
            seen[h["doc_ref"]] = h["text"]
        if len(seen) >= limit:
            break
    return list(seen.items())


def meta_scores(q: str, rows: dict[str, dict], limit: int = POOL) -> list[str]:
    """項目（番号・題名・訳題・出願人・発行元・要約）の語の一致。足りた語の重み（希な語ほど大きい）の割合で並べる。"""
    _rows_cache_ready = _rows_cache["tokens"]
    toks = {t for t in textproc.tokens(q) if len(t) >= 2}
    if not toks:
        return []
    n = max(1, len(_rows_cache["rows"]))
    weight = {t: 1.0 + (n / (1 + _rows_cache["df"].get(t, 0))) ** 0.5 for t in toks}
    total = sum(weight.values())
    scored = []
    for ref, rt in _rows_cache_ready.items():
        got = sum(w for t, w in weight.items() if t in rt)
        if got / total >= 0.34:
            scored.append((got / total, ref))
    scored.sort(reverse=True)
    return [ref for _, ref in scored[:limit]]


def _terms(q: str) -> list[str]:
    out: list[str] = []
    for t in _RUN.findall(unicodedata.normalize("NFKC", q)):
        t = t.lower()
        if t not in out and len(t) >= 2:
            out.append(t)
    return out[:6]


def _news_conn() -> sqlite3.Connection | None:
    from app.news import db as news_db

    if not news_db.path().exists():
        return None
    conn = sqlite3.connect(f"file:{news_db.path()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def news_term_search(q: str, user_id: int | None, *, limit: int = POOL, translated: bool = True) -> list[dict]:
    """ニュースの語の一致（題・抜粋・話題・日本語訳）。前もって作る索引（search_index の nf）を引く。索引が使えなければ news_items を直に走査する。"""
    from app.news import db as news_db

    try:
        if news_db.path().exists():
            search_index.ensure("news", _stamp_of("news"), lambda: search_index.refresh_news(news_db.path(), force=True))
            return search_index.news_search(q, user_id, limit=limit)
    except Exception as exc:  # noqa: BLE001 - 索引が使えなければ従来の走査へ
        logger.warning("ニュースの索引が使えません: %s", exc)
    return _news_term_scan(q, user_id, limit=limit, translated=translated)


def _news_term_scan(q: str, user_id: int | None, *, limit: int = POOL, translated: bool = True) -> list[dict]:
    """ニュースの DB（news_items）の語の一致。題・抜粋・話題・**日本語訳（summary_ja）** を引く。語の半分以上が当たった記事を、当たった数・新しさの順に。"""
    terms = _terms(q)
    if not terms:
        return []
    cols = "COALESCE(title,'') || ' ' || COALESCE(summary,'') || ' ' || COALESCE(topics,'') || ' ' || COALESCE(gist,'')"
    if translated:
        cols += " || ' ' || COALESCE(summary_ja,'')"
    expr = " + ".join(f"(instr(lower({cols}), ?) > 0)" for _ in terms)
    need = max(1, -(-len(terms) // 2))
    sql = (f"SELECT id, kind, source, title, url, summary, summary_ja, published_at, ({expr}) AS hits FROM news_items "
           f"WHERE (user_id IS NULL OR user_id = ?) AND ({expr}) >= ? ORDER BY hits DESC, published_at DESC LIMIT ?")
    conn = _news_conn()
    if conn is None:
        return []
    try:
        return [dict(r) for r in conn.execute(sql, [*terms, user_id, *terms, need, limit])]
    finally:
        conn.close()


def _news_conn_exists() -> bool:
    from app.news import db as news_db

    return news_db.path().exists()


def news_hidden(urls: list[str], user_id: int | None) -> set[str]:
    """ニュースの DB にあるが、この人には見えない（他の人宛ての）記事の URL。"""
    conn = _news_conn() if urls else None
    if conn is None:
        return set()
    try:
        out: set[str] = set()
        for i in range(0, len(urls), 400):
            part = urls[i:i + 400]
            for r in conn.execute(f"SELECT url, user_id FROM news_items WHERE url IN ({','.join('?' * len(part))})", part):
                if r["user_id"] is not None and r["user_id"] != user_id:
                    out.add(r["url"])
        return out
    finally:
        conn.close()


def news_meta(urls: list[str], user_id: int | None) -> dict[str, dict]:
    if not urls:
        return {}
    conn = _news_conn()
    if conn is None:
        return {}
    try:
        out: dict[str, dict] = {}
        for i in range(0, len(urls), 400):
            part = urls[i:i + 400]
            marks = ",".join("?" * len(part))
            for r in conn.execute(
                    f"SELECT id, kind, source, title, url, summary, summary_ja, published_at, user_id FROM news_items WHERE url IN ({marks})", part):
                if r["user_id"] is None or r["user_id"] == user_id:
                    out[r["url"]] = dict(r)
        return out
    finally:
        conn.close()


def news_doc_ids(urls: list[str]) -> dict[str, int]:
    if not urls or not store.shard_path("news").exists():
        return {}
    conn = store.connect("news")
    try:
        out: dict[str, int] = {}
        for i in range(0, len(urls), 400):
            part = urls[i:i + 400]
            marks = ",".join("?" * len(part))
            for r in conn.execute(f"SELECT id, url FROM documents WHERE url IN ({marks})", part):
                out[r["url"]] = int(r["id"])
        return out
    finally:
        conn.close()


def shard_lists(shard: str, names: list[str], q: str, q_en: str, vector, model: str, limit: int = POOL, phase: str = "all") -> dict[str, list[tuple[str, str, dict]]]:
    """1 つの分野を、語（fts）・意味（vector）・訳した語（fts_en）で別々に引く。戻りは リスト名 → [(文書の参照, 当たった本文, 文書の行)]。"""
    out: dict[str, list] = {}
    if not names:
        return out
    jobs = []
    if phase in ("all", "text"):
        jobs.append(("fts", q, "fulltext", None))
    if phase in ("all", "en") and q_en:
        jobs.append(("fts_en", q_en, "fulltext", None))
    if vector is not None and phase in ("all", "vector"):
        jobs.append(("vector", q, "vector", vector))
    for key, question, mode, vec in jobs:
        hits = store.search(names, question, query_vector=vec, model=model, mode=mode, limit=limit * 6)
        docs = _doc_order(hits, limit)
        by_ref = {h["doc_ref"]: h for h in hits}
        out[key] = [(ref, text, by_ref[ref]) for ref, text in docs]
    return out


# ---- 検索の本体 ----

@dataclass
class Params:
    q: str
    types: tuple[str, ...] = TYPES
    date_from: str = ""
    date_to: str = ""
    publisher: str = ""
    assignee: str = ""
    section: str = ""
    source: str = ""          # local / noesis / ""（両方）
    sort: str = "relevance"
    page: int = 1
    per_page: int = 20
    collections: tuple[str, ...] = ()      # 範囲の指定（会話の結び付け・分野の指定）。守るコレクションがあれば Noesis へは問わない
    consumer: str = "human"                # human（画面）/ local / cloud（MCP）
    bound: tuple[str, ...] = ()
    user_id: int | None = None
    rerank: bool = True
    translate: bool = True
    noesis: bool = True
    fields: tuple[str, ...] = ()           # 欄の指定（title・abstract・claims・problem・solution・effects・body・scope・number）。空は全部
    related: bool = False                  # 上位の文書から 1 段だけ書誌の関係（引用する・引用される・別の版）を足す（特許の「公報」・Flow の「資料」が使う）
    index: bool = True                     # 欄の索引（search_index）を使う（評価の前後比較で切る）
    conversations: bool = False            # 会話の資料も探す（旧 POST /knowledge/find の include_conversations）
    claims: str = "all"                    # claims を引くとき independent（独立請求項だけ）/ all
    noesis_kinds: tuple[str, ...] = ()     # Noesis へ求める行の種類（空＝既定の分け合い。("doc",) なら文書の行だけを深く。開発の文脈 dev_context が使う）
    noesis_wait: float = 0.0               # Noesis を待つ上限（秒）。0＝既定の NOESIS_WAIT_S
    intent_weights: bool | None = None     # 問いの性格による資料の種類の重み（search_weights）。None＝AI の道（consumer が local・cloud）だけ入。画面（human）は人が分野を選ぶので入れない（2026-12-13 利用者）
    exclude_protected: bool = False        # 読んだ会話に鍵の要る資料（守る資料・案件・アイデア）は、出さずに件数だけを数える（鍵を付けられない呼び手 = 調査）
    locked: bool | None = None             # 会話に鍵があるか（None＝会話の秘密のスコープに従う）。資料の関所（access_gate）の入力
    cumulative: bool = False               # 続きの読み込み（画面）: 先頭からこのページの終わりまでを返す。続きのページは深く探し直して順位が動くので、ページの切れ目で抜けないように


def parse_types(value: str | list[str] | tuple[str, ...] | None) -> tuple[str, ...]:
    if not value:
        return TYPES
    items = value.split(",") if isinstance(value, str) else list(value)
    items = [i.strip() for i in items if i and i.strip()]
    bad = [i for i in items if i not in TYPES]
    if bad:
        raise SearchError(f"types に未知の種類があります: {bad}。{list(TYPES)} から選びます")
    return tuple(dict.fromkeys(items)) or TYPES


def _date(value: str) -> str:
    value = (value or "").strip()
    if value and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", value):
        raise SearchError("日付は YYYY・YYYY-MM・YYYY-MM-DD の形です")
    return value


def _day(value) -> str:
    return str(value or "")[:10]


def _row_date(c: Cand) -> str:
    return _day(c.row.get("date"))


def _passes(c: Cand, p: Params) -> bool:
    d = _row_date(c)
    if p.date_from and (not d or d < p.date_from):
        return False
    if p.date_to and (not d or d[:len(p.date_to)] > p.date_to):
        return False
    if p.assignee or p.section:
        if c.type != "patent":
            return False
        if p.assignee and p.assignee.lower() not in " ".join(c.row.get("assignees") or []).lower():
            return False
        if p.section and p.section.upper() not in (c.row.get("sections") or []):
            return False
    if p.publisher:
        pub = (c.row.get("publisher") or c.row.get("media") or "").lower()
        if p.publisher.lower() not in pub:
            return False
    return True


LIST_WEIGHTS = {"idx": 2.0, "idx_en": 1.5, "noesis": 1.5, "title": 1.0, "exact": 1.0, "terms": 1.5, "terms_en": 0.7}      # 欄の索引・Noesis は精密な順位なので重く（評価で決めた）


def _title_signal(cands: dict[str, Cand], q: str) -> None:
    """題名（4 文字以上）が問いにそのまま入っている候補を 1 本の順位にする（物・出来事・製品名の名指し）。長い題名ほど上。"""
    nq = _title_key(q)
    hits = []
    for c in cands.values():
        for t in (c.row.get("title"), c.row.get("title_ja")):
            k = _title_key(t or "")
            if len(k) >= 4 and k in nq:
                hits.append((len(k), c))
                if k == nq:
                    c.named = True
                break
    hits.sort(key=lambda h: -h[0])
    for rank, (_, c) in enumerate(hits[:POOL], 1):
        c.ranks.setdefault("title", rank)


_CUES = {
    "news": re.compile(r"ニュース|最新|発売|発表|公開|リリース|速報|今日|昨日|今週|先週|今月|\d{4}年|\d+月\d+日|release|launch|announce|news", re.I),
    "patent": re.compile(r"特許|公報|請求項|出願|発明|クレーム|patent|claim", re.I),
    "standard": re.compile(r"規格|標準|試験方法|\bAC\s*\d|MIL-|\bJIS\b|\bISO\b|\bIEC\b|FAA|standard", re.I),
}
CUE_BOOST = 1.25
CHAT_PENALTY = 0.35        # 会話由来の資料（collection が chat- で始まる参照文献・Web 回答のメモ）は、明示しない限り下げる
_CHAT_HINT = re.compile(r"会話|チャット|参照文献|web回答|web検索|ウェブ回答", re.I)


def _is_chat(c: Cand) -> bool:
    return str(c.row.get("collection") or "").startswith("chat-")


def _bias(c: Cand, q: str, explicit_general: bool) -> float:
    """問いの性質で種類ごとの重みを変える（ニュースらしい語・特許らしい語・規格らしい語）。会話由来の資料は下げる。"""
    f = 1.0
    cue = _CUES.get(c.type) or (_CUES["news"] if c.type in ("thing", "event") else None)
    if cue is not None and cue.search(q):
        f *= CUE_BOOST
    if _is_chat(c) and not explicit_general and not _CHAT_HINT.search(q):
        f *= CHAT_PENALTY
    return f


def _rrf(cands: dict[str, Cand], weights: dict[str, float] | None = None) -> None:
    weights = weights or LIST_WEIGHTS
    for c in cands.values():
        c.rrf = sum(weights.get(name, 1.0) / (RRF_K + r) for name, r in c.ranks.items())
        if c.exact:
            c.rrf += EXACT_BOOST


def _add(cands: dict[str, Cand], ref: str, typ: str, name: str, rank: int, row: dict | None = None, text: str = "") -> Cand:
    c = cands.get(ref)
    if c is None:
        c = cands[ref] = Cand(ref=ref, type=typ, row=row or {})
    c.ranks.setdefault(name, rank)
    if text and not c.hit_text:
        c.hit_text = text
    return c


def _news_row(meta: dict) -> dict:
    translated = bool(meta.get("summary_ja"))
    return {"title": meta["title"], "title_ja": "", "date": _day(meta["published_at"]), "media": meta["source"], "url": meta["url"],
            "translated": translated, "news_kind": meta["kind"], "summary": meta.get("summary_ja") or meta.get("summary") or "",
            "category": "news", "collection": "news", "sensitivity": "public"}


def local_candidates(p: Params, q_en: str, vector, model: str, phase: str = "all", depth: int = POOL) -> tuple[dict[str, Cand], dict]:
    """手元の候補（種類をまたいで、参照 → Cand）。同期（スレッドで呼ぶ）。depth はリストごとに取る数（続きのページで深くする）。"""
    rows = rows_by_ref()
    names = collection_names(p.conversations)
    want = [t for t in p.types if t in LOCAL_TYPES and not (p.fields and t == "news")]
    cands: dict[str, Cand] = {}
    info = {"lists": {}}
    shards = []
    if any(t in want for t in ("patent", "standard", "paper", "general", "book", "research")):
        shards += ["patents", "standards", "general"]
    if "news" in want:
        shards.append("news")
    scope = set(p.collections)
    focus = bool(p.fields) and any(t in want for t in ("patent", "standard", "paper", "general", "book", "research"))
    idx_ok = False
    if phase in ("all", "text", "en") and any(t in want for t in ("patent", "standard", "paper", "general", "book", "research")) and p.index:
        try:
            t_i = time.monotonic()
            search_index.ensure("docs", _stamp_of("docs"), lambda: search_index.refresh(rows, force=True))
            info["index_refresh_ms"] = round((time.monotonic() - t_i) * 1000, 1)
            for name, query in (("idx", p.q), ("idx_en", q_en if p.translate else "")):
                if not query or (phase == "text" and name == "idx_en") or (phase == "en" and name == "idx"):
                    continue
                n_idx = 0
                for rank, h in enumerate(search_index.search(query, fields=p.fields or None, claims=p.claims, limit=depth), 1):
                    n_idx = rank
                    ref = h["ref"]
                    typ = _type_of(ref, rows)
                    if typ not in want or (scope and rows.get(ref, {}).get("collection") not in scope):
                        continue
                    c = _add(cands, ref, typ, name, rank, rows.get(ref))
                    if name == "idx":
                        c.row = {**c.row, "_claims": h["claims"], "_fields": h["fields"]}
                    if not c.hit_text:
                        c.hit_text = search_index.field_text(ref, h["field"], h["n"])
                info["lists"][name] = n_idx
            idx_ok = True
            info["idx_ms"] = round((time.monotonic() - t_i) * 1000, 1)
        except Exception as exc:  # noqa: BLE001 - 索引が使えなければ従来の道だけで探す
            logger.warning("欄の索引が使えません: %s", exc)
    t_s = time.monotonic()
    for shard in shards:
        if focus and idx_ok and shard != "news":
            continue
        if (phase == "vector" and vector is None) or (phase == "en" and (not q_en or shard == "news")):
            continue
        nm = [n for n in names.get(shard, []) if not scope or n in scope]
        # 訳した語は特許・規格・論文・一般だけに足す（評価 2026-12-02: ニュースへ足すと Recall が 0.54→0.44 に下がった）
        lists = shard_lists(shard, nm, p.q, q_en if p.translate and shard != "news" else "", vector if not p.fields else None, model, limit=depth, phase=phase)
        for name, items in lists.items():
            info["lists"][f"{shard}.{name}"] = len(items)
            for rank, (ref, text, hit) in enumerate(items, 1):
                if shard == "news":
                    cur = cands.get(ref) or Cand(ref=ref, type="news", row={"url": hit.get("url", ""), "title": hit.get("title", ""), "media": hit.get("source", "")})
                    cands[ref] = cur
                    cur.ranks.setdefault(name, rank)
                    cur.hit_text = cur.hit_text or text
                    continue
                typ = _type_of(ref, rows)
                if typ not in want:
                    continue
                added = _add(cands, ref, typ, name, rank, rows.get(ref), text)
                if not added.locator and isinstance(hit.get("locator"), dict) and hit["locator"].get("pid"):
                    added.locator = hit["locator"]        # 本のページ・行の座標（locator.pid があるときだけ。結果の book に載せる）
    info["shards_ms"] = round((time.monotonic() - t_s) * 1000, 1)
    if phase in ("all", "text") and any(t in want for t in ("patent", "standard", "paper", "general", "book", "research")):
        rows_view = {r: v for r, v in rows.items() if not scope or v["collection"] in scope}
        if not idx_ok:
            for rank, ref in enumerate(meta_scores(p.q, rows_view, depth), 1):
                typ = _type_of(ref, rows)
                if typ in want:
                    _add(cands, ref, typ, "meta", rank, rows.get(ref))
        for ref in exact_refs(p.q, rows_view):
            typ = _type_of(ref, rows)
            if typ in want:
                c = _add(cands, ref, typ, "exact", 1, rows.get(ref))
                c.exact = True
        # 本の表示名を保存した直後も、索引の非同期更新を待たずに書名の完全一致を見つける。
        title_key = _title_key(p.q) if "book" in want and (not p.fields or "title" in p.fields) else ""
        if title_key and not textproc.has_explicit_syntax(p.q):
            for ref, row in rows_view.items():
                if row.get("category") != "book" or not any(
                    _title_key(row.get(field) or "") == title_key for field in ("title", "title_ja")
                ):
                    continue
                c = _add(cands, ref, "book", "exact", 1, row)
                c.exact = True
    if phase in ("all", "text", "en") and "news" in want and (not scope or "news" in scope) and not p.fields:
        # 訳した英語の語でもニュースの索引（前もって作る trigram の索引）を引く。日本語の問い→英語の記事の橋（評価 2026-12-03: ニュース R@10 0.78→0.86・日→英 0.54→0.69）
        for name, query in (("terms", p.q if phase != "en" else ""), ("terms_en", q_en if p.translate and phase != "text" else "")):
            if not query:
                continue
            n_terms = 0
            for rank, m in enumerate(news_term_search(query, p.user_id, limit=depth), 1):
                n_terms = rank
                ref_url = m["url"]
                key = f"url:{ref_url}"
                c = cands.get(key)
                if c is None:
                    c = cands[key] = Cand(ref=key, type="news", row=_news_row(m))
                c.ranks.setdefault(name, rank)
            info["lists"][f"news.{name}"] = n_terms
    # 手元の news は URL で束ねる（断片の検索と語の検索を同じ記事に）
    news_urls = [c.row.get("url") for c in cands.values() if c.type == "news" and c.row.get("url")]
    metas = news_meta(list(dict.fromkeys(news_urls)), p.user_id)
    ids = news_doc_ids(list(dict.fromkeys(news_urls)))
    hidden = news_hidden([u for u in dict.fromkeys(news_urls) if u not in metas], p.user_id)
    merged: dict[str, Cand] = {}
    for ref, c in cands.items():
        if c.type != "news":
            merged[ref] = c
            continue
        url = c.row.get("url")
        meta = metas.get(url)
        if meta is None:
            if url in hidden:
                continue                                   # 見えない記事（他の人宛て）は出さない。ニュースの DB に無い（古くて消えた）記事は出す
            meta = {"title": c.row.get("title", ""), "url": url, "source": c.row.get("media", ""), "published_at": "", "summary": "", "summary_ja": "", "kind": "news"}
        key = f"news:{ids[url]}" if url in ids else f"url:{url}"
        got = merged.get(key)
        if got is None:
            c.ref = key
            c.row = _news_row(meta)
            merged[key] = c
        else:
            for n, r in c.ranks.items():
                got.ranks.setdefault(n, r)
            got.hit_text = got.hit_text or c.hit_text
    return merged, info


def _noesis_type(row: dict) -> str | None:
    kind = row.get("kind")
    if kind == "article":
        return "news"
    if kind in ("thing", "event"):
        return kind
    if kind == "doc":
        shard = str(row.get("source") or "")
        return material_kinds.kind_of_ident(row.get("ident")) or _NOESIS_DOC_TYPE.get(shard, "general")      # 講座・参照コード・ベンチマークは ident で決める（一般には出さない）
    return None


def _noesis_cands(rows: list[dict], want: tuple[str, ...]) -> dict[str, Cand]:
    out: dict[str, Cand] = {}
    seen: dict[str, int] = {}
    for r in rows:
        typ = _noesis_type(r)
        if typ is None or typ not in want:
            continue
        seen[typ] = seen.get(typ, 0) + 1
        key = f"noesis:{r['ref']}"
        c = Cand(ref=key, type=typ, origin=["noesis"], noesis_ref=r["ref"],
                 row={"title": r.get("title") or "", "date": _day(r.get("date")), "media": r.get("source") if typ == "news" else "",
                      "publisher": "", "noesis_source": r.get("source") or "", "ident": r.get("ident") or "", "category": typ, "ai_use": r.get("ai_use") or "allowed",
                      "book": r.get("book") if isinstance(r.get("book"), dict) else None},
                 hit_text=r.get("point") or "")
        c.ranks["noesis"] = seen[typ]
        out[key] = c
    return out


def _title_key(title: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKC", title or "").lower() if ch.isalnum())


def _link_duplicates(local: dict[str, Cand], noesis: dict[str, Cand]) -> dict[str, Cand]:
    """手元と Noesis が同じ資料なら 1 件にして出どころを両方付ける（識別子 → 題名の順）。"""
    idents = federated.local_idents([c.ref for c in local.values() if ":" in c.ref and c.ref.split(":")[0] in federated.LOCAL_SHARDS and c.type != "news"])
    by_ident = {v: k for k, v in idents.items() if v}
    by_title = {(c.type, _title_key(c.row.get("title") or "")): ref for ref, c in local.items() if c.row.get("title")}
    out: dict[str, Cand] = {}
    for key, c in noesis.items():
        ident = c.row.get("ident") or ""
        target = by_ident.get(ident) or by_title.get((c.type, _title_key(c.row.get("title") or "")))
        if target and target in local:
            mine = local[target]
            if "noesis" not in mine.origin:
                mine.origin.append("noesis")
            mine.noesis_ref = c.noesis_ref
            if ident and not mine.row.get("ident"):
                mine.row = {**mine.row, "ident": ident}      # 同じ資料の識別子を結果へ出す（開発の文脈 dev_context が種類を見分ける）
            mine.ranks.setdefault("noesis", c.ranks["noesis"])
            continue
        out[key] = c
    return out


# ---- 判定の呼び口（1 か所）。検索は「見せてよいか・Noesis へ問うか・守る資料か」を access_gate でしか判定しない ----
# 判定の中身は knowledge/access_gate（規則の表 access_rules.json）。ここは検索の形（consumer・鍵）を関所の入力へ写すだけ。

def _tier(p: Params) -> str:
    from app.security import caller_tier

    return caller_tier.tier_of_consumer(p.consumer)


def judge_visible(doc: dict, consumer: str, bound=()) -> bool:
    """この文書を consumer（human・local・cloud＝外部）に見せてよいか。"""
    return access_gate.allowed(doc, consumer, bound)


def judge_noesis(guard_docs: list[dict], names, tier: str = "external") -> bool:
    """Noesis へ問いを出してよいか（用途 noesis_query の規則）。検索語は検査しない。表で止める設定のときだけ止まる。"""
    return federated.noesis_allowed(guard_docs, names, tier)


def judge_protected(doc: dict) -> bool:
    """守る資料か（画面の印のため。結果から外すかどうかには使わない）。"""
    return access_gate.classify(doc) != "public"


def _doc_view(ref: str) -> dict:
    """consumer=cloud・local 用に、権限を判定する文書の形（allowed_for・is_protected_doc が見る項目）。"""
    try:
        return documents.get_document(ref)
    except store.KnowledgeError:
        return {}


def _balance(ordered: list[Cand], page_size: int, offset: int) -> list[Cand]:
    """複数の種類に結果があるとき、先頭から page_size×(ページ) までの中で 1 種類が占める数に上限を付けて入れ替える（偏りの防止）。"""
    kinds = {c.type for c in ordered}
    if len(kinds) < 2:
        return ordered
    window = offset + page_size
    cap = max(2, int(window * SHARE_CAP + 0.999))
    head: list[Cand] = []
    rest: list[Cand] = []
    count: dict[str, int] = {}
    for c in ordered:
        if len(head) < window and count.get(c.type, 0) < cap:
            head.append(c)
            count[c.type] = count.get(c.type, 0) + 1
        else:
            rest.append(c)
    return head + rest


def _highlight(text: str, q: str, q_en: str, width: int = 200) -> tuple[str, list[list[int]]]:
    terms = [t for t in textproc.query_terms(q + " " + q_en) if len(t) >= 2]
    terms += [t for t in _terms(q + " " + q_en)]
    snip = textproc.snippet(text, list(dict.fromkeys(terms)), width) if text else ""
    marks: list[list[int]] = []
    low = textproc.normalize(snip)
    if len(low) == len(snip):
        for t in sorted(set(terms), key=len, reverse=True):
            t = textproc.normalize(t)
            start = 0
            while t and (i := low.find(t, start)) >= 0:
                if not any(i < b and i + len(t) > a for a, b in marks):
                    marks.append([i, i + len(t)])
                start = i + len(t)
    marks.sort()
    return snip, marks


def _details(c: Cand, full: dict) -> dict:
    row = c.row
    if c.type == "patent":
        m = full.get("meta") or {}
        return {"number": row.get("number") or "", "assignees": row.get("assignees") or [], "section": row.get("section") or "",
                "problem": (m.get("problem") or "")[:160], "country": row.get("country") or ""}
    if c.type == "standard":
        m = full.get("meta") or {}
        scope = m.get("scope") or ""
        return {"publisher": row.get("publisher") or "", "number": row.get("number") or "", "revision": row.get("revision") or "",
                "status": row.get("status") or "", "scope": scope[:160]}
    if c.type == "news":
        return {"media": row.get("media") or "", "translated": bool(row.get("translated")), "url": row.get("url") or ""}
    if c.type == "paper":
        return {"doi": row.get("number") or ""}
    if c.type == "book":
        return {"authors": row.get("authors") or [], "publisher": row.get("publisher") or "", "isbn": row.get("number") or "", "year": row.get("date") or ""}
    return {}


def _origin_label(c: Cand) -> dict:
    if c.origin == ["local"]:
        src = {"local": True, "noesis": False}
    else:
        src = {"local": "local" in c.origin, "noesis": "noesis" in c.origin}
    acquired = c.row.get("media") or c.row.get("noesis_source") or c.row.get("collection") or ""
    return {**src, "acquired_from": acquired}


_BOOK_KEYS = ("pid", "koma", "chapter", "heading", "lines")


def book_of(c: Cand) -> dict:
    """結果に載せる本の場所 {pid, koma, chapter, heading, lines}。手元の断片の locator（pid があるとき）か、Noesis の行の book をそのまま通す。
    無ければ空（{}）。画面・search_knowledge・調査の出典が同じ形で読む。"""
    src = c.row.get("book") if isinstance(c.row.get("book"), dict) else c.locator
    if not isinstance(src, dict) or not src.get("pid"):
        return {}
    return {k: src.get(k, [] if k == "lines" else "" if k in ("chapter", "heading") else None) for k in _BOOK_KEYS}


def _present(c: Cand, p: Params, q_en: str, full: dict) -> dict:
    row = c.row
    ref = next((r for r in (c.ref if ":" in c.ref and not c.ref.startswith(("noesis:", "url:")) else "", c.noesis_ref) if r), c.ref)
    local_ref = c.ref if (c.ref.split(":")[0] in store.SHARDS and "local" in c.origin) else ""
    text = c.hit_text or row.get("summary") or ""
    excerpt, marks = _highlight(text, p.q, q_en)
    title = row.get("title") or ""
    return {
        "type": c.type, "ref": ref, "local_ref": local_ref, "noesis_ref": c.noesis_ref,
        "open": ({"via": "knowledge", "ref": local_ref} if local_ref else {"via": "noesis", "ref": c.noesis_ref} if c.noesis_ref
                 else {"via": "url", "ref": row.get("url") or ""}),
        "ident": str(row.get("ident") or ""), "kind": search_weights.material_kind(c),
        "title": title, "title_ja": row.get("title_ja") or "", "excerpt": excerpt, "excerpt_marks": marks,
        "collection": row.get("collection") or "", "sensitivity": row.get("sensitivity") or "", "claims_hit": row.get("_claims") or [],
        "matched_fields": row.get("_fields") or [], "locator": c.locator or {}, "book": book_of(c),
        "date": _row_date(c), "origin": _origin_label(c), "detail": _details(c, full), "exact": c.exact,
        "protected": bool(full.get("protected")),
        "score": {"final": round(c.final, 5), "rrf": round(c.rrf, 5), "rerank": None if c.rerank is None else round(c.rerank, 4),
                  "fts": c.ranks.get("fts") or c.ranks.get("terms"), "vector": c.ranks.get("vector"),
                  "fts_en": c.ranks.get("fts_en") or c.ranks.get("terms_en"), "meta": c.ranks.get("meta"), "noesis": c.ranks.get("noesis")},
    }


def _facets(pool: list[Cand]) -> dict:
    def count(values):
        d: dict[str, int] = {}
        for v in values:
            if v:
                d[v] = d.get(v, 0) + 1
        return [{"name": k, "count": n} for k, n in sorted(d.items(), key=lambda kv: (-kv[1], kv[0]))][:30]

    types = {t: 0 for t in TYPES}
    for c in pool:
        types[c.type] += 1
    return {"types": types,
            "years": sorted(count(_row_date(c)[:4] for c in pool), key=lambda f: f["name"], reverse=True),
            "publishers": count((c.row.get("publisher") or "") for c in pool if c.type == "standard"),
            "assignees": count(a for c in pool if c.type == "patent" for a in (c.row.get("assignees") or [])),
            "sources": count((c.row.get("media") or c.row.get("noesis_source") or "") for c in pool)}


def _rerank_text(c: Cand) -> str:
    row = c.row
    head = " ".join(x for x in (row.get("number") or "", row.get("title_ja") or "", row.get("title") or "") if x)
    body = c.hit_text or row.get("summary") or ""
    return f"{head}\n{body}"[:700]


async def _rerank(q: str, pool: list[Cand]) -> bool:
    from app.workflows import research_tools as rt

    if len(pool) < 2:
        return False
    # 予算を超えても打ち切らずに裏で続ける（shield）。打ち切ると reranker の worker の起動（GPU の初回 約 4 秒）ごと止まって殺され、
    # 次の検索も冷えたままになる。2026-12-13: このため本番の検索で並べ直しが 100 問中 0 回しか効いていなかった（物差し v1）。
    task = asyncio.ensure_future(rt.rerank_scores(q, [_rerank_text(c) for c in pool], len(pool)))
    try:
        scores = await asyncio.wait_for(asyncio.shield(task), RERANK_BUDGET_S)
    except asyncio.TimeoutError:      # 今回は使わない。裏の分は温まりとして残る（結果は捨てる）
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
        return False
    except Exception:  # noqa: BLE001 - reranker が使えないときは飛ばす
        return False
    if not scores:
        return False
    for c, s in zip(pool, scores):
        c.rerank = float(s)
    return True


async def question_vector(q: str, vector_fn=None):
    """問いの埋め込み（同じ問いは覚えて使い回す）。使えなければ (None, "")。"""
    from app.knowledge import context

    key = _norm_q(q).lower()
    cached = _embed_cache.get(key) if not vector_fn else None
    if cached is not None:
        return cached
    vec, mod = await (vector_fn or context.query_vector)(q)
    if vec is not None and not vector_fn:
        if len(_embed_cache) >= EMBED_CACHE_MAX:
            _embed_cache.clear()
        _embed_cache[key] = (vec, mod)
    return vec, mod


async def score_pool(q: str, pool: list[Cand], *, rerank: bool = True, rerank_fn=None, vector=None, model: str = "", intent: bool = False) -> bool:
    """候補の順位の点（final）を付ける。語と意味の合算（rrf）の順位に、並べ直し（reranker）の順位と問いの性格の重みを重ねる。
    串刺し検索と AI の文脈（context.search_and_build）が同じ式を使う（2026-12-26。別々だったので、同じ問いで AI の道だけ MRR が 0.16 低かった）。
    戻りは並べ直しが効いたか。"""
    reranked = False
    if rerank and len(pool) > 1:
        reranked = await (rerank_fn or _rerank)(q, [c for c in pool if not c.exact][:RERANK_POOL])
    if reranked:
        rr = {c.ref: i for i, c in enumerate(sorted((c for c in pool if c.rerank is not None), key=lambda c: -c.rerank), 1)}
        base = {c.ref: i for i, c in enumerate(sorted(pool, key=lambda c: -c.rrf), 1)}
        for c in pool:
            c.final = (EXACT_BOOST if c.exact else 0.0) + (NAME_BOOST if c.named else 0.0) + 1.0 / (RRF_K + base[c.ref]) + (RERANK_WEIGHT / (RRF_K + rr[c.ref]) if c.ref in rr else 0.0)
    else:
        for c in pool:
            c.final = c.rrf + (NAME_BOOST if c.named else 0.0)
    if intent and vector is not None:
        # 物差し v1（評価用 40 問）で MRR 0.357→0.448・時間は増えない（2026-12-13）。LLM は呼ばない（問いの埋め込みを使い回す）
        if model in search_weights._exemplar_vecs:
            factors = search_weights.kind_factors(search_weights.intent_weights(vector, model))
            for c in pool:
                c.final *= factors.get(search_weights.material_kind(c), 1.0)
        else:
            search_weights.prepare_in_background(model)      # 見本の埋め込みは裏で作る（この問いは重みなし）
    return reranked


_embed_cache: dict[str, tuple] = {}
_result_cache: dict[tuple, tuple[float, int, dict]] = {}
_noesis_late: dict[str, tuple[float, list]] = {}


def _stamp_of(kind: str) -> str:
    shards = ("news",) if kind == "news" else ("patents", "standards", "general")
    out = []
    for shard in shards:
        path = store.shard_path(shard)
        try:
            out.append(str(path.stat().st_mtime_ns // 1000))
        except OSError:
            out.append("0")
    if kind == "news":
        from app.news import db as news_db

        try:
            out.append(str(news_db.path().stat().st_mtime_ns // 1000))
        except OSError:
            pass
    return ",".join(out)


def _stamp() -> int:
    """データが変わったか（分野の DB・ニュースの DB の更新時刻）。変われば結果の覚えを無効にする。"""
    total = 0
    for shard in store.SHARDS:
        path = store.shard_path(shard)
        for suffix in ("", "-wal"):
            try:
                total += int(path.with_name(path.name + suffix).stat().st_mtime_ns // 1000)
            except OSError:
                pass
    return total


def _cache_key(p: Params) -> tuple:
    return (p.q, p.types, p.date_from, p.date_to, p.publisher, p.assignee, p.section, p.source, p.sort, p.page, p.per_page, p.collections,
            p.consumer, p.locked, p.exclude_protected, p.bound, p.user_id, p.rerank, p.translate, p.noesis, p.fields, p.claims, p.conversations, p.index, p.related, p.cumulative, p.intent_weights, p.noesis_kinds)


async def search(p: Params, *, vector_fn=None, noesis_fn=None, rerank_fn=None, use_cache: bool = True) -> dict:
    """同じ問いの結果は短い間（RESULT_TTL）覚える。分野・ニュースの DB が変われば無効。評価・試験の差し替え（fn）があるときは覚えない。"""
    key = _cache_key(p)
    cacheable = use_cache and not (vector_fn or noesis_fn or rerank_fn)
    if cacheable:
        hit = _result_cache.get(key)
        stamp = _stamp()
        if hit and time.monotonic() - hit[0] < RESULT_TTL and hit[1] == stamp:
            out = {**hit[2], "cached": True}
            out["took_ms"] = 0.5
            return out
    out = await _search(p, vector_fn=vector_fn, noesis_fn=noesis_fn, rerank_fn=rerank_fn)
    if cacheable and not out.get("_degraded"):      # 意味の検索が間に合わなかった結果は覚えない（次の同じ問いで完全な結果を返す）
        if len(_result_cache) > 300:
            _result_cache.clear()
        _result_cache[key] = (time.monotonic(), _stamp(), out)
    return out


async def _search(p: Params, *, vector_fn=None, noesis_fn=None, rerank_fn=None) -> dict:
    """串刺し検索。戻りは API の形（items・facets・took_ms・notes・total…）。vector_fn・noesis_fn・rerank_fn は評価・試験で差し替える。"""
    started = time.monotonic()
    q = " ".join((p.q or "").split())
    if not q:
        raise SearchError("q は 1 文字以上")
    if p.sort not in SORTS:
        raise SearchError(f"sort は {list(SORTS)}")
    if p.source and p.source not in SOURCES:
        raise SearchError(f"source は {list(SOURCES)}")
    p.q = q
    notes: list[str] = []
    timing: dict[str, float] = {}
    depth = page_depth(p)
    want_local = p.source in ("", "local")
    want_noesis = p.source in ("", "noesis") and p.noesis

    # 訳・埋め込みは先に始め、語の検索（欄の索引・FTS）と重ねる（待ちを隠す）
    t0 = time.monotonic()
    trans_task = asyncio.ensure_future(translate_with_budget(q, TRANSLATE_BUDGET_S, t0)) if (p.translate and want_local) else None

    embed_task = asyncio.ensure_future(question_vector(q, vector_fn)) if want_local else None
    q_en, tstate = ("", "off")
    degraded = False
    vector, model = None, ""
    local: dict[str, Cand] = {}
    info: dict = {}
    if want_local:
        t1 = time.monotonic()
        text_task = asyncio.ensure_future(asyncio.to_thread(local_candidates, p, "", None, "", "text", depth))      # 日本語の問いの語の検索は、訳・埋め込みを待たずに始める
        if trans_task is not None:
            q_en, tstate = await trans_task
            if tstate.startswith("skipped"):
                notes.append("検索語の英訳は使いませんでした（" + {"skipped:slow": "予算内に返らなかった", "skipped:busy": "別の訳が動いている",
                                                              "skipped:error": "手元の LLM が使えない"}.get(tstate, tstate) + "）")
        timing["translate"] = round((time.monotonic() - t0) * 1000, 1)
        local, info = await text_task
        if q_en:
            en_cands, info_en = await asyncio.to_thread(local_candidates, p, q_en, None, "", "en", depth)
            info["lists"].update({f"en.{k}": v for k, v in info_en.get("lists", {}).items()})
            for key, c in en_cands.items():
                got = local.get(key)
                if got is None:
                    local[key] = c
                else:
                    for n, r in c.ranks.items():
                        got.ranks.setdefault(n, r)
        timing["text"] = round((time.monotonic() - t1) * 1000, 1)
        t_v = time.monotonic()
        left = max(0.0, EMBED_WAIT_S - (time.monotonic() - t0))
        try:
            vector, model = await asyncio.wait_for(asyncio.shield(embed_task), timeout=left if not embed_task.done() else None)
        except asyncio.TimeoutError:      # 間に合わなければ語の結果だけで先に返す。埋め込みは裏で続けて覚える（同じ問いの次は意味も入る）
            vector, model, degraded = None, "", True
            embed_task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
            notes.append("意味の検索は間に合わなかったため、語の結果を先に返しました（同じ問いをもう一度出すと意味の結果も入ります）")
        timing["embed_wait"] = round((time.monotonic() - t_v) * 1000, 1)
        if vector is None and not degraded:
            notes.append("埋め込みが使えないため、語の一致だけで探しました")
        elif vector is not None:
            t_v2 = time.monotonic()
            vec_cands, _ = await asyncio.to_thread(local_candidates, p, q_en, vector, model, "vector", depth)
            for key, c in vec_cands.items():
                got = local.get(key)
                if got is None:
                    local[key] = c
                else:
                    for n, r in c.ranks.items():
                        got.ranks.setdefault(n, r)
                    got.hit_text = got.hit_text or c.hit_text
            timing["vector"] = round((time.monotonic() - t_v2) * 1000, 1)
        timing["local"] = round((time.monotonic() - t1) * 1000, 1)
        timing["index"] = info.get("idx_ms", 0.0)
        timing["fts"] = info.get("shards_ms", 0.0)
    # 資料の関所（access_gate）: 呼び手の区分と会話の鍵で、守る資料・自分の案件・アイデアを外す。画面（human）は全部見える
    pre_filter = dict(local)
    tier = _tier(p)
    locked = access_gate.current_locked() if p.locked is None else p.locked
    access: dict = {"tier": tier, "locked": locked, "need_lock": False, "lock_after": False, "hidden": 0}
    if tier != "human":
        def check() -> None:
            for ref, c in list(local.items()):
                if c.type == "news":
                    continue
                full = _doc_view(ref)
                d = access_gate.decide({**full, "collection": full.get("collection")}, tier=tier, locked=locked, bound=p.bound) if full else None
                if d is None or not d.visible or (d.lock_after and p.exclude_protected):
                    local.pop(ref)
                    access["hidden"] += 1
                    access["need_lock"] = access["need_lock"] or bool(d and (d.need_lock or d.lock_after))
                elif d.lock_after:
                    access["lock_after"] = True
        await asyncio.to_thread(check)
        if access["need_lock"]:
            notes.append(access_gate.NEED_LOCK_NOTICE)
    _rrf(local)
    _rrf(pre_filter)

    # Noesis（守る資料が手元の上位・範囲にあれば問わない）
    noesis: dict[str, Cand] = {}
    noesis_state = "none"      # 画面が出どころを 1 行で言うための状態: used・not_linked・guarded（守る資料があるので問わない）・late・error・none（問う対象でない）
    if want_noesis and any(t in p.types for t in ("news", "thing", "event", "patent", "standard", "paper", "general") + material_kinds.NOESIS_IDS):
        top_local = sorted(pre_filter.values(), key=lambda c: -c.rrf)[:max(p.per_page, 10)]
        guard = [{"ref": c.ref, "collection": c.row.get("collection") or ("news" if c.type == "news" else ""),
                  "sensitivity": c.row.get("sensitivity") or "public", "ai_use": c.row.get("ai_use") or "allowed"}
                 for c in top_local if c.ref.split(":")[0] in store.SHARDS]
        names = list(p.collections) or None
        t2 = time.monotonic()
        if not federated.enabled():
            noesis_state = "not_linked"
            notes.append("Noesis には問いませんでした（つないでいない・設定が切）")
        elif not await asyncio.to_thread(judge_noesis, guard, names, tier):
            noesis_state = "guarded"
            notes.append("Noesis には問いませんでした（守る資料が結果か範囲にあるため。手元の結果だけです）")
        else:
            try:
                n_limit = max(40, depth)
                late_key = (q if n_limit == 40 else f"{q}\n{n_limit}") + (f"\n{','.join(p.noesis_kinds)}" if p.noesis_kinds else "") + f"\n@{p.consumer}"      # consumer ごとに通す範囲が違う（cloud へ家の中だけの行を使い回さない）
                late = _noesis_late.get(late_key)
                if late and time.monotonic() - late[0] < RESULT_TTL:
                    rows = late[1]
                else:
                    fut = asyncio.ensure_future(asyncio.to_thread(noesis_fn or functools.partial(federated.fetch_noesis, kinds=list(p.noesis_kinds) if p.noesis_kinds else None, consumer=p.consumer), q, limit=n_limit))

                    def _keep(f, q=late_key):
                        if not f.cancelled() and f.exception() is None:
                            if len(_noesis_late) > 300:
                                _noesis_late.clear()
                            _noesis_late[q] = (time.monotonic(), f.result())
                    fut.add_done_callback(_keep)
                    rows = await asyncio.wait_for(asyncio.shield(fut), p.noesis_wait or NOESIS_WAIT_S)
                noesis = _link_duplicates(local, _noesis_cands(rows, p.types))
                noesis_state = "used"
            except asyncio.TimeoutError:
                noesis_state = "late"
                notes.append("Noesis の答えが遅いため、手元の結果を先に返しました（同じ問いをもう一度出すと Noesis の分が入ります）")
            except Exception as exc:  # noqa: BLE001 - Noesis が答えなくても手元の結果は返す
                noesis_state = "error"
                notes.append("Noesis が答えませんでした（" + (getattr(exc, "message", None) or type(exc).__name__)[:60] + "）。手元の結果だけです")
        timing["noesis"] = round((time.monotonic() - t2) * 1000, 1)
        _rrf(noesis)

    pool_all: dict[str, Cand] = {**local, **noesis}
    for c in pool_all.values():
        if c.type == "news" and "local" in c.origin and "noesis" in c.origin:
            pass
    _title_signal(pool_all, q)
    _rrf(pool_all)
    explicit_general = bool(p.collections) or tuple(p.types) in (("general",), ("paper", "general"))
    for c in pool_all.values():
        if not c.exact:
            c.rrf *= _bias(c, q, explicit_general) * (VECTOR_ONLY_FACTOR if set(c.ranks) == {"vector"} else 1.0)
    # 種類ごとに上位を取る（ニュースが件数で上を占めない）。絞り込みの後に
    by_type: dict[str, list[Cand]] = {}
    for c in pool_all.values():
        if set(c.ranks) == {"vector"} and c.ranks["vector"] > VECTOR_ONLY_MAX_RANK and not c.exact:
            continue
        if c.type in p.types and _passes(c, p):
            by_type.setdefault(c.type, []).append(c)
    pool: list[Cand] = []
    keep = max(depth, p.page * p.per_page)
    truncated = False
    for typ, items in by_type.items():
        items.sort(key=lambda c: (-c.rrf, c.ref))
        truncated = truncated or len(items) > keep
        pool += items[:keep]
    pool.sort(key=lambda c: (-c.rrf, c.ref))
    pool = pool[:MAX_POOL_TOTAL if depth <= POOL else MAX_POOL_DEEP]

    timing["merge_start"] = round((time.monotonic() - started) * 1000, 1)
    use_intent = p.intent_weights if p.intent_weights is not None else p.consumer != "human"
    t3 = time.monotonic()
    wanted = p.rerank and len(pool) > 1 and p.sort == "relevance"
    reranked = await score_pool(q, pool, rerank=wanted, rerank_fn=rerank_fn, vector=vector, model=model, intent=use_intent and p.sort == "relevance")
    if wanted:
        timing["rerank"] = round((time.monotonic() - t3) * 1000, 1)
        if not reranked:
            notes.append("reranker が使えないため、語と意味の合算の順です")
    if p.sort == "newest":
        pool.sort(key=lambda c: (_row_date(c), c.final), reverse=True)
    else:
        pool.sort(key=lambda c: (-c.final, c.ref))
    offset = (p.page - 1) * p.per_page
    ordered = _balance(pool, p.per_page, offset) if p.sort == "relevance" else pool
    page = ordered[0 if p.cumulative else offset:offset + p.per_page]

    def hydrate() -> list[dict]:
        out = []
        for c in page:
            full = {}
            if c.type in ("patent", "standard") and c.ref.split(":")[0] in store.SHARDS:
                try:
                    d = documents.get_document(c.ref)
                    full = {"meta": d["meta"], "protected": _protected(d)}
                except store.KnowledgeError:
                    pass
            elif c.type in ("paper", "general", "book", "research") and c.ref.split(":")[0] in store.SHARDS:
                full = {"protected": _protected({"ref": c.ref, "collection": c.row.get("collection"), "sensitivity": c.row.get("sensitivity"),
                                                 "ai_use": c.row.get("ai_use")})}
            elif c.ref.startswith("noesis:") and c.row.get("ai_use") in ("local_only", "prohibited"):
                full = {"protected": True}      # Noesis の家の中だけの文書（非営利の公開講座など）。画面に守る印を出す（クラウドの consumer へは doc_visible が来させない）
            out.append(_present(c, p, q_en, full))
        return out

    def expand() -> list[dict]:
        """上位 3 件の文書から書誌の関係を 1 段だけ（元の documents.search_documents の 1 hop と同じ。種類の規則の外＝ページの後ろに足す）。"""
        have = {c.ref for c in pool}
        out: list[dict] = []
        rows = rows_by_ref()
        for c in [c for c in page if c.ref.split(":")[0] in store.SHARDS and c.type != "news" and "local" in c.origin][:3]:
            for rel in documents.related_documents(c.ref, limit=3):
                d = access_gate.decide(rel, tier=tier, locked=locked, bound=p.bound)
                if rel["ref"] in have or not d.visible or (d.lock_after and p.exclude_protected):
                    continue
                have.add(rel["ref"])
                row = rows.get(rel["ref"]) or {"title": rel["title"], "collection": rel["collection"], "sensitivity": rel["sensitivity"], "ai_use": rel["ai_use"]}
                cand = Cand(ref=rel["ref"], type=_type_of(rel["ref"], rows), row=row)
                cand.final = cand.rrf = round(c.final * 0.5, 5)
                item = _present(cand, p, q_en, {})
                item.update(relation=rel["relation"], via=rel["via"], **{"from": c.ref})
                out.append(item)
        return out[:documents.MAX_RELATED]

    items = await asyncio.to_thread(hydrate)
    related = await asyncio.to_thread(expand) if p.related else []
    total = len(pool)
    # 続きがあるか: このページの後ろに残りがある・または掘った深さいっぱいまで候補が返っている（もっと深く掘れば出る）
    saturated = truncated or any(n >= depth for n in (info.get("lists") or {}).values())
    more = offset + p.per_page < total or (saturated and depth < MAX_DEPTH and bool(page))
    _record_health(degraded=degraded, rerank_wanted=bool(p.rerank and p.sort == "relevance" and len(pool) > 1), reranked=reranked, noesis_state=noesis_state)
    return {"items": items, "total": total, "more": more, "depth": depth, "page": p.page, "per_page": p.per_page, "pages": max(1, -(-total // p.per_page)),
            "facets": _facets(pool), "took_ms": round((time.monotonic() - started) * 1000, 1), "notes": notes,
            "query": {"q": q, "q_en": q_en, "translation": tstate, "types": list(p.types), "sort": p.sort, "reranked": reranked, "noesis": noesis_state,
                      "noesis_used": bool(noesis) or any(c for c in local.values() if "noesis" in c.origin)},
            "timing_ms": timing, "related": related, "access": access, "_degraded": degraded, "_cands": pool}


async def noesis_rows(question: str, *, consumer: str, locked: bool | None, bound=()) -> list[dict]:
    """LLM の文脈へ足す Noesis の行。入口は search() 1 本（Noesis を引くのも関所を通る）。つないでいない・答えが無いときは空。
    手元の検索の結果には依らないので、呼び手は手元の検索と並べて始めてよい。"""
    if not federated.enabled():
        return []
    try:
        found = await search(Params(q=question, source="noesis", consumer=consumer, locked=locked, bound=tuple(bound), per_page=4,
                                    rerank=False, translate=False), use_cache=True)
    except Exception:  # noqa: BLE001 - Noesis が答えなくても手元の結果は返す
        return []
    return found.get("items", [])


def noesis_section(items: list[dict], *, first_label: int = 1, budget: int = 2500):
    """noesis_rows の行を、番号つきの資料の文に組む。戻りは (本文, 出典の一覧, 画面に出す抜粋)。入る物が無ければ None。"""
    parts, sources, excerpts, used = [], [], {}, 0
    for it in items:
        if not it.get("noesis_ref") or it.get("local_ref"):
            continue
        label = f"D{first_label + len(sources)}"
        piece = f"[{label}] {it['title']}（Noesis）\n{str(it.get('excerpt') or '')[:600]}"
        if used + len(piece) > budget:
            break
        used += len(piece)
        parts.append(piece)
        sources.append({"label": label, "ref": it["noesis_ref"], "title": it["title"], "collection": "Noesis", "relation": "noesis",
                        "protected": False, "book": {}})
        excerpts[label] = str(it.get("excerpt") or "")[:500]
    return ("\n\n".join(parts), sources, excerpts) if parts else None


# ---- 検索の段が間に合っているか（診断「検索の速さ」）。メモリだけ・直近 HEALTH_N 回 ----
HEALTH_N = 50
_health: list[dict] = []


def _record_health(*, degraded: bool, rerank_wanted: bool, reranked: bool, noesis_state: str) -> None:
    _health.append({"embed": not degraded, "rerank": reranked if rerank_wanted else None,
                    "noesis": None if noesis_state in ("none", "not_linked", "guarded") else noesis_state == "used"})
    del _health[:-HEALTH_N]


def health() -> dict:
    """直近の検索で、意味の検索・並べ直し・Noesis が間に合った割合（対象の回数がある段だけ）。2026-12-13: 埋め込みのサーバーが全コアでコアを取り合い
    1 回 2.7 秒かかって意味の検索がほぼ毎回落ちていた・並べ直しが打ち切りで一度も効いていなかった、を後から気づけるように。"""
    out: dict = {"searches": len(_health)}
    for key in ("embed", "rerank", "noesis"):
        vals = [h[key] for h in _health if h[key] is not None]
        out[key] = {"n": len(vals), "ok_rate": round(sum(vals) / len(vals), 2) if vals else None}
    return out


def _protected(doc: dict) -> bool:
    return judge_protected(doc)


def page_depth(p: Params) -> int:
    """種類ごと・リストごとに掘る深さ。1 ページ目（per_page が POOL 以下）は POOL のまま（速さと順位を変えない）。
    続きのページは 1 ページ先まで掘る（続きがあるかを確かに言えるように）。上限は MAX_DEPTH。"""
    if p.page <= 1 and p.per_page <= POOL:
        return POOL
    return min(MAX_DEPTH, max(POOL, (p.page + 1) * p.per_page))
