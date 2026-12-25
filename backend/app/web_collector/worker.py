"""本文を取り出す子プロセス（`python -I worker.py`）。信頼できない HTML・PDF の解析を、サーバーの外で行う。

標準入力から 1 行の JSON {"id", "kind", …} を読み（kind="pdf" のときは、続けて "size" バイトの中身）、1 行の JSON を返す。
通信はしない（取得済みの中身だけを受け取る）。機能「Web 本文抽出」の専用 venv には ControlDeck が無いので、
このファイルは ControlDeck の他のモジュールを import しない。

HTML の本文（2026-12-25 の実測。docs/PLAN-web-collector.md §8）:
- resiliparse があれば、その「本文だけ」の判定に、落とされた文章の塊（短い語やリンクの一覧ではない物）を戻す。
- 一覧のページ（文字の半分以上がリンク）は、リンクの一覧が本文なので、「本文だけ」にしない。
- 残りが薄ければ（ページの文字の 45% 未満か 400 字未満）、メニュー・フッターだけを除いた全文にする。
  余分な行は後の段（まとめ・検索）で捨てられるが、落とした本文は取り戻せないため、落とさないほうへ寄せる。
- resiliparse が無ければ BeautifulSoup で、同じ「薄ければ全文」を使う。
"""
from __future__ import annotations

import datetime as dt
import html as htmllib
import json
import re
import sys
import time
from collections import Counter
from urllib.parse import urljoin, urlsplit

THIN_CHARS, THIN_RATIO = 400, 0.45   # 「本文だけ」がこれより薄ければ全文にする
PROSE_CHARS, PROSE_LINKS = 25, 0.7   # 1 行の平均がこれ以上で、リンクの割合がこれ未満の塊を「文章」と見る
LIST_LINKS = 0.5                     # 文字の半分以上がリンクなら一覧のページ（記事は 0.48 以下、一覧は 0.58 以上だった）
MAX_LINKS = 500
_MEDIA = ["img", "area", "svg", "video", "audio", "object", "embed"]
_CHROME = ["nav", "footer", "aside", "select", "button"]
_ROLES = ["[role=navigation]", "[role=contentinfo]", "[role=complementary]", "[role=search]", "[role=dialog]", "[hidden]",
          "[aria-hidden=true]"]
_BLOCKS = ("p", "div", "section", "article", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "blockquote", "table",
           "ul", "ol", "dd", "dt", "header", "form", "figure", "figcaption")
_EDIT_LINK = re.compile(r"\s*\[\s*(?:編集|ソースを編集|edit|edit source)\s*\]", re.I)
_XML_DECL = re.compile(r"^\s*<\?xml[^>]*\?>")
_SCRIPT = re.compile(r"<(script|style|template)\b.*?</\1\s*>", re.I | re.S)
_ANCHOR = re.compile(r"<a\b([^>]*)>(.{0,5000}?)</a\s*>", re.I | re.S)
_ANY_TAG = re.compile(r"<[^>]*>")

