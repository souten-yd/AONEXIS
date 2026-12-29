"""PDF の取り込み（docs/research-patent-standards-rag.md §2.5）。特許・規格・一般で共通。

- ページごとの文章: Poppler の pdftotext（-layout）。文字の少ないページは pdftoppm + Tesseract（jpn+eng）で OCR。
- 図: 埋め込み画像（pdfimages）と、図・表・グラフのあるページの画像（pdftoppm、PNG）を原本と別に保存（ハッシュ名）。
- 図・表・グラフの中身: ローカル専用の VLM（vision.analyze）に、図の内容・表（Markdown）・グラフの軸と単位と値を
  書かせる。モデルの推論・未確認として、同じ文書の断片（locator.kind=figure）と注釈に保存する。VLM が使えなければ飛ばす。
- 断片はページ（規格は条項）を locator に持つ。全文は bodies に入れる（全文を入れる回答に使う）。

外部コマンドは配列引数で呼び、時間・大きさに上限を設ける（AGENTS.md 絶対ルール 2）。図・ページの WebP 化と、文章・表・図の座標つきの構造の取り出し・再構成は knowledge/docextract.py・docview.py
（2026-12-02。pypdfium2・pdfplumber・Pillow。Docling は比較のみ）。
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import json
import logging
import os
import re
import time
import shutil
import tempfile
from dataclasses import dataclass, field
from contextlib import contextmanager
from pathlib import Path

from app.config import data_dir
from app.knowledge.source_snapshot import SourceSnapshot

logger = logging.getLogger("control_deck.knowledge.pdf")

MAX_PDF_BYTES = 100 * 1024 * 1024
# ページ数では拒まない（2026-12-02。MIL-STD-810H は 1,107 ページ）。塊（CHUNK_PAGES）ごとに順に処理し、
# メモリは塊の分だけ。時間・ディスクの安全の網は拒否でなく注意（WARN_*）。値は環境変数で変えられる。
CHUNK_PAGES = int(os.environ.get("CONTROL_DECK_PDF_CHUNK_PAGES", "50"))
WARN_PAGES = int(os.environ.get("CONTROL_DECK_PDF_WARN_PAGES", "5000"))
WARN_SECONDS = int(os.environ.get("CONTROL_DECK_PDF_WARN_SECONDS", str(6 * 3600)))
MAX_PAGES = WARN_PAGES          # 後方互換の別名（超えても止めない）
OCR_MIN_CHARS = 40
MAX_FIGURE_PAGES = 12
MAX_EMBEDDED_IMAGES = 60
MAX_IMAGE_BYTES = 2 * 1024 * 1024
PAGE_DPI = 110
_FIGURE_HINT = re.compile(r"(図\s*[0-9０-９]|表\s*[0-9０-９]|Fig(?:ure)?\.?\s*\d|Table\s*\d|グラフ|波形)", re.I)


class PdfError(ValueError):
    pass


@dataclass
class Page:
    number: int
    text: str
    method: str = "text"          # text / ocr
    has_images: bool = False


@dataclass
class Extracted:
    sha256: str
    page_count: int
    pages: list[Page]
    images: list[dict] = field(default_factory=list)          # {page, png}
    figure_pages: list[int] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)       # 止めずに出す注意（ページ数・時間が大きいなど）
    chunks: int = 0

    @property
    def text(self) -> str:
        return "\n\n".join(f"〔p.{p.number}〕\n{p.text.strip()}" for p in self.pages if p.text.strip())


async def _run(*argv: str, timeout: int = 120, cwd: Path | None = None, input_data: bytes | None = None) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE, stdin=asyncio.subprocess.PIPE if input_data is not None else None)
    try:
        out, err = await asyncio.wait_for(proc.communicate(input_data) if input_data is not None else proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        raise PdfError(f"{Path(argv[0]).name} が時間内に終わりませんでした")
    finally:
        if proc.returncode is None:     # 時間切れのほか、呼び出し側の締め切り・取り消しでも残さない
            proc.kill()
            await proc.wait()
    return proc.returncode or 0, out, err


async def _run_pdf(source, *before: str, after: tuple[str, ...] = (), timeout: int = 120):
    if isinstance(source, SourceSnapshot):
        return await _run(*before, "-", *after, timeout=timeout, input_data=source.data)
    return await _run(*before, str(source), *after, timeout=timeout)


def _require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        from app.features import system_packages

        raise PdfError(f"{tool} がありません。{system_packages.guide('system-ocr')}")
    return path


def chunk_ranges(total: int, size: int | None = None) -> list[tuple[int, int]]:
    """1 始まり・両端を含むページ範囲の塊（例 1,107 ページ・50 → 23 塊）。"""
    size = max(1, size or CHUNK_PAGES)
    return [(a, min(a + size - 1, total)) for a in range(1, total + 1, size)]


async def extract(path: Path, *, ocr: bool = True, max_pages: int | None = None, ocr_limit: int | None = None,
                  images: bool = True, chunk_pages: int | None = None, on_chunk=None,
                  checkpoint_dir: Path | None = None, stage_check=None) -> Extracted:
    """PDF から文字を取り出す（PDF の読みはここだけ。知識の取り込み・チャットの添付・Web 調査が共通で使う）。

    max_pages: 先頭の何ページまで読むか（超えても失敗にせず打ち切る。チャット・Web 用）。ocr_limit: OCR をかける最大ページ数。
    images: 埋め込み画像・図表ページの検出（知識の取り込みだけ。文字だけ欲しい経路は False で速くする）。"""
    check = stage_check or (lambda: None)
    await asyncio.to_thread(check)
    data = await asyncio.to_thread(path.read_bytes)
    if len(data) > MAX_PDF_BYTES:
        raise PdfError("PDF は 100MiB 以内にしてください")
    if not data.startswith(b"%PDF"):
        raise PdfError("PDF ではありません")
    code, out, err = await _run_pdf(path, _require("pdfinfo"), timeout=30)
    if code != 0:
        msg = err.decode("utf-8", "replace")
        raise PdfError("パスワード付きの PDF は読めません" if "ncrypt" in msg or "assword" in msg else "PDF を読めませんでした")
    match = re.search(r"^Pages:\s+(\d+)", out.decode("utf-8", "replace"), re.M)
    page_count = int(match.group(1)) if match else 0
    if page_count <= 0:
        raise PdfError("ページがありません")
    notices: list[str] = []
    if max_pages is None and page_count > WARN_PAGES:
        notices.append(f"{page_count} ページあります（注意の目安 {WARN_PAGES} ページ）。時間・ディスクを使います")
    if max_pages is not None:
        page_count = min(page_count, max_pages)
    image_pages = await _image_pages(path) if images else set()
    tmp_root = data_dir() / "tmp" / "pdf"
    tmp_root.mkdir(parents=True, exist_ok=True)
    pages: list[Page] = []
    embedded: list[dict] = []
    started = time.monotonic()
    ranges = chunk_ranges(page_count, chunk_pages)
    sha = hashlib.sha256(data).hexdigest()
    del data
    for first, last in ranges:
        await asyncio.to_thread(check)
        cached = _load_chunk(checkpoint_dir, first, last)
        if cached is not None:
            chunk = [Page(n, t, m) for n, t, m in cached]
        else:
            chunk = await _extract_chunk(path, first, last, ocr=ocr, ocr_limit=ocr_limit, tmp_root=tmp_root)
            await asyncio.to_thread(check)
            _save_chunk(checkpoint_dir, first, last, chunk)
        for page in chunk:
            page.has_images = page.number in image_pages
        pages.extend(chunk)
        if images and len(embedded) < MAX_EMBEDDED_IMAGES:
            await asyncio.to_thread(check)
            with tempfile.TemporaryDirectory(dir=tmp_root) as tmp:
                embedded += (await _embedded_images(path, Path(tmp), first, last))[: MAX_EMBEDDED_IMAGES - len(embedded)]
        if time.monotonic() - started > WARN_SECONDS and not any("時間" in n for n in notices):
            notices.append(f"読み取りに {WARN_SECONDS // 3600} 時間以上かかっています（止めずに続けます）")
        if on_chunk:
            on_chunk(last, page_count)
    figure_pages = [p.number for p in pages if p.has_images or _FIGURE_HINT.search(p.text)][:MAX_FIGURE_PAGES]
    return Extracted(sha, page_count, pages, embedded, figure_pages, notices, len(ranges))


def is_two_column(text: str) -> bool:
    """`pdftotext -layout` の 1 ページの文字が 2 段組か（左右の段が 1 行に並んでいるか）。
    左右の両側に文字のある行の大半が、同じ位置に 3 桁以上の空きを持つなら 2 段組。1 段組の文章は語の間の空きが
    行ごとにばらつくので、3 桁以上の空きが大半の行でそろうことはない。"""
    lines = [ln.rstrip().expandtabs(8) for ln in text.splitlines() if ln.strip()]
    width = max((len(ln) for ln in lines), default=0)
    if len(lines) < 8 or width < 40:
        return False
    for c in range(int(width * 0.25), int(width * 0.75)):
        both = [ln for ln in lines if len(ln) > c + 6 and len(ln[: c - 2].strip()) >= 20 and len(ln[c + 3:].strip()) >= 20]
        if len(both) < 6 or len(both) < 0.3 * len(lines):
            continue
        if sum(1 for ln in both if not ln[c: c + 2].strip()) >= 0.9 * len(both):
            return True
    return False


async def _extract_chunk(path: Path, first: int, last: int, *, ocr: bool, ocr_limit: int | None,
                         tmp_root: Path) -> list[Page]:
    code, out, _ = await _run_pdf(path, _require("pdftotext"), "-layout", "-enc", "UTF-8", "-f", str(first), "-l", str(last),
                              after=("-",), timeout=300)
    texts = out.decode("utf-8", "replace").split("\f") if code == 0 else []
    chunk = [Page(n, texts[n - first] if n - first < len(texts) else "") for n in range(first, last + 1)]
    # 2 段組のページは -layout だと左右の段が 1 行につながり、検索の断片が文をまたいで壊れる。そのページだけ
    # 読み順（左の段 → 右の段）の抽出へ替える（表の桁そろえは表の段が別に持つ）
    for page in chunk:
        if page.text and is_two_column(page.text):
            code2, out2, _ = await _run_pdf(path, _require("pdftotext"), "-enc", "UTF-8", "-f", str(page.number), "-l", str(page.number),
                                        after=("-",), timeout=120)
            if code2 == 0 and out2.strip():
                page.text = out2.decode("utf-8", "replace").replace("\f", "")
    if ocr and shutil.which("tesseract"):
        with tempfile.TemporaryDirectory(dir=tmp_root) as tmp:
            work = Path(tmp)
            for page in chunk:
                if ocr_limit is not None and page.number > ocr_limit:
                    break
                if len(re.sub(r"\s", "", page.text)) >= OCR_MIN_CHARS:
                    continue
                png = await render_page(path, page.number, dpi=200, work=work)
                if png is None:
                    continue
                (work / "ocr.png").write_bytes(png)
                code, out, _ = await _run(_require("tesseract"), str(work / "ocr.png"), "-", "-l", "jpn+eng",
                                          timeout=180)
                if code == 0 and out.strip():
                    page.text = out.decode("utf-8", "replace")
                    page.method = "ocr"
    return chunk


def _chunk_file(directory: Path | None, first: int, last: int) -> Path | None:
    return directory / f"text-{first:06d}-{last:06d}.json" if directory else None


def _load_chunk(directory: Path | None, first: int, last: int):
    file = _chunk_file(directory, first, last)
    if file is None or not file.exists():
        return None
    try:
        rows = json.loads(file.read_text("utf-8"))
        return rows if len(rows) == last - first + 1 else None
    except (OSError, ValueError):
        return None


def _save_chunk(directory: Path | None, first: int, last: int, chunk: list[Page]) -> None:
    file = _chunk_file(directory, first, last)
    if file is None:
        return
    directory.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps([[p.number, p.text, p.method] for p in chunk], ensure_ascii=False), "utf-8")
    tmp.replace(file)


async def extract_text(data: bytes, *, max_pages: int, ocr: bool = True, ocr_limit: int | None = None) -> tuple[str, int]:
    """PDF のバイト列から本文（ページ印なし）とページ数。チャットの添付・Web 調査の PDF 用。"""
    tmp_root = data_dir() / "tmp" / "pdf"
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=tmp_root) as tmp:
        path = Path(tmp) / "in.pdf"
        await asyncio.to_thread(path.write_bytes, data)
        got = await extract(path, ocr=ocr, max_pages=max_pages, ocr_limit=ocr_limit, images=False)
    text = "\n\n".join(p.text.strip() for p in got.pages if p.text.strip())
    return text.encode("utf-8", "replace").decode("utf-8"), got.page_count


async def _image_pages(path: Path) -> set[int]:
    if not shutil.which("pdfimages"):
        return set()
    code, out, _ = await _run_pdf(path, "pdfimages", "-list", timeout=60)
    pages = set()
    if code == 0:
        for line in out.decode("utf-8", "replace").splitlines()[2:]:
            cols = line.split()
            if len(cols) > 4 and cols[0].isdigit() and cols[2] == "image":
                width, height = int(cols[3]), int(cols[4])
                if width >= 120 and height >= 120:   # 罫線・ロゴのような小さい画像は数えない
                    pages.add(int(cols[0]))
    return pages


async def _embedded_images(path: Path, work: Path, first: int = 1, last: int | None = None) -> list[dict]:
    if not shutil.which("pdfimages"):
        return []
    outdir = work / "img"
    outdir.mkdir()
    span = ["-f", str(first)] + (["-l", str(last)] if last else [])
    code, _, _ = await _run_pdf(path, "pdfimages", *span, "-png", "-p", after=(str(outdir / "i"),), timeout=180)
    if code != 0:
        return []
    found = []
    for file in sorted(outdir.glob("i-*.png"))[: MAX_EMBEDDED_IMAGES * 3]:
        m = re.match(r"i-(\d+)-\d+\.png$", file.name)
        size = file.stat().st_size
        if not m or size < 4096 or size > MAX_IMAGE_BYTES:   # 小さな飾り・大きすぎるものは保存しない
            continue
        found.append({"page": int(m.group(1)), "png": file.read_bytes()})
        if len(found) >= MAX_EMBEDDED_IMAGES:
            break
    return found


async def render_page(path: Path, page: int, *, dpi: int = PAGE_DPI, work: Path | None = None) -> bytes | None:
    own = work is None
    if own:
        tmp_root = data_dir() / "tmp" / "pdf"
        tmp_root.mkdir(parents=True, exist_ok=True)
        holder = tempfile.TemporaryDirectory(dir=tmp_root)
        work = Path(holder.name)
    try:
        prefix = work / f"page{page}"
        code, _, _ = await _run_pdf(path, _require("pdftoppm"), "-f", str(page), "-l", str(page), "-r", str(dpi), "-png",
                                "-singlefile", after=(str(prefix),), timeout=120)
        file = prefix.with_suffix(".png")
        if code != 0 or not file.exists():
            return None
        return file.read_bytes()
    finally:
        if own:
            holder.cleanup()


FIGURE_PROMPT = (
    "これは技術文書（特許・規格・技術資料）の 1 ページです。ページにある図・表・グラフ（波形を含む）だけについて、"
    "日本語で次を書いてください。\n"
    "1. 図表ごとに番号（図1・表2 など、読めれば）と種類（回路図・ブロック図・波形・グラフ・表・写真など）\n"
    "2. 図: 何を示しているか。部品・符号・接続・矢印の意味\n"
    "3. 表: 中身を Markdown の表で（読めない値は「不明」）\n"
    "4. グラフ・波形: 横軸と縦軸の量と単位、目盛りの範囲、読み取れる主な値・ピーク・条件\n"
    "読めない・確信がないものは推測と書き、無い値を作らないこと。図表が無ければ「図表なし」とだけ書く。")


_PROCESSING_GUARD = contextvars.ContextVar("pdf_processing_guard", default=None)


@contextmanager
def processing_guard(check):
    token = _PROCESSING_GUARD.set(check)
    try:
        yield
    finally:
        _PROCESSING_GUARD.reset(token)


_VLM_COUNTER: contextvars.ContextVar[dict | None] = contextvars.ContextVar("vlm_counter", default=None)


def start_vlm_counter() -> dict:
    """この非同期の流れの中の VLM への問い合わせ数を数える（取り込みの段ごとの回数の記録・試験用）。戻りの dict["n"] が回数。"""
    counter = {"n": 0}
    _VLM_COUNTER.set(counter)
    return counter


async def vlm_ask(prompt: str, png: bytes, job=None, *, max_tokens: int = 2048, role: str = "general", role_prompt: str | None = None) -> tuple[str | None, str]:
    """ローカル専用の VLM（ゲートウェイの vision.analyze）に画像 1 枚と指示を渡す。(答え, モデル名)。使えなければ (None, "")。
    呼ぶ側が AI 利用の方針（allowed か local_only か）を確かめてから呼ぶこと。ここでは文書の方針を知らない。
    **行き先の保証はここ 1 か所**（文書の画像を VLM に渡す道は全部ここを通る）: ① 宛先は require_local_target（ゲートウェイ管理・loopback・
    Host 登録のローカルのモデル）を通らなければ断る＝外部のモデル・クラウド・ノードのモデルは選べない ② 要求に local_only=True を付け、
    実行の直前に _complete_with_host_admission がもう一度 require_local_target を確かめ、ゲートウェイには機密の印を付けて
    手元のノード以外（RunPod の trust=external など）へ振り分けさせない。local_only の文書（買った本・ライセンス不明の論文・機密の特許）の画像は、この保証の上で渡す。
    role="table"（2026-12-04）: 表の読み取り専用の VLM（vision.table。MinerU2.5 など Sly-Radiance に登録した文書専用モデル）を先に試し、
    登録が無い・手元の検査を通らない・答えが返らない・落ちているときは今の vision.analyze（prompt）へ戻る。表専用モデルには role_prompt を渡す
    （無ければ prompt）。どちらの宛先も同じ ① ② を通る（別の道ではない）。"""
    from app.addon_runtime.ai import _complete_with_host_admission
    from app.models_mgmt.ai_gateway import AITargetUnavailable, require_local_target, resolve_ai_target
    from app.models_mgmt.runtime_provider import RuntimeChatRequest
    from app.patents.service import _JobRequest

    if len(png) > MAX_IMAGE_BYTES:
        return None, ""
    capabilities = ["vision.analyze"]
    if role == "table":
        from app.knowledge.reader import tiers

        if tiers.table_vlm_enabled():
            capabilities.insert(0, "vision.table")
    url = "data:image/png;base64," + base64.b64encode(png).decode("ascii")
    for capability in capabilities:
        check = _PROCESSING_GUARD.get()
        if check is not None:
            await asyncio.to_thread(check)
        try:
            target = await resolve_ai_target(capability)
            await asyncio.to_thread(require_local_target, target)
        except (AITargetUnavailable, OSError):
            continue
        if check is not None:
            await asyncio.to_thread(check)
        counter = _VLM_COUNTER.get()
        if counter is not None:
            counter["n"] += 1
        special = capability == "vision.table"
        text = (role_prompt or prompt) if special else prompt
        request = RuntimeChatRequest(
            base_url=target.base_url, model=target.model, temperature=0.0 if special else 0.1, max_tokens=max_tokens, thinking=False,
            disable_thinking=True, timeout_seconds=300, local_only=True,
            # 表専用モデルの OTSL（<fcel>…<nl>）は特殊トークンなので、出力から落とさせない
            extra_body={"skip_special_tokens": False} if special else None,
            messages=[{"role": "user", "content": [{"type": "text", "text": text},
                                                    {"type": "image_url", "image_url": {"url": url}}]}])
        try:
            answer, _ = await _complete_with_host_admission(target, request, _JobRequest(job))
        except Exception as exc:  # noqa: BLE001 - VLM は補助。失敗しても取り込みは続ける（表専用なら今の vision へ戻る）
            logger.warning("VLM の呼び出しに失敗しました（%s）: %s", capability, exc)
            continue
        if (answer or "").strip():
            return answer.strip(), str(target.model)
        if capability == "vision.analyze":
            return None, ""
    return None, ""


async def describe_page(png: bytes, job=None) -> str | None:
    """ローカル専用の VLM でページの図表を書き起こす。使えなければ None。"""
    answer, _ = await vlm_ask(FIGURE_PROMPT, png, job)
    return None if not answer or answer.startswith("図表なし") else answer
