"""本（book）の項目と章分け（PDF と EPUB）。項目: 題名・著者・出版社・年・ISBN・章立て（目次）。章ごとに断片を分ける（chapter_chunks）。
扱いの既定（守る資料）は intake の方針の値で決める（reader/register.py → intake）。ここは判定しない。"""
from __future__ import annotations

from app.knowledge.source_snapshot import pdfium_input

import re
import io
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

ISBN = re.compile(r"\bISBN(?:-1[03])?:?\s*((?:97[89][\- ]?)?\d{1,5}[\- ]?\d{1,7}[\- ]?\d{1,7}[\- ]?[\dXx])\b", re.I)
PUBLISHER = re.compile(r"(?:Published by|Publisher:?|発行所?|出版社?|発行元)[:：]?\s*([^\n]{3,80})", re.I)
CHAPTER_LINE = re.compile(r"^\s*(?:Chapter|CHAPTER|第)\s*([0-9０-９IVXivx一二三四五六七八九十]+)\s*(?:章|[.:：\-–—]|\s)\s*(\S[^\n]{0,80})?$", re.M)


def pdf_toc(path: Path) -> list[dict]:
    """PDF のしおり（目次）。[{title, page, level}]。無ければ空。"""
    import pypdfium2

    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない
        pdf = pypdfium2.PdfDocument(pdfium_input(path))
        try:
            out = []
            for bm in pdf.get_toc(max_depth=2):
                dest = bm.get_dest()
                index = dest.get_index() if dest is not None else None
                out.append({"title": (bm.get_title() or "").strip(), "page": (index + 1) if index is not None else None, "level": getattr(bm, "level", 0) + 1})
            return out
        finally:
            pdf.close()


def pdf_info(path: Path) -> dict:
    """PDF の文書情報（題名・著者）。無ければ空。"""
    import pypdfium2

    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない
        pdf = pypdfium2.PdfDocument(pdfium_input(path))
        try:
            md = pdf.get_metadata_dict()
            return {"title": (md.get("Title") or "").strip(), "author": (md.get("Author") or "").strip()}
        finally:
            pdf.close()


def toc_from_text(text: str) -> list[dict]:
    """しおりの無い PDF: 本文の「Chapter N」「第 N 章」の行から。ページの印（〔p.N〕）を使って位置を付ける。"""
    marks = [(m.start(), int(m.group(1))) for m in re.finditer(r"〔p\.(\d+)〕\n", text)]
    out = []
    for m in CHAPTER_LINE.finditer(text):
        page = max((p for s, p in marks if s <= m.start()), default=None)
        title = f"{m.group(0).strip()}"[:100]
        if not out or out[-1]["title"] != title:
            out.append({"title": title, "page": page, "level": 1})
    return out


# 前付け（表紙・扉・奥付・Copyright のページ）の規則。クラウドも LLM も使わない（reader/book_front.py が足りない分だけ手元の LLM で補う）
COPYRIGHT = re.compile(r"(?:Copyright|©|\(c\))\s*(?:©\s*)?((?:19|20)\d{2}(?:\s*[,\-–]\s*(?:19|20)\d{2})*)\s*(?:by\s+|,\s*)?([^\n]{0,90})", re.I)
FIRST_PUBLISHED = re.compile(r"(?:First|Second|Third|Fourth|Fifth|Sixth|\d+(?:st|nd|rd|th)?)?\s*(?:edition\s+)?published\s+(?:in\s+)?((?:19|20)\d{2})\s*(?:by\s+)?([^\n]{0,90})", re.I)
PUBLISHER_WORDS = re.compile(
    r"\b(?:Inc|Ltd|LLC|LLP|GmbH|Corp|Corporation|Press|Publish\w*|Verlag|Springer|Wiley|Elsevier|Books|Academic|University|Pearson|McGraw|"
    r"O'Reilly|Prentice|Cambridge|Oxford|CRC|Taylor|Francis|IEEE|Wiley-IEEE|Morgan|Kaufmann|Newnes|Butterworth)\b|出版|書房|株式会社|社$", re.I)
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)")
EDITION = re.compile(r"\b((?:First|Second|Third|Fourth|Fifth|Sixth|Seventh|Eighth|Ninth|Tenth|\d{1,2}(?:st|nd|rd|th))\s+edition)\b", re.I)
AUTHOR_LINE = re.compile(r"(?:^|\n)\s*(?:Edited by|Written by|by|Authors?|著者?|編著?|著)[:：]?\s+([^\n]{2,80})", re.I)
FRONT_CHARS = 20000


def _clean_publisher(raw: str) -> str:
    raw = re.split(r"\bAll rights reserved\b|\.\s+[A-Z]|\s{2,}|©|\bISBN\b", raw, maxsplit=1, flags=re.I)[0]
    raw = raw.strip(" ,;.\t")
    if re.search(r"\b(?:Inc|Ltd|Co|Corp|LLC)$", raw, re.I):
        raw += "."
    return raw[:100]


