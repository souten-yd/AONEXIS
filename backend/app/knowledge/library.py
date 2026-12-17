"""資料の一覧（分類ごとの閲覧・絞り込み・検索・ページ送り）。`GET /api/v1/knowledge/documents` の中身。

- 形は文書の meta の約束（2026-12-02。共通: summary・category、特許: pub_number・assignees・cpc・section…、
  規格: publisher・doc_number・revision・status…）。まだ meta に無い項目は、今ある情報（書誌 meta.biblio・
  規格 meta.standard・識別子）から補い、無ければ空で返す（画面が空の見せ方を持つ）。
- 検索は作り直さない: 本文は `documents.search_documents`、番号は `documents.find_by_identifier` を通す。
  ここで足すのは、一覧に出している項目（番号・題名・出願人・発行元・要約）の部分一致だけ。
- 絞り込み（大分類・出願人・年・発行元・状態）と件数（facets）は、1 回の読みで作った軽い行の上で行う。
  meta の全体は読まず、要る項目だけを SQLite の json_extract で取り出す（1 万件で 0.1 秒台）。
- 画面での閲覧（人）だけに使う。LLM へ渡す道ではない（渡す道は context.py・protection.py）。
"""
from __future__ import annotations

import json
import time
import re
from typing import Iterable

from app.knowledge import biblio as biblio_ids
from app.knowledge import documents, material_kinds, noesis_catalog, store, textproc

CATEGORIES = material_kinds.IDS                  # 資料の種類の語彙は material_kinds の 1 か所（探す・入れる・AI の重みと同じ表）。手元の文書だけの種類は LOCAL_CATEGORIES、講座・参照コード・ベンチマークは Noesis だけ
LOCAL_CATEGORIES = material_kinds.LOCAL_IDS
SHARDS = ("patents", "standards", "general")          # ニュースと会話の資料は「資料の管理」に出さない
SECTIONS = {"A": "生活必需品", "B": "処理操作・運輸", "C": "化学・冶金", "D": "繊維・紙",
            "E": "固定構造物", "F": "機械工学・照明・加熱", "G": "物理学", "H": "電気"}
SORTS = ("newest", "relevance")
MATCHES = ("strict", "broad")
MAX_PER_PAGE = 200
SEARCH_LIMIT = 200          # 検索で文書を集める上限（search_documents の limit）
TOP_LIMIT = 6               # 候補の先出し（全分類）
FACET_LIMIT = 60
_PATHS = ("category", "summary", "pub_number", "pub_date", "country", "title", "title_ja", "assignees", "inventors",
          "cpc", "ipc", "section", "legal_status", "publisher", "doc_number", "revision", "issue_date", "status",
          "biblio", "standard", "created_by", "evidence_count", "claims_count",
          "book_display_title", "book.title", "book.authors", "book.publisher", "book.year", "book.isbn")
_SQL = ("SELECT d.id, d.title, d.source, d.sensitivity, d.ai_use, d.created, c.name AS collection, "
        "CASE WHEN json_valid(d.meta) THEN json_extract(d.meta, " + ", ".join(f"'$.{p}'" for p in _PATHS) + ") END AS m, "
        "CASE WHEN json_valid(d.meta) THEN json_array_length(d.meta, '$.book.toc') END AS book_chapters, c.kind AS ckind, "
        "(SELECT group_concat(i.scheme || char(31) || CASE WHEN i.raw<>'' THEN i.raw ELSE i.value END, char(30)) "
        " FROM identifiers i WHERE i.doc_id=d.id AND i.own=1) AS idents, "
        "EXISTS(SELECT 1 FROM document_assets a WHERE a.doc_id=d.id AND a.role='original') AS has_original "
        "FROM documents d JOIN collections c ON c.id=d.collection_id WHERE c.kind NOT IN ('conversation', 'trash')")