# 抽出は書式を落とすので、リンク・表・見出し・pre の範囲を、制御文字の印として先に入れておく（後で Markdown に直す）
_LINK_ON, _LINK_OFF, _CELL, _ROW, _TABLE_END, _PRE_ON, _PRE_OFF = "\x01", "\x02", "\x03", "\x04", "\x06", "\x0e", "\x0f"
_LINK_MARKS = re.compile("[\x01\x02]")
_LINKED = re.compile("\x01([^\x02]*)\x02?")
_PRE = re.compile(r"(<pre\b[^>]*>)(.*?)(</pre\s*>)", re.I | re.S)
_BEFORE = (
    (re.compile(r"<a\b[^>]*>\s*(?:¶|&para;|&#182;|#|§|🔗)\s*</a\s*>", re.I), ""),                # 見出しへのリンクの目印（文書サイトに多い）。題の一部ではない
    (re.compile(r"<(/?)time\b", re.I), r"<\1span"),                                             # resiliparse が必ず捨てる
    (re.compile(r"""\sitemprop\s*=\s*["']?(?:datePublished|author|url)\b["']?""", re.I), " "),   # 同上
    (re.compile(r"(<a\b[^>]*>)", re.I), "\\1" + _LINK_ON),
    (re.compile(r"</a\s*>", re.I), _LINK_OFF + "</a>"),
    (re.compile(r"(<t[dh]\b[^>]*>)", re.I), "\\1" + _CELL),
    (re.compile(rf"(<tr\b[^>]*>\s*<t[dh]\b[^>]*>){_CELL}", re.I), "\\1" + _ROW),                  # tr の直下の文字は表の外へ出されるので、最初の欄に
    (re.compile(r"(</table\s*>)", re.I), "\\1" + _TABLE_END),
    (re.compile(r"(<h([1-6])\b[^>]*>)", re.I), lambda m: m[1] + "#" * int(m[2]) + " "),
)
_PARTS = re.compile(f"({_PRE_ON}[^{_PRE_ON}{_PRE_OFF}]*{_PRE_OFF}|{_ROW}[^{_ROW}{_TABLE_END}]*|{_TABLE_END})")
CELL_CHARS = 400                     # これより長い欄がある表は、配置のための表と見て、文章として並べる


