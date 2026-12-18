"""大学の公開講座の写し（TU Delft OCW・MIT OCW）→ Noesis の文書（分野 engineering・種類 lecture）。docs/PLAN-sim-knowledge.md の S3（理論の層）。

決まり:
- 資料の扱いは判定シートの 1 部品（policy_sheet の c-noncommercial-open・u-noncommercial-open）。区分 public・ai_use **local_only**・本文を持つ・Noesis へ可・
  クラウドの LLM へは出さない。判定が違えば 1 件も送らない。根拠: 2026-12-12 利用者「MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない」。
- 文書は PDF 1 つ＝1 文書＋講座ごとの概要 1 文書（講座のページの HTML の本文）。ident は ``ocw:tudelft/<slug>/<ファイル名>``・``ocw:mit/<slug>/<ファイルの道>``（同じ入力から常に同じ・Noesis の形に安全に詰める）。
- 出どころは ``--source``（tudelft＝既定・mit）。写しの形だけが違い、判定シート・文字の取り出し・文書の形・送り方は同じ部品を通る。
  MIT は ``license_cc`` が偽・ライセンスが CC に読めない講座は送らず数え、PDF は中身の hash で講座の中の重複を 1 つにする。順番は学科（ocw_order.yaml の mit_tiers）で決め、段の中は年の新しい順。
- PDF の文字は docextract（段組・読む順）の text_only で取る。文字の取れない PDF（画像だけ）は既定では送らず数える。
  ``--ocr``（2026-12-13）のときだけ、そのページを画像にして手元の VLM（pdf_ingest.vlm_ask の 1 口・手元のモデルだけ）で文字に起こして本文にする
  （local_only の文書の画像は手元の VLM へ渡してよい・policy_sheet）。読んだページは手元に覚え（止まっても続きから）、meta.ocr に印を付ける。ident は同じ。
- 通信は noesis_push（hub_link.call の 1 本）だけ。写しは読むだけ・外のインターネットへは出ない。概念への言及は付けない（深い取り出しは後で測って決める）。
- 何度流しても同じ（文書の中身に時刻・乱数を入れない）。途中で止まっても同じ命令を流し直せば、Noesis の unchanged で続きから進む。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import unicodedata
import urllib.parse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable

import yaml

from app.news import hub_link
from app.simbench import noesis_push
from app.simbench.noesis_push import CHUNK_CHARS, Doc, PushError, chunk_lines, noncommercial_policy

OCW_ROOT = Path("/data2tb/archives/tudelft-ocw")
MIT_ROOT = Path("/data2tb/archives/mit-ocw")
SOURCES = ("tudelft", "mit")
ORDER_YAML = Path(__file__).parent / "ocw_order.yaml"
SHARD = "engineering"
KIND = "lecture"
SOURCE = "tudelft"
SOURCE_TAG = {"tudelft": "tudelft-ocw", "mit": "mit-ocw"}      # 文書の source・meta.source
SOURCE_LABEL = {"tudelft": "TU Delft OCW", "mit": "MIT OCW"}
VERSION = "s3-v1"
MIN_TEXT_CHARS = 200            # 空白を除いた文字がこれ未満の PDF は「文字なし」（画像だけのスライド・スキャン）
MAX_BODY_CHARS = 4_000_000      # Noesis の本文の上限は 5,000,000
MAX_OVERVIEW_CHARS = 200_000
IDENT_PREFIX = f"ocw:{SOURCE}/"          # 既定（tudelft）。出どころごとは ident_prefix()
OVERVIEW_NAME = "_course"
BASIS = ("大学の公開講座（TU Delft OCW・CC BY-NC-SA など）。2026-12-12 利用者「家の中だけで使い、クラウドの LLM へ出さない」・"
         "2026-12-13 利用者「講座は推奨から順に全部入れて」。判定シートの c-noncommercial-open（公開・手元の LLM だけ）")
BASIS_MIT = ("大学の公開講座（MIT OCW・CC BY-NC-SA）。2026-12-12 利用者「MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない」・"
             "2026-12-13 利用者「MIT OCW を入れて」。判定シートの c-noncommercial-open（公開・手元の LLM だけ）")
OPEN_LICENSE = re.compile(r"^CC BY(-NC)?(-SA|-ND)?\b", re.I)       # 判定シートへ渡す「再利用に条件のある公開ライセンス」。これに当たらない資料は送らない
_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}
_SHORTCODE = re.compile(r"\{\{[<%].*?[>%]\}\}", re.S)             # MIT のページの Hugo の短縮記法（{{< sup "®" >}} など）
_CC_URL = re.compile(r"creativecommons\.org/licenses/(by(?:-[a-z]{2})*)/(\d(?:\.\d)?)", re.I)
_VIDEO_TEXT = re.compile(r"^3play\b|transcript\s*$|_transcript$", re.I)       # 動画の書き起こしの PDF（題が「3play pdf file」・末尾が transcript）
_URL_LINE = re.compile(r"^\s*(https?://\S+)\s*$")


# ---------------------------------------------------------------- 順番の表

def load_order(available: list[str], path: Path | None = None) -> tuple[list[tuple[int, str]], dict]:
    """(段, slug) の並び（第 1 段→第 2 段→第 3 段）。表に無い写しの講座は第 3 段の末尾へ（アルファベット順）。
    戻りの 2 つ目は報告用: missing（表にあって写しに無い slug）・extra（第 3 段へ足した slug）。"""
    data = yaml.safe_load((path or ORDER_YAML).read_text(encoding="utf-8")) or {}
    tiers = data.get("tiers")
    if not isinstance(tiers, dict) or sorted(tiers) != [1, 2]:
        raise PushError("ocw_order.yaml の形が正しくありません（tiers に 1 と 2 が要ります）")
    seen: dict[str, int] = {}
    for tier in (1, 2):
        for slug in tiers[tier] or []:
            if slug in seen:
                raise PushError(f"ocw_order.yaml に slug が重複しています: {slug}")
            seen[slug] = tier
    have = set(available)
    order = [(seen[s], s) for tier in (1, 2) for s in tiers[tier] if s in have]
    extra = sorted(have - set(seen))
    order += [(3, s) for s in extra]
    return order, {"missing": [s for s in seen if s not in have], "extra": extra}


# ---------------------------------------------------------------- 識別子・題

_IDENT_BAD = re.compile(r"[^A-Za-z0-9._\-]")


def safe_name(name: str, limit: int = 200) -> str:
    """ファイル名を ident の一部に詰める。使えない文字は _ にし、変えた・長すぎるときは元の名前の短い hash を足す（別の名前が同じに潰れない・同じ入力は常に同じ）。"""
    cleaned = _IDENT_BAD.sub("_", name)
    if cleaned == name and len(name) <= limit:
        return name
    h = hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]
    return f"{cleaned[:limit - 9]}~{h}"


def ident_prefix(source: str = SOURCE) -> str:
    return f"ocw:{source}/"


def ident_of(slug: str, name: str, source: str = SOURCE) -> str:
    return f"{ident_prefix(source)}{safe_name(slug, 80)}/{safe_name(name)}"


def default_root(source: str = SOURCE) -> Path:
    if source not in SOURCES:
        raise PushError(f"知らない写しの出どころです: {source}（{', '.join(SOURCES)}）")
    return MIT_ROOT if source == "mit" else OCW_ROOT


def cc_license_name(url: str) -> str:
    """MIT のファイルの license（https://creativecommons.org/licenses/by-nc-sa/4.0/）→ 「CC BY-NC-SA 4.0」。CC の再利用許諾に読めなければ空（public domain・CC0・欠けは送らない側）。"""
    m = _CC_URL.search(url or "")
    return f"CC {m.group(1).upper()} {m.group(2)}" if m else ""


