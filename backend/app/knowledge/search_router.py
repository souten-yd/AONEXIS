"""資料の串刺し検索 API: GET /api/v1/search（2026-12-02）。中身は knowledge/unified_search（route_map: search-unified）。

引数: q・types（news,patent,standard,paper,general,thing,event。省略で全部。types=tech は技術の分野＝Noesis の講座・ベンチマーク・参照の実装だけを文書の行で深く取る。kinds=lecture,benchmark,code_ref でその中を絞る）・from/to（日付 YYYY[-MM[-DD]]）・publisher・assignee・section（CPC の大分類 A〜H）・
source（local・noesis）・sort（relevance・newest）・page・per_page・related（上位の書誌の関係を 1 段）・drop_superseded（規格の旧版を除く）・cumulative（先頭からこのページの終わりまでを返す。続きの読み込み用）・fields（title,abstract,claims,problem,solution,effects,body,scope,number）・claims（independent|all）・collection（範囲の指定。繰り返し可）。
戻り: items・facets・took_ms・timing_ms（内訳）・notes・total・page・pages・more（続きがあるか）・query。
続きのページ（page≥2）は、種類ごと・リストごとの深さを 30 から（page+1）×per_page（上限 300）へ深くして探す（1 ページ目の速さは変えない。2026-12-04）。権限は knowledge の閲覧（workflows.run）と同じ。監査は語でなく長さだけ。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.knowledge import search_index, search_weights, unified_search
from app.models import User
from app.security.deps import require_permission

router = APIRouter(tags=["search"])
VIEW = Depends(require_permission("workflows.run"))


@router.get("/search")
async def search(
        request: Request, q: str = Query(min_length=1, max_length=500), types: str = Query("", max_length=120), kinds: str = Query("", max_length=120),
        date_from: str = Query("", alias="from", max_length=10), date_to: str = Query("", alias="to", max_length=10),
        publisher: str = Query("", max_length=120), assignee: str = Query("", max_length=300), section: str = Query("", max_length=1),
        source: str = Query("", pattern="^(|local|noesis)$"), sort: str = Query("relevance", pattern="^(relevance|newest)$"),
        page: int = Query(1, ge=1, le=100), per_page: int = Query(20, ge=1, le=50),
        fields: str = Query("", max_length=120), claims: str = Query("all", pattern="^(all|independent)$"),
        collection: list[str] = Query(default=[]), related: bool = Query(False), drop_superseded: bool = Query(False), cumulative: bool = Query(False),
        user: User = VIEW, db: Session = Depends(get_db)):
    try:
        bad = [f for f in fields.split(",") if f.strip() and f.strip() not in search_index.FIELDS]
        if bad:
            raise unified_search.SearchError(f"fields に未知の欄があります: {bad}。{list(search_index.FIELDS)} から選びます")
        tech = [t.strip() for t in types.split(",") if t.strip()] == ["tech"]      # 画面の「技術」の分野: Noesis の技術の資料（講座・ベンチマーク・参照の実装）。手元には無いので Noesis の文書だけを深く取る
        want_kinds = tuple(dict.fromkeys(k.strip() for k in kinds.split(",") if k.strip()))
        bad_kinds = [k for k in want_kinds if k not in search_weights.TECH_KINDS]
        if bad_kinds:
            raise unified_search.SearchError(f"kinds に未知の種類があります: {bad_kinds}。{list(search_weights.TECH_KINDS)} から選びます")
        if want_kinds and not tech:
            raise unified_search.SearchError("kinds は types=tech のときに使います")
        if "tech" in types and not tech:
            raise unified_search.SearchError("tech は単独で指定します（types=tech）")
        params = unified_search.Params(
            q=q, types=("general",) if tech else unified_search.parse_types(types), kinds=(want_kinds or search_weights.TECH_KINDS) if tech else (),
            noesis_kinds=("doc",) if tech else (), date_from=unified_search._date(date_from), date_to=unified_search._date(date_to),
            publisher=publisher, assignee=assignee, section=section.upper(), source="noesis" if tech else source, sort=sort, page=page, per_page=per_page,
            collections=tuple(collection), consumer="human", user_id=user.id,
            fields=tuple(f.strip() for f in fields.split(",") if f.strip()), claims=claims, related=related, cumulative=cumulative)
        out = await unified_search.search(params)
    except unified_search.SearchError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    out = {k: v for k, v in out.items() if not k.startswith("_")}
    if drop_superseded:      # 画面の「探す」: 規格の旧版を現行の要求として出さない（このページの中から除く）
        import asyncio

        from app.knowledge import standards

        def keep(rows: list[dict]) -> list[dict]:
            local = [r for r in rows if r.get("local_ref")]
            ok = {d["ref"] for d in standards.drop_superseded([{"ref": r["local_ref"]} for r in local])}
            return [r for r in rows if not r.get("local_ref") or r["local_ref"] in ok]
        out["items"] = await asyncio.to_thread(keep, out["items"])
        out["related"] = await asyncio.to_thread(keep, out.get("related") or [])
    audit.record(db, "knowledge.search", user=user, resource_type="knowledge", result="success", request=request,
                 metadata={"query_len": len(q), "types": out["query"]["types"], "count": out["total"], "noesis": out["query"]["noesis_used"],
                           "took_ms": out["took_ms"]})
    return out