def front_rules(text: str) -> dict:
    """前付けの文字から、規則で取れる項目だけを返す（取れなかった項目は入れない）。{publisher, year, authors[], doi, edition}。"""
    front = re.sub(r"〔p\.\d+〕\n", "", text or "")[:FRONT_CHARS]
    out: dict = {}
    this_year = time.localtime().tm_year
    for pattern in (COPYRIGHT, FIRST_PUBLISHED):
        for m in pattern.finditer(front):
            years = [int(y) for y in re.findall(r"(?:19|20)\d{2}", m.group(1)) if int(y) <= this_year + 1]
            if years and "year" not in out:
                out["year"] = max(years)
            pub = _clean_publisher(m.group(2))
            if pub and "publisher" not in out and PUBLISHER_WORDS.search(pub):
                out["publisher"] = pub
        if "year" in out and "publisher" in out:
            break
    if "publisher" not in out:
        pm = PUBLISHER.search(front)
        if pm and PUBLISHER_WORDS.search(pm.group(1)):
            out["publisher"] = _clean_publisher(pm.group(1))
    am = AUTHOR_LINE.search(front)
    if am:
        names = [a.strip(" .") for a in re.split(r"[,;、/]| and ", am.group(1)) if a.strip(" .")]
        if names and not any(PUBLISHER_WORDS.search(n) for n in names):
            out["authors"] = names[:10]
    dm = DOI.search(front)
    if dm:
        out["doi"] = dm.group(1).rstrip(".,;)")
    em = EDITION.search(front)
    if em:
        out["edition"] = em.group(1).title()
    return out


def fields(text: str, *, toc: list[dict] | None = None, pdf_meta: dict | None = None) -> dict:
    front = re.sub(r"〔p\.\d+〕\n", "", text or "")[:8000]
    pdf_meta = pdf_meta or {}
    lines = [ln.strip() for ln in front.splitlines() if ln.strip()]
    isbn = ISBN.search(front)
    rules = front_rules(text)
    title = pdf_meta.get("title") or (lines[0] if lines else "")
    author = pdf_meta.get("author") or ""
    authors = [a.strip() for a in re.split(r"[,;、/]| and ", author) if a.strip()][:10] or rules.get("authors", [])
    found = {"authors": bool(authors), "publisher": bool(rules.get("publisher")), "year": bool(rules.get("year")),
             "doi": bool(rules.get("doi")), "edition": bool(rules.get("edition"))}
    src = {k: ("pdf_meta" if k == "authors" and author else "rule") for k, v in found.items() if v}
    out = {"category": "book", "title": title[:200], "authors": authors,
           "publisher": rules.get("publisher", ""), "year": rules.get("year"),
           "isbn": re.sub(r"[\- ]", "", isbn.group(1)) if isbn else "", "toc": toc or [], "_from": {"all": "rule", **src}}
    for key in ("doi", "edition"):
        if rules.get(key):
            out[key] = rules[key]
    return out


def chapter_ranges(toc: list[dict], page_count: int) -> list[dict]:
    """目次（level 1 を優先）から章の [{title, first, last}]。"""
    top = [t for t in toc if t.get("page")]
    if top and any(t.get("level", 1) == 1 for t in top):
        top = [t for t in top if t.get("level", 1) == 1]
    top = sorted(top, key=lambda t: t["page"])
    out = []
    for i, t in enumerate(top):
        last = (top[i + 1]["page"] - 1) if i + 1 < len(top) else page_count
        out.append({"title": t["title"], "first": t["page"], "last": max(last, t["page"])})
    if out and out[0]["first"] > 1:
        out.insert(0, {"title": "前付け", "first": 1, "last": out[0]["first"] - 1})
    return out


# ---------------------------------------------------------------- EPUB（標準ライブラリだけ: zipfile + html.parser）

NS = {"c": "urn:oasis:names:tc:opendocument:xmlns:container", "o": "http://www.idpf.org/2007/opf", "dc": "http://purl.org/dc/elements/1.1/"}


class _Text:
    """HTML から文字だけを抜く（script・style は除く）。見出し（h1〜h3）の最初を章題の候補にする。"""

    def __init__(self):
        from html.parser import HTMLParser

        outer = self
        self.parts: list[str] = []
        self.heading = ""
        self._skip = 0
        self._in_head = False
        self._buf = ""

        class P(HTMLParser):
            def handle_starttag(s, tag, attrs):
                if tag in ("script", "style"):
                    outer._skip += 1
                elif tag in ("h1", "h2", "h3") and not outer.heading:
                    outer._in_head = True
                    outer._buf = ""
                elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"):
                    outer.parts.append("\n")

            def handle_endtag(s, tag):
                if tag in ("script", "style"):
                    outer._skip = max(0, outer._skip - 1)
                elif tag in ("h1", "h2", "h3") and outer._in_head:
                    outer._in_head = False
                    outer.heading = re.sub(r"\s+", " ", outer._buf).strip()
                if tag in ("p", "div", "li", "tr", "h1", "h2", "h3", "h4"):
                    outer.parts.append("\n")

            def handle_data(s, data):
                if not outer._skip:
                    outer.parts.append(data)
                    if outer._in_head:
                        outer._buf += data

        self.parser = P()

    def feed(self, html: str) -> tuple[str, str]:
        self.parser.feed(html)
        text = re.sub(r"[ \t　]+", " ", "".join(self.parts))
        return re.sub(r"\n\s*\n+", "\n\n", text).strip(), self.heading