def readable_title(filename: str) -> str:
    """拡張子を外し、%20・_ を空白にして読みやすくする。"""
    stem = urllib.parse.unquote(Path(filename).stem)
    return re.sub(r"\s+", " ", stem.replace("_", " ")).strip() or filename


# ---------------------------------------------------------------- 文字の取り出し

def clean_text(text: str) -> str:
    """PDF の文字を整える。NUL・私用領域の記号フォントの文字（F020–F03F は ASCII の記号・数字、ほかは捨てる）・合字・行内の連続する空白。"""
    out = []
    for ch in text.replace("\x00", ""):
        o = ord(ch)
        if 0xF020 <= o <= 0xF03F:
            ch = chr(o - 0xF000)
        elif 0xE000 <= o <= 0xF8FF:
            continue
        out.append(_LIGATURES.get(ch, ch))
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in unicodedata.normalize("NFC", "".join(out)).split("\n")]
    return "\n".join(ln for ln in lines if ln)


OCR_PROMPT = ("これは大学の講義資料（スライドまたはスキャン）の 1 ページです。ページに書かれている文字を、読む順に、そのまま書き起こしてください。"
              "数式は LaTeX（$…$ または $$…$$）で、表は Markdown の表で書きます。図は文字（軸名・ラベル・符号）だけを拾い、絵の説明はしません。"
              "要約・翻訳・前置き・感想は書かず、書き起こした文字だけを返します。読めない所は書かず、文字が無いページは何も返しません。")
OCR_DPI = 150
OCR_PAGE_MAX_TOKENS = 3000


