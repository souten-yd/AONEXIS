"""論文（paper）の項目の取り出し（規則。LLM は使わない）。題名・著者・所属・掲載誌／会議・年・DOI・arXiv ID・要旨・キーワード・参考文献（件数と上位）。
入力は 1 ページ目の語（サイズつき）と全文。取れなかった項目は空。ライセンスの手がかり（CC の表記）は license_hint に出すだけで、判定はしない
（扱いの判定は intake。reader/register.py が入口へ渡す 1 か所）。"""
from __future__ import annotations

from app.knowledge.source_snapshot import plumber_input

import re
from pathlib import Path

ARXIV_NEW = re.compile(r"arXiv:\s*(\d{4}\.\d{4,5})(v\d+)?\s*(?:\[([\w.\-]+)\])?\s*(\d{1,2}\s+\w{3,9}\s+(\d{4}))?", re.I)
ARXIV_OLD = re.compile(r"arXiv:\s*([a-z\-]+(?:\.[A-Z]{2})?/\d{7})(v\d+)?", re.I)
DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+[^\s\"<>.,;)])")
CC = re.compile(r"creativecommons\.org/licenses/([a-z\-]+)/([\d.]+)|\bCC[ \-]BY(?:[ \-](?:SA|NC|ND|NC-SA|NC-ND))?(?:[ \-]\d\.\d)?\b|arxiv\.org/licenses/nonexclusive", re.I)
AFFIL = re.compile(r"University|Universit|Institute|Laborator|Research|School|Department|College|Google|Microsoft|Meta\b|OpenAI|Anthropic|DeepMind|Corporation|Inc\.|Ltd|大学|研究所|研究科|株式会社|@", re.I)
VENUE = re.compile(r"(Proceedings of [^\n]{5,120}|(?:In )?Proc\.[^\n]{5,100}|(?:Journal|Transactions|Letters|Review[s]?) (?:of|on)[^\n]{3,100}|[A-Z][A-Za-z]+ (?:Conference|Symposium|Workshop) on[^\n]{3,100}|\b(?:NeurIPS|ICML|ICLR|ACL|EMNLP|CVPR|ICCV|ECCV|AAAI|IJCAI|KDD|SIGIR)\b[ \-]?\d{2,4})")


