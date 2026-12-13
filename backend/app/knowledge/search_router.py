"""資料の串刺し検索 API: GET /api/v1/search（2026-12-02）。中身は knowledge/unified_search（route_map: search-unified）。

引数: q・types（資料の種類 patent,standard,paper,book,lecture,code_ref,benchmark,general,research とニュース news,thing,event。語彙は knowledge/material_kinds の 1 か所。省略で全部。講座・参照コード・ベンチマークだけを指すと Noesis の文書の行を深く取る。互換: types=tech は 3 つの短縮、kinds=lecture,benchmark,code_ref でその中を絞る）・from/to（日付 YYYY[-MM[-DD]]）・publisher・assignee・section（CPC の大分類 A〜H）・
source（local・noesis）・sort（relevance・newest）・page・per_page・related（上位の書誌の関係を 1 段）・drop_superseded（規格の旧版を除く）・cumulative（先頭からこのページの終わりまでを返す。続きの読み込み用）・fields（title,abstract,claims,problem,solution,effects,body,scope,number）・claims（independent|all）・collection（範囲の指定。繰り返し可）。
戻り: items・facets・took_ms・timing_ms（内訳）・notes・total・page・pages・more（続きがあるか）・query。
続きのページ（page≥2）は、種類ごと・リストごとの深さを 30 から（page+1）×per_page（上限 300）へ深くして探す（1 ページ目の速さは変えない。2026-12-04）。権限は knowledge の閲覧（workflows.run）と同じ。監査は語でなく長さだけ。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.audit import service as audit
from app.database import get_db
from app.knowledge import material_kinds, search_index, unified_search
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
        # 種類の語彙は knowledge/material_kinds の 1 か所。types は資料の種類（patent・standard・paper・book・lecture・code_ref・benchmark・general・research）とニュース（news・thing・event）。
        # 古い呼び方 types=tech は講座・参照コード・ベンチマークの 3 つへ読み替える（互換）。kinds は types=tech のときの絞り込み（互換。新しい形は types=lecture,code_ref のように直接渡す）
        want_types = material_kinds.expand(types)
        want_kinds = tuple(dict.fromkeys(k.strip() for k in kinds.split(",") if k.strip()))
        if want_kinds:
            bad_kinds = [k for k in want_kinds if k not in material_kinds.NOESIS_IDS]
            if bad_kinds:
                raise unified_search.SearchError(f"kinds に未知の種類があります: {bad_kinds}。{list(material_kinds.NOESIS_IDS)} から選びます")
            if not want_types or any(t not in material_kinds.NOESIS_IDS for t in want_types):
                raise unified_search.SearchError("kinds は types=tech のときに使います")
            want_types = tuple(t for t in want_types if t in want_kinds)
            if not want_types:
                raise unified_search.SearchError("kinds と types が重なりません")
        noesis_only = bool(want_types) and all(t in material_kinds.NOESIS_IDS for t in want_types)      # 講座・参照コード・ベンチマークだけ: 手元に文書が無いので Noesis の文書の行を深く取る
        params = unified_search.Params(
            q=q, types=unified_search.parse_types(want_types), noesis_kinds=("doc",) if noesis_only else (),
            date_from=unified_search._date(date_from), date_to=unified_search._date(date_to),
            publisher=publisher, assignee=assignee, section=section.upper(), source="noesis" if noesis_only else source, sort=sort, page=page, per_page=per_page,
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
