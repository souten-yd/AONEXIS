"""大学の公開講座の写し（TU Delft OCW）→ Noesis の文書（分野 engineering・種類 lecture）。docs/PLAN-sim-knowledge.md の S3（理論の層）。

決まり:
- 資料の扱いは判定シートの 1 部品（policy_sheet の c-noncommercial-open・u-noncommercial-open）。区分 public・ai_use **local_only**・本文を持つ・Noesis へ可・
  クラウドの LLM へは出さない。判定が違えば 1 件も送らない。根拠: 2026-12-12 利用者「MIT・TU Delft OCW（CC BY-NC-SA）は家の中だけで使い、クラウドの LLM へ出さない」。
- 文書は PDF 1 つ＝1 文書＋講座ごとの概要 1 文書（講座のページの HTML の本文）。ident は ``ocw:tudelft/<slug>/<ファイル名>``（同じ入力から常に同じ・Noesis の形に安全に詰める）。
- PDF の文字は docextract（段組・読む順）の text_only で取る。文字の取れない PDF（画像だけ）は送らず数える（OCR はしない）。
- 通信は noesis_push（hub_link.call の 1 本）だけ。写しは読むだけ・外のインターネットへは出ない。概念への言及は付けない（深い取り出しは後で測って決める）。
- 何度流しても同じ（文書の中身に時刻・乱数を入れない）。途中で止まっても同じ命令を流し直せば、Noesis の unchanged で続きから進む。
"""
from __future__ import annotations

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

from app.simbench import noesis_push
from app.simbench.noesis_push import CHUNK_CHARS, Doc, PushError, chunk_lines, noncommercial_policy

OCW_ROOT = Path("/data2tb/archives/tudelft-ocw")
ORDER_YAML = Path(__file__).parent / "ocw_order.yaml"
SHARD = "engineering"
KIND = "lecture"
SOURCE = "tudelft"
VERSION = "s3-v1"
MIN_TEXT_CHARS = 200            # 空白を除いた文字がこれ未満の PDF は「文字なし」（画像だけのスライド・スキャン）
MAX_BODY_CHARS = 4_000_000      # Noesis の本文の上限は 5,000,000
MAX_OVERVIEW_CHARS = 200_000
IDENT_PREFIX = f"ocw:{SOURCE}/"
OVERVIEW_NAME = "_course"
BASIS = ("大学の公開講座（TU Delft OCW・CC BY-NC-SA など）。2026-12-12 利用者「家の中だけで使い、クラウドの LLM へ出さない」・"
         "2026-12-13 利用者「講座は推奨から順に全部入れて」。判定シートの c-noncommercial-open（公開・手元の LLM だけ）")
OPEN_LICENSE = re.compile(r"^CC BY(-NC)?(-SA|-ND)?\b", re.I)       # 判定シートへ渡す「再利用に条件のある公開ライセンス」。これに当たらない資料は送らない
_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl"}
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


def ident_of(slug: str, name: str) -> str:
    return f"{IDENT_PREFIX}{safe_name(slug, 80)}/{safe_name(name)}"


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

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0          # article の入れ子の深さ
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


def html_text(html: str) -> str:
    p = _Article()
    p.feed(html)
    lines = clean_text("".join(p.parts)).split("\n")
    return "\n".join(ln for ln in lines if not _URL_LINE.match(ln))


# ---------------------------------------------------------------- 講座 → 文書

@dataclass
class CourseBuild:
    slug: str
    tier: int
    docs: list[Doc] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)


def _new_stats() -> dict:
    return {"docs": 0, "pdf_docs": 0, "overview": 0, "no_text": 0, "unreadable": 0, "non_pdf": 0, "no_license": 0, "chars": 0, "pages": 0, "no_text_files": [], "unreadable_files": []}