@dataclass
class OcrOptions:
    """--ocr の設定と、1 回の実行の中の数え。ask は試験用の差し替え（既定は pdf_ingest.vlm_ask＝手元の VLM だけ）。"""
    max_pages: int = 60              # 1 PDF で読むページの上限（先頭から）
    page_timeout: float = 240.0      # 1 ページの秒の上限（超えたページは読まずに飛ばす）
    max_docs: int | None = None      # 新しく VLM を使った PDF の数の上限（覚えたページだけで足りる PDF は数えない）
    cache_dir: Path | None = None    # 読んだページの置き場（既定は data/ocw-ocr）
    ask: Callable[..., Any] | None = None
    render: Callable[..., Any] | None = None
    device: str = "gpu"              # "gpu"（既定・ゲートウェイの VLM）か "cpu"（--ocr-device cpu・GPU を使わない PaddleOCR-VL。simbench/ocr_cpu.py）
    used: int = 0
    dead: bool = False               # VLM が使えない（続けて失敗した）ので、この実行では読まない


def _ocr_cache_dir(opt: OcrOptions) -> Path:
    if opt.cache_dir is not None:
        return opt.cache_dir
    from app.config import data_dir
    return data_dir() / "ocw-ocr"


async def _ocr_page(path: Path, n: int, opt: OcrOptions) -> tuple[str | None, str]:
    from app.knowledge import pdf_ingest

    render = opt.render or pdf_ingest.render_page
    ask = opt.ask or pdf_ingest.vlm_ask
    png = await render(path, n, dpi=OCR_DPI)
    if png and len(png) > pdf_ingest.MAX_IMAGE_BYTES:
        png = await render(path, n, dpi=pdf_ingest.PAGE_DPI)
    if not png:
        return None, ""
    return await ask(OCR_PROMPT, png, None, max_tokens=OCR_PAGE_MAX_TOKENS)


async def _ocr_pdf_async(path: Path, page_count: int, opt: OcrOptions) -> dict:
    digest = hashlib.sha1(path.read_bytes()).hexdigest()
    cdir = _ocr_cache_dir(opt) / digest
    n_read = min(page_count, opt.max_pages)
    pages = [""] * page_count
    model, fails, used_vlm, done = "", 0, False, 0
    for n in range(1, n_read + 1):
        f = cdir / f"p{n}.json"
        if f.is_file():
            c = json.loads(f.read_text(encoding="utf-8"))
            pages[n - 1], model = c["text"], c.get("model") or model
            done += 1
            continue
        if fails >= 3 or (opt.max_docs is not None and not used_vlm and opt.used >= opt.max_docs):
            break                                  # 続けて失敗した・上限に達した（読んだ分は残る。次の実行で続きから）
        try:
            answer, m = await asyncio.wait_for(_ocr_page(path, n, opt), opt.page_timeout)
        except (asyncio.TimeoutError, OSError):
            answer, m = None, ""
        if answer is None:
            fails += 1
            continue
        fails = 0
        if not used_vlm:
            used_vlm = True
            opt.used += 1
        text = clean_text(answer)
        pages[n - 1], model = text, m or model
        cdir.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"text": text, "model": m}, ensure_ascii=False), encoding="utf-8")
        done += 1
    if fails >= 3 and done == 0:
        opt.dead = True
    return {"pages": pages, "page_count": page_count, "ocr": {"model": model, "pages": done}}


def ocr_pdf(path: Path, page_count: int, opt: OcrOptions) -> dict:
    """文字の取れない PDF を手元の VLM で読む。戻りは extract_pdf_pages と同じ形に "ocr": {"model", "pages"} を足したもの。"""
    return asyncio.run(_ocr_pdf_async(path, page_count, opt))


def extract_pdf_pages(path: str) -> dict:
    """PDF 1 つのページごとの文字。戻りは {"pages": [文字, ...]（ページの順）, "page_count": n} か {"error": 理由}。別プロセスで呼べるよう最上位の関数。読むだけ。"""
    from app.knowledge import docextract

    try:
        res = docextract.extract(Path(path), ocr=False, text_only=True)
    except Exception as exc:                      # 壊れた・暗号化された PDF。1 つで全体を止めない
        return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    pages = []
    for pg in res.layout["pages"]:
        parts = [b["text"] for b in pg["blocks"] if b.get("t") in ("heading", "text") and b.get("text")]
        pages.append(clean_text("\n".join(parts)))
    return {"pages": pages, "page_count": len(res.layout["pages"])}