_SENTENCE = re.compile(r"(?<=[。．！？!?])|(?<=\.)\s")


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _names(value) -> list[str]:
    """文字の配列（出願人・発明者）。1 つの文字で入っていても配列にする。"""
    if isinstance(value, str):
        value = [value]
    return [v.strip() for v in value or [] if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _codes(value) -> list[str]:
    """分類記号の配列。文字でも {"code": …} の形でも受ける。"""
    out = []
    for item in value if isinstance(value, list) else []:
        code = item.get("code") if isinstance(item, dict) else item
        if isinstance(code, str) and code.strip():
            out.append(code.strip())
    return out


def first_sentence(text: str, limit: int = 140) -> str:
    text = " ".join((text or "").split())
    head = next((p for p in _SENTENCE.split(text) if p and p.strip()), "").strip()
    return head if len(head) <= limit else head[:limit - 1] + "…"


def _row(shard: str, r) -> dict:
    try:
        m = dict(zip(_PATHS, json.loads(r["m"]))) if r["m"] else {}
    except (json.JSONDecodeError, TypeError):
        m = {}
    biblio = m.get("biblio") if isinstance(m.get("biblio"), dict) else {}
    std = m.get("standard") if isinstance(m.get("standard"), dict) else {}
    idents = [tuple(part.split("\x1f", 1)) for part in (r["idents"] or "").split("\x1e") if "\x1f" in part]
    by_scheme = {scheme: raw for scheme, raw in reversed(idents)}
    category = m.get("category") if m.get("category") in LOCAL_CATEGORIES else ""
    if not category and (r["ckind"] == "book" or m.get("book.title") is not None or m.get("book.isbn") is not None):
        category = "book"   # 本（reader/book.py）。meta.book は取り込みの入口が書く。本の資料集に入った文書は本として並べる
    if not category:
        if shard == "standards":
            category = "standard"
        elif shard == "patents" and ("patent" in by_scheme or biblio or m.get("pub_number")):
            category = "patent"   # 番号も書誌も無い文書（自分のアイデアのメモなど）は一般へ
        else:
            category = "paper" if "doi" in by_scheme else "general"
    summary = _text(m.get("summary"))
    row = {"ref": f"{shard}:{r['id']}", "category": category, "collection": r["collection"],
           "sensitivity": r["sensitivity"], "ai_use": r["ai_use"], "created": r["created"],
           "has_original": bool(r["has_original"]), "has_summary": bool(summary), "summary_line": first_sentence(summary),
           "summary": summary}
    stored = _text(r["title"]) or _text(r["source"])
    if category == "patent":
        number = _text(m.get("pub_number")) or by_scheme.get("patent", "")
        title = _text(m.get("title")) or _text(biblio.get("title")) or stored
        if number and title.startswith(number):   # 「番号 題名」で保存した題名から番号を外す
            title = title[len(number):].strip(" 　:：-") or title
        codes = _codes(m.get("cpc")) + _codes(m.get("ipc")) + _codes(biblio.get("ipc"))
        sections = [s for s in dict.fromkeys([_text(m.get("section")).upper()[:1]] + [c[:1].upper() for c in codes])
                    if s in SECTIONS]
        date = _text(m.get("pub_date")) or _text(biblio.get("publication_date"))
        row.update(number=number, title=title, title_ja=_text(m.get("title_ja")),
                   assignees=_names(m.get("assignees")) or _names(biblio.get("applicants")),
                   inventors=_names(m.get("inventors")) or _names(biblio.get("inventors")),
                   date=date, section=sections[0] if sections else "", sections=sections,
                   cpc=list(dict.fromkeys(codes))[:4], country=_text(m.get("country")) or _text(biblio.get("country")),
                   legal_status=_text(m.get("legal_status")))
    elif category == "standard":
        number = _text(m.get("doc_number")) or _text(std.get("designation")) or by_scheme.get("standard", "")
        title = _text(m.get("title")) or _text(std.get("title")) or stored
        if number and title.startswith(number):
            title = title[len(number):].strip(" 　:：-") or title
        publisher = _text(m.get("publisher")) or (re.match(r"[A-Za-z]{2,}", number) or [""])[0].upper()
        row.update(number=number, title=title, title_ja=_text(m.get("title_ja")), publisher=publisher,
                   revision=_text(m.get("revision")) or _text(std.get("edition")),
                   status=_text(m.get("status")) or _text(std.get("status")) or "unknown",
                   date=_text(m.get("issue_date")))
    elif category == "book":
        year = m.get("book.year") if isinstance(m.get("book.year"), int) else None
        custom_title = _text(m.get("book_display_title"))
        row.update(number=_text(m.get("book.isbn")), title=custom_title or _text(m.get("book.title")) or stored,
                   title_ja="" if custom_title else _text(m.get("title_ja")),
                   authors=_names(m.get("book.authors")), publisher=_text(m.get("book.publisher")),
                   chapters=int(r["book_chapters"] or 0), date=str(year) if year else "")
    elif category == "research":
        row.update(number="", title=stored, title_ja="", source=_text(r["source"]), date=time.strftime("%Y-%m-%d", time.localtime(float(r["created"] or 0))),
                   created_by=_text(m.get("created_by")), evidence_count=int(m.get("evidence_count") or 0),
                   claims_count=int(m.get("claims_count") or 0))
    else:
        row.update(number=by_scheme.get("doi", ""), title=stored, title_ja="", source=_text(r["source"]),
                   date=_text(m.get("pub_date")))
    row["year"] = int(row["date"][:4]) if re.match(r"\d{4}", row["date"]) else None
    row["same_key"] = _same_key(row["number"], by_scheme.get("patent", "")) if category == "patent" else ""
    return row


# J-PlatPat の PDF のファイル名の形（JPA2026116114・JPB7123456）。biblio.extract は「JP…A」の形だけを読む
_JP_FILE = re.compile(r"^JP([AB])(\d{4})?(\d{6,7})$")


def _same_key(*numbers: str) -> str:
    """同じ公報を 1 件にまとめるための鍵（番号の正規化。biblio の識別子の値と同じ形）。取れなければ空（まとめない）。"""
    for number in numbers:
        if not number:
            continue
        found = next((i.value for i in biblio_ids.extract(number) if i.scheme == "patent"), "")
        if found:
            return found
        m = _JP_FILE.match(re.sub(r"[\s\-‐－/]", "", number.upper()))
        if m and m.group(1) == "A" and m.group(2) and len(m.group(3)) == 6:
            return f"jp-a-{m.group(2)}-{m.group(3)}"
        if m and m.group(1) == "B" and not m.group(2) and len(m.group(3)) == 7:
            return f"jp-b-{m.group(3)}"
    return ""


def _copy(row: dict) -> dict:
    return {"ref": row["ref"], "number": row.get("number") or "", "title": row.get("title_ja") or row.get("title") or "",
            "collection": row["collection"], "sensitivity": row["sensitivity"], "ai_use": row["ai_use"],
            "has_original": row["has_original"], "protected": row["sensitivity"] != "public"}


def merge_same(rows: list[dict], universe: list[dict] | None = None) -> list[dict]:
    """同じ公報（same_key が同じ）の行を、表示のために 1 件へまとめる。文書は別のまま（ref・区分・AI での扱いは変えない）。

    代表は公開の行（書誌のある公報のページ）、無ければ先に出た行。残りは copies（ref・区分・原本の有無）に入れ、
    手元の PDF（原本）を持つ写しがあれば local_pdf、その写しが守る資料なら local_pdf_protected を立てる。並びは先に出た位置。
    universe（全部の行）を渡すと、検索で写しの片方にだけ当たったときも、同じ代表の行にまとめて出す。"""
    groups: dict[str, list[dict]] = {}
    for row in universe if universe is not None else rows:
        if row.get("same_key"):
            groups.setdefault(row["same_key"], []).append(row)
    if not any(len(g) > 1 for g in groups.values()):
        return rows
    out: list[dict] = []
    done: set[str] = set()
    for row in rows:
        key = row.get("same_key") or ""
        group = groups.get(key, [])
        if len(group) < 2:
            out.append(row)
            continue
        if key in done:
            continue
        done.add(key)
        head = next((r for r in group if r["sensitivity"] == "public"), group[0])
        others = [r for r in group if r is not head]
        with_pdf = [r for r in others if r["has_original"]]
        merged = {**head, "copies": [_copy(r) for r in others], "local_pdf": bool(with_pdf),
                  "local_pdf_protected": any(r["sensitivity"] != "public" for r in with_pdf)}
        hit = next((r["hit"] for r in rows if r.get("same_key") == key and r.get("hit")), None)   # 当たった所は、当たった方の文書のもの
        if hit:
            merged["hit"] = hit
        if not merged.get("summary"):   # 要約は持っている方のものを見せる
            donor = next((r for r in others if r.get("summary")), None)
            if donor:
                merged.update(summary=donor["summary"], summary_line=donor["summary_line"], has_summary=True)
        out.append(merged)
    return out


def copies(ref: str) -> list[dict]:
    """同じ公報の、ほかの文書（詳細で出どころを並べて見せる）。自分を先頭にして返す。1 件だけなら空。"""
    rows = load_rows()
    me = next((r for r in rows if r["ref"] == ref), None)
    if not me or not me.get("same_key"):
        return []
    group = [r for r in rows if r.get("same_key") == me["same_key"]]
    return [_copy(r) for r in [me] + [r for r in group if r is not me]] if len(group) > 1 else []


def load_rows() -> list[dict]:
    """資料の管理に出す全部の文書の軽い行（meta の要る項目だけ）。"""
    out = []
    for shard in SHARDS:
        if not store.shard_path(shard).exists():
            continue
        conn = store.connect(shard)
        try:
            out += [_row(shard, r) for r in conn.execute(_SQL)]
        finally:
            conn.close()
    return out


def _sort_key(row: dict):
    # 日付（公開日・発行日）の新しい順。日付の無い文書は取り込みの新しい順で後ろへ
    return (row["date"] or "", row["created"] or 0)


_FIELDS = (("番号", "number"), ("題名", "title_ja"), ("題名", "title"), ("出願人", "assignees"),
           ("発明者", "inventors"), ("発行元", "publisher"), ("著者", "authors"), ("要約", "summary"))


def _field_hit(row: dict, terms: list[str]) -> dict | None:
    """一覧に出している項目（番号・題名・出願人・発行元・要約）に、検索語が全部入っているか。入っていれば最初に当たった項目。"""
    values = [(label, " ".join(row.get(key) or []) if isinstance(row.get(key), list) else row.get(key) or "")
              for label, key in _FIELDS]
    hay = textproc.normalize(" \n ".join(v for _, v in values))
    squeezed = hay.replace(" ", "")
    norm = [textproc.normalize(t) for t in terms]
    if not norm or not all(t in hay or t.replace(" ", "") in squeezed for t in norm):
        return None
    for label, value in values:
        if value and norm[0] in textproc.normalize(value):
            return {"field": label, "text": textproc.snippet(value, terms, 120)}
    return {"field": "番号", "text": row.get("number") or ""}


def _search(q: str, rows: dict[str, dict], names: list[str], match: str, query_vector, model: str) -> list[dict]:
    """検索語に当たった文書を、関連の高い順に返す（hit=どこに当たったか）。本文と番号は既存の検索を通す。"""
    terms = textproc.query_terms(q)
    explicit = textproc.has_explicit_syntax(q)
    # strict: 入力に合わせて「絞る」。語をそのまま含む文書だけ（句として AND）。broad: 意味の近い文書も（ハイブリッド）
    question = q if match == "broad" or explicit else " ".join('"%s"' % t.replace('"', "") for t in terms)
    ranked = documents.search_documents(
        question, names=names, consumer="human", query_vector=query_vector if match == "broad" else None, model=model,
        mode="hybrid" if match == "broad" and query_vector is not None else "fulltext", limit=SEARCH_LIMIT, expand=False) \
        if question.strip() and names else []
    out: list[dict] = []
    seen: set[str] = set()

    def add(ref: str, hit: dict) -> None:
        if ref in rows and ref not in seen:
            seen.add(ref)
            out.append({**rows[ref], "hit": hit})

    if not explicit:
        for ref in documents.find_by_identifier(q):   # 番号がぴったり一致（規格番号・公報番号）
            add(ref, {"field": "番号", "text": rows.get(ref, {}).get("number") or q, "exact": True})
        wanted = textproc.normalize(q).replace(" ", "")
        for ref, row in rows.items():                 # 一覧の番号と同じ（識別子に取れていない番号でも飛べるように）
            if wanted and textproc.normalize(row.get("number") or "").replace(" ", "") == wanted:
                add(ref, {"field": "番号", "text": row["number"], "exact": True})
    by_field = {ref: hit for ref, row in rows.items() if (hit := _field_hit(row, terms))} if terms else {}
    for doc in ranked:
        if doc["ref"] in by_field and by_field[doc["ref"]]["field"] in ("番号", "題名"):
            add(doc["ref"], by_field[doc["ref"]])
        elif doc["hits"]:
            best = doc["hits"][0]
            add(doc["ref"], {"field": "本文", "text": documents.snippet(best["text"], q, 120),
                             "page": best["locator"].get("page")})
        else:
            add(doc["ref"], {"field": "番号", "text": rows.get(doc["ref"], {}).get("number") or "",
                             "exact": doc.get("relation") == "exact"})
    for ref in sorted(by_field, key=lambda k: _sort_key(rows[k]), reverse=True):
        add(ref, by_field[ref])
    return out


def _count(values: Iterable[str]) -> list[dict]:
    counts: dict[str, int] = {}
    for value in values:
        if value:
            counts[value] = counts.get(value, 0) + 1
    return [{"name": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))][:FACET_LIMIT]


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in ("summary", "same_key")}


