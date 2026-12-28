"""文書を単位にした検索・全文・骨格・書誌の関係（docs/research-patent-standards-rag.md §2.1〜2.3）。

- search_documents: 断片の検索結果を文書ごとに集め、文書を並べる。上位の文書から書誌の関係で 1 hop だけ広げる。
- document_text: 文書の全文（保存した本文。無ければ断片を元の順につなぐ）。
- document_outline: 全文が入らないときの骨格（特許: 要約・請求項、規格: 適用範囲・引用規格）と当たった節（元の順）。
- related_documents: 識別子（公報番号・規格番号・DOI）で結んだ確定した関係（引用する・引用される・別の版）。
- allowed_for: 答えを作るモデル（local / cloud / human）に渡してよい文書か（機密区分と規格の AI 利用）。
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Iterable

from app.knowledge import access_gate, protection, store, textproc

CONSUMERS = ("human", "local", "cloud")
MAX_RELATED = 6


def parse_ref(ref: str, what: str = "文書の参照が不正です") -> tuple[str, int]:
    """「分野:番号」を読む唯一の場所（抽出・リンクの参照も同じ形なので、ここを通す）。

    番号は ASCII の数字だけ・18 桁まで。全角などの数字・長いゼロ埋めは断る。同じ文書を別の綴りで書けると、綴りを見て
    持ち主を確かめる関所（chat_space）を抜けるため、読める綴りと確かめる綴りを同じにする。"""
    shard, _, number = (ref or "").partition(":")
    if shard not in store.SHARDS or not re.fullmatch(r"[0-9]{1,18}", number):
        raise store.KnowledgeError(what)
    return shard, int(number)


def allowed_for(doc: dict, consumer: str, bound: Iterable[str] = ()) -> bool:
    """答えを作るモデル（local / cloud＝外部 / human）に渡してよい文書か。判定は knowledge/access_gate の 1 か所（規則は access_rules.json）。"""
    return access_gate.allowed(doc, consumer, bound)


def get_document(ref: str, *, include_trash: bool = False, _conn=None) -> dict:
    shard, doc_id = parse_ref(ref)
    if _conn is None and not store.shard_path(shard).exists():
        raise store.KnowledgeError("文書がありません")
    conn = _conn if _conn is not None else store.connect(shard)
    try:
        row = conn.execute("SELECT d.*, c.name AS collection, c.kind AS collection_kind FROM documents d "
                           "JOIN collections c ON c.id=d.collection_id WHERE d.id=?", (doc_id,)).fetchone()
        if row is None or (row["collection_kind"] == "trash" and not include_trash):
            raise store.KnowledgeError("文書がありません")
        idents = [dict(r) for r in conn.execute(
            "SELECT scheme, value, edition, own, raw FROM identifiers WHERE doc_id=? ORDER BY own DESC, id", (doc_id,))]
        assets = [dict(r) for r in conn.execute(
            "SELECT a.sha256, a.role, a.ord, a.meta, b.mime, b.bytes FROM document_assets a "
            "LEFT JOIN blobs b ON b.sha256=a.sha256 WHERE a.doc_id=? ORDER BY a.role, a.ord", (doc_id,))]
        notes = [dict(r) for r in conn.execute(
            "SELECT id, kind, basis, review_status, content, source_revision, created FROM annotations WHERE doc_id=? ORDER BY id",
            (doc_id,))]
    finally:
        if _conn is None:
            conn.close()
    meta = json.loads(row["meta"] or "{}")
    for asset in assets:
        asset["meta"] = json.loads(asset["meta"] or "{}")
    return {"ref": ref, "shard": shard, "id": doc_id, "collection": row["collection"],
            "collection_kind": row["collection_kind"], "title": row["title"] or row["source"], "source": row["source"],
            "url": row["url"], "ext_id": row["ext_id"], "sensitivity": row["sensitivity"], "basis": row["basis"],
            "ai_use": row["ai_use"], "meta": meta, "chunk_count": row["chunk_count"], "created": row["created"],
            "identifiers": [i for i in idents if i["own"]], "references": [i for i in idents if not i["own"]],
            "assets": assets, "annotations": notes}


def capture_rebuild_document(ref: str, collection_scope: tuple[str, int, bytes]) -> tuple[dict, store.RebuildSource]:
    """Capture a document and its incarnation atomically for this new operation."""
    shard, doc_id = parse_ref(ref)
    if not store.shard_path(shard).exists():
        raise store.KnowledgeError("文書がありません")
    conn = store.connect(shard)
    try:
        conn.execute("BEGIN IMMEDIATE")
        doc = get_document(ref, _conn=conn)
        expected = store.capture_rebuild_source(conn, shard, doc_id, collection_scope)
        conn.commit()
        return doc, expected
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def document_assets(ref: str) -> list[dict]:
    """文書に付いた資産の行だけ（get_document の assets のうち sha256・role・meta・mime）。

    図表の一覧・構造の読み出しは資産の行しか使わないので、本体・識別子・注釈まで読まない。
    無い文書・ごみ箱の文書は get_document と同じく断る。"""
    shard, doc_id = parse_ref(ref)
    if not store.shard_path(shard).exists():
        raise store.KnowledgeError("文書がありません")
    conn = store.connect(shard)
    try:
        row = conn.execute("SELECT c.kind FROM documents d JOIN collections c ON c.id=d.collection_id WHERE d.id=?",
                           (doc_id,)).fetchone()
        if row is None or row["kind"] == "trash":
            raise store.KnowledgeError("文書がありません")
        rows = conn.execute("SELECT a.sha256, a.role, a.meta, b.mime FROM document_assets a "
                            "LEFT JOIN blobs b ON b.sha256=a.sha256 WHERE a.doc_id=? ORDER BY a.role, a.ord", (doc_id,)).fetchall()
    finally:
        conn.close()
    return [{"sha256": r["sha256"], "role": r["role"], "mime": r["mime"], "meta": json.loads(r["meta"] or "{}")} for r in rows]


def _chunks_in(conn, doc_id: int) -> list[dict]:
    rows = conn.execute("SELECT id, idx, text, parent, locator FROM chunks WHERE doc_id=? ORDER BY idx, id",
                        (doc_id,)).fetchall()
    return [{"id": r["id"], "idx": r["idx"], "text": r["text"], "parent": r["parent"],
             "locator": json.loads(r["locator"] or "{}")} for r in rows]


def _chunks(shard: str, doc_id: int) -> list[dict]:
    conn = store.connect(shard)
    try:
        return _chunks_in(conn, doc_id)
    finally:
        conn.close()


def _body_text(row, chunks: Iterable[dict]) -> str:
    if row is not None and row[0].strip():
        return row[0]
    parts, seen = [], set()
    for chunk in chunks:
        if chunk["locator"].get("kind") == "metadata":   # 番号・題名だけの断片は本文ではない
            continue
        piece = chunk["parent"] or chunk["text"]
        if piece in seen:
            continue
        seen.add(piece)
        parts.append(piece)
    return "\n\n".join(parts)


def document_text(ref: str) -> str:
    shard, doc_id = parse_ref(ref)
    conn = store.connect(shard)
    try:
        row = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (doc_id,)).fetchone()
        return _body_text(row, () if row is not None and row[0].strip() else _chunks_in(conn, doc_id))
    finally:
        conn.close()


_CLAIMS_HEAD = re.compile(r"【特許請求の範囲】|【請求項\s*[1１]】|^\s*(?:What is claimed is|Claims)\s*:?\s*$", re.M | re.I)
_ABSTRACT_HEAD = re.compile(r"【要約】|^\s*Abstract\s*$", re.M | re.I)
_ABSTRACT_END = re.compile(r"【選択図】|【特許請求の範囲】|【発明の詳細な説明】|【技術分野】|【書誌事項】")
_SECTION_END = re.compile(r"\n【(?!請求項)[^】]{1,12}】")


def _section(text: str, head: re.Pattern, limit: int) -> str:
    m = head.search(text)
    if not m:
        return ""
    start = m.start()
    tail = text[m.end():]
    end = _ABSTRACT_END.search(tail) if head is _ABSTRACT_HEAD else _SECTION_END.search(tail)
    if head is _CLAIMS_HEAD:
        end = re.search(r"\n【(?!請求項)(?!特許請求)[^】]{1,12}】", tail)
    return text[start:m.end() + (end.start() if end else len(tail))][:limit].strip()


def document_outline(ref: str, hit_chunk_ids: Iterable[int] = (), limit: int = 12000) -> str:
    """全文が入らないときの骨格と、当たった箇所（元の順・親の見出し付き）。"""
    shard, doc_id = parse_ref(ref)
    doc = get_document(ref)
    text = document_text(ref)
    return outline_from_material(doc, text, _chunks(shard, doc_id), hit_chunk_ids, limit)


def outline_from_material(doc: dict, text: str, chunks: list[dict], hit_chunk_ids: Iterable[int],
                          limit: int) -> str:
    head = [f"題名: {doc['title']}"]
    own = ", ".join(f"{i['raw'] or i['value']}" for i in doc["identifiers"][:5])
    if own:
        head.append(f"識別子: {own}")
    parts = ["\n".join(head)]
    kind = doc["collection_kind"]
    if kind in ("patent", "generic") or _CLAIMS_HEAD.search(text):
        abstract = _section(text, _ABSTRACT_HEAD, 1500)
        claims = _section(text, _CLAIMS_HEAD, limit // 2)
        if abstract:
            parts.append(abstract)
        if claims:
            parts.append(claims)
    if kind == "standard":
        # 適用範囲（1）と引用規格（2）は必ず入れる
        for chunk in chunks:
            clause = str(chunk["locator"].get("clause", ""))
            if clause in ("1", "2") or clause.startswith(("1.", "2.")):
                parts.append(chunk["text"])
    hits = set(int(i) for i in hit_chunk_ids)
    picked = [c for c in chunks if c["id"] in hits]
    for chunk in picked:   # 元の順
        heading = chunk["locator"].get("heading") or ""
        page = chunk["locator"].get("page")
        label = " ".join(x for x in (f"[{chunk['locator'].get('clause')}]" if chunk["locator"].get("clause") else "",
                                     heading, f"(p.{page})" if page else "") if x)
        piece = chunk["parent"] or chunk["text"]
        parts.append((label + "\n" if label else "") + piece)
    out, size = [], 0
    for part in parts:
        if part in out:
            continue
        if size + len(part) > limit:
            out.append(part[: max(0, limit - size)])
            break
        out.append(part)
        size += len(part)
    return "\n\n…\n\n".join(p for p in out if p)


def related_documents(ref: str, limit: int = MAX_RELATED, *,
                      allowed_names: set[str] | None = None, evidence_snapshot: bool = False) -> list[dict]:
    """識別子で結んだ関係。cites=この文書が参照する文書、cited_by=この文書を参照する文書、version=同じ番号の別の版。"""
    if allowed_names is not None and not allowed_names:
        return []
    shard, doc_id = parse_ref(ref)
    conn = store.connect(shard)
    try:
        mine = [dict(r) for r in conn.execute("SELECT scheme, value, edition, own FROM identifiers WHERE doc_id=?", (doc_id,))]
    finally:
        conn.close()
    own = [(i["scheme"], i["value"]) for i in mine if i["own"]]
    refs = [(i["scheme"], i["value"]) for i in mine if not i["own"]]
    out: list[dict] = []
    seen = {ref}
    allowed = sorted(allowed_names) if allowed_names is not None else []
    collection_filter = f" AND c.name IN ({','.join('?' for _ in allowed)})" if allowed else ""
    for other in store.SHARDS:
        if not store.shard_path(other).exists():
            continue
        conn = store.connect(other)
        try:
            def query(pairs, own_flag):
                rows = []
                for start in range(0, len(pairs), 200):
                    part = pairs[start:start + 200]
                    cond = " OR ".join(["(scheme=? AND value=?)"] * len(part))
                    flat = [x for pair in part for x in pair]
                    rows += conn.execute(
                        f"SELECT DISTINCT i.doc_id, i.value, d.title, d.sensitivity, d.ai_use, c.name AS collection, c.kind AS collection_kind, "
                        f"d.collection_id, c.name, c.kind, d.created, d.updated, d.source, d.sha256, d.meta, "
                        f"CASE WHEN json_valid(d.meta) THEN json_extract(d.meta,'$.policy') END AS policy "
                        f"FROM identifiers i JOIN documents d ON d.id=i.doc_id JOIN collections c ON c.id=d.collection_id "
                        f"WHERE i.own=? AND c.kind<>'trash' AND ({cond}){collection_filter} LIMIT ?",
                        (own_flag, *flat, *allowed, limit * 4)).fetchall()
                return rows
            for relation, pairs, flag in (("cites", refs, 1), ("cited_by", own, 0), ("version", own, 1)):
                if not pairs:
                    continue
                for row in query(pairs, flag):
                    target = f"{other}:{row['doc_id']}"
                    if target in seen:
                        continue
                    seen.add(target)
                    out.append({"ref": target, "relation": relation, "via": row["value"], "title": row["title"],
                                "collection": row["collection"], "collection_kind": row["collection_kind"],
                                "sensitivity": row["sensitivity"],
                                "ai_use": row["ai_use"]})
                    if evidence_snapshot:
                        out[-1]["policy"] = row["policy"]
                        out[-1]["_evidence_version"] = store.evidence_version(row)
        finally:
            conn.close()
    order = {"cites": 0, "version": 1, "cited_by": 2}
    out.sort(key=lambda r: order[r["relation"]])
    return out[:limit]


def _identifier_matches(text: str, *, evidence_snapshot: bool = False) -> list:
    """番号での完全一致（規格番号・公報番号）。"""
    from app.knowledge import biblio

    pairs = [(i.scheme, i.value) for i in biblio.extract(text)]
    out = []
    for shard in store.SHARDS:
        if not pairs or not store.shard_path(shard).exists():
            continue
        conn = store.connect(shard)
        try:
            cond = " OR ".join(["(scheme=? AND value=?)"] * len(pairs))
            flat = [x for pair in pairs for x in pair]
            rows = conn.execute(
                f"SELECT DISTINCT d.id, d.title, d.source, d.sensitivity, d.ai_use, d.collection_id, "
                f"c.name, c.kind, d.created, d.updated, d.sha256, d.meta, "
                f"CASE WHEN json_valid(d.meta) THEN json_extract(d.meta,'$.policy') END AS policy "
                f"FROM identifiers i JOIN documents d ON d.id=i.doc_id JOIN collections c ON c.id=d.collection_id "
                f"WHERE i.own=1 AND c.kind<>'trash' AND ({cond})", flat)
            for row in rows:
                ref = f"{shard}:{row['id']}"
                if evidence_snapshot:
                    out.append({"ref": ref, "title": row["title"] or row["source"], "collection": row["name"],
                                "sensitivity": row["sensitivity"], "ai_use": row["ai_use"], "policy": row["policy"],
                                "_evidence_version": store.evidence_version(row)})
                else:
                    out.append(ref)
        finally:
            conn.close()
    return out


def find_by_identifier(text: str) -> list[str]:
    return _identifier_matches(text)


# Explicit title requests are resolved independently of the body chunk pool.
_BOOK_CITATION = re.compile(r"『([^』]{4,240})』|「([^」]{4,240})」")
_BOOK_BIBLIO_FIELD = r"目次|章構成|書誌(?:情報)?|版情報|著者(?:名)?|table of contents|bibliography"
_BOOK_BIBLIO_SUFFIX = re.compile(
    rf"\s*の?\s*(?:{_BOOK_BIBLIO_FIELD})\s*(?:を|は)?\s*"
    r"(?:(?:教えて|見せて|表示して|確認して|調べて)(?:ください)?|知りたい|何(?:ですか)?|誰(?:ですか)?)?\s*[。！？!?]*$",
    re.I,
)
_BOOK_BIBLIO_PREFIX = re.compile(r"(?:(?:Knowledge|ナレッジ)(?:の|に登録された)\s*)?", re.I)
_BOOK_END_PUNCT = re.compile(r"\s*[。！？!?]*\s*$")


def _book_title_key(value: str | None) -> str:
    return " ".join(textproc.normalize(value or "").split()).casefold()


def _book_title_keys(question: str, *, bibliography_only: bool = False) -> tuple[str, ...]:
    question = question.strip()
    if len(question) > 500 or textproc.has_explicit_syntax(question):
        return ()
    values = [question, _BOOK_BIBLIO_SUFFIX.sub("", question)]
    for match in _BOOK_CITATION.finditer(question):
        # General search may rank a cited title first. Only a title alone or an
        # explicitly bibliographic request may skip normal content retrieval.
        if bibliography_only:
            prefix, suffix = question[:match.start()].strip(), question[match.end():].strip()
            if not _BOOK_BIBLIO_PREFIX.fullmatch(prefix) or not (
                _BOOK_END_PUNCT.fullmatch(suffix) or _BOOK_BIBLIO_SUFFIX.fullmatch(suffix)
            ):
                continue
        values.append(next(v for v in match.groups() if v))
    return tuple(dict.fromkeys(k for value in values if 4 <= len(k := _book_title_key(value)) <= 240))


_BOOK_TITLE_SELECT = (
    "SELECT d.id, c.name, c.kind, d.collection_id, d.created, d.updated, d.sha256, d.meta, "
    "d.title, d.source, d.sensitivity, d.ai_use, "
    "CASE WHEN json_valid(d.meta) THEN json_extract(d.meta, '$.policy') END AS policy, "
    "CASE WHEN json_valid(d.meta) THEN json_extract(d.meta, '$.book.title') END AS book_title, "
    "CASE WHEN json_valid(d.meta) THEN json_extract(d.meta, '$.book_display_title') END AS book_display_title "
)


def _book_title_result(row) -> dict:
    return {"ref": f"general:{row['id']}", "title": row["book_display_title"] or row["book_title"] or row["title"] or row["source"],
            "collection": row["name"], "sensitivity": row["sensitivity"], "ai_use": row["ai_use"],
            "policy": row["policy"], "score": 1.0, "best": 1.0, "hits": [], "relation": "title"}


def _book_title_version(row) -> tuple:
    return store.evidence_version(row)


def find_book_titles(question: str, *, names: Iterable[str] | None = None, consumer: str = "human",
                     bound: Iterable[str] = (), limit: int = 8, snapshot: bool = False,
                     bibliography_only: bool = False) -> list[dict]:
    """Exact catalog matches only. Search the indexed general/book collection, never chunks or news."""
    keys = _book_title_keys(question, bibliography_only=bibliography_only)
    if not keys or limit <= 0 or not store.shard_path("general").exists():
        return []
    scope = None if names is None else set(names)
    bound = tuple(bound)
    if scope is not None and not scope:
        return []
    out: list[dict] = []
    conn = store.connect("general")
    conn.create_function("book_title_key", 1, _book_title_key, deterministic=True)
    try:
        marks = ",".join("?" for _ in keys)
        for row in conn.execute(
            _BOOK_TITLE_SELECT +
            "FROM collections c CROSS JOIN documents d INDEXED BY ix_documents_collection ON d.collection_id=c.id "
            "WHERE c.kind='book' AND ("
            f"book_title_key(d.title) IN ({marks}) OR book_title_key(book_title) IN ({marks}) OR "
            f"book_title_key(CASE WHEN json_valid(d.meta) THEN json_extract(d.meta, '$.title_ja') END) IN ({marks})) "
            "ORDER BY d.id DESC", (*keys, *keys, *keys),
        ):
            if scope is not None and row["name"] not in scope:
                continue
            result = _book_title_result(row)
            if access_gate.allowed(result, consumer, bound):
                if snapshot:
                    result["_book_version"] = _book_title_version(row)
                out.append(result)
                if len(out) >= limit:
                    break
    finally:
        conn.close()
    return out


def read_evidence_material(hit: dict, *, consumer: str, bound: Iterable[str],
                             exclude_protected: bool) -> tuple[dict, str, list[dict]] | None:
    """Read authorized full text, excerpts and citations from the same ranked version."""
    shard, doc_id = parse_ref(hit["ref"])
    title_hit = hit.get("relation") == "title"
    version = hit.get("_book_version" if title_hit else "_evidence_version")
    if version is None or not store.shard_path(shard).exists():
        return None
    conn = store.connect(shard)
    try:
        conn.execute("BEGIN")  # A read transaction: authorize, then read body and chunks from exactly that snapshot.
        row = conn.execute(
            _BOOK_TITLE_SELECT +
            "FROM documents d JOIN collections c ON c.id=d.collection_id WHERE d.id=? AND c.kind<>'trash'",
            (doc_id,),
        ).fetchone()
        if row is None or store.evidence_version(row) != version:
            return None
        if row["kind"] == "conversation" and row["name"] not in bound:
            return None
        current = {"ref": hit["ref"], "title": ((row["book_display_title"] or row["book_title"]) if title_hit else None) or row["title"] or row["source"],
                   "collection": row["name"], "sensitivity": row["sensitivity"], "ai_use": row["ai_use"],
                   "policy": row["policy"], "relation": hit.get("relation", "match")}
        current.update({k: hit[k] for k in ("score", "best", "via", "from") if k in hit})
        if not access_gate.allowed(current, consumer, bound) or (exclude_protected and access_gate.is_protected_doc(current)):
            return None
        body = conn.execute("SELECT text FROM bodies WHERE doc_id=?", (doc_id,)).fetchone()
        chunks = _chunks_in(conn, doc_id)
        current["collection_kind"] = row["kind"]
        current["identifiers"] = [dict(r) for r in conn.execute(
            "SELECT raw, value FROM identifiers WHERE doc_id=? AND own=1 ORDER BY id LIMIT 5", (doc_id,))]
        # Use only current chunk locators; an earlier ranking may refer to an ID since reused by a different version.
        ids = {h["chunk_id"] for h in hit.get("hits", [])}
        current["hits"] = [{"chunk_id": c["id"], "locator": c["locator"]} for c in chunks if c["id"] in ids]
        return current, _body_text(body, chunks), chunks
    finally:
        conn.close()


def fill_book_excerpt_hits(question: str, doc: dict, chunks: list[dict], limit: int = 4) -> None:
    """Recover a few hits inside one document (a book found by title, a patent opened by the claim judge)."""
    if doc["hits"]:
        return
    title_tokens = set(textproc.tokens(doc["title"]))
    terms = set(t for t in list(dict.fromkeys(textproc.tokens(question)))[:48] if t not in title_tokens)
    if not terms:
        return
    scored = []
    for chunk in chunks:
        if chunk["locator"].get("kind") == "metadata":
            continue
        searchable = (str(chunk["locator"].get("heading", "")) + " " + chunk["text"])[:8192]
        count = len(terms.intersection(textproc.tokens(searchable)))
        if count:
            scored.append((-count, chunk["idx"], chunk["id"], chunk))
    doc["hits"] = [{"chunk_id": chunk["id"], "locator": chunk["locator"]}
                   for _, _, _, chunk in sorted(scored)[:limit]]


def book_title_outline(hit: dict, limit: int, *, consumer: str, bound: Iterable[str] = (),
                       exclude_protected: bool = False) -> str | None:
    """Read outline and policy together; None means the selected version is no longer admissible."""
    shard, doc_id = parse_ref(hit["ref"])
    if shard != "general" or not store.shard_path(shard).exists():
        return None
    conn = store.connect(shard)
    try:
        row = conn.execute(
            _BOOK_TITLE_SELECT +
            "FROM documents d JOIN collections c ON c.id=d.collection_id WHERE d.id=? AND c.kind='book'",
            (doc_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    current = _book_title_result(row)
    if not access_gate.allowed(current, consumer, bound) or (exclude_protected and access_gate.is_protected_doc(current)):
        return None
    if _book_title_version(row) != hit.get("_book_version"):
        return None
    if limit <= 0:
        return ""
    try:
        metadata = json.loads(row["meta"])
    except (TypeError, ValueError):
        return ""
    book = metadata.get("book") if isinstance(metadata, dict) else None
    if not isinstance(book, dict):
        return ""
    parts = [f"{label}: {str(book[key])[:160]}" for key, label in
             (("edition", "版"), ("publisher", "発行元"), ("year", "発行年"), ("isbn", "ISBN"))
             if isinstance(book.get(key), (str, int)) and book[key]]
    authors = book.get("authors")
    if isinstance(authors, list):
        names = [" ".join(name.split())[:80] for name in authors[:10] if isinstance(name, str) and name.strip()]
        if names:
            parts.insert(0, f"著者: {'、'.join(names)}")
    toc = book.get("toc")
    if isinstance(toc, list):
        lines = []
        for item in toc[:100]:
            title = item.get("title") if isinstance(item, dict) else item
            if isinstance(title, str) and title.strip():
                page = item.get("page") if isinstance(item, dict) else None
                suffix = f" (p. {page})" if type(page) is int and page > 0 else ""
                lines.append("- " + " ".join(title.split())[:160] + suffix)
        if lines:
            parts.extend(["目次（登録データ）:", *lines])
            if len(toc) > 100:
                parts.append("（以下省略）")
    text = "\n".join(parts)
    if len(text) > limit:
        note = "\n（以下省略）"
        if limit <= len(note):
            return text[:limit]
        return text[:limit - len(note)].rsplit("\n", 1)[0] + note
    return text


def visible_names(names: Iterable[str] | None, consumer: str, bound: frozenset[str]):
    """この呼び手が探してよいコレクションの名前と、1 件ずつ確かめる関数。会話の資料は、画面か、その会話に結び付けた物だけ。"""
    collections = store.list_collections()
    conversation_names = {c["collection"] for c in collections if c["kind"] == "conversation"}

    def in_scope(name: str, kind: str = "") -> bool:
        return consumer == "human" or (kind != "conversation" and name not in conversation_names) or name in bound

    candidates = list(names) if names is not None else [
        c["collection"] for c in collections if c["kind"] != "conversation" or c["collection"] in bound]
    return [name for name in candidates if in_scope(name)], in_scope


def search_documents(question: str, *, names: Iterable[str] | None = None, consumer: str = "human",
                     bound: Iterable[str] = (), query_vector=None, model: str = "", mode: str = "hybrid",
                     limit: int = 10, expand: bool = True, evidence_snapshot: bool = False) -> list[dict]:
    """断片を探して文書ごとに集め、文書の順位を返す。番号の完全一致は先頭。1 hop の関係を足す。"""
    if consumer not in CONSUMERS:
        raise store.KnowledgeError("consumer は human / local / cloud")
    bound = frozenset(bound)
    names, in_scope = visible_names(names, consumer, bound)
    allowed_names = set(names)
    if not allowed_names:
        return []  # 一覧が空のとき、下位の検索に「全体」と扱わせない。
    hits = store.search(names, question, query_vector=query_vector, model=model, mode=mode, limit=limit * 10,
                        **({"evidence_snapshot": True} if evidence_snapshot else {}))
    docs: dict[str, dict] = {}
    for hit in hits:
        # Hydration can follow a replaced chunk ID. Reapply the exact requested collection set.
        if (hit["collection"] not in allowed_names or not in_scope(hit["collection"])
                or not access_gate.allowed(hit, consumer, bound)):
            continue
        entry = docs.setdefault(hit["doc_ref"], {
            "ref": hit["doc_ref"], "title": hit["title"] or hit["source"], "collection": hit["collection"],
            "sensitivity": hit["sensitivity"], "ai_use": hit["ai_use"], "score": 0.0, "best": 0.0,
            "policy": hit.get("policy"), "hits": [], "relation": "match"})
        if evidence_snapshot:
            version = hit.get("_evidence_version")
            if not version or entry.setdefault("_evidence_version", version) != version:
                continue
        entry["hits"].append({"chunk_id": int(hit["chunk_ref"].split(":")[1]), "text": hit["text"],
                              "locator": hit["locator"], "score": hit["score"]})
        entry["best"] = max(entry["best"], hit["score"])
    docs = {ref: entry for ref, entry in docs.items() if entry["hits"]}
    for entry in docs.values():
        scores = sorted((h["score"] for h in entry["hits"]), reverse=True)
        entry["score"] = round(scores[0] + 0.2 * sum(scores[1:4]), 5)
    explicit = textproc.has_explicit_syntax(question)
    exact_rows = {} if explicit or not evidence_snapshot else {
        d["ref"]: d for d in _identifier_matches(question, evidence_snapshot=True)}
    exact_all = [] if explicit else list(exact_rows) if evidence_snapshot else find_by_identifier(question)
    for ref in exact_all:   # 番号が完全に一致した文書は、本文の当たりがあっても先頭へ
        if ref in docs and (not evidence_snapshot or docs[ref]["_evidence_version"] == exact_rows[ref]["_evidence_version"]):
            docs[ref]["relation"] = "exact"
            docs[ref]["score"] = 10.0 + docs[ref]["score"]
    if evidence_snapshot:
        mismatched = {ref for ref in exact_rows.keys() & docs.keys()
                      if exact_rows[ref]["_evidence_version"] != docs[ref]["_evidence_version"]}
        for ref in mismatched:
            docs.pop(ref)
        exact_all = [ref for ref in exact_all if ref not in mismatched]
    exact = [r for r in exact_all if r not in docs]
    ranked = sorted(docs.values(), key=lambda d: -d["score"])
    for ref in reversed(exact):
        try:
            doc = exact_rows[ref] if evidence_snapshot else get_document(ref)
        except store.KnowledgeError:
            continue
        if doc["collection"] not in allowed_names:
            continue
        if not access_gate.allowed(doc, consumer, bound):
            continue
        ranked.insert(0, {**(doc if evidence_snapshot else {}), "ref": ref, "title": doc["title"],
                          "collection": doc["collection"], "sensitivity": doc["sensitivity"],
                          "ai_use": doc["ai_use"], "score": 1.0, "best": 1.0, "hits": [], "relation": "exact"})
    books = find_book_titles(question, names=names, consumer=consumer, bound=bound, limit=limit,
                             snapshot=evidence_snapshot)
    if books:
        refs = {book["ref"] for book in books}
        for book in books:
            if book["ref"] in docs and (not evidence_snapshot or
                    book["_book_version"] == docs[book["ref"]]["_evidence_version"]):
                book["hits"] = docs[book["ref"]]["hits"]
        ranked = books + [entry for entry in ranked if entry["ref"] not in refs]
    ranked = ranked[:limit]
    if expand and not explicit:
        ranked += related_rows(ranked, names=names, consumer=consumer, bound=bound, evidence_snapshot=evidence_snapshot)
    return ranked


def related_rows(ranked: list[dict], *, names: Iterable[str] | None, consumer: str, bound: Iterable[str],
                 evidence_snapshot: bool = False) -> list[dict]:
    """上位 3 件の文書から、書誌の関係（引用する・引用される・別の版）を 1 段だけたどった行。見てよい範囲は検索と同じ。"""
    bound = frozenset(bound)
    names, in_scope = visible_names(names, consumer, bound)
    allowed_names = set(names)
    have = {d["ref"] for d in ranked}
    extra = []
    for doc in ranked[:3]:
        for rel in related_documents(doc["ref"], limit=3, allowed_names=allowed_names,
                                     **({"evidence_snapshot": True} if evidence_snapshot else {})):
            if (rel["ref"] in have or rel["collection"] not in allowed_names or not in_scope(rel["collection"], rel.get("collection_kind", ""))
                    or not access_gate.allowed(rel, consumer, bound)):
                continue
            have.add(rel["ref"])
            extra.append({"ref": rel["ref"], "title": rel["title"], "collection": rel["collection"],
                          "sensitivity": rel["sensitivity"], "ai_use": rel["ai_use"],
                          "score": round(doc["score"] * 0.5, 5), "best": 0.0, "hits": [],
                          "relation": rel["relation"], "via": rel["via"], "from": doc["ref"],
                          **({"_evidence_version": rel["_evidence_version"], "policy": rel.get("policy")}
                             if evidence_snapshot else {})})
    return extra[:MAX_RELATED]


def snippet(text: str, question: str, width: int = 180) -> str:
    return textproc.snippet(text, textproc.query_terms(question), width)
