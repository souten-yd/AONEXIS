"""Google Patents の公報ページ（patents.google.com/patent/<番号>/<言語>）の専用の取り出し。

汎用の本文抽出は、このページの 8〜9 割を占める引用・被引用の表を本文として拾い（US6285999B1 で 39.7 万字）、書誌（出願人・発明者・日付）・
請求項の構造・ファミリー・法的状態を落とす（2026-11-21 の評価）。ページは schema.org の itemprop で構造が付いているので、そこから項目ごとに取り出す。

- 入力は HTML 1 つ（通信しない）。出力は構造化した dict と、検索・判定に入れる整形済みの本文（請求項・明細書の全文＋書誌＋引用の上位）。
- 通信は `data_api` の関所（egress の guarded_client・許可リストのホスト・robots の確認）を通る。ここは読むだけ。
- 取れない項目（IPC は無い・外観図は URL だけ）は structure に出さず `missing` に名前を入れる（取れたと誤認させない）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

HOST = "patents.google.com"
_PATH = re.compile(r"^/patent/([A-Za-z0-9]{4,24})(?:/([a-z]{2}(?:-[A-Za-z]{2,4})?))?$")
CITE_MD_MAX = 60        # 本文に入れる引用・被引用の行数（全件は structure に残す）


def match(url: str) -> dict | None:
    parts = urlsplit(url)
    if (parts.hostname or "").lower() != HOST or parts.scheme not in ("http", "https") or parts.port not in (None, 80, 443):
        return None
    m = _PATH.match(parts.path.rstrip("/"))
    if not m:
        return None
    return {"number": m.group(1).upper(), "lang": m.group(2) or "en"}


def url_for(number: str, lang: str = "en") -> str:
    """公開番号（空白・ハイフン・スラッシュは除く）から URL。"""
    clean = re.sub(r"[\s\-/,.]", "", number or "").upper()
    if not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{3,20}", clean) or len(re.findall(r"\d", clean)) < 3 or not re.fullmatch(r"[A-Za-z0-9\s\-/,.]+", number or ""):
        raise ValueError(f"公開番号の形ではありません: {number!r}")
    return f"https://{HOST}/patent/{clean}/{lang}"


def _t(node) -> str:
    return " ".join(node.get_text(" ", strip=True).split()) if node is not None else ""


def _first(soup, name: str, tag: str | None = None):
    return soup.find(tag, attrs={"itemprop": name}) if tag else soup.find(attrs={"itemprop": name})


def _row(tr) -> dict:
    def f(name):
        return _t(tr.find(attrs={"itemprop": name}))

    link = tr.find("a", href=True)
    return {"number": f("publicationNumber") or f("representativePublication"), "application": f("applicationNumber"),
            "priority_date": f("priorityDate"), "date": f("publicationDate") or f("filingDate"), "assignee": f("assigneeOriginal"),
            "title": f("title"), "examiner_cited": tr.find(attrs={"itemprop": "examinerCited"}) is not None,
            "relation": f("relationType"), "status": f("ifiStatus"), "href": link["href"] if link else ""}


def _rows(soup, *names: str) -> list[dict]:
    out, seen = [], set()
    for tr in soup.find_all("tr", attrs={"itemprop": list(names)}):
        row = _row(tr)
        key = row["number"] or row["application"] or row["title"]
        if key and key not in seen:
            seen.add(key)
            out.append(row)
    return out


def _claims(soup) -> list[dict]:
    box = soup.find("section", attrs={"itemprop": "claims"})
    out: list[dict] = []
    if box is None:
        return out
    tagged = box.find_all("claim")      # JP・WO・機械翻訳の公報は <claim num=""> の形
    for div in tagged or box.find_all("div", class_="claim"):
        if not tagged and div.find("div", class_="claim"):      # 入れ子の外側（全体を囲む）は飛ばす
            continue
        parts = div.find_all(["claim-text", "div"], class_=lambda c: c is None or "claim-text" in c) if tagged else div.find_all("div", class_="claim-text")
        text = "\n".join(t for t in (_t(c) for c in (parts if tagged and not div.find("claim") else parts)) if t) or _t(div)
        if not text:
            continue
        number = div.get("num") or (re.match(r"\s*(\d+)\s*[.．]", text) or [None, ""])[1]
        dependent = bool(div.find("claim-ref")) or bool(re.search(r"\b(?:of|to|in|with) (?:any (?:one )?of )?claims? \d+|請求項\s*\d+", text[:200], re.I))
        out.append({"no": int(number) if str(number).isdigit() else len(out) + 1, "text": text, "dependent": dependent})
    return out


def _description(soup) -> tuple[list[dict], str]:
    box = soup.find("section", attrs={"itemprop": "description"})
    paras: list[dict] = []
    if box is None:
        return paras, ""
    heading = ""
    for el in box.find_all(["heading", "div", "p"]):
        if el.name == "heading":
            heading = _t(el)
        elif (el.name == "p" and el.get("num")) or set(el.get("class") or []) & {"description-paragraph", "description-line"}:
            text = _t(el)
            if text:
                num = (re.match(r"\s*\[?(\d{3,5})\]?", text) or [None, ""])[1]
                paras.append({"heading": heading, "num": el.get("num") or num, "text": text})
    return paras, "\n\n".join(p["text"] for p in paras)


def _abstract(soup) -> str:
    box = soup.find("section", attrs={"itemprop": "abstract"})
    if box is None:
        return ""
    inner = box.find("div", attrs={"itemprop": "content"}) or box
    return _t(inner.find("div", class_="abstract") or inner)


def _texts(soup) -> dict:
    paras, description = _description(soup)
    return {"abstract": _abstract(soup), "claims": _claims(soup), "description_paragraphs": paras, "description": description}


def _original_soup(html: str):
    """機械翻訳のページ（JP・CN・KR など）の原文側。notranslate の span を、その中の原文（google-src-text）だけに置き換える。"""
    soup = BeautifulSoup(html, "html.parser")
    srcs = soup.find_all(class_="google-src-text")
    if not srcs:
        return None
    for span in soup.find_all("span", class_="notranslate"):
        src = span.find(class_="google-src-text")
        if src is not None:
            span.replace_with(src)
    return soup


def _cpc(soup) -> list[dict]:
    out, seen = [], set()
    for li in soup.find_all("li", attrs={"itemprop": "classifications"}):
        code = _t(li.find(attrs={"itemprop": "Code"}))
        if not code or code in seen or not li.find(attrs={"itemprop": "IsCPC"}):
            continue
        seen.add(code)
        out.append({"code": code, "text": _t(li.find(attrs={"itemprop": "Description"})), "leaf": li.find(attrs={"itemprop": "Leaf"}) is not None})
    return out


def _legal(soup) -> list[dict]:
    out = []
    for tr in soup.find_all("tr", attrs={"itemprop": "legalEvents"}):
        attrs = {_t(p.find(attrs={"itemprop": "label"})): _t(p.find(attrs={"itemprop": "value"})) for p in tr.find_all(attrs={"itemprop": "attributes"})}
        out.append({"date": _t(tr.find(attrs={"itemprop": "date"})), "code": _t(tr.find(attrs={"itemprop": "code"})),
                    "title": _t(tr.find(attrs={"itemprop": "title"})), "attributes": attrs})
    return out


def parse(html: str, url: str = "") -> dict | None:
    """公報ページの構造化。公報のページではない（itemprop が無い・番号が取れない）ときは None。"""
    soup = BeautifulSoup(html, "html.parser")
    original = _original_soup(html)
    for src in soup.find_all(class_="google-src-text"):      # 機械翻訳ページは原文の span が翻訳と並ぶ。翻訳の方だけ残す
        src.decompose()
    h1 = _t(soup.find("h1", attrs={"itemprop": "pageTitle"}))
    m = re.match(r"([A-Z]{2}[A-Z0-9]+?)\s+-\s+(.*?)\s+-\s+Google Patents$", h1)
    number = (m.group(1) if m else "") or _t(_first(soup, "publicationNumber", "span"))
    if not number or not any(soup.find("section", attrs={"itemprop": n}) for n in ("claims", "abstract", "description", "metadata")):
        return None
    title = (m.group(2) if m else "") or _t(soup.find("meta", attrs={"name": "DC.title"}))
    translated = _texts(soup)
    src_texts = _texts(original) if original is not None else None
    # 翻訳のページでは原文（権利の根拠）を本体にし、翻訳は translation に置く
    abstract, claims, paras, description = ((src_texts or translated)[k] for k in ("abstract", "claims", "description_paragraphs", "description"))
    lang_from = _t(soup.find(attrs={"itemprop": "translatedLanguage"}))
    patent_cites = _rows(soup, "backwardReferences", "backwardReferencesOrig")
    family_cites = _rows(soup, "backwardReferencesFamily")
    cited_by = _rows(soup, "forwardReferences", "forwardReferencesOrig")
    cited_by_family = _rows(soup, "forwardReferencesFamily")
    npl = [_t(tr.find(attrs={"itemprop": "title"})) for tr in soup.find_all("tr", attrs={"itemprop": "detailedNonPatentLiterature"})]
    events = [{"date": _t(e.find("time")), "type": _t(e.find(attrs={"itemprop": "type"})), "title": _t(e.find(attrs={"itemprop": "title"}))}
              for e in soup.find_all("dd", attrs={"itemprop": "events"})]
    images = [i["content"] for i in soup.find_all("meta", attrs={"itemprop": "full"}) if i.get("content")]
    pdf = soup.find("meta", attrs={"name": "citation_pdf_url"})
    data = {
        "number": number, "url": url, "title": title,
        "language": _t(_first(soup, "primaryLanguage")) or "", "country": _t(_first(soup, "countryCode")),
        "kind": (soup.find("meta", attrs={"itemprop": "kindCode"}) or {}).get("content", "") if soup.find("meta", attrs={"itemprop": "kindCode"}) else "",
        "application_number": _t(_first(soup, "applicationNumber", "dd")),
        "inventors": [_t(x) for x in soup.find_all("dd", attrs={"itemprop": "inventor"})],
        "assignees_original": [_t(x) for x in soup.find_all("dd", attrs={"itemprop": "assigneeOriginal"})],
        "assignees_current": [_t(x) for x in soup.find_all("dd", attrs={"itemprop": "assigneeCurrent"})],
        "priority_date": (soup.find("time", attrs={"itemprop": "priorityDate"}) or {}).get("datetime", ""),
        "filing_date": (soup.find("time", attrs={"itemprop": "filingDate"}) or {}).get("datetime", ""),
        "publication_date": (soup.find("time", attrs={"itemprop": "publicationDate"}) or {}).get("datetime", ""),
        "legal_status": _t(soup.find("span", attrs={"itemprop": "status"})),
        "cpc": _cpc(soup), "abstract": abstract, "claims": claims, "description_paragraphs": paras, "description": description,
        "patent_citations": patent_cites, "patent_citations_family": family_cites, "cited_by": cited_by, "cited_by_family": cited_by_family,
        "non_patent_citations": [x for x in npl if x], "family": _rows(soup, "docdbFamily"), "family_applications": _rows(soup, "applications"),
        "child_applications": _rows(soup, "childApps"), "priority_claims": _rows(soup, "appsClaimingPriority"),
        "legal_events": _legal(soup), "events": events, "images": images, "pdf": pdf["content"] if pdf and pdf.get("content") else "",
        "translated_from": lang_from, "translation": translated if src_texts else None,
        "missing": ["ipc"],       # Google Patents のページに IPC は載らない（CPC のみ）
    }
    if not data["title"]:
        data["title"] = _t(soup.find("span", attrs={"itemprop": "title"}))
    for key in ("abstract", "claims", "description", "inventors", "assignees_original", "cpc", "legal_events", "family"):
        if not data[key]:
            data["missing"].append(key)
    return data


def _cite_lines(rows: list[dict], label: str) -> list[str]:
    if not rows:
        return []
    lines = [f"## {label}（{len(rows)} 件）"]
    for r in rows[:CITE_MD_MAX]:
        lines.append(f"- {r['number']}{'*' if r['examiner_cited'] else ''} {r['date']} {r['assignee']} {r['title']}".rstrip())
    if len(rows) > CITE_MD_MAX:
        lines.append(f"- …ほか {len(rows) - CITE_MD_MAX} 件（構造化データに全件）")
    return lines


def to_markdown(d: dict) -> str:
    """検索・判定に入れる本文。請求項と明細書は全文。引用は上位だけ（表が本文を埋めないように）。"""
    out = [f"# {d['number']} {d['title']}", "", "## 書誌 Bibliographic data",
           f"- 公開番号 Publication number: {d['number']}", f"- 出願番号 Application number: {d['application_number']}",
           f"- 出願人 Original assignee（原出願人）: {' / '.join(d['assignees_original'])}", f"- 現在の権利者 Current assignee: {' / '.join(d['assignees_current'])}",
           f"- 発明者 Inventor: {' / '.join(d['inventors'])}",
           f"- 優先日 Priority date: {d['priority_date']}　出願日 Filing date: {d['filing_date']}　公開日 Publication date: {d['publication_date']}",
           f"- 法的状態 Legal status（Google の推定）: {d['legal_status']}",
           f"- 分類 CPC: {' '.join(c['code'] for c in d['cpc'] if c['leaf'])}"]
    out += ["", "## 要約 Abstract", d["abstract"], "", f"## 請求項 Claims（{len(d['claims'])}）"]
    out += [c["text"] if re.match(r"\s*\d+\s*[.．]", c["text"]) else f"{c['no']}. {c['text']}" for c in d["claims"]]
    out += ["", "## 明細書 Description"]
    heading = None
    for p in d["description_paragraphs"]:
        if p["heading"] != heading:
            heading = p["heading"]
            out += ["", f"### {heading}"] if heading else []
        out.append(p["text"])
    tr = d.get("translation")
    if tr:
        out += ["", f"## 英訳（機械翻訳・{d['translated_from']}から）の要約", tr["abstract"], "", f"## 英訳の請求項（{len(tr['claims'])}）"] + [c["text"] for c in tr["claims"]]
    out += [""] + _cite_lines(d["patent_citations"], "引用した特許 Patent citations") + _cite_lines(d["cited_by"], "被引用 Cited by")
    if d["family"]:
        out += ["", f"## ファミリー Also published as（同じ出願の公開）{len(d['family'])} 件"] + [f"- {r['number']} {r['date']}" for r in d["family"][:30]]
    if d["legal_events"]:
        out += ["", "## 法的事象 Legal events"] + [f"- {e['date']} {e['code']} {e['title']}" for e in d["legal_events"][:40]]
    return "\n".join(x for x in out if x is not None).strip() + "\n"