def _categories(category: str | list[str] | tuple[str, ...]) -> tuple[str, ...]:
    """分類の指定（カンマ区切りの文字・配列。複数選べる）。空・all は全部＝空の並びで返す。古い呼び方（tech）は講座・参照コード・ベンチマークへ読み替える。"""
    items = material_kinds.expand(category)
    items = tuple(i for i in items if i != "all")
    bad = [i for i in items if i not in CATEGORIES]
    if bad:
        raise store.KnowledgeError(f"category は {' / '.join(CATEGORIES)}（複数はカンマ区切り）。空か all で全部")
    return items


def browse(*, category: str | list[str] | tuple[str, ...] = "patent", section: str = "", q: str = "", assignee: str = "", publisher: str = "",
           year: int | None = None, status: str = "", sort: str = "", match: str = "strict", page: int = 1,
           per_page: int = 50, query_vector=None, model: str = "", refs_only: bool = False) -> dict:
    wanted = _categories(category)       # 空＝資料の全部。複数選べる
    if match not in MATCHES or (sort and sort not in SORTS):
        raise store.KnowledgeError("sort は newest / relevance、match は strict / broad")
    q = (q or "").strip()
    page, per_page = max(1, int(page)), min(max(1, int(per_page)), MAX_PER_PAGE)
    all_rows = load_rows()
    if q:
        names = sorted({r["collection"] for r in all_rows})
        found = _search(q, {r["ref"]: r for r in all_rows}, names, match, query_vector, model)
    else:
        found = all_rows
    found = merge_same(found, all_rows)   # 同じ公報は 1 件に（件数・絞り込み・ページ送りもまとめた後の数）
    # Noesis にだけある資料（講座・参照コード・ベンチマーク）も同じ一覧に並べる。題・識別子・出どころの部分一致だけ（本文は読まない）
    remote, remote_state = noesis_catalog.rows_nowait()   # Noesis を待たない（読み込み中・落ちていても手元の一覧と件数は返す）
    if q:
        terms = [textproc.normalize(t) for t in textproc.query_terms(q)]
        remote = [{**r, "hit": {"field": "題名", "text": r["title"]}} for r in remote
                  if terms and all(t in textproc.normalize(" ".join((r["title"], r["ident"], r["source"]))) for t in terms)]
    found = found + remote
    counts = {c: 0 for c in CATEGORIES}
    for row in found:
        counts[row["category"]] += 1
    scoped = [r for r in found if not wanted or r["category"] in wanted]
    facets = {
        "sections": {s: sum(1 for r in scoped if s in r.get("sections", ())) for s in SECTIONS},
        "assignees": _count(a for r in scoped for a in r.get("assignees", ())),
        "years": sorted(_count(str(r["year"]) for r in scoped if r.get("year")), key=lambda f: f["name"], reverse=True),
        "publishers": _count(r.get("publisher", "") for r in scoped),
        "statuses": _count(r.get("status", "") for r in scoped),
    }
    section = section.strip().upper()
    low_assignee = assignee.strip().lower()
    picked = [r for r in scoped
              if (not section or section in r.get("sections", ()))
              and (not low_assignee or any(low_assignee == a.lower() for a in r.get("assignees", ())))
              and (not publisher or r.get("publisher") == publisher)
              and (year is None or r.get("year") == year)
              and (not status or r.get("status") == status)]
    if refs_only:   # 「この分類を全部選ぶ」用: ページに関係なく、絞り込みに当たる全部の文書の ref（同じ公報の写しも含む）。Noesis にだけある資料は消せないので含めない
        return {"refs": [ref for r in picked if r.get("origin") != "noesis" for ref in [r["ref"], *[c["ref"] for c in r.get("copies", ())]]],
                "rows": len(picked), "category": ",".join(wanted)}
    sort = sort or ("relevance" if q else "newest")
    if sort == "newest" or not q:
        picked = sorted(picked, key=_sort_key, reverse=True)
    total = len(picked)
    start = (page - 1) * per_page
    return {"items": [_public(r) for r in picked[start:start + per_page]], "total": total, "page": page,
            "per_page": per_page, "pages": max(1, -(-total // per_page)), "category": ",".join(wanted), "categories": list(wanted), "sort": sort,
            "match": match, "q": q, "counts": counts, "remote": remote_state, "facets": facets, "sections": SECTIONS,
            "top": [_public(r) for r in found[:TOP_LIMIT]] if q else []}
