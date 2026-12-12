"""横断検索: ControlDeck の統合ナレッジ（search_documents）と Noesis（記事・物・出来事＋知識の分野の特許・規格）を **1 回の問い**でまとめて返す（2026-12-02 利用者「Noesis への同期と検索、横断検索」）。

手元の検索（search_documents）は変えない。ここは「その結果」と「Noesis の結果」を合わせるだけ（新しい検索の道を作らない）。
- Noesis へは noesis_tools.search（1 回。記事・物・出来事・知識の分野の文書を公開の区分だけ）。通信は hub_route.read（読むだけ・手元の写しを既定・遅いとき正本）。
- **守り**: 手元の結果に守る資料が 1 つでもあれば、または調べる範囲に守るコレクションがあれば、Noesis へは問わない（影の読みと同じ規則。noesis_shadow.eligible の考え方）。
  Noesis から返る行は公開の区分・AI 利用可だけ（noesis_tools が検査）。設定 news.hub.features.cross_search（既定は入）が切、つないでいない、Noesis が答えない、のときは手元だけ（失敗は握って理由を返す）。
- **点数の合わせ方（RRF）**: 手元と Noesis は点数の尺度が違う（hybrid の融合点・BM25・順位だけ）ので、点数でなく**順位**を合わせる。各出どころの順位 r から 1/(60+r) を取り、
  同じ文書（下の重複の除き）は合算する。両方が見つけた文書は上がる。番号の完全一致（手元の relation=exact）は先頭へ。同じ点なら手元を先に（原本・全文がある）。
- **重複の除き**: ControlDeck から Noesis へ移した文書の識別子（noesis_migrate.ident_of）で手元と Noesis の行を 1 件にし、出どころの札を両方付ける（origin: local・noesis）。
- 行の形: {key, title, kind, origin[], local_ref, noesis_ref, point, score, relation}。noesis_ref は noesis_read へ渡せる（d…・t…・e…・k:分野/id）。
"""
from __future__ import annotations

import logging
import sqlite3
import time

from app.knowledge import noesis_migrate, protection, store
from app.news import hub_link

logger = logging.getLogger("control_deck.knowledge.federated")

RRF_K = 60
EXACT_BOOST = 1.0
NOESIS_LIMIT = 12
LOCAL_SHARDS = ("general", "patents", "standards")


def enabled() -> bool:
    from app.news import settings as news_settings

    try:
        return bool(news_settings.load()["hub"]["features"].get("cross_search", True)) and hub_link.ready()
    except Exception:  # noqa: BLE001
        return False


def _public_standard(doc: dict) -> bool:
    """規格の分野の結果のうち、米国政府の公開規格（protection.is_public_us_gov_standard）と読めるもの。検索の行は meta を持たないので、文書の行を読み取り専用で引く。"""
    shard, _, num = str(doc.get("ref") or "").partition(":")
    path = store.shard_path("standards") if shard == "standards" and num.isdigit() else None
    if path is None or not path.exists():
        return False
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        row = conn.execute("SELECT sensitivity, ai_use, meta FROM documents WHERE id = ?", (int(num),)).fetchone()
    finally:
        conn.close()
    return bool(row) and protection.is_public_us_gov_standard({"shard": "standards", "sensitivity": row[0], "ai_use": row[1], "meta": row[2]})


def noesis_allowed(ranked: list[dict], names=None) -> bool:
    """Noesis（家の QNAP）へ問いを出してよいか。秘密（アイデア・案件・規格。米国政府の公開規格を除く）が結果にある・範囲にあるときは出さない。購入した本は数えない（2026-12-12）。"""
    if any(protection.is_secret_doc(d) and not _public_standard(d) for d in ranked):
        return False      # 秘密（アイデア・案件・規格）が結果にある。購入した本（local_only）だけなら止めない（protection.is_secret_doc）
    return names is None or not [n for n in dict.fromkeys(names) if protection.is_secret_collection(n) and (n != "standards" or not _std_collection_all_public())]


