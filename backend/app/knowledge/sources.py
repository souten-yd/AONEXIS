"""外部の公開データの取得（計画 §10、R3-2）。ResearchDataHub の connectors.py と PatentBuddy #40 を統合したもの。

- 取得先は公式 API・フィードだけ: EPO OPS（公報の書誌・要約）、USPTO ODP（米国出願の書誌）、OpenAlex（論文の書誌）、
  RSS/Atom（任意の公開フィード）、GDELT（世界のニュースの見出し）。J-PlatPat の自動取得はしない（ロボットによる定期的な収集を禁じる）。
  Google Patents は **/patent/ の公報ページだけ**（robots.txt が許す。検索画面・内部の検索 API は禁じるので使わない）を Web 収集の取得
  （`web_collector.fetch.collect`＝関所・robots・専用の取り出し `patent_pages`）で番号から取る。語での探索は同じ検索エンジン経由（`site:`）。
  2026-12-02 の評価 `~/ControlDeck-評価/2026-12-02-Webページから取れる特許情報の評価.md`。
- **外へ送る検索語は利用者が「公開してよい語」と確認したものだけ**（統合の決まり 3）。案件の自由記述を自動で送らない。
- 取得は大きさ・件数・間隔に上限。内部アドレスへの接続とリダイレクトは拒む（SSRF）。環境のプロキシは使わない。
- 鍵は data_dir/knowledge-sources.json に Fernet で暗号化して置き、画面・ログ・API の応答には出さない。
- 結果は統合ストアの書誌の形（meta["biblio"]、`knowledge/biblio.py`）にそろえて取り込む。既定は機密（confidential）。
"""
from __future__ import annotations

import base64
import json
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET

from app.config import data_dir
from app.security import keystore

logger = logging.getLogger("control_deck.knowledge.sources")

MAX_BYTES = 8 * 1024 * 1024
MAX_RESULTS = 100
UA = "ControlDeck-Knowledge/1.0"
CONFIG_NAME = "knowledge-sources.json"

SOURCES = {
    "epo": {"label": "EPO OPS（世界の公報）", "kind": "patent", "keys": ["epo_key", "epo_secret"],
            "hint": "CQL。例: ic=H02M and pd>=2024 / ta=インバータ", "signup": "https://developers.epo.org/"},
    "uspto": {"label": "USPTO ODP（米国の出願）", "kind": "patent", "keys": ["uspto_key"],
              "hint": "検索語。例: inverter common mode", "signup": "https://data.uspto.gov/apis/getting-started"},
    "jpo": {"label": "特許庁 特許情報取得 API（番号で経過・書誌を引く）", "kind": "patent",
            "keys": ["jpo_token_url", "jpo_id", "jpo_password"],
            "hint": "出願番号（西暦 4 桁＋通番 6 桁、例: 2020008423）。空白で区切って複数。言葉では探せません",
            "signup": "https://www.jpo.go.jp/system/laws/sesaku/data/api-provision.html"},
    "gpatents": {"label": "Google Patents の公報ページ（鍵なし・番号か語）", "kind": "patent", "keys": [],
                 "hint": "公開番号（例: US6285999B1 JP2026116114A。空白区切りで複数）。語なら検索エンジンで /patent/ のページを探してから取る（語は外へ出る）",
                 "signup": ""},
    "faa": {"label": "FAA の公開規格（Advisory Circular・Order。鍵なし・番号か語）", "kind": "standard", "keys": [],
            "hint": "番号（例: AC 20-115D・AC 25.1309-1B・FAA Order 8110.4C。1 件ずつ）か語（AC の題名・説明。語は FAA のサイトへ出る）。PDF を取り込み、抽出・再構成・要約まで行う",
            "signup": ""},
    "assist": {"label": "米国防総省の公開規格（ASSIST-QuickSearch・配布区分 A だけ・鍵なし）", "kind": "standard", "keys": [],
               "hint": "番号（例: MIL-STD-882E・MIL-HDBK-516C）か語（題名・キーワード。語は ASSIST へ出る）。配布区分 A（公開）以外・輸出管理の印のあるものは取らない",
               "signup": ""},
    "openalex": {"label": "OpenAlex（論文）", "kind": "paper", "keys": [],
                 "hint": "検索語。例: common mode noise inverter", "signup": "https://openalex.org/"},
    "rss": {"label": "RSS / Atom（公開フィード）", "kind": "news", "keys": [], "hint": "フィードの URL", "signup": ""},
    "gdelt": {"label": "GDELT（世界のニュースの見出し）", "kind": "news", "keys": [],
              "hint": "検索語（英語が多い）。例: power semiconductor", "signup": ""},
}
COLLECTIONS = {"patent": ("patent-sources", "patents", "patent"), "paper": ("papers", "general", "general"),
               "news": ("news", "general", "general")}