def read_epub(path: Path | io.BytesIO, *, max_bytes: int = 200 * 1024 * 1024) -> dict:
    """EPUB を読む。戻り {metadata{title,authors,publisher,year,isbn,language}, chapters[{title, href, text}]}。
    zip 爆弾を避けるため、展開後の合計に上限（max_bytes）。暗号化（DRM）された EPUB は読めない。"""
    with zipfile.ZipFile(path) as z:
        total = sum(i.file_size for i in z.infolist())
        if total > max_bytes:
            raise ValueError("EPUB が大きすぎます")
        names = set(z.namelist())
        if "META-INF/encryption.xml" in names and b"EncryptedData" in z.read("META-INF/encryption.xml") and \
                b"fontobfuscation" not in z.read("META-INF/encryption.xml"):
            raise ValueError("DRM で保護された EPUB は読めません")
        container = ET.fromstring(z.read("META-INF/container.xml"))
        rootfile = container.find(".//c:rootfile", NS).get("full-path")
        opf = ET.fromstring(z.read(rootfile))
        base = rootfile.rsplit("/", 1)[0] + "/" if "/" in rootfile else ""
        md = opf.find("o:metadata", NS)

        def dc(tag):
            return [e.text.strip() for e in (md.findall(f"dc:{tag}", NS) if md is not None else []) if e.text and e.text.strip()]

        ids = dc("identifier")
        isbn = next((re.sub(r"[^0-9Xx]", "", i) for i in ids if re.search(r"(97[89])?\d{9}[\dXx]", re.sub(r"[^0-9Xx]", "", i)) and len(re.sub(r"[^0-9Xx]", "", i)) in (10, 13)), "")
        date = (dc("date") or [""])[0]
        manifest = {i.get("id"): i for i in opf.findall(".//o:manifest/o:item", NS)}
        spine = [manifest[r.get("idref")] for r in opf.findall(".//o:spine/o:itemref", NS) if r.get("idref") in manifest]
        nav_titles = _nav_titles(z, manifest, base)
        chapters = []
        for item in spine:
            href = item.get("href", "")
            if "html" not in (item.get("media-type") or "") and not href.lower().endswith((".xhtml", ".html", ".htm")):
                continue
            path_in = (base + href).split("#")[0]
            try:
                raw = z.read(path_in).decode("utf-8", "replace")
            except KeyError:
                continue
            text, heading = _Text().feed(raw)
            if len(text) < 20:
                continue
            chapters.append({"title": nav_titles.get(href.split("#")[0]) or heading or f"章 {len(chapters) + 1}", "href": href, "text": text})
    year = re.match(r"(\d{4})", date)
    return {"metadata": {"title": (dc("title") or [""])[0], "authors": dc("creator"), "publisher": (dc("publisher") or [""])[0],
                         "year": int(year.group(1)) if year else None, "isbn": isbn, "language": (dc("language") or [""])[0]},
            "chapters": chapters}


def _nav_titles(z: zipfile.ZipFile, manifest: dict, base: str) -> dict[str, str]:
    """目次（EPUB3 の nav か EPUB2 の NCX）から href → 章題。"""
    out: dict[str, str] = {}
    for item in manifest.values():
        props = item.get("properties") or ""
        href = item.get("href", "")
        try:
            if "nav" in props.split():
                from html.parser import HTMLParser

                class P(HTMLParser):
                    cur = None
                    def handle_starttag(s, tag, attrs):
                        s.cur = dict(attrs).get("href") if tag == "a" else s.cur
                    def handle_data(s, data):
                        if s.cur and data.strip():
                            out.setdefault(s.cur.split("#")[0], data.strip())
                            s.cur = None
                P().feed(z.read(base + href).decode("utf-8", "replace"))
            elif (item.get("media-type") or "") == "application/x-dtbncx+xml":
                ncx = ET.fromstring(z.read(base + href))
                for np_ in ncx.iter("{http://www.daisy.org/z3986/2005/ncx/}navPoint"):
                    label = np_.find("{http://www.daisy.org/z3986/2005/ncx/}navLabel/{http://www.daisy.org/z3986/2005/ncx/}text")
                    content = np_.find("{http://www.daisy.org/z3986/2005/ncx/}content")
                    if label is not None and content is not None and label.text:
                        out.setdefault((content.get("src") or "").split("#")[0], label.text.strip())
        except (KeyError, ET.ParseError):
            continue
    return out