def _meta_base(m: dict, role: str) -> dict:
    return {"source": "tudelft-ocw", "course": {"slug": m["slug"], "title": m["title"], "url": m["url"]}, "role": role,
            "programs": list(m.get("programs") or []), "themes": list(m.get("themes") or []), "levels": list(m.get("levels") or [])}


def _payload(m: dict, ident: str, title: str, url: str, abstract: str, meta: dict, body: str, chunks: list[dict], license_: str) -> dict:
    return {"shard": SHARD, "ident": ident, "kind": KIND, "title": title[:400], "url": url[:1000], "source": "tudelft-ocw",
            "published_at": str(m.get("publication") or "")[:32] or None, "version": VERSION, "abstract": abstract[:6000],
            "meta": meta, "body": body, "chunks": chunks,
            "policy": noncommercial_policy(BASIS, {"material": "ocw", "target_shard": SHARD, "license": license_})}


def overview_doc(m: dict, course_dir: Path) -> Doc | None:
    """講座の概要 1 文書（各ページの本文）。本文が空なら None。"""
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
    if not sections or not OPEN_LICENSE.match(lic or "CC BY-NC-SA"):
        return None
    body = ("\n".join(head) + "\n\n" + "\n\n".join(sections))[:MAX_OVERVIEW_CHARS]
    chunks = [{"text": t, "locator": {"kind": "lines", "file": OVERVIEW_NAME, "line_start": a, "line_end": b}} for t, a, b in chunk_lines(body)]
    meta = {**_meta_base(m, "overview"), "license": lic, "items": len(sections), "text_chars": len(body)}
    title = f"{m['title']} — 講座の概要"
    abstract = f"{m['title']} の講座のページ（{len(sections)} 項目）の本文。{', '.join(m.get('programs') or [])}（TU Delft OCW・{lic}）"
    return Doc(_payload(m, ident_of(m["slug"], OVERVIEW_NAME), title, m["url"], abstract, meta, body, chunks, lic))


def build_course(slug: str, tier: int, root: Path | None = None, jobs: int = 1,
                 extract: Callable[[str], dict] | None = None) -> CourseBuild:
    """講座 1 つの文書を作る（送らない）。PDF の文字の取り出しは jobs 本まで並べる。extract は試験用の差し替え。"""
    root = root or OCW_ROOT
    course_dir = root / "courses" / slug
    meta_path = course_dir / "meta.json"
    out = CourseBuild(slug, tier, stats=_new_stats())
    if not meta_path.is_file():
        out.stats["error"] = "meta.json がありません（写しが途中）"
        return out
    m = json.loads(meta_path.read_text(encoding="utf-8"))
    st = out.stats
    todo: list[tuple[dict, Path]] = []
    for f in m.get("files") or []:
        path = course_dir / str(f.get("path") or "")
        if f.get("type") != "application/pdf" or path.suffix.lower() != ".pdf":
            st["non_pdf"] += 1
            continue
        if not OPEN_LICENSE.match(str(f.get("license") or "")) or not path.is_file():
            st["no_license"] += 1             # item ごとの例外などで再利用の条件が読めないもの・写しに無いものは送らない
            continue
        todo.append((f, path))
    fn = extract or extract_pdf_pages
    if jobs > 1 and extract is None and len(todo) > 1:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            results = list(ex.map(fn, [str(p) for _f, p in todo], chunksize=1))
    else:
        results = [fn(str(p)) for _f, p in todo]
    for (f, path), res in zip(todo, results):
        name = path.name
        if "error" in res:
            st["unreadable"] += 1
            st["unreadable_files"].append(f"{name}: {res['error']}")
            continue
        pages = res["pages"]
        solid = sum(len(re.sub(r"\s", "", t)) for t in pages)
        if solid < MIN_TEXT_CHARS:
            st["no_text"] += 1
            st["no_text_files"].append(name)
            continue
        chunks, body = pages_to_chunks(pages, name)
        truncated = len(body) > MAX_BODY_CHARS
        if truncated:
            body = body[:MAX_BODY_CHARS]
            chunks = [c for c in chunks if sum(len(x["text"]) for x in chunks[:chunks.index(c) + 1]) <= MAX_BODY_CHARS]
        lic = str(f["license"])
        ftitle = readable_title(name)
        meta = {**_meta_base(m, "pdf"), "file": name, "item": str(f.get("item") or ""), "license": lic, "pages": res["page_count"],
                "text_chars": solid, "truncated": truncated}
        abstract = f"{m['title']} の講義資料「{ftitle}」（{res['page_count']} ページ。TU Delft OCW・{lic}）"
        out.docs.append(Doc(_payload(m, ident_of(slug, name), f"{m['title']} — {ftitle}", str(f.get("url") or m["url"]), abstract, meta, body, chunks, lic)))
        st["pdf_docs"] += 1
        st["chars"] += solid
        st["pages"] += res["page_count"]
    ov = overview_doc(m, course_dir)
    if ov is not None:
        out.docs.append(ov)
        st["overview"] = 1
        st["chars"] += ov.payload["meta"]["text_chars"]
    st["docs"] = len(out.docs)
    idents = [d.ident for d in out.docs]
    if len(idents) != len(set(idents)):
        raise PushError(f"{slug}: 識別子が重複しています")
    return out