def _std_collection_all_public() -> bool:
    """規格のコレクションの文書が全部、米国政府の公開規格か（範囲に指定されたときの判定。1 件でも違えば偽）。"""
    path = store.shard_path("standards")
    if not path.exists():
        return False
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute("SELECT sensitivity, ai_use, meta FROM documents").fetchall()
    finally:
        conn.close()
    return bool(rows) and all(protection.is_public_us_gov_standard({"shard": "standards", "sensitivity": r[0], "ai_use": r[1], "meta": r[2]}) for r in rows)


def local_idents(refs: list[str]) -> dict[str, str]:
    """手元の文書の参照（shard:id）→ Noesis での識別子（移していれば一致する）。読み取り専用。"""
    by_shard: dict[str, list[int]] = {}
    for ref in refs:
        shard, _, num = str(ref).partition(":")
        if shard in LOCAL_SHARDS and num.isdigit():
            by_shard.setdefault(shard, []).append(int(num))
    out: dict[str, str] = {}
    for shard, ids in by_shard.items():
        path = store.shard_path(shard)
        if not path.exists():
            continue
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            for i, cname, ext in conn.execute(
                    f"SELECT d.id, c.name, d.ext_id FROM documents d JOIN collections c ON c.id = d.collection_id WHERE d.id IN ({','.join('?' * len(ids))})", ids):
                out[f"{shard}:{i}"] = noesis_migrate.ident_of(cname, ext, int(i))
        finally:
            conn.close()
    return out


def _local_row(d: dict, rank: int, ident: str) -> dict:
    hits = d.get("hits") or []
    return {"key": ident or d["ref"], "title": d.get("title") or "", "kind": d.get("collection") or "", "origin": ["local"], "local_ref": d["ref"], "noesis_ref": "",
            "point": (hits[0]["text"][:110] if hits else ""), "score": 1.0 / (RRF_K + rank), "relation": d.get("relation", "match")}


def _noesis_row(r: dict, rank: int) -> dict:
    return {"key": r.get("ident") or r["ref"], "title": r.get("title") or "", "kind": r.get("kind") or "", "origin": ["noesis"], "local_ref": "", "noesis_ref": r["ref"],
            "point": r.get("point") or "", "score": 1.0 / (RRF_K + rank), "relation": "match", "source": r.get("source") or ""}


DOC_PER_SHARD = 12          # 語ごとの検索で、分野（shard）ごとに採る上位の数（ハブの行は分野ごとに順位がある。分野をまたぐ並びは関連の順ではない）
DOC_CANDIDATES_MAX = 150


def fetch_doc_candidates(question: str, *, limit: int = DOC_CANDIDATES_MAX, consumer: str = "cloud") -> list[dict]:
    """Noesis の文書の候補（consumer が cloud なら公開・AI 利用可の行だけ。human・local は公開の local_only も。noesis_tools.doc_rows）。依頼のような長い文は、ハブの語の検索が全部の語を要求して 0〜数件になるので、
    文全体の検索と、語（noesis_tools.doc_terms が分けたもの）ごとの検索の和を取る。順位は信用せず、呼び出し側が文との近さで選び直す（knowledge/dev_context.py）。
    語の表は持たない（語は文の分け方だけで決まる）。"""
    from concurrent.futures import ThreadPoolExecutor

    from app.knowledge import noesis_tools

    question = " ".join(str(question or "").split())[:500]
    terms = [t for t in noesis_tools.doc_terms(question).split() if len(t) >= 2]
    queries = [question] + [t for t in terms if t != question]

    def one(q: str) -> list[dict]:
        try:
            return noesis_tools.doc_rows(q, 50, consumer=consumer)[0]
        except Exception as exc:  # noqa: BLE001 - 1 つの語の検索が落ちても、ほかの語の結果で続ける
            logger.info("Noesis の文書の検索（語）に失敗: %s", type(exc).__name__)
            return []

    with ThreadPoolExecutor(max_workers=min(4, len(queries))) as pool:      # QNAP の読み書きを抑える（同時は 4 本まで）
        groups = list(pool.map(one, queries))
    out: list[dict] = []
    seen: set[str] = set()
    for rows in groups:
        taken: dict[str, int] = {}
        for r in rows:
            shard = str(r.get("source") or "")
            if taken.get(shard, 0) >= DOC_PER_SHARD or r["ref"] in seen:
                continue
            taken[shard] = taken.get(shard, 0) + 1
            seen.add(r["ref"])
            out.append(r)
    return out[:limit]


