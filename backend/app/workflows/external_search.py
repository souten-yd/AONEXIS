"""外部情報検索ソース群（統合ノードから呼ばれる）。

- arxiv:    arXiv 論文（キー不要。3 秒に 1 回・同時 1 本）
- openalex・openalex_recent: OpenAlex（後者は題名と要旨・1 年以内）
- github・hackernews: リポジトリと、技術の話題（元の記事の URL を返す）
- crossref: Crossref 文献/DOI（キー不要）
- patent:   PatentsView 特許（無料 API キーが必要 = data.uspto.gov で取得）
- market:   SEC EDGAR 全文検索（企業/市場調査・キー不要）

すべて {title, snippet, url, meta} に正規化して返す。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import re
import time
import weakref
import xml.etree.ElementTree as ET

import httpx

UA = "ControlDeck/1.0 (research)"   # 連絡先は送らない（設定の連絡先があるときだけ _headers が足す）
RETRY_WAIT_S = 3.0   # OpenAlex の 429 のやり直しまでの間（試験で 0 にする）


def contact() -> str:
    """利用者が設定した連絡先（エキスパートの設定・既定は空）。空なら外部へ何も送らない。"""
    try:
        from app.workflows import research_keys

        return research_keys.contact_email()
    except Exception:  # noqa: BLE001 - 設定を読めないときは「連絡先なし」で動く
        return ""


def _headers() -> dict:
    mail = contact()
    return {"User-Agent": f"{UA[:-1]}; {mail})" if mail else UA}


def _mailto(params: dict) -> dict:
    mail = contact()
    return {**params, "mailto": mail} if mail else params


async def _get_retry(client, url: str, **kwargs):
    """429（混雑）なら間をあけて 1 回だけやり直す。"""
    r = await client.get(url, **kwargs)
    if r.status_code == 429:
        await asyncio.sleep(RETRY_WAIT_S)
        r = await client.get(url, **kwargs)
    return r


class SearchError(Exception):
    pass


def _client(**kwargs) -> httpx.AsyncClient:
    """外部の学術・特許・市場 API へ出る唯一のクライアント。オフライン調査がオンなら通信の前に止める。"""
    from app.security.offline import ensure_external_allowed

    ensure_external_allowed("学術・特許・市場の検索")
    from app.web_collector import egress

    # 宛先の検査は egress の guarded transport（接続ごとに名前解決→公開のアドレスだけ・検査済みの IP へ接続）。
    # リダイレクトを追う呼び出し（arxiv）も、各段の接続が同じ検査を通る
    return httpx.AsyncClient(transport=egress.guarded_transport(egress.DEFAULT_POLICY), trust_env=False, **kwargs)


ARXIV_GAP_S = 3.0      # arXiv の利用の決まり: 3 秒に 1 回・同時に 1 本（https://info.arxiv.org/help/api/tou.html）
_arxiv_next = 0.0
_arxiv_one: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = weakref.WeakKeyDictionary()
_EN_STOP = frozenset("a an the of to in on for and or not is are be with by from as at that this how what why which when do does can using use used via vs recent latest new".split())
ABSTRACT_CHARS = 2_000


def arxiv_query(query: str) -> str:
    """検索語を arXiv の書き方へ。"" で囲んだ句は題名と要旨の句、ほかの語は（多くても 4 語を）全部含む物。英字の語が無ければ空。
    そのまま all: に続けると最初の語にしか掛からず、無関係な論文が並ぶ（2026-12-25 実測: 有用 4/40。句は 7/25）。"""
    if re.search(r"\b(?:ti|abs|au|cat|all|id):", query):      # arXiv の書き方で渡された物は、そのまま
        return query
    phrases = [" ".join(re.findall(r"[A-Za-z0-9][\w.+-]*", p)) for p in re.findall(r'"([^"]+)"', query)]
    words = [w for w in re.findall(r"[A-Za-z][\w.+-]*", re.sub(r'"[^"]*"', " ", query)) if w.casefold() not in _EN_STOP]
    parts = [f'(ti:"{p}" OR abs:"{p}")' for p in phrases if p][:3]
    return " AND ".join([*parts, *(f"all:{w}" for w in words[:4 - len(parts)])])


async def arxiv(query: str, limit: int) -> list[dict]:
    global _arxiv_next
    search_query = arxiv_query(query)
    if not search_query:
        return []
    # 句で絞れた検索は新しい順。語だけの検索は当たりが広いので、近い順
    params = {"search_query": search_query, "start": "0", "max_results": str(limit),
              "sortBy": "submittedDate" if '"' in search_query else "relevance", "sortOrder": "descending"}
    async with _arxiv_one.setdefault(asyncio.get_running_loop(), asyncio.Lock()):
        start = max(time.monotonic(), _arxiv_next)
        _arxiv_next = start + ARXIV_GAP_S
        await asyncio.sleep(max(0.0, start - time.monotonic()))
        try:
            async with _client(timeout=30, follow_redirects=True, headers=_headers()) as client:
                r = await _get_retry(client, "https://export.arxiv.org/api/query", params=params)
        finally:
            _arxiv_next = max(_arxiv_next, time.monotonic() + ARXIV_GAP_S)
    if r.status_code >= 400:
        raise SearchError(f"arXiv エラー {r.status_code}（混雑・制限の可能性）")
    ns = {"a": "http://www.w3.org/2005/Atom"}
    try:
        root = ET.fromstring(r.text)
    except ET.ParseError as exc:
        raise SearchError(f"arXiv が XML でない応答を返しました（HTTP {r.status_code}・先頭 {r.text[:40]!r}）") from exc
    out = []
    for e in root.findall("a:entry", ns):
        pdf = next((l.get("href", "") for l in e.findall("a:link", ns) if l.get("title") == "pdf"), "")
        out.append({
            "title": (e.findtext("a:title", "", ns) or "").strip(),
            "snippet": (e.findtext("a:summary", "", ns) or "").strip()[:ABSTRACT_CHARS],
            "url": re.sub(r"v\d+$", "", (e.findtext("a:id", "", ns) or "").strip()).replace("http://", "https://", 1),
            "meta": {"authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)],
                     "published": e.findtext("a:published", "", ns), "pdf": pdf},
        })
    return out


async def crossref(query: str, limit: int) -> list[dict]:
    async with _client(timeout=30, headers=_headers()) as client:
        r = await client.get("https://api.crossref.org/works", params={"query": query, "rows": str(limit)})
    if r.status_code >= 400:
        raise SearchError(f"Crossref エラー {r.status_code}")
    out = []
    for it in r.json().get("message", {}).get("items", []):
        out.append({
            "title": (it.get("title") or [""])[0],
            "snippet": (it.get("abstract", "") or "")[:1000],
            "url": it.get("URL", ""),
            "meta": {"authors": [f"{a.get('given','')} {a.get('family','')}".strip() for a in it.get("author", [])],
                     "doi": it.get("DOI", ""), "container": (it.get("container-title") or [""])[0],
                     "published": "-".join(str(x) for x in (it.get("published", {}).get("date-parts", [[None]])[0] or []))},
        })
    return out


async def patent(query: str, limit: int, api_key: str) -> list[dict]:
    if not api_key:
        raise SearchError("特許検索には PatentsView の無料 API キーが必要です（data.uspto.gov で取得し、ノードの API キー欄に設定）")
    import json as _json

    body = {
        "q": {"_text_any": {"patent_title": query}},
        "f": ["patent_id", "patent_title", "patent_abstract", "patent_date", "assignees.assignee_organization"],
        "o": {"size": limit},
    }
    async with _client(timeout=30, headers={"X-Api-Key": api_key, "User-Agent": UA}) as client:
        r = await client.post("https://search.patentsview.org/api/v1/patent/", content=_json.dumps(body))
    if r.status_code >= 400:
        raise SearchError(f"PatentsView エラー {r.status_code}: {r.text[:150]}")
    out = []
    for p in r.json().get("patents", []) or []:
        pid = p.get("patent_id", "")
        assignees = ", ".join(a.get("assignee_organization", "") for a in (p.get("assignees") or []) if a.get("assignee_organization"))
        out.append({
            "title": p.get("patent_title", ""),
            "snippet": (p.get("patent_abstract", "") or "")[:1000],
            "url": f"https://patents.google.com/patent/US{pid}",
            "meta": {"patent_id": pid, "date": p.get("patent_date", ""), "assignee": assignees},
        })
    return out


async def openalex(query: str, limit: int) -> list[dict]:
    """OpenAlex（2.5億件超・全分野・キー不要）。"""
    async with _client(timeout=25, headers=_headers()) as client:
        r = await _get_retry(client, "https://api.openalex.org/works", params=_mailto({"search": query, "per-page": limit}))
    if r.status_code >= 400:
        raise SearchError(f"OpenAlex エラー {r.status_code}")
    return [_openalex_item(w) for w in r.json().get("results", [])]


async def openalex_recent(query: str, limit: int) -> list[dict]:
    """OpenAlex のうち、題名と要旨に語があり、1 年以内に出た物（2026-12-25 実測: 有用 17/40、月齢の中央 5 か月）。"""
    words = " ".join(re.findall(r"[^\s,:|()\"!&]+", query))      # filter の区切りと演算子に読まれる記号を除く
    if not words:
        return []
    since = dt.date.today() - dt.timedelta(days=365)
    async with _client(timeout=25, headers=_headers()) as client:
        r = await _get_retry(client, "https://api.openalex.org/works", params=_mailto({
            "filter": f"title_and_abstract.search:{words},from_publication_date:{since}", "sort": "relevance_score:desc", "per-page": limit}))
    if r.status_code >= 400:
        raise SearchError(f"OpenAlex エラー {r.status_code}")
    return [_openalex_item(w) for w in r.json().get("results", [])]


def _openalex_item(w: dict) -> dict:
    # abstract は inverted index なので語順復元
    inv = w.get("abstract_inverted_index") or {}
    abstract = ""
    if inv:
        positions = sorted((pos, word) for word, poss in inv.items() for pos in poss)
        abstract = " ".join(w for _, w in positions)[:ABSTRACT_CHARS]
    return {
        "title": w.get("title", "") or "",
        "snippet": abstract,
        "url": w.get("doi") or w.get("id", ""),
        "meta": {"year": w.get("publication_year"), "published": w.get("publication_date"), "cited_by": w.get("cited_by_count"),
                 "authors": [a.get("author", {}).get("display_name", "") for a in (w.get("authorships") or [])][:8],
                 "oa": (w.get("open_access") or {}).get("oa_url", ""),
                 "oa_urls": oa_candidates(w)},
    }


_ARXIV_ABS = re.compile(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+?)(?:\.pdf)?(?:v\d+)?$", re.I)


def _arxiv_pdf(url: str, doi: str = "") -> str:
    m = _ARXIV_ABS.search(str(url or ""))
    if m:
        return f"https://arxiv.org/pdf/{m.group(1)}"
    m = re.search(r"10\.48550/arxiv\.(\S+)$", str(doi or ""), re.I)
    return f"https://arxiv.org/pdf/{m.group(1)}" if m else ""


def oa_candidates(w: dict) -> list[str]:
    """OpenAlex の作品から、本文（PDF か HTML）の取り先を優先順に（連絡先は要らない）。
    出版社・リポジトリの OA の PDF → arXiv の版（locations の arXiv・DOI の 10.48550/arXiv.）→ OA の HTML（oa_url・landing page）。
    OA でない場所（is_oa が偽の landing page）は入れない。重複は除く。"""
    locs = [l for l in [w.get("best_oa_location"), *(w.get("locations") or [])] if isinstance(l, dict)]
    open_access = w.get("open_access") or {}
    pdfs: list[str] = []
    arxiv: list[str] = []
    html: list[str] = []
    for loc in locs:
        if not loc.get("is_oa"):
            continue
        landing = str(loc.get("landing_page_url") or "")
        pdf = str(loc.get("pdf_url") or "")
        ax = _arxiv_pdf(landing) or _arxiv_pdf(pdf)
        if ax:
            arxiv.append(ax)
        elif pdf:
            pdfs.append(pdf)
        elif landing:
            html.append(landing)
    ax = _arxiv_pdf("", str(w.get("doi") or "").removeprefix("https://doi.org/"))
    if ax:
        arxiv.append(ax)
    oa_url = str(open_access.get("oa_url") or "")
    if oa_url:
        (arxiv if _arxiv_pdf(oa_url) else html).append(_arxiv_pdf(oa_url) or oa_url)
    return list(dict.fromkeys([*pdfs, *arxiv, *html]))


async def oa_lookup(doi: str) -> list[str]:
    """DOI から本文の取り先の候補を優先順に。OpenAlex の場所の情報（連絡先なし）→ 連絡先の設定があれば Unpaywall。
    どちらも失敗・空なら空のリスト（調査は止めない）。"""
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi or "").strip())
    if not re.match(r"^10\.\d{4,9}/\S+$", doi):
        return []
    out: list[str] = []
    try:
        async with _client(timeout=20, headers=_headers()) as client:
            r = await _get_retry(client, "https://api.openalex.org/works", params=_mailto({
                "filter": f"doi:https://doi.org/{doi}", "per-page": 1,
                "select": "doi,open_access,best_oa_location,locations"}))
        if r.status_code < 400:
            out = oa_candidates((r.json().get("results") or [{}])[0])
    except (httpx.HTTPError, ValueError):
        pass
    if contact():
        url = await unpaywall_pdf(doi)
        if url and url not in out:
            out.append(url)
    return out


async def openalex_links(doi: str, per_side: int = 10) -> dict[str, list[dict]]:
    """OpenAlex の引用のたどり（Deep Research 段 2b・1 ホップ）。DOI の作品の後方（参考文献）と前方（被引用）を、
    それぞれ被引用数の多い順に最大 per_side 件。通信は _client（egress・秘密の会話では止まる）。キー不要。"""
    fields = "id,doi,title,publication_year,cited_by_count,authorships,open_access,best_oa_location,locations,abstract_inverted_index"
    base = "https://api.openalex.org/works"
    common = _mailto({})
    async with _client(timeout=25, headers=_headers(), follow_redirects=False) as client:
        r = await _get_retry(client, base, params={"filter": f"doi:https://doi.org/{doi}", "select": "id,referenced_works", **common})
        if r.status_code >= 400:
            raise SearchError(f"OpenAlex エラー {r.status_code}")
        found = (r.json().get("results") or [None])[0]
        if not found:
            return {"backward": [], "forward": []}
        refs = found.get("referenced_works") or []
        work_id = str(found.get("id") or "").rsplit("/", 1)[-1]
        valid_work_id = re.fullmatch(r"W[0-9]+", work_id) is not None
        out: dict[str, list[dict]] = {"backward": [], "forward": []}
        # For wide lists have OpenAlex sort the full backward relation, not an
        # arbitrary first-50 slice. This replaces one request; no retry/fallback.
        backward_filter = ""
        if len(refs) > 50:
            if valid_work_id:
                backward_filter = f"cited_by:{work_id}"
        elif refs:
            ids = [str(x).rsplit("/", 1)[-1] for x in refs]
            if all(re.fullmatch(r"W[0-9]+", wid) for wid in ids):
                backward_filter = "openalex:" + "|".join(ids)
        if backward_filter:
            r = await client.get(base, params={"filter": backward_filter, "sort": "cited_by_count:desc",
                                               "per-page": per_side, "select": fields, **common})
            if r.status_code < 400:
                out["backward"] = [_openalex_item(w) for w in r.json().get("results", [])[:per_side]]
        if valid_work_id:
            r = await client.get(base, params={"filter": f"cites:{work_id}", "sort": "cited_by_count:desc",
                                               "per-page": per_side, "select": fields, **common})
            if r.status_code < 400:
                out["forward"] = [_openalex_item(w) for w in r.json().get("results", [])]
    return out


async def semanticscholar(query: str, limit: int) -> list[dict]:
    """Semantic Scholar（キー不要・レート制限あり）。"""
    async with _client(timeout=25, headers=_headers()) as client:
        r = await client.get("https://api.semanticscholar.org/graph/v1/paper/search",
                             params={"query": query, "limit": limit, "fields": "title,abstract,url,year,authors,citationCount,openAccessPdf"})
    if r.status_code == 429:
        raise SearchError("Semantic Scholar が混雑しています（時間をおいて再試行）")
    if r.status_code >= 400:
        raise SearchError(f"Semantic Scholar エラー {r.status_code}")
    out = []
    for p in r.json().get("data", []) or []:
        out.append({
            "title": p.get("title", "") or "",
            "snippet": (p.get("abstract") or "")[:1000],
            "url": p.get("url", ""),
            "meta": {"year": p.get("year"), "cited_by": p.get("citationCount"),
                     "authors": [a.get("name", "") for a in (p.get("authors") or [])][:8],
                     "pdf": (p.get("openAccessPdf") or {}).get("url", "")},
        })
    return out


async def europepmc(query: str, limit: int) -> list[dict]:
    """Europe PMC（生医学・ライフサイエンス中心・キー不要）。"""
    async with _client(timeout=25, headers=_headers()) as client:
        r = await client.get("https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                             params={"query": query, "format": "json", "pageSize": limit, "resultType": "core"})      # core でないと要旨が付かない
    if r.status_code >= 400:
        raise SearchError(f"Europe PMC エラー {r.status_code}")
    out = []
    for it in r.json().get("resultList", {}).get("result", []):
        pmid = it.get("pmid", "")
        out.append({
            "title": it.get("title", "") or "",
            "snippet": re.sub(r"<[^>]+>", " ", it.get("abstractText") or "")[:ABSTRACT_CHARS],
            "url": f"https://europepmc.org/article/{it.get('source','MED')}/{it.get('id','')}",
            "meta": {"year": it.get("pubYear"), "published": it.get("firstPublicationDate"), "doi": it.get("doi", ""),
                     "journal": it.get("journalTitle", ""), "authors": it.get("authorString", ""), "pmid": pmid},
        })
    return out


async def github(query: str, limit: int) -> list[dict]:
    """GitHub のリポジトリ（近い順・キー不要で 1 分 10 回まで）。"""
    async with _client(timeout=20, headers={"User-Agent": UA, "Accept": "application/vnd.github+json"}) as client:
        r = await client.get("https://api.github.com/search/repositories", params={"q": query, "per_page": limit})
    if r.status_code >= 400:
        raise SearchError(f"GitHub エラー {r.status_code}")
    return [{
        "title": x.get("full_name", ""), "url": x.get("html_url", ""), "kind": "repository",
        "snippet": f"{x.get('description') or ''} ★{x.get('stargazers_count', 0)} {' '.join(x.get('topics') or [])}".strip()[:ABSTRACT_CHARS],
        "meta": {"published": str(x.get("pushed_at") or "")[:10], "stars": x.get("stargazers_count", 0)},
    } for x in r.json().get("items", [])]


async def hackernews(query: str, limit: int) -> list[dict]:
    """Hacker News に投稿された記事。URL は元の記事（無ければ投稿）。"""
    async with _client(timeout=20, headers={"User-Agent": UA}) as client:
        r = await client.get("https://hn.algolia.com/api/v1/search", params={"query": query, "tags": "story", "hitsPerPage": limit})
    if r.status_code >= 400:
        raise SearchError(f"Hacker News エラー {r.status_code}")
    out = []
    for x in r.json().get("hits", []):
        thread = f"https://news.ycombinator.com/item?id={x.get('objectID')}"
        out.append({"title": x.get("title") or "", "url": x.get("url") or thread,
                    "snippet": re.sub(r"<[^>]+>", " ", x.get("story_text") or "")[:ABSTRACT_CHARS],
                    "meta": {"published": str(x.get("created_at") or "")[:10], "points": x.get("points"), "comments": x.get("num_comments"), "thread": thread}})
    return out


async def doaj(query: str, limit: int) -> list[dict]:
    """DOAJ（オープンアクセス学術誌・キー不要）。"""
    from urllib.parse import quote

    async with _client(timeout=25, headers=_headers()) as client:
        r = await client.get(f"https://doaj.org/api/search/articles/{quote(query)}", params={"pageSize": limit})
    if r.status_code >= 400:
        raise SearchError(f"DOAJ エラー {r.status_code}")
    out = []
    for it in r.json().get("results", []):
        b = it.get("bibjson", {})
        link = next((l.get("url", "") for l in b.get("link", []) if l.get("url")), "")
        out.append({
            "title": b.get("title", "") or "",
            "snippet": (b.get("abstract") or "")[:1000],
            "url": link,
            "meta": {"year": b.get("year"), "journal": (b.get("journal") or {}).get("title", ""),
                     "authors": [a.get("name", "") for a in (b.get("author") or [])][:8]},
        })
    return out


async def dblp(query: str, limit: int) -> list[dict]:
    """DBLP（計算機科学の書誌・キー不要）。"""
    async with _client(timeout=25, headers=_headers()) as client:
        r = await client.get("https://dblp.org/search/publ/api", params={"q": query, "format": "json", "h": limit})
    if r.status_code >= 400:
        raise SearchError(f"DBLP エラー {r.status_code}")
    try:
        body = r.json()
    except ValueError as exc:
        # dblp は Anubis のロボット確認（HTTP 202・HTML）を返す。回避しない（決まり）＝この検索元は使えないと診断に残す
        robot = "robot" in r.text[:2000].lower() or "bot" in r.text[:400].lower()
        raise SearchError("DBLP はロボット確認の応答（回避しない）" if robot else f"DBLP が JSON でない応答（HTTP {r.status_code}）") from exc
    hits = body.get("result", {}).get("hits", {}).get("hit", [])
    out = []
    for h in hits:
        info = h.get("info", {})
        authors = info.get("authors", {}).get("author", [])
        if isinstance(authors, dict):
            authors = [authors]
        out.append({
            "title": info.get("title", "") or "",
            "snippet": f"{info.get('venue','')} {info.get('year','')}",
            "url": info.get("ee") or info.get("url", ""),
            "meta": {"year": info.get("year"), "venue": info.get("venue", ""),
                     "authors": [a.get("text", "") if isinstance(a, dict) else str(a) for a in authors][:8]},
        })
    return out


async def market(query: str, limit: int) -> list[dict]:
    """SEC EDGAR 全文検索（企業の開示文書＝市場/競合調査に有用）。"""
    async with _client(timeout=30, headers=_headers()) as client:
        r = await client.get("https://efts.sec.gov/LATEST/search-index", params={"q": query})
    if r.status_code >= 400:
        raise SearchError(f"SEC EDGAR エラー {r.status_code}")
    hits = r.json().get("hits", {}).get("hits", [])[:limit]
    out = []
    for h in hits:
        src = h.get("_source", {})
        names = "; ".join(src.get("display_names", []) or [])
        adsh = (src.get("_id") or h.get("_id", "")).split(":")[0].replace("-", "")
        cik = (src.get("ciks") or [""])[0]
        url = f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}" if cik else ""
        out.append({
            "title": f"{names} — {src.get('file_type','')} ({src.get('file_date','')})",
            "snippet": f"{src.get('file_description','')}",
            "url": url,
            "meta": {"form": src.get("file_type", ""), "date": src.get("file_date", ""), "ciks": src.get("ciks", [])},
        })
    return out


SOURCES = {
    "arxiv": arxiv, "crossref": crossref, "openalex": openalex,
    "semanticscholar": semanticscholar, "europepmc": europepmc, "doaj": doaj,
    "dblp": dblp, "patent": patent, "market": market,
    "openalex_recent": openalex_recent, "github": github, "hackernews": hackernews,
}
# 串刺し検索（all）で並列に叩くキー不要の学術ソース。DBLP（ロボット確認）・Crossref（中央 5.3 秒で OpenAlex より当たりが少ない）・
# 鍵なしの Semantic Scholar（17 回中 16 回断られた）は入れない（2026-12-25 実測。docs/design-research-renewal.md §4）
FEDERATED_SOURCES = ["openalex", "arxiv", "europepmc", "doaj"]


async def unpaywall_pdf(doi: str) -> str:
    """DOI から open access の本文の URL（Unpaywall・キー不要）。Unpaywall はメールの欄が必須なので、利用者が連絡先を設定したときだけ呼ぶ
    （架空の宛先は 422 で拒まれるので送らない）。連絡先が空・見つからないときは空。"""
    import re as _re

    doi = _re.sub(r"^https?://(dx\.)?doi\.org/", "", str(doi or "").strip())
    mail = contact()
    if not mail or not _re.match(r"^10\.\d{4,9}/\S+$", doi):
        return ""
    async with _client(timeout=20, headers=_headers()) as client:
        r = await client.get(f"https://api.unpaywall.org/v2/{doi}", params={"email": mail})
    if r.status_code >= 400:
        return ""
    loc = r.json().get("best_oa_location") or {}
    return str(loc.get("url_for_pdf") or loc.get("url") or "")


def _norm_title(t: str) -> str:
    import re as _re
    return _re.sub(r"[^a-z0-9]+", "", (t or "").lower())[:80]


async def search(source: str, query: str, limit: int, api_key: str = "") -> list[dict]:
    limit = max(1, min(int(limit), 50))
    try:
        if source == "patent":
            return await patent(query, limit, api_key)
        fn = SOURCES.get(source)
        if fn is None:
            raise SearchError(f"不明な検索ソース: {source}")
        return await fn(query, limit)
    except httpx.HTTPError as e:
        raise SearchError(f"{source} 取得失敗: {e}")
    except (ET.ParseError, ValueError) as e:
        raise SearchError(f"{source} 応答の解析に失敗: {e}")


async def federated(query: str, limit_per: int, sources: list[str] | None = None) -> dict:
    """複数ソースを並列に叩き、タイトル/DOI で重複統合する串刺し検索。"""
    srcs = sources or FEDERATED_SOURCES
    limit_per = max(1, min(int(limit_per), 25))
    results = await asyncio.gather(
        *(search(s, query, limit_per) for s in srcs), return_exceptions=True
    )
    merged: list[dict] = []
    seen: set[str] = set()
    errors: dict[str, str] = {}
    for src, res in zip(srcs, results):
        if isinstance(res, Exception):
            errors[src] = str(res)[:120]
            continue
        for item in res:
            key = _norm_title(item.get("title", "")) or item.get("url", "")
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append({**item, "source": src})
    # 被引用数があれば多い順、なければ元の順
    merged.sort(key=lambda x: -(x.get("meta", {}).get("cited_by") or 0))
    return {"results": merged, "count": len(merged), "sources": srcs, "errors": errors}