def pages_to_chunks(pages: list[str], name: str, limit: int = CHUNK_CHARS) -> tuple[list[dict], str]:
    """ページを、ページの境界を優先してチャンクにする（先頭に [p.N] の印）。1 ページが limit を超えるときだけ行の境界で割る。戻りは (チャンク, 本文全体)。"""
    chunks: list[dict] = []
    buf: list[str] = []
    first = last = 0
    size = 0

    def flush() -> None:
        nonlocal buf, size
        if buf:
            chunks.append({"text": "\n\n".join(buf), "locator": {"kind": "pages", "file": name, "page_start": first, "page_end": last}})
        buf, size = [], 0

    for n, text in enumerate(pages, 1):
        if not text.strip():
            continue
        block = f"[p.{n}]\n{text}"
        if len(block) > limit:
            flush()
            for piece, _a, _b in chunk_lines(block, limit):
                chunks.append({"text": piece, "locator": {"kind": "pages", "file": name, "page_start": n, "page_end": n}})
            continue
        if buf and size + len(block) + 2 > limit:
            flush()
        if not buf:
            first = n
        buf.append(block)
        size += len(block) + 2
        last = n
    flush()
    return chunks, "\n\n".join(f"[p.{n}]\n{t}" for n, t in enumerate(pages, 1) if t.strip())