class SourceError(RuntimeError):
    pass


# ---- 鍵の保存（暗号化） ----

def _path():
    return data_dir() / CONFIG_NAME


_store = keystore.NamedKeys(lambda: _path())
_lock = _store.lock
_load_raw = _store.load


def _secret(name: str) -> str:
    return _store.secret(name)


def set_keys(values: dict[str, str]) -> None:
    """鍵を保存する（空文字は削除）。知らない名前は拒む。"""
    known = {k for s in SOURCES.values() for k in s["keys"]}
    _store.set_many(values, known=known.__contains__, unknown=lambda n: SourceError(f"知らない鍵です: {n}"),
                    strip_empty=False)


def listing() -> list[dict]:
    """画面用。鍵の値は返さない（設定済みかだけ）。"""
    return [{"id": sid, "label": s["label"], "kind": s["kind"], "hint": s["hint"], "signup": s["signup"],
             "ready": all(_secret(k) for k in s["keys"]), "keys": s["keys"]} for sid, s in SOURCES.items()]


# ---- 取得（同期。呼び出し側は asyncio.to_thread） ----

_last_call: dict[str, float] = {}


def _public_host(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise SourceError("https の URL だけを使えます")


async def _aget(url: str, headers: dict, data: bytes | None, method: str, timeout: int) -> bytes:
    import httpx

    from app.web_collector import egress

    try:
        async with egress.guarded_client(timeout=timeout, headers={"User-Agent": UA, "Accept": "*/*"}) as client:
            async with client.stream(method, url, content=data, headers=headers) as resp:
                if 300 <= resp.status_code < 400:
                    raise SourceError("リダイレクトは追いません")
                if resp.status_code >= 400:
                    raise SourceError(f"HTTP {resp.status_code}")
                chunks, size = [], 0
                async for chunk in resp.aiter_bytes():
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise SourceError("応答が大きすぎます")
                    chunks.append(chunk)
                return b"".join(chunks)
    except egress.EgressRejected as exc:
        raise SourceError("内部のアドレスへは取りに行きません") from exc
    except httpx.HTTPError as exc:
        raise SourceError(f"接続できません: {type(exc).__name__}") from exc


def http_get(url: str, *, headers: dict | None = None, data: bytes | None = None, method: str | None = None,
             pace: float = 1.0, timeout: int = 30) -> bytes:
    """同期の取得（呼び出し側は asyncio.to_thread）。接続は Web 収集エンジンの出口（解決した IP にそのまま接続）。
    以前は urllib で IP を確かめた後に別に名前解決していた（DNS rebinding で抜けられた）。"""
    import asyncio

    _public_host(url)
    host = urllib.parse.urlsplit(url).hostname or ""
    wait = pace - (time.time() - _last_call.get(host, 0))
    if wait > 0:
        time.sleep(min(wait, 10))
    _last_call[host] = time.time()
    return asyncio.run(_aget(url, headers or {}, data, method or ("POST" if data is not None else "GET"), timeout))


def _strip_html(text: str) -> str:
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text or "", flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    for a, b in (("&nbsp;", " "), ("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"')):
        text = text.replace(a, b)
    return re.sub(r"\s+", " ", text).strip()


def _date(value: str) -> str:
    digits = re.sub(r"\D", "", value or "")
    return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}" if len(digits) >= 8 else ""


def _record(ext_id: str, title: str, url: str, source: str, body: str, kind: str, biblio: dict | None = None) -> dict:
    return {"ext_id": ext_id[:200], "title": (title or ext_id)[:300], "url": url, "source": source, "body": body or title,
            "kind": kind, "biblio": biblio or {}}


# EPO OPS -------------------------------------------------------------------
_epo_token = {"value": "", "exp": 0.0}


def _epo_auth() -> str:
    key, secret = _secret("epo_key"), _secret("epo_secret")
    if not key or not secret:
        raise SourceError("EPO OPS の Consumer Key / Secret が未設定です（設定してから使えます）")
    if _epo_token["value"] and _epo_token["exp"] > time.time() + 30:
        return _epo_token["value"]
    basic = base64.b64encode(f"{key}:{secret}".encode()).decode()
    raw = http_get("https://ops.epo.org/3.2/auth/accesstoken", data=b"grant_type=client_credentials", method="POST",
                   headers={"Authorization": "Basic " + basic, "Content-Type": "application/x-www-form-urlencoded"})
    data = json.loads(raw.decode())
    _epo_token.update(value=data["access_token"], exp=time.time() + int(data.get("expires_in", 1200)))
    return _epo_token["value"]


def epo(query: str, limit: int) -> list[dict]:
    token = _epo_auth()
    url = "https://ops.epo.org/3.2/rest-services/published-data/search/biblio?" + urllib.parse.urlencode(
        {"q": query, "Range": f"1-{max(1, min(limit, 100))}"})
    raw = http_get(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    return epo_docs(json.loads(raw.decode()))


def epo_docs(data: dict) -> list[dict]:
    def as_list(x):
        return x if isinstance(x, list) else ([x] if x else [])

    def txt(x):
        if isinstance(x, dict):
            return x.get("$", "")
        if isinstance(x, list):
            return " ".join(txt(i) for i in x)
        return str(x or "")

    try:
        results = data["ops:world-patent-data"]["ops:biblio-search"]["ops:search-result"]["exchange-documents"]
    except (KeyError, TypeError):
        return []
    out = []
    for ed in as_list(results):
        for d in as_list(ed.get("exchange-document")):
            pn = f"{d.get('@country', '')}{d.get('@doc-number', '')}{d.get('@kind', '')}"
            bib = d.get("bibliographic-data", {})
            titles = as_list(bib.get("invention-title"))
            title = next((txt(t) for t in titles if isinstance(t, dict) and t.get("@lang") == "ja"), "") or \
                (txt(titles[0]) if titles else pn)
            abstract = " ".join(txt(a.get("p")) for a in as_list(d.get("abstract")) if isinstance(a, dict))
            parties = bib.get("parties", {})
            applicants = [txt(a.get("applicant-name", {}).get("name")) for a in as_list(parties.get("applicants", {}).get("applicant"))
                          if isinstance(a, dict) and a.get("@data-format") in ("epodoc", "original")]
            inventors = [txt(a.get("inventor-name", {}).get("name")) for a in as_list(parties.get("inventors", {}).get("inventor"))
                         if isinstance(a, dict) and a.get("@data-format") in ("epodoc", "original")]
            ipc = [re.sub(r"\s+", " ", txt(c.get("text"))).strip()[:20]
                   for c in as_list(bib.get("classifications-ipcr", {}).get("classification-ipcr")) if isinstance(c, dict)]
            pub = as_list(bib.get("publication-reference", {}).get("document-id"))
            app = as_list(bib.get("application-reference", {}).get("document-id"))
            biblio = {"applicants": list(dict.fromkeys(a for a in applicants if a))[:6],
                      "inventors": list(dict.fromkeys(a for a in inventors if a))[:10],
                      "ipc": list(dict.fromkeys(c for c in ipc if c))[:20],
                      "publication_date": next((_date(txt(p.get("date"))) for p in pub if isinstance(p, dict) and p.get("date")), ""),
                      "filing_date": next((_date(txt(p.get("date"))) for p in app if isinstance(p, dict) and p.get("date")), ""),
                      "priority_date": "", "country": d.get("@country", ""), "kind": d.get("@kind", ""),
                      "claims_count": None, "title": title, "source": "epo"}
            out.append(_record(pn, title, f"https://worldwide.espacenet.com/patent/search?q=pn%3D{pn}", "EPO OPS",
                               f"{title}\n{abstract}", "patent", biblio))
    return out


# USPTO ODP -----------------------------------------------------------------
def uspto(query: str, limit: int) -> list[dict]:
    key = _secret("uspto_key")
    if not key:
        raise SourceError("USPTO ODP の API キーが未設定です（設定してから使えます）")
    url = "https://api.uspto.gov/api/v1/patent/applications/search?" + urllib.parse.urlencode(
        {"q": query, "limit": max(1, min(limit, 100))})
    data = json.loads(http_get(url, headers={"X-API-KEY": key, "Accept": "application/json"}).decode())
    out = []
    for item in data.get("patentFileWrapperDataBag", []) or []:
        meta = item.get("applicationMetaData", {}) or {}
        appno = item.get("applicationNumberText", "")
        title = meta.get("inventionTitle", appno)
        applicants = [a.get("applicantNameText", "") for a in meta.get("applicantBag", []) or [] if isinstance(a, dict)]
        biblio = {"applicants": [a for a in applicants if a][:6], "inventors": [], "ipc": [],
                  "filing_date": _date(meta.get("filingDate", "")), "publication_date": _date(meta.get("earliestPublicationDate", "")),
                  "priority_date": "", "country": "US", "kind": "", "claims_count": None, "title": title, "source": "uspto"}
        out.append(_record(f"US{appno}", title, f"https://data.uspto.gov/patent-file-wrapper/search/details/{appno}",
                           "USPTO ODP", title, "patent", biblio))
    return out


# OpenAlex ------------------------------------------------------------------
def openalex(query: str, limit: int) -> list[dict]:
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        {"search": query, "per-page": max(1, min(limit, 50)), "select": "id,doi,display_name,publication_date,authorships,abstract_inverted_index,primary_location,best_oa_location,open_access"})
    data = json.loads(http_get(url, headers={"Accept": "application/json"}).decode())
    out = []
    for w in data.get("results", []) or []:
        inv = w.get("abstract_inverted_index") or {}
        words = sorted(((pos, word) for word, positions in inv.items() for pos in positions), key=lambda p: p[0])
        abstract = " ".join(word for _, word in words)[:20000]
        authors = [a.get("author", {}).get("display_name", "") for a in w.get("authorships", []) or []][:10]
        doi = (w.get("doi") or "").replace("https://doi.org/", "")
        title = w.get("display_name") or doi
        out.append(_record(doi or w.get("id", ""), title, w.get("doi") or w.get("id", ""), "OpenAlex",
                           f"{title}\n{abstract}" + (f"\nDOI: {doi}" if doi else ""), "paper",
                           {"authors": authors, "publication_date": w.get("publication_date", ""), "source": "openalex",
                            **_open_access(w)}))
    return out


def _open_access(work: dict) -> dict:
    """OpenAlex の open access の場所から PDF の URL とライセンス（無ければ空）。PDF の URL は、ナレッジの URL の取り込みへ渡せる。"""
    loc = work.get("best_oa_location") or {}
    url = loc.get("pdf_url") or ""
    return {"pdf_url": url if url.lower().startswith(("http://", "https://")) else "", "oa_license": str(loc.get("license") or ""),
            "is_oa": bool((work.get("open_access") or {}).get("is_oa"))}


# RSS / Atom ----------------------------------------------------------------
def rss(url: str, limit: int) -> list[dict]:
    raw = http_get(url, pace=2.0)
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise SourceError(f"フィードを読めません: {exc}") from exc
    ns = {"a": "http://www.w3.org/2005/Atom"}
    items = root.findall(".//item") or root.findall(".//a:entry", ns)
    out = []
    for it in items[:limit]:
        def t(tag):
            el = it.find(tag, ns) if ":" in tag else it.find(tag)
            return (el.text or "").strip() if el is not None and el.text else ""
        link = t("link") or (it.find("a:link", ns).get("href", "") if it.find("a:link", ns) is not None else "")
        title = t("title") or t("a:title")
        summary = _strip_html(t("description") or t("a:summary") or t("a:content"))
        out.append(_record(link or title, title, link, urllib.parse.urlsplit(url).hostname or "RSS",
                           f"{title}\n{summary}", "news", {"publication_date": _date(t("pubDate") or t("a:updated")),
                                                         "source": "rss"}))
    return out


# GDELT ---------------------------------------------------------------------
def gdelt(query: str, limit: int) -> list[dict]:
    params = urllib.parse.urlencode({"query": query, "mode": "ArtList", "format": "json", "sort": "DateDesc",
                                     "maxrecords": max(1, min(limit, 250)), "timespan": "1w"})
    raw = http_get("https://api.gdeltproject.org/api/v2/doc/doc?" + params, pace=5.5)
    try:
        data = json.loads(raw.decode("utf-8", "replace") or "{}")
    except ValueError as exc:
        raise SourceError("GDELT の応答を読めません") from exc
    return [_record(a.get("url", ""), a.get("title", ""), a.get("url", ""), a.get("domain", "GDELT"), a.get("title", ""),
                    "news", {"publication_date": _date(a.get("seendate", "")), "source": "gdelt"})
            for a in data.get("articles", []) or []]


# ---- 特許庁 特許情報取得 API（docs/research-web-collector.md §6）----
# 利用登録の後に特許庁から通知される「トークン取得の URL」・ID・パスワードを使う（URL は公開されていない）。
# 番号で引く API だけで、言葉で探す API は無い。上限は API ごと（app_progress は 400 回/日、2023 年資料）。
JPO_BASE = "https://ip-data.jpo.go.jp/api/patent/v1"
_jpo_token = {"value": "", "refresh": "", "exp": 0.0}


def _jpo_auth() -> str:
    token_url, user, password = _secret("jpo_token_url"), _secret("jpo_id"), _secret("jpo_password")
    if not (token_url and user and password):
        raise SourceError("特許庁 API のトークン取得の URL・ID・パスワードが未設定です（利用登録の後に通知されます）")
    if not token_url.startswith("https://ip-data.jpo.go.jp/"):
        raise SourceError("トークン取得の URL は https://ip-data.jpo.go.jp/ で始まるものを入れてください")
    if _jpo_token["value"] and _jpo_token["exp"] > time.time() + 30:
        return _jpo_token["value"]
    form = {"grant_type": "password", "username": user, "password": password}
    if _jpo_token["refresh"]:
        form = {"grant_type": "refresh_token", "refresh_token": _jpo_token["refresh"]}
    try:
        raw = http_get(token_url, data=urllib.parse.urlencode(form).encode(), method="POST",
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    except SourceError:
        if form["grant_type"] != "refresh_token":
            raise
        _jpo_token.update(refresh="")
        return _jpo_auth()
    data = json.loads(raw.decode())
    _jpo_token.update(value=data["access_token"], refresh=data.get("refresh_token", ""),
                      exp=time.time() + int(data.get("expires_in", 3600)))
    return _jpo_token["value"]


_JP_APP_NO = re.compile(r"^(\d{4})(\d{6})$")


def jpo(query: str, limit: int) -> list[dict]:
    """出願番号ごとに経過情報（app_progress）を引く。応答の中身は API の仕様どおりに残し、題名・出願人は分かる範囲で拾う。"""
    numbers = [re.sub(r"[^0-9]", "", n) for n in re.split(r"[\s,、]+", query) if n.strip()]
    bad = [n for n in numbers if not _JP_APP_NO.match(n)]
    if not numbers or bad:
        raise SourceError("出願番号は西暦 4 桁＋通番 6 桁の 10 桁で入れてください（例: 2020008423）")
    token = _jpo_auth()
    out = []
    for number in numbers[:limit]:
        raw = http_get(f"{JPO_BASE}/app_progress/{number}", headers={"Authorization": "Bearer " + token,
                                                                    "Accept": "application/json"}, pace=1.5)
        data = json.loads(raw.decode())
        result = data.get("result", data)
        code = str(result.get("statusCode", ""))
        if code and code not in ("100", "0"):
            out.append(_record(f"jpo:{number}", f"特願{number[:4]}-{number[4:]}（取得できません: {code}）", "", "jpo",
                               json.dumps(result, ensure_ascii=False)[:4000], "patent",
                               {"application_number": number, "office": "JP"}))
            continue
        body = result.get("data", result)
        flat = json.dumps(body, ensure_ascii=False)
        title = _first_key(body, ("inventionTitle", "invention_title", "title")) or f"特願{number[:4]}-{number[4:]}"
        applicant = _first_key(body, ("applicantName", "applicant_name", "name"))
        out.append(_record(f"jpo:{number}", title, "", "jpo", flat[:200_000], "patent",
                           {"application_number": number, "office": "JP", "title": title,
                            "applicants": [applicant] if applicant else []}))
    return out


def _first_key(value, names: tuple[str, ...]) -> str:
    """入れ子の JSON から最初に見つかった名前の値（API の版で入れ子の形が変わっても拾えるように）。"""
    if isinstance(value, dict):
        for name in names:
            if isinstance(value.get(name), str) and value[name].strip():
                return value[name].strip()[:300]
        for child in value.values():
            found = _first_key(child, names)
            if found:
                return found
    elif isinstance(value, list):
        for child in value[:50]:
            found = _first_key(child, names)
            if found:
                return found
    return ""


GPATENT_INTERVAL_NOTE = "同じサイトへは 10 秒以上あける（data_api.PATENT_MIN_INTERVAL_S）"
_NUMBER_TOKEN = re.compile(r"^[A-Za-z]{2}[A-Za-z0-9/,.\-]{4,22}$")


def _patent_numbers(query: str) -> list[str]:
    """空白・読点で区切った全部が公開番号の形ならその番号。1 つでも語が混じれば空（語の探索へ）。"""
    from app.web_collector import patent_pages

    tokens = [t for t in re.split(r"[\s,、;；]+", query.strip()) if t]
    out = []
    for token in tokens:
        if not _NUMBER_TOKEN.match(token) or not re.search(r"\d{3}", token):
            return []
        try:
            out.append(patent_pages.url_for(token).split("/patent/")[1].split("/")[0])
        except ValueError:
            return []
    return list(dict.fromkeys(out))


def search_hits(words: str, limit: int) -> list[dict]:
    """語 → 検索エンジン（SearXNG。site: で /patent/ のページ）→ [{number, title}]。同じ公報の言語違いは 1 つにする。
    外へ出る語の確認は、この関数の前（patents/router の `_guard_query`・AI の道具は knowledge/patent_tools）で済んでいる。"""
    import asyncio

    from app.web_collector import patent_pages
    from app.workflows import research_tools

    hits = asyncio.run(research_tools.engine_search("searxng", f"site:patents.google.com/patent {words}", max(10, limit * 2)))
    out: list[dict] = []
    for hit in hits:
        found = patent_pages.match(hit.get("url", ""))
        if found and all(found["number"] != o["number"] for o in out):
            out.append({"number": found["number"], "title": re.sub(r"\s*-\s*Google Patents\s*$", "", str(hit.get("title") or "")).strip()})
    return out[:limit]


def _search_numbers(words: str, limit: int) -> list[str]:
    return [h["number"] for h in search_hits(words, limit)]


def gpatents(query: str, limit: int) -> list[dict]:
    """Google Patents の公報ページを番号で取る（語なら先に番号を探す）。1 件ずつ Web 収集の取得（robots・関所・専用の取り出し）を通る。"""
    import asyncio

    from app.knowledge import patent_meta
    from app.web_collector import fetch, patent_pages

    limit = min(limit, 20)       # 1 回の取得の上限（同じサイトへ 10 秒おきなので 20 件で 3 分強）
    numbers = _patent_numbers(query) or _search_numbers(query, limit)
    out = []
    for number in numbers[:limit]:
        url = patent_pages.url_for(number)
        page = asyncio.run(fetch.collect(url, limit_chars=1_500_000))
        data = (page.get("metadata") or {}).get("patent")
        if page["status"] != "success" or not data:
            out.append(_record(f"gpat:{number}", f"{number}（取得できません: {page['status']}）", url, "Google Patents",
                               page.get("error", "") or page["status"], "patent", {"office": number[:2], "source": "gpatents"}))
            continue
        biblio = {"applicants": data["assignees_original"][:6], "inventors": data["inventors"][:10],
                  "cpc": [c["code"] for c in data["cpc"] if c["leaf"]][:20], "ipc": [],
                  "publication_date": data["publication_date"], "filing_date": data["filing_date"],
                  "priority_date": data["priority_date"], "country": data["country"], "kind": data["kind"],
                  "claims_count": len(data["claims"]) or None, "title": data["title"], "source": "gpatents",
                  "legal_status": data["legal_status"], "cited_by_count": len(data["cited_by"]), "family": [r["number"] for r in data["family"][:30]]}
        rec = _record(f"gpat:{number}", f"{number} {data['title']}", url, "Google Patents", page["markdown"], "patent", biblio)
        rec["patent_meta"] = patent_meta.from_page(data)       # 特許の検討項目のうち公報ページの構造から取れるもの（課題などの LLM の項目は取り込みの後段）
        out.append(rec)
    return out


MAX_STANDARDS_PER_FETCH = 10      # 1 回の取得の上限（同じサイトへ 10 秒おき・1 件あたり 3〜6 回の通信）


def _std_record(doc) -> dict:
    return {"ext_id": f"std:{doc.designation}"[:200], "title": f"{doc.designation} {doc.title}"[:300], "url": doc.source_url,
            "source": doc.source, "body": doc.description or doc.title, "kind": "standard", "biblio": {}, "doc": doc}


def _std_error(source: str, name: str, message: str) -> dict:
    return {"ext_id": f"std:{name}"[:200], "title": f"{name}（取得できません）", "url": "", "source": source,
            "body": message, "kind": "standard", "biblio": {}, "doc": None, "error": message}


def _std_fetch(source: str, query: str, limit: int) -> list[dict]:
    """FAA・ASSIST の公開規格を取る（Web 収集の関所・robots・間隔。1 件ずつ PDF まで）。取れない・区分が違うものは理由つきの記録にする。"""
    import asyncio

    from app.web_collector import public_standards as ps

    limit = min(limit, MAX_STANDARDS_PER_FETCH)

    async def run() -> list[dict]:
        out: list[dict] = []
        async with ps.Session() as session:
            try:
                if source == "faa":
                    rows = await ps.faa_find(session, query, limit)
                else:
                    rows = await ps.assist_search(session, query, limit)
            except ps.PublicStandardError as exc:
                return [_std_error(source, query, str(exc))]
            if not rows:
                return [_std_error(source, query, "見つかりませんでした")]
            for row in rows:
                name = row.get("number") or row.get("doc_id") or query
                try:
                    if source == "faa":
                        doc = await ps.faa_document(session, row)
                    else:
                        doc = await ps.assist_document(session, row["ident"], want_revision=ps.split_assist_id(query)[1] if query.upper().startswith("MIL-") else "")
                    out.append(_std_record(doc))
                except ps.PublicStandardError as exc:
                    out.append(_std_error(source, str(name), str(exc)))
                    if exc.stop:
                        break
        return out

    return asyncio.run(run())


def faa(query: str, limit: int) -> list[dict]:
    return _std_fetch("faa", query, limit)


def assist(query: str, limit: int) -> list[dict]:
    return _std_fetch("assist", query, limit)


FETCHERS = {"faa": faa, "assist": assist, "gpatents": gpatents, "jpo": jpo, "epo": epo, "uspto": uspto, "openalex": openalex, "rss": rss, "gdelt": gdelt}


def fetch(source: str, query: str, limit: int = 25) -> list[dict]:
    if source not in FETCHERS:
        raise SourceError("知らない取得先です")
    query = (query or "").strip()
    if not query or len(query) > 500:
        raise SourceError("検索語（1〜500 文字）を入れてください")
    return FETCHERS[source](query, max(1, min(int(limit), MAX_RESULTS)))


async def ingest(records: list[dict], job=None) -> dict:
    """取得した書誌を統合ストアへ。種類ごとのコレクション（公報は特許の分野）。既定は機密。"""
    import asyncio

    from app.knowledge import ingest as kingest
    from app.knowledge import intake, stages, store
    from app.workflows import rag

    added, unchanged, refs = 0, 0, []
    for rec in records:
        if rec["kind"] == "standard":
            from app.knowledge import public_standards

            if rec.get("doc") is None:
                refs.append({"ref": "", "new": False, "title": rec["title"], "kind": "standard", "error": rec.get("error", "")})
                continue
            # Keep authenticated source-fetch ownership through the standard
            # admission. Existing scheduler/watch authorization needs its own
            # contract; this narrow route cannot bless an ownerless watch.
            source_job = job if getattr(job, "kind", None) == "patents.fetch" else None
            res = await public_standards.register_doc(rec["doc"], job=source_job)
            is_new = bool(res.get("ref")) and not res.get("unchanged")
            if res.get("ref"):
                if is_new:
                    added += 1
                else:
                    unchanged += 1
            refs.append({"ref": res.get("ref", ""), "new": is_new, "title": rec["title"], "kind": "standard",
                         **{k: v for k, v in res.items() if k in ("skipped", "summary_error", "summary_skipped", "summary_repaired", "summary_completed", "summary_retried", "ingest_s", "summary_s", "pages")}})
            continue
        name, shard, kind = COLLECTIONS[rec["kind"]]
        if await asyncio.to_thread(store.find_collection, name) is None:
            await asyncio.to_thread(intake.create_collection, name, policy_kind="public_source", shard=shard, kind=kind,
                                    config=dict(rag.DEFAULT_CONFIG), description="公開データの取得（公式 API・フィード）")
        chunks = kingest.paragraph_chunks(rec["body"])
        model, _ = await kingest._embed(chunks, name)
        import hashlib

        result = await asyncio.to_thread(
            intake.intake, name, chunks, source=rec["source"], title=rec["title"], url=rec["url"],
            ext_id=rec["ext_id"], sha256=hashlib.sha256(rec["body"].encode()).hexdigest(), body=rec["body"],
            meta={"biblio": rec["biblio"], **(rec.get("patent_meta") or {})}, model=model, kind="public_source",
            stages=stages.describe("text", "paragraph", size=1200))
        # 公式 API・フィードから取った公開の資料は外へ出てよい（利用者の決定 2026-11-29。守るのは自分のアイデアと規格だけ）。
        # 既に機密で作られたコレクションは書き換えない（利用者が同じ所へ入れた文書まで公開にしない＝守る側に倒す）
        ref = f"{shard}:{result['doc_id']}"
        if result.get("unchanged"):
            unchanged += 1
        else:
            added += 1
        refs.append({"ref": ref, "new": not result.get("unchanged"), "title": rec["title"], "kind": rec["kind"]})
    # 後段: 特許の検討項目の LLM の部分（課題・解決手段・効果・要約）。ローカルのモデルが使えなければ後から Job で付く
    pending = [(d["ref"], {}) for d, r in zip(refs, records) if r.get("patent_meta") and d["new"]]
    if pending:
        from app.knowledge import patent_meta
        try:
            await patent_meta.after_ingest(pending, job)
        except Exception as exc:  # noqa: BLE001 - 取り込みは成功させる
            logging.getLogger("control_deck.knowledge.sources").warning("特許の項目の後段に失敗: %s", exc)
    return {"added": added, "unchanged": unchanged, "documents": refs}
