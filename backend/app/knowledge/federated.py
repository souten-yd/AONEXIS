"""Noesis の行を手元の検索へ足すための部品（2026-12-13 に POST /knowledge/find の横断を串刺し検索へ寄せて、順位の合算 merge・search は消した）。

串刺し検索（knowledge/unified_search）と開発の文脈（knowledge/dev_context）が使う。Noesis へは noesis_tools（読むだけ・手元の写しを既定・遅いとき正本）。
- **守り**: Noesis へ問うかは access_gate の用途 noesis_query の規則（既定は全部 allow。検索語は検査しない。2026-12-20）。
  Noesis から返る行は公開の区分・AI 利用可だけ（noesis_tools が検査）。設定 news.hub.features.cross_search（既定は入）が切、つないでいない、のときは問わない（enabled）。
- 重複の除き: ControlDeck から Noesis へ移した文書の識別子（noesis_migrate.ident_of）で手元と Noesis の行を 1 件にする（local_idents）。
"""
from __future__ import annotations

import logging
import sqlite3

from app.knowledge import documents, noesis_migrate, protection, store
from app.news import hub_link

logger = logging.getLogger("control_deck.knowledge.federated")

NOESIS_LIMIT = 12
LOCAL_SHARDS = ("general", "patents", "standards")


def enabled() -> bool:
    from app.news import settings as news_settings

    try:
        return bool(news_settings.load()["hub"]["features"].get("cross_search", True)) and hub_link.ready()
    except Exception:  # noqa: BLE001
        return False


def noesis_allowed(ranked: list[dict], names=None, tier: str = "external") -> bool:
    """Noesis（家の QNAP）へ問いを出してよいか。用途 noesis_query の規則（access_rules.json）で決める。
    既定は全部 allow（利用者の決まり 2026-12-20「検索語は検査しない。守るのは Noesis・knowledge から出ていく中身」。Noesis から返る行は
    noesis_tools が公開・AI 利用可だけに絞る）。表で deny にした区分が結果・範囲にあるときだけ問わない。"""
    from app.knowledge import access_gate

    def ok(doc: dict) -> bool:
        return access_gate.decide(doc, tier=tier, locked=True, purpose="noesis_query").visible

    if not all(ok(d) for d in ranked):
        return False
    return not [n for n in dict.fromkeys(names or []) if not ok(access_gate.collection_doc(n))]


def local_idents(refs: list[str]) -> dict[str, str]:
    """手元の文書の参照（shard:id）→ Noesis での識別子（移していれば一致する）。読み取り専用。"""
    by_shard: dict[str, list[int]] = {}
    for ref in refs:
        try:
            shard, num = documents.parse_ref(str(ref))
        except store.KnowledgeError:
            continue
        if shard in LOCAL_SHARDS:
            by_shard.setdefault(shard, []).append(num)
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