class _Article(HTMLParser):
    """講座のページの <article> の中の文字だけ（script・style・動画の枠は除く）。"""
    BLOCK = {"p", "div", "br", "li", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section"}
    SKIP = {"script", "style", "noscript", "iframe", "svg", "form"}

    def __init__(self, whole: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 1 if whole else 0          # article の入れ子の深さ（whole＝全体が本文の断片）
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "article":
            self.depth += 1
        if self.depth and tag in self.SKIP:
            self.skip += 1
        if self.depth and tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.depth and tag in self.SKIP and self.skip:
            self.skip -= 1
        if self.depth and tag in self.BLOCK:
            self.parts.append("\n")
        if tag == "article" and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        if self.depth and not self.skip:
            self.parts.append(data)


def html_text(html: str, whole: bool = False) -> str:
    p = _Article(whole)
    p.feed(html)
    lines = clean_text("".join(p.parts)).split("\n")
    return "\n".join(ln for ln in lines if not _URL_LINE.match(ln))


# ---------------------------------------------------------------- 入っている文書の目録（読み直さないため）

MANIFEST_PAGE = 500          # Noesis の MANIFEST_LIMIT_MAX


def load_ingested(source: str = SOURCE, fetch: Callable[..., dict] | None = None) -> set[str]:
    """Noesis の engineering の目録（GET /knowledge/manifest/engineering・読むだけ）から、この出どころの ident の集合を作る。
    方式: 目録は meta の**指紋（meta_fp）**しか返さず meta 本体も version も読めない。文字の取り出し前には新しい meta_fp を作れないので、
    指紋の突き合わせはできない。そこで「ident が入っている」ことだけで飛ばす（PDF 1 つ＝ident 1 つ・同じ ident は同じ PDF）。
    PDF や道具の版（VERSION）が変わって読み直したいときは ``--full``。"""
    call = fetch or hub_link.call
    prefix = ident_prefix(source)
    out: set[str] = set()
    after = 0
    while True:
        r = call("GET", f"/knowledge/manifest/{SHARD}", params={"after_id": after, "limit": MANIFEST_PAGE, "light": "true"}, timeout=120)   # light: 本体を読まない（Noesis 0.2.34〜。古い版は無視して全部返す）
        for d in r.get("docs") or []:
            ident = str(d.get("ident") or "")
            if ident.startswith(prefix):
                out.add(ident)
        after = r.get("next_after")
        if not after:
            return out


# ---------------------------------------------------------------- 講座 → 文書

@dataclass
class CourseBuild:
    slug: str
    tier: int
    docs: list[Doc] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _new_stats() -> dict:
    return {"docs": 0, "pdf_docs": 0, "overview": 0, "no_text": 0, "unreadable": 0, "non_pdf": 0, "no_license": 0, "duplicates": 0, "skipped": 0,
            "chars": 0, "pages": 0, "ocr_docs": 0, "ocr_pages": 0, "already": 0, "no_text_files": [], "unreadable_files": []}


def _basis(source: str) -> str:
    return BASIS_MIT if source == "mit" else BASIS


def _course_ref(m: dict, source: str) -> dict:
    ref = {"slug": m["slug"], "title": m["title"], "url": m["url"]}
    if source == "mit":
        ref.update(numbers=list(m.get("numbers") or []), departments=list(m.get("departments") or []), year=m.get("year"))
    return ref


def _meta_base(m: dict, role: str, source: str = SOURCE) -> dict:
    base = {"source": SOURCE_TAG[source], "course": _course_ref(m, source), "role": role}
    if source == "mit":
        base["topics"] = list(m.get("topics") or [])
    else:
        base.update(programs=list(m.get("programs") or []), themes=list(m.get("themes") or []), levels=list(m.get("levels") or []))
    return base


def _payload(m: dict, ident: str, title: str, url: str, abstract: str, meta: dict, body: str, chunks: list[dict], license_: str, source: str = SOURCE) -> dict:
    return {"shard": SHARD, "ident": ident, "kind": KIND, "title": title[:400], "url": url[:1000], "source": SOURCE_TAG[source],
            "published_at": str(m.get("publication") or "")[:32] or None, "version": VERSION, "abstract": abstract[:6000],
            "meta": meta, "body": body, "chunks": chunks,
            "policy": noncommercial_policy(_basis(source), {"material": "ocw", "target_shard": SHARD, "license": license_})}


def course_label(m: dict, source: str = SOURCE) -> str:
    """題に使う講座名。MIT は「講座名（番号・年）」。"""
    if source != "mit":
        return m["title"]
    extra = [x for x in ("/".join(m.get("numbers") or []), str(m.get("year") or "")) if x]
    return f"{m['title']}（{'・'.join(extra)}）" if extra else m["title"]


def _overview_doc(m: dict, source: str, sections: list[str], lic: str, head: list[str]) -> Doc | None:
    if not sections or not OPEN_LICENSE.match(lic or "CC BY-NC-SA"):
        return None
    body = ("\n".join(head) + "\n\n" + "\n\n".join(sections))[:MAX_OVERVIEW_CHARS]
    chunks = [{"text": t, "locator": {"kind": "lines", "file": OVERVIEW_NAME, "line_start": a, "line_end": b}} for t, a, b in chunk_lines(body)]
    meta = {**_meta_base(m, "overview", source), "license": lic, "items": len(sections), "text_chars": len(body)}
    label = course_label(m, source)
    if source == "mit":
        where = f"学科: {', '.join(m.get('departments') or [])}"
    else:
        where = ", ".join(m.get("programs") or [])
    abstract = f"{m['title']} の講座のページ（{len(sections)} 項目）の本文。{where}（{SOURCE_LABEL[source]}・{lic}）"
    return Doc(_payload(m, ident_of(m["slug"], OVERVIEW_NAME, source), f"{label} — 講座の概要", m["url"], abstract, meta, body, chunks, lic, source))


def overview_doc(m: dict, course_dir: Path) -> Doc | None:
    """TU Delft の講座の概要 1 文書（各ページの本文）。本文が空なら None。"""
    lic = " / ".join(m.get("item_licenses") or []) or str(m.get("license") or "")
    head = [f"講座: {m['title']}（TU Delft OCW）", f"学部・分野: {', '.join(m.get('programs') or [])}", f"テーマ: {', '.join(m.get('themes') or [])}",
            f"ライセンス: {lic}", f"出典: {m['url']}"]
    sections = []
    for it in m.get("items") or []:
        page = course_dir / str(it.get("page") or "")
        if not it.get("page") or not page.is_file():
            continue
        text = html_text(page.read_text(encoding="utf-8", errors="replace"))
        if text.strip():
            sections.append(f"## {it.get('title', '')}\n{text}")
    return _overview_doc(m, "tudelft", sections, lic, head)


def _json(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return d if isinstance(d, dict) else {}


def mit_overview_doc(m: dict, site: Path) -> Doc | None:
    """MIT の講座の概要 1 文書（講座の説明＋各ページ pages/**/data.json の本文）。下書き・本文なしは飛ばす。"""
    lic = str(m.get("license") or "")
    head = [f"講座: {course_label(m, 'mit')}（MIT OCW）", f"学科: {', '.join(m.get('departments') or [])}", f"トピック: {', '.join(m.get('topics') or [])}",
            f"ライセンス: {lic}", f"出典: {m['url']}"]
    sections = []
    desc = clean_text(html_text(_SHORTCODE.sub("", str(_json(site / "data.json").get("course_description") or "")).replace("\n", "<br>"), whole=True))
    if desc.strip():
        sections.append(f"## 講座の説明\n{desc}")
    for page in sorted((site / "pages").rglob("data.json")):
        d = _json(page)
        if d.get("draft") or not d.get("content"):
            continue
        text = html_text(_SHORTCODE.sub("", str(d["content"])), whole=True)
        if text.strip():
            sections.append(f"## {d.get('title') or page.parent.name}\n{text}")
    return _overview_doc(m, "mit", sections, lic, head)


def _pdf_doc(m: dict, source: str, slug: str, name: str, ftitle: str, url: str, item: str, lic: str, res: dict, solid: int, store_name: str) -> Doc:
    pages = res["pages"]
    chunks, body = pages_to_chunks(pages, name)
    truncated = len(body) > MAX_BODY_CHARS
    if truncated:
        body = body[:MAX_BODY_CHARS]
        chunks = [c for c in chunks if sum(len(x["text"]) for x in chunks[:chunks.index(c) + 1]) <= MAX_BODY_CHARS]
    meta = {**_meta_base(m, "pdf", source), "file": store_name, "item": item, "license": lic, "pages": res["page_count"], "text_chars": solid, "truncated": truncated}
    if res.get("ocr"):
        meta["ocr"] = res["ocr"]
    abstract = f"{m['title']} の講義資料「{ftitle}」（{res['page_count']} ページ。{SOURCE_LABEL[source]}・{lic}）"
    return Doc(_payload(m, ident_of(slug, name, source), f"{course_label(m, source)} — {ftitle}", url or m["url"], abstract, meta, body, chunks, lic, source))


def _todo_tudelft(m: dict, course_dir: Path, st: dict) -> list[dict]:
    todo = []
    for f in m.get("files") or []:
        path = course_dir / str(f.get("path") or "")
        if f.get("type") != "application/pdf" or path.suffix.lower() != ".pdf":
            st["non_pdf"] += 1
            continue
        if not OPEN_LICENSE.match(str(f.get("license") or "")) or not path.is_file():
            st["no_license"] += 1             # item ごとの例外などで再利用の条件が読めないもの・写しに無いものは送らない
            continue
        todo.append({"path": path, "name": path.name, "title": readable_title(path.name), "url": str(f.get("url") or ""), "item": str(f.get("item") or ""),
                     "license": str(f["license"]), "store_name": path.name})
    return todo


def _todo_mit(m: dict, site: Path, st: dict) -> list[dict]:
    """MIT: site/resources/<名前>/data.json（title・file・file_type・license）が PDF の台帳。実体は site/static_resources/。同じ中身の PDF は講座の中で 1 つ。"""
    todo, seen = [], set()
    for rp in sorted((site / "resources").glob("*/data.json")):
        d = _json(rp)
        ftype = str(d.get("file_type") or "")
        if not ftype:
            continue                              # 台帳の項目だが実体なし（動画の枠など）
        title = str(d.get("title") or "").strip()
        if ftype != "application/pdf" or _VIDEO_TEXT.search(title) or _VIDEO_TEXT.search(rp.parent.name) or any("Video" in str(x) for x in d.get("learning_resource_types") or []):
            st["non_pdf"] += 1                    # 画像・動画・字幕と、動画の書き起こし（3Play の PDF）は入れない
            continue
        lic = cc_license_name(str(d.get("license") or ""))
        path = site / "static_resources" / Path(str(d.get("file") or "")).name
        if not lic or not OPEN_LICENSE.match(lic):
            st["no_license"] += 1
            continue
        if not path.is_file():
            st["unreadable"] += 1
            st["unreadable_files"].append(f"{rp.parent.name}: 写しに PDF がありません")
            continue
        digest = hashlib.sha1(path.read_bytes()).hexdigest()
        if digest in seen:
            st["duplicates"] += 1
            continue
        seen.add(digest)
        name = f"{rp.parent.name}.pdf"
        todo.append({"path": path, "name": name, "title": title or readable_title(name),
                     "url": f"{m['url']}resources/{rp.parent.name}/", "item": str(d.get("parent_title") or ""), "license": lic, "store_name": path.name})
    return todo


def build_course(slug: str, tier: int, root: Path | None = None, jobs: int = 1,
                 extract: Callable[[str], dict] | None = None, source: str = SOURCE, ocr: OcrOptions | None = None,
                 known: set[str] | None = None) -> CourseBuild:
    """講座 1 つの文書を作る（送らない）。PDF の文字の取り出しは jobs 本まで並べる。extract は試験用の差し替え。
    known は Noesis に入っている ident の集合（load_ingested）。入っている PDF・概要は文字の取り出しも作成もせず、stats.already に数える。"""
    root = root or default_root(source)
    course_dir = root / "courses" / slug
    meta_path = course_dir / "meta.json"
    out = CourseBuild(slug, tier, stats=_new_stats())
    if not meta_path.is_file():
        out.stats["error"] = "meta.json がありません（写しが途中）"
        return out
    m = json.loads(meta_path.read_text(encoding="utf-8"))
    st = out.stats
    if source == "mit":
        site = course_dir / "site"
        if not m.get("license_cc") or not _mit_course_license(m) or not site.is_dir():
            st["skipped"] = 1                     # CC に読めない講座は 1 文書も送らない
            return out
        todo = _todo_mit(m, site, st)
    else:
        todo = _todo_tudelft(m, course_dir, st)
    if known:
        kept = []
        for t in todo:
            if ident_of(slug, t["name"], source) in known:
                st["already"] += 1
            else:
                kept.append(t)
        todo = kept
    fn = extract or extract_pdf_pages
    if jobs > 1 and extract is None and len(todo) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(fn, [str(t["path"]) for t in todo], chunksize=1))
    else:
        results = [fn(str(t["path"])) for t in todo]
    for t, res in zip(todo, results):
        name = t["name"]
        if "error" in res:
            st["unreadable"] += 1
            st["unreadable_files"].append(f"{name}: {res['error']}")
            continue
        pages = res["pages"]
        solid = sum(len(re.sub(r"\s", "", x)) for x in pages)
        if solid < MIN_TEXT_CHARS and ocr is not None and not ocr.dead:
            res = ocr_pdf(t["path"], res["page_count"], ocr)
            pages = res["pages"]
            solid = sum(len(re.sub(r"\s", "", x)) for x in pages)
            if solid >= MIN_TEXT_CHARS:
                st["ocr_docs"] += 1
                st["ocr_pages"] += res["ocr"]["pages"]
            else:
                res.pop("ocr", None)
        if solid < MIN_TEXT_CHARS:
            st["no_text"] += 1
            st["no_text_files"].append(name)
            continue
        out.docs.append(_pdf_doc(m, source, slug, name, t["title"], t["url"], t["item"], t["license"], res, solid, t["store_name"]))
        st["pdf_docs"] += 1
        st["chars"] += solid
        st["pages"] += res["page_count"]
    if known and ident_of(slug, OVERVIEW_NAME, source) in known:
        st["already"] += 1
        ov = None
    else:
        ov = mit_overview_doc(m, course_dir / "site") if source == "mit" else overview_doc(m, course_dir)
    if ov is not None:
        out.docs.append(ov)
        st["overview"] = 1
        st["chars"] += ov.payload["meta"]["text_chars"]
    st["docs"] = len(out.docs)
    idents = [d.ident for d in out.docs]
    if len(idents) != len(set(idents)):
        raise PushError(f"{slug}: 識別子が重複しています")
    return out


def _mit_course_license(m: dict) -> str:
    """講座の license（「CC BY-NC-SA 4.0 (MIT OpenCourseWare)」）。CC に読めなければ空。"""
    lic = str(m.get("license") or "")
    return lic if OPEN_LICENSE.match(lic) else ""


# ---------------------------------------------------------------- 全体

def mit_order(available: list[str], root: Path | None = None, path: Path | None = None) -> tuple[list[tuple[int, str]], dict]:
    """MIT の (段, slug)。段は学科（ocw_order.yaml の mit_tiers）で決め、複数の学科にまたがる講座は一番上の段。表に無い学科は第 3 段。
    段の中は年の新しい順（年が無い講座は末尾）・同じ年は slug 順。"""
    data = yaml.safe_load((path or ORDER_YAML).read_text(encoding="utf-8")) or {}
    tiers = data.get("mit_tiers")
    if not isinstance(tiers, dict) or sorted(tiers) != [1, 2]:
        raise PushError("ocw_order.yaml の mit_tiers の形が正しくありません（1 と 2 が要ります）")
    dept_tier: dict[str, int] = {}
    for tier in (1, 2):
        for d in tiers[tier] or []:
            if str(d) in dept_tier:
                raise PushError(f"ocw_order.yaml の mit_tiers に学科が重複しています: {d}")
            dept_tier[str(d)] = tier
    base = (root or MIT_ROOT) / "courses"
    rows = []
    for slug in available:
        m = _json(base / slug / "meta.json")
        tier = min([dept_tier.get(str(d), 3) for d in m.get("departments") or []] or [3])
        year = m.get("year")
        rows.append((tier, -(year if isinstance(year, int) else 0), slug))
    rows.sort()
    return [(t, s) for t, _y, s in rows], {"missing": [], "extra": []}


def order_for(source: str, root: Path | None = None) -> tuple[list[tuple[int, str]], dict]:
    avail = available_courses(root, source)
    return mit_order(avail, root) if source == "mit" else load_order(avail)


def select(order: list[tuple[int, str]], *, courses: list[str] | None = None, from_tier: int = 1, limit: int | None = None) -> list[tuple[int, str]]:
    known = {s for _t, s in order}
    for c in courses or []:
        if c not in known:
            raise PushError(f"写しにない講座です: {c}")
    sel = [(t, s) for t, s in order if t >= from_tier and (not courses or s in courses)]
    return sel[:limit] if limit else sel


def available_courses(root: Path | None = None, source: str = SOURCE) -> list[str]:
    base = (root or default_root(source)) / "courses"
    if not base.is_dir():
        raise PushError(f"写しがありません: {base}")
    return sorted(p.name for p in base.iterdir() if p.is_dir() and (p / "meta.json").is_file())      # meta.json の無い講座（写しが途中）は対象外


def plan(root: Path | None = None, *, courses: list[str] | None = None, from_tier: int = 1, limit: int | None = None, jobs: int = 1,
         extract: Callable[[str], dict] | None = None, on_course: Callable[[CourseBuild], None] | None = None, source: str = SOURCE,
         ocr: OcrOptions | None = None, known: set[str] | None = None) -> dict:
    """送らずに数える。known があれば、入っている文書は飛ばして already に数える。段ごと・講座ごとの文書の数・文字なしの数・合計の文字数。文書は 1 講座ずつ作って捨てる（メモリを食わない）。"""
    order, rep = order_for(source, root)
    sel = select(order, courses=courses, from_tier=from_tier, limit=limit)
    noncommercial_policy(_basis(source))           # 判定が違えば、数える前に止める
    tiers: dict[int, dict] = {}
    per_course = []
    for tier, slug in sel:
        b = build_course(slug, tier, root, jobs, extract, source, ocr, known)
        t = tiers.setdefault(tier, {"courses": 0, **{k: 0 for k in _new_stats() if not k.endswith("_files")}})
        t["courses"] += 1
        for k, v in b.stats.items():
            if isinstance(v, int):
                t[k] += v
        per_course.append({"tier": tier, "slug": slug, **{k: v for k, v in b.stats.items() if not k.endswith("_files")},
                           "no_text_files": b.stats["no_text_files"], "unreadable_files": b.stats["unreadable_files"]})
        if on_course:
            on_course(b)
    total = {"courses": len(per_course), **{k: sum(t[k] for t in tiers.values()) for k in _new_stats() if not k.endswith("_files")}}
    return {"tiers": dict(sorted(tiers.items())), "courses": per_course, "total": total, **rep}


def push(root: Path | None = None, *, courses: list[str] | None = None, from_tier: int = 1, limit: int | None = None, jobs: int = 1,
         dry_run: bool = False, extract: Callable[[str], dict] | None = None, source: str = SOURCE, ocr: OcrOptions | None = None,
         full: bool = False, known: set[str] | None = None) -> dict:
    """講座を順に（段の順）Noesis へ送る。講座ごとに文書を作って送り、メモリへ溜めない。dry_run は作って形を検査するだけで通信しない。
    止まったら同じ命令を流し直す。既定は Noesis の目録で入っている文書を飛ばす（読み直さない）。full は全部読み直して送る（Noesis が同じ中身を unchanged にする）。
    known を渡せば目録は読まない（試験用）。"""
    order, rep = order_for(source, root)
    sel = select(order, courses=courses, from_tier=from_tier, limit=limit)
    noncommercial_policy(_basis(source))
    if not full and known is None:
        known = load_ingested(source)
    if full:
        known = None
    with contextlib.ExitStack() as stack:
        if ocr is not None and ocr.device == "cpu" and ocr.ask is None:
            # 回の初めに CPU の読み取りを起動し、終わりに（例外でも）必ず止める。GPU の口（vlm_ask）は呼ばない
            from app.simbench import ocr_cpu

            ocr.ask = stack.enter_context(ocr_cpu.session()).ask
        return _push_loop(order, rep, sel, root, jobs, dry_run, extract, source, ocr, full, known)


def _push_loop(order, rep, sel, root, jobs, dry_run, extract, source, ocr, full, known) -> dict:
    report: dict[str, Any] = {"dry_run": dry_run, "courses": 0, "docs": 0, "no_text": 0, "ocr_docs": 0, "ocr_pages": 0, "unreadable": 0, "skipped_courses": 0, "already": 0, "full": full, "by_shard": {},
                              "documents": {"created": 0, "updated": 0, "unchanged": 0, "failed": []}, **rep}
    for tier, slug in sel:
        b = build_course(slug, tier, root, jobs, extract, source, ocr, known)
        report["courses"] += 1
        report["already"] += b.stats["already"]
        report["no_text"] += b.stats["no_text"]
        report["ocr_docs"] += b.stats["ocr_docs"]
        report["ocr_pages"] += b.stats["ocr_pages"]
        report["unreadable"] += b.stats["unreadable"]
        report["skipped_courses"] += b.stats["skipped"]
        if not b.docs:
            continue
        r = noesis_push.push(b.docs, dry_run=dry_run, link=False)
        report["docs"] += r["docs"]
        for k, v in r["by_shard"].items():
            report["by_shard"][k] = report["by_shard"].get(k, 0) + v
        if not dry_run:
            for k in ("created", "updated", "unchanged"):
                report["documents"][k] += r["documents"][k]
            report["documents"]["failed"] += r["documents"]["failed"]
    return report