def _title_from_words(words: list[dict]) -> str:
    """1 ページ目の上 45% で最も大きい文字の連続した行（題名）。"""
    if not words:
        return ""
    sizes = sorted(w["size"] for w in words)
    body = sizes[len(sizes) // 2]
    top = [w for w in words if w["top"] < 0.45 * max(x["bottom"] for x in words)]
    big = max((w["size"] for w in top), default=0)
    if big < body * 1.15:
        return ""
    sel = [w for w in top if w["size"] >= big * 0.75]       # 小さい大文字（Small Caps）の語も題名に含める
    lines: dict[int, list[dict]] = {}
    for w in sorted(sel, key=lambda w: (w["top"], w["x0"])):
        for key in lines:
            if abs(key - w["top"]) < big * 0.6:
                lines[key].append(w)
                break
        else:
            lines[int(w["top"])] = [w]
    return re.sub(r"\s+", " ", " ".join(" ".join(x["text"] for x in sorted(ws, key=lambda x: x["x0"])) for _, ws in sorted(lines.items()))).strip()


def first_page_words(pdf_path: Path) -> list[dict]:
    import pdfplumber

    with pdfplumber.open(plumber_input(pdf_path)) as pdf:
        page = pdf.pages[0]
        # 縦書き・回転した文字（arXiv の余白の印「arXiv:… [cs.CL] 日付」など）は題名の候補から外す
        return [{"text": w["text"], "x0": w["x0"], "top": w["top"], "bottom": w["bottom"], "size": w["bottom"] - w["top"]}
                for w in page.extract_words(x_tolerance=1.0, extra_attrs=["upright"]) if w.get("upright", True) and not re.match(r"arXiv:", w["text"], re.I)]


def _lines(words: list[dict]) -> list[tuple[float, str, float]]:
    """1 ページ目の語を行にする（上から下。(top, 文字, 文字の大きさの最大)）。"""
    rows: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if rows and abs(rows[-1][0]["top"] - w["top"]) < max(w["size"] * 0.5, 2):
            rows[-1].append(w)
        else:
            rows.append([w])
    return [(r[0]["top"], " ".join(x["text"] for x in sorted(r, key=lambda x: x["x0"])), max(x["size"] for x in r)) for r in rows]


def fields(text: str, words: list[dict] | None = None, *, openalex: dict | None = None) -> dict:
    """text: 全文（〔p.N〕の印つき可）。words: 1 ページ目の語。openalex: 書誌（取得元から。あれば優先）。"""
    body = re.sub(r"〔p\.\d+〕\n", "", text or "")
    front = body[:6000]
    out: dict = {"category": "paper", "title": "", "authors": [], "affiliations": [], "venue": "", "year": None, "doi": "", "arxiv_id": "",
                 "abstract": "", "keywords": [], "references": {"count": 0, "top": []}, "license_hint": "", "_from": {}}
    m = ARXIV_NEW.search(front) or ARXIV_OLD.search(front)
    if m:
        out["arxiv_id"] = m.group(1)
        out["_from"]["arxiv_id"] = "rule"
        if m.lastindex and m.lastindex >= 5 and m.group(5):
            out["year"] = int(m.group(5))
    d = DOI.search(front)
    if d:
        out["doi"] = d.group(1)
    cc = CC.search(body[:20000])
    if cc:
        out["license_hint"] = cc.group(0).strip()
    title = _title_from_words(words or [])
    lines = [ln.strip() for ln in front.splitlines() if ln.strip()]
    if not title and lines:
        title = next((ln for ln in lines if len(ln) > 12 and not ARXIV_NEW.search(ln)), "")
    out["title"] = title
    # 著者・所属: 題名の行より下から「Abstract」の行より上まで（1 ページ目の語の行。無ければ本文の文字から）
    after: list[str] = []
    page_lines = _lines(words) if words else []
    if page_lines and title:
        big = max(sz for _, _, sz in page_lines[: max(len(page_lines) // 2, 1)])
        last_title = max((i for i, (_, t_, sz) in enumerate(page_lines) if sz >= big * 0.75 and t_.split()[0] in title), default=-1)
        stop = next((i for i, (_, t_, _) in enumerate(page_lines) if i > last_title and re.match(r"abstract\b", t_.strip(), re.I)), min(len(page_lines), last_title + 8))
        after = [t_.strip() for _, t_, _ in page_lines[last_title + 1: stop] if t_.strip()]
    elif title:
        head = body[: body.lower().find("abstract")] if "abstract" in body.lower()[:6000] else body[:800]
        after = [ln.strip() for ln in head.splitlines()[1:] if ln.strip()]
    affs = [ln for ln in after if AFFIL.search(ln) and len(ln.split()) <= 14 and not re.search(r"permission|provided|copyright|licensed|reproduce|@", ln, re.I)]
    names = [ln for ln in after if not AFFIL.search(ln) and len(ln) < 160 and not re.search(r"\d{4}|http|arXiv|permission|provided", ln)]
    authors: list[str] = []
    for ln in names[:6]:
        for part in re.split(r",|\band\b|∗|\*|†|‡|\d|\s{2,}", ln):
            part = part.strip()
            if re.fullmatch(r"[A-Z][\w.'\-]+(?: [A-Z][\w.'\-]+){0,3}", part):
                authors.append(part)
        if not authors and ln:                       # 名前を「Name* Name†」と記号だけで並べた行
            authors += [p_.strip() for p_ in re.split(r"[∗*†‡]", ln) if re.fullmatch(r"[A-Z][\w.'\-]+(?: [A-Z][\w.'\-]+){1,3}", p_.strip())]
    out["authors"] = authors[:30]
    out["affiliations"] = [re.sub(r"\s+", " ", a)[:160] for a in affs][:10]
    # 要旨
    page_text = "\n".join(t_ for _, t_, _ in _lines(words)) if words else ""
    am = re.search(r"\bAbstract\b[\s.:—\-]*([\s\S]{80,3000}?)(?=\b(?:1\.?\s+|I\.\s+)?(?:Introduction|INTRODUCTION)\b|\n\s*(?:Keywords|Index Terms)|\Z)", page_text[:9000], re.I) if page_text else None
    am = am or re.search(r"\bAbstract\b[\s.:—\-]*([\s\S]{80,3000}?)(?=\b(?:1\.?\s+|I\.\s+)?(?:Introduction|INTRODUCTION)\b|\n\s*(?:Keywords|Index Terms)|\Z)", body[:9000], re.I)
    if am:
        out["abstract"] = re.sub(r"\s+", " ", am.group(1)).strip()
    km = re.search(r"(?:Keywords|Key words|Index Terms)\s*[:—\-]\s*([^\n]{5,300})", body[:9000], re.I)
    if km:
        out["keywords"] = [k.strip() for k in re.split(r"[;,·•]", km.group(1)) if k.strip()][:12]
    vm = VENUE.search(front)
    if vm:
        out["venue"] = vm.group(1).strip()[:160]
    if out["year"] is None:
        ym = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", front)
        out["year"] = int(ym.group(1)) if ym else None
    # 参考文献
    rm = list(re.finditer(r"\n\s*(?:References|REFERENCES|Bibliography|参考文献)\s*\n", body))
    if rm:
        refs = body[rm[-1].end():]
        items = re.split(r"\n\s*(?=\[\d+\]|\d{1,3}\.\s+[A-Z])", refs)
        items = [re.sub(r"\s+", " ", i).strip() for i in items if len(i.strip()) > 25]
        out["references"] = {"count": len(items), "top": items[:5]}
    if openalex:
        for k in ("title", "doi", "year", "venue", "authors", "abstract"):
            if openalex.get(k):
                out[k] = openalex[k]
                out["_from"][k] = "openalex"
    return out