# ---------------------------------------------------------------- 全体

def select(order: list[tuple[int, str]], *, courses: list[str] | None = None, from_tier: int = 1, limit: int | None = None) -> list[tuple[int, str]]:
    known = {s for _t, s in order}
    for c in courses or []:
        if c not in known:
            raise PushError(f"写しにない講座です: {c}")
    sel = [(t, s) for t, s in order if t >= from_tier and (not courses or s in courses)]
    return sel[:limit] if limit else sel


def available_courses(root: Path | None = None) -> list[str]:
    base = (root or OCW_ROOT) / "courses"
    if not base.is_dir():
        raise PushError(f"写しがありません: {base}")
    return sorted(p.name for p in base.iterdir() if p.is_dir() and (p / "meta.json").is_file())      # meta.json の無い講座（写しが途中）は対象外


def plan(root: Path | None = None, *, courses: list[str] | None = None, from_tier: int = 1, limit: int | None = None, jobs: int = 1,
         extract: Callable[[str], dict] | None = None, on_course: Callable[[CourseBuild], None] | None = None) -> dict:
    """送らずに数える。段ごと・講座ごとの文書の数・文字なしの数・合計の文字数。文書は 1 講座ずつ作って捨てる（メモリを食わない）。"""
    order, rep = load_order(available_courses(root))
    sel = select(order, courses=courses, from_tier=from_tier, limit=limit)
    noncommercial_policy(BASIS)           # 判定が違えば、数える前に止める
    tiers: dict[int, dict] = {}
    per_course = []
    for tier, slug in sel:
        b = build_course(slug, tier, root, jobs, extract)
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
         dry_run: bool = False, extract: Callable[[str], dict] | None = None) -> dict:
    """講座を順に（段の順）Noesis へ送る。講座ごとに文書を作って送り、メモリへ溜めない。dry_run は作って形を検査するだけで通信しない。
    止まったら同じ命令を流し直す（Noesis が同じ中身を unchanged にする）。"""
    order, rep = load_order(available_courses(root))
    sel = select(order, courses=courses, from_tier=from_tier, limit=limit)
    noncommercial_policy(BASIS)
    report: dict[str, Any] = {"dry_run": dry_run, "courses": 0, "docs": 0, "no_text": 0, "unreadable": 0, "by_shard": {},
                              "documents": {"created": 0, "updated": 0, "unchanged": 0, "failed": []}, **rep}
    for tier, slug in sel:
        b = build_course(slug, tier, root, jobs, extract)
        report["courses"] += 1
        report["no_text"] += b.stats["no_text"]
        report["unreadable"] += b.stats["unreadable"]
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