def fetch_noesis(question: str, *, limit: int = NOESIS_LIMIT, kinds: list[str] | None = None, consumer: str = "cloud") -> list[dict]:
    """Noesis の行（公開だけ）。失敗は HubError / ToolInput のまま上げる（呼び出し側が握る）。
    kinds を渡すとその種類だけを求める（["doc"] なら文書の行だけを limit まで。省くと記事・物・出来事・文書で分け合う）。"""
    from app.knowledge import noesis_tools

    if kinds == ["doc"]:
        return fetch_doc_candidates(question, limit=limit, consumer=consumer)
    reply = noesis_tools.search(question[:500], kinds=kinds, limit=limit, raw=True, consumer=consumer)
    if reply.get("is_error"):
        raise hub_link.HubError(str(reply.get("error") or "Noesis の検索に失敗しました"))
    return reply.get("rows") or []


def merge(local: list[dict], noesis: list[dict], *, limit: int = 10, idents: dict[str, str] | None = None) -> list[dict]:
    """順位を合わせる（RRF）。手元・Noesis の各リストは良い順。重複は識別子で 1 件にして合算する。"""
    idents = idents if idents is not None else local_idents([d["ref"] for d in local])
    merged: dict[str, dict] = {}
    order: list[str] = []
    for i, d in enumerate(local, 1):
        row = _local_row(d, i, idents.get(d["ref"], ""))
        if row["relation"] == "exact":
            row["score"] += EXACT_BOOST
        if row["key"] in merged:
            continue
        merged[row["key"]] = row
        order.append(row["key"])
    for i, r in enumerate(noesis, 1):
        row = _noesis_row(r, i)
        have = merged.get(row["key"])
        if have is not None:
            if "noesis" not in have["origin"]:
                have["origin"].append("noesis")
                have["score"] += row["score"]
                have["noesis_ref"] = row["noesis_ref"]
            continue
        merged[row["key"]] = row
        order.append(row["key"])
    rank = {k: n for n, k in enumerate(order)}
    rows = sorted(merged.values(), key=lambda r: (-r["score"], rank[r["key"]]))      # 同点は手元が先（先に並べた順）
    for r in rows:
        r["score"] = round(r["score"], 5)
    return rows[:limit]


def search(question: str, local_ranked: list[dict], *, names=None, limit: int = 10) -> dict:
    """手元の結果（search_documents の戻り）と Noesis の結果を合わせる。戻りは {rows, noesis: {used, reason, count, ms}}。手元だけのときも rows は同じ形。"""
    started = time.monotonic()
    info = {"used": False, "reason": "", "count": 0, "ms": 0.0}
    noesis_rows: list[dict] = []
    if not enabled():
        info["reason"] = "off"
    elif not noesis_allowed(local_ranked, names):
        info["reason"] = "protected"
    else:
        try:
            noesis_rows = fetch_noesis(question)
            info.update(used=True, count=len(noesis_rows))
        except Exception as exc:  # noqa: BLE001 - Noesis が答えなくても手元の結果は返す
            info["reason"] = f"error:{(getattr(exc, 'message', None) or type(exc).__name__)[:80]}"
            logger.info("横断検索で Noesis を引けませんでした: %s", info["reason"])
    rows = merge(local_ranked, noesis_rows, limit=limit)
    info["ms"] = round((time.monotonic() - started) * 1000, 1)
    return {"rows": rows, "noesis": info}