# ---- 日付・題名などの手がかり（ページが自分で名乗る物だけ。推し量らない） ----
_MONTHS = {name: i for i, name in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
_YMD = r"(?:19|20)\d\d\s?[-/.年]\s?\d{1,2}(?:\s?[-/.月]\s?\d{1,2}\s?日?)?"
_NAMED = r"(?:\d{1,2}\s+[A-Z][a-z]{2,8}\.?,?\s+20\d\d|[A-Z][a-z]{2,8}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+20\d\d)"
_LABEL_NEW = re.compile(rf"(?:公開|投稿|掲載|発表|発行|作成)(?:日時?|年月日)?\s*[:：|]?\s*({_YMD})|({_YMD})\s*(?:に)?(?:公開|投稿|掲載)"
                        rf"|(?:Published|Posted|Submitted|Created|Issued?)(?:\s+(?:on|date))?\s*:?\s*({_YMD}|{_NAMED})", re.I)
_LABEL_MOD = re.compile(rf"(?:最終)?(?:更新|改訂|改定)(?:日時?|年月日)?\s*[:：|]?\s*({_YMD})|({_YMD})\s*(?:に)?更新"
                        rf"|(?:Updated|Modified|Revised)(?:\s+on)?\s*:?\s*({_YMD}|{_NAMED})", re.I)
_DATE_LINE = re.compile(rf"^\W*({_YMD}|{_NAMED})\W*$", re.M)
_LD = re.compile(r"<script\b[^>]*ld\+json[^>]*>(.*?)</script", re.I | re.S)
_LD_DATE = re.compile(r'"date(Published|Modified)"\s*:\s*"([^"]{4,40})"')
_TAG = re.compile(r"<(?:meta|time)\b[^>]*>", re.I)
_ATTR = re.compile(r"""([\w:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+))""")
_NEW_KEYS = {"article:published_time", "citation_publication_date", "citation_date", "citation_online_date", "dc.date",
             "dc.date.issued", "dc.date.created", "dcterms.date", "dcterms.issued", "dcterms.created", "datepublished", "date",
             "pubdate", "publishdate", "publish-date", "release_date"}
_MOD_KEYS = {"article:modified_time", "og:updated_time", "datemodified", "last-modified", "dcterms.modified", "dc.date.modified"}
_FIELDS = {"title": ("citation_title", "og:title", "dc.title"), "author": ("author", "citation_author", "dc.creator"),
           "sitename": ("og:site_name",), "description": ("description", "og:description")}


def iso_date(value: str) -> str:
    """いろいろな書き方の日付 → YYYY-MM-DD（日が無ければ YYYY-MM）。読めない・先の日付は空。"""
    m = re.search(r"((?:19|20)\d\d)(?:\s?[-/.年]\s?(\d{1,2})(?:\s?[-/.月]\s?(\d{1,2}))?|(\d\d)(\d\d))(?!\d)", value)
    if m:
        year, month, day = int(m[1]), int(m[2] or m[4]), int(m[3] or m[5] or 0)
    else:
        m = re.search(r"(?:(\d{1,2})\s+)?([A-Za-z]{3})[a-z]*\.?\s*(?:(\d{1,2})(?:st|nd|rd|th)?)?,?\s+(20\d\d)", value)
        if not m or m[2].lower() not in _MONTHS:
            return ""
        year, month, day = int(m[4]), _MONTHS[m[2].lower()], int(m[1] or m[3] or 0)
    try:
        when = dt.date(year, month, day or 1)
    except ValueError:
        return ""
    return "" if when > dt.date.today() + dt.timedelta(days=1) else when.isoformat()[: 10 if day else 7]


def metadata(html: str, url: str, text: str) -> dict:
    """題名・日付など。日付は JSON-LD → meta・time → 本文の「公開日」「更新日」→ 題名の近くの日付だけの行 → URL の順。

    一覧のページのように日付がいくつもあって決まらないときは、付けない（間違った日付は、無いより悪い）。"""
    dates = {"new": "", "mod": ""}
    meta: dict[str, str] = {}
    times: set[str] = set()

    def put(kind: str, value: str) -> None:
        dates[kind] = dates[kind] or iso_date(value)

    for block in _LD.findall(html):
        for key, value in _LD_DATE.findall(block):
            put("new" if key == "Published" else "mod", value)
    for tag in _TAG.findall(html):
        attrs = {k.casefold(): htmllib.unescape(a or b or c) for k, a, b, c in _ATTR.findall(tag)}
        key = (attrs.get("itemprop") or attrs.get("property") or attrs.get("name") or "").casefold()
        value = " ".join((attrs.get("content") or attrs.get("datetime") or "").split())
        if key in _NEW_KEYS or key in _MOD_KEYS:
            put("new" if key in _NEW_KEYS else "mod", value)
        elif "datetime" in attrs:
            times.add(iso_date(value))
        if key and value:
            meta.setdefault(key, value)
    near = text[:3000] + "\n" + text[-1500:]
    for kind, label in (("new", _LABEL_NEW), ("mod", _LABEL_MOD)):
        found = [next(filter(None, m.groups()), "") for m in label.finditer(near)]
        if 0 < len(set(found)) <= 2:            # 3 つ以上あれば一覧のページ。先頭がこのページの日付とは限らない
            put(kind, found[0])
    for lines in (times - {""}, {iso_date(v) for v in _DATE_LINE.findall(text[:1500])} - {""}):
        if not any(dates.values()) and len(lines) == 1:
            dates["new"] = lines.pop()
    in_url = re.search(r"/((?:19|20)\d\d)[/-]?(\d\d)[/-]?(\d\d)(?=\D|$)", url)
    if in_url:
        put("new", "-".join(in_url.groups()))
    title = re.search(r"<title[^>]*>([^<]*)", html, re.I)
    out = {name: next((meta[k] for k in keys if meta.get(k)), "")[:2000] for name, keys in _FIELDS.items()}
    out["title"] = (out["title"] or " ".join(htmllib.unescape(title[1]).split() if title else []))[:500]
    lang = re.search(r"<html\b[^>]*\blang\s*=\s*[\"']?([A-Za-z]{2,3})", html[:5000], re.I)
    out |= {"date": dates["new"] or dates["mod"], "modified": dates["mod"], "language": lang[1].lower() if lang else "",
            "url": url, "hostname": urlsplit(url).hostname or ""}
    return {k: v for k, v in out.items() if v}


# ---- 本文 ----
def _thin(part: str, whole: str) -> bool:
    return len(part) < max(THIN_CHARS, THIN_RATIO * len(whole))


def _linked(text: str) -> float:
    """文字のうち、リンクの割合。"""
    return sum(map(len, _LINKED.findall(text))) / max(1, len(" ".join(_LINK_MARKS.sub("", text).split())))


def _is_prose(lines: list[str]) -> bool:
    texts = [_LINK_MARKS.sub("", line).strip() for line in lines if line.strip()]
    return sum(map(len, texts)) >= PROSE_CHARS * len(texts) > 0 and _linked("\n".join(lines)) < PROSE_LINKS


def _with_lost_prose(main: str, whole: str) -> str:
    """「本文だけ」の行を元の順に並べ、間で落とされた塊のうち、文章の物を戻す。"""
    kept = Counter(line.strip() for line in main.splitlines())
    out: list[str] = []
    lost: list[str] = []
    for line in [*whole.splitlines(), None]:
        found = line is not None and kept[line.strip()] > 0 and line.strip()
        if line is not None and not found:
            lost.append(line)
            continue
        if _is_prose(lost):
            out.extend(lost)
        lost.clear()
        if found:
            kept[line.strip()] -= 1
            out.append(line)
    return "\n".join(out)


def _marked(html: str) -> str:
    """印を入れ、pre の外の改行（HTML では空白と同じ）を空白にする。"""
    html = re.sub("[\x01-\x06\x0e\x0f]", "", html)
    parts = _PRE.split(html)                    # 外, <pre>, 中, </pre>, 外, …
    for i, part in enumerate(parts):
        if i % 4 == 0:
            parts[i] = part.replace("\r", " ").replace("\n", " ")
        elif i % 4 == 2:
            parts[i] = _PRE_ON + part + _PRE_OFF
    html = "".join(parts)
    for pattern, new in _BEFORE:
        html = pattern.sub(new, html)
    return html


def _markdown(text: str) -> str:
    """印の入った文字 → Markdown（塊の間は空行。箇条書きと表の行は続ける）。"""
    out: list[str] = []
    last = ""

    def put(kind: str, line: str) -> None:
        nonlocal last
        if out and not (kind == last and kind in ("list", "row")):
            out.append("")
        out.append(line)
        last = kind

    def lines(part: str) -> None:
        nonlocal last
        for piece in _PARTS.split(part):
            if piece.startswith(_PRE_ON):
                code = piece[1:-1].strip("\r\n")
                if code.strip():
                    put("code", f"```\n{code}\n```")
            elif piece.startswith(_ROW):
                cells = [" ".join(cell.split()) for cell in piece[1:].split(_CELL)]
                if len(cells) == 1 or _PRE_ON in piece or max(map(len, cells)) > CELL_CHARS:
                    for cell in piece[1:].split(_CELL):
                        lines(cell)
                elif any(cells):
                    first = last != "row"
                    put("row", "| " + " | ".join(cell.replace("|", "\\|") for cell in cells) + " |")
                    if first:
                        out.append("|" + " --- |" * len(cells))
            elif piece == _TABLE_END:
                last = ""
            else:
                for line in re.split(f"[\n{_CELL}{_PRE_ON}{_PRE_OFF}]", piece):
                    item = re.match(r"([ \t]*)•[ \t]*(.*)", line)
                    if item and item[2]:
                        put("list", item[1].expandtabs(2)[2:] + "- " + item[2].strip())
                    elif line.strip(" \t•#"):
                        put("list" if re.match(r"\s*\d{1,3}\. ", line) else "text", line.strip())

    text = re.sub(r"^[ \t]*(#{1,6})[ \t]*\n\s*(?=[^\s#])", r"\1 ", _LINK_MARKS.sub("", text), flags=re.M)   # 見出しの中が塊に分かれている
    lines(_EDIT_LINK.sub("", text.replace("\r\n", "\n")))
    return "\n".join(out)


def _links(html: str, url: str) -> list[dict]:
    """リンク（絶対の http(s) だけ・同じ物は 1 つ）。DOM の a を 1 つずつ引くと、リンクの多いページで数秒かかる。"""
    out: dict[str, str] = {}
    for tag in _ANCHOR.finditer(_SCRIPT.sub("", html)):
        href = next((a or b or c for k, a, b, c in _ATTR.findall(tag[1]) if k.casefold() == "href"), "")
        try:
            target = urljoin(url, htmllib.unescape(href).strip()).split("#", 1)[0] if href else ""
        except ValueError:                      # 壊れた URL（角括弧など）
            continue
        if target.startswith(("http://", "https://")) and target not in out:
            out[target] = " ".join(htmllib.unescape(_ANY_TAG.sub(" ", tag[2])).split())[:200]
            if len(out) >= MAX_LINKS:
                break
    return [{"url": u, "text": t} for u, t in out.items()]


def _with_resiliparse(html: str, full: bool) -> str:
    from resiliparse.extract.html2text import extract_plain_text
    from resiliparse.parse.html import HTMLTree

    tree = HTMLTree.parse(html)
    if tree.body is None:
        return ""
    options = {"preserve_formatting": True, "alt_texts": True}   # alt_texts=False は figure の中の表・説明まで捨てる
    whole = extract_plain_text(tree, skip_elements=[*_CHROME, *_MEDIA], **options)
    text = extract_plain_text(tree, skip_elements=[*_CHROME, *_MEDIA, *_ROLES], **options)
    if not full and _linked(text) < LIST_LINKS:
        text = _with_lost_prose(extract_plain_text(tree, main_content=True, skip_elements=_MEDIA, **options), text)
    return whole if _thin(text, whole) else text


def _with_bs4(html: str, full: bool) -> str:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", *_CHROME, *_MEDIA]):
        tag.decompose()
    for tag in soup.find_all(_BLOCKS):
        tag.insert_before("\n")
        tag.append("\n")
        if tag.name == "li":
            tag.insert(0, "  • ")
    whole = soup.get_text()
    if full:
        return whole
    for tag in soup(["header", "form"]):        # ページの枠のことが多いが、本文が全部この中にあるページもある
        tag.decompose()
    text = soup.get_text()
    return whole if _thin(" ".join(text.split()), " ".join(whole.split())) else text


def read_html(html: str, url: str = "", mode: str = "article") -> dict:
    """HTML から本文（Markdown）・題名・メタデータ・リンクを取り出す。"""
    html = _XML_DECL.sub("", html)
    try:
        import resiliparse  # noqa: F401
        engine, name, warnings = _with_resiliparse, "resiliparse", []
    except ImportError:
        engine, name, warnings = _with_bs4, "beautifulsoup", ["web_extract_not_installed"]
    text = _markdown(engine(_marked(html), mode != "article"))
    meta = metadata(html, url, text)
    return {"markdown": text, "title": meta.get("title", ""), "metadata": meta, "links": _links(html, url),
            "warnings": warnings, "extractor": name}


def read_pdf(data: bytes, max_pages: int, limit_chars: int, budget_s: float) -> dict:
    """PDF の文字（表の桁はそろえない）。ページ・文字・時間のどれかの上限で止め、そこまでを返す。"""
    import pypdfium2 as pdfium

    until = time.monotonic() + budget_s
    pages: list[str] = []
    size = done = 0
    pdf = pdfium.PdfDocument(data)
    total = len(pdf)
    for index in range(min(total, max_pages)):
        page = pdf[index]
        textpage = page.get_textpage()
        # \ufffe・\x02 は行末で切れた語のハイフン。続きの行とつなぐ
        text = re.sub("[\ufffe\x02][\r\n]*", "", textpage.get_text_bounded()).replace("\r\n", "\n").replace("\x00", "")
        textpage.close()
        page.close()
        done += 1
        pages.append(text.strip())
        size += len(text)
        if size >= limit_chars or time.monotonic() > until:
            break
    return {"text": "\n\n".join(p for p in pages if p)[:limit_chars], "pages": total, "read_pages": done}


def main() -> int:
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    for line in iter(source.readline, b""):
        request = json.loads(line)
        try:
            if request.get("kind") == "pdf":
                out = read_pdf(source.read(request["size"]), request["max_pages"], request["limit_chars"], request["budget_s"])
            else:
                out = read_html(request["html"], request.get("url", ""), request.get("mode", "article"))
            out["ok"] = True
        except Exception as exc:  # noqa: BLE001 - 1 件の失敗で worker を止めない
            out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]}
        sink.write(json.dumps({**out, "id": request.get("id")}, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
        sink.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
