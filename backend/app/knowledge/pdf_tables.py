"""読めない表の判定と、画像→VLM での読み直し（2026-12-02。PDF の表の抽出は docextract が罫線から行う）。

- 判定（quality_issues）: 罫線の表の抽出が崩れる典型だけを規則で見る。
  merged_cells（1 セルに複数行・数値が複数まとまる）・empty_column（見出しのある列が全部空）・ragged（行ごとに中身のある列数がばらつく）・sparse（セルの大半が空）・
  numeric_split（数値の列に文字が混じる・数が割れる）・caption_no_table（「Table N」の見出しがあるのに表が見つからない）。
- 読み直し（refine_page）: 表の範囲（無ければページ全体）を 200dpi の画像にし、ローカルの VLM に行・列・見出しを JSON で返させる。
  元の抽出（rows）は残し、VLM の結果は block["vlm"]（モデル名・ページ・範囲・行・未確認のセル）に別に持つ。
- 2026-12-02 の直し（実物の公開規格 11 文書での評価に基づく）: merged_cells は cell_lines >= max(3, 行数×2) と 400 字超だけ
  （読めている表の誤判定が多かった）。図・グラフの誤検出（figure_like）は読み直さない。caption_no_table は行頭の見出し
  （直後に題名）だけ。VLM と元の語がほぼ同じなら元を残す（same_as_original）。見出し行の抜け・列数のばらつきは警告（warnings）。
  スキャンだけのページ（OCR で表も caption も拾えない）はページ全体を VLM に渡して表があれば返す。
- 値の検証（verify_cells）: VLM の各セルの語・数値が、そのページの文字（PDF のテキスト層。画像のページは OCR）に出るかを照らす。
  出ないセルは「未確認」の印（作り話の疑い）を付けて数える。
- 守り: 呼ぶ側（ingest）が文書の AI 利用が allowed（守る資料でない）ときだけ呼ぶ（allowed_for）。ここは文書の方針を判定しない。
  画像の送り先は pdf_ingest.vlm_ask（ゲートウェイの vision.analyze・ローカルだけ）。
"""
from __future__ import annotations

from app.knowledge.source_snapshot import pdfium_input

import asyncio
import io
import json
import logging
import os
import re
import unicodedata
from pathlib import Path

from app.knowledge import pdf_ingest

logger = logging.getLogger("control_deck.knowledge.pdf_tables")

VLM_DPI = 200
MAX_SIDE_PX = 2400
_NUMTOK = re.compile(r"^[-+±]?\d[\d.,]*%?$")
# 表の見出し: 行頭の「Table N」「表 N」の直後に題名が続くもの（本文中の「Table 5 shows…」の言及は除く）
_CAPTION = re.compile(r"^[ \t]*(?:Table|TABLE|表)[ \t]*[0-9０-９A-Z][\w.\-]*[ \t]*(?:[.:：–—-][ \t]*|[ \t]+)(?=[A-Z0-9（(\u3040-\u9fff])[^\n]{2,160}$", re.M)
RULES_VERSION = 4          # 規則を変えたら上げる（既存の文書の読み直し Job が、古い版で読んだ文書を対象にする）
DEFAULT_BUDGET = 400       # 文書あたりの VLM への問い合わせ（表＋グラフの合算）の既定。実測の対象数は評価書。グラフは 1 ページ 1 問い
_SUPER = str.maketrans("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉", "-+01234567890123456789")
_SUPER_CHARS = set("⁻⁺⁰¹²³⁴⁵⁶⁷⁸⁹")
_FUSED_NUMS = re.compile(r"\d[\d.,]*(?:\s+[-+]?\d[\d.,]*){3,}")
UNCONFIRMED = "（未確認）"
# 表専用 VLM（MinerU2.5。2026-12-04 実測: 文字 0.947・構造 10/10・罫線なし表 0.954）へ渡す指示。答えは OTSL（<fcel>…<nl>）で返る
TABLE_OTSL_PROMPT = "\nTable Recognition:"
_OTSL_TAGS = re.compile(r"(<fcel>|<ecel>|<lcel>|<ucel>|<xcel>|<ched>|<rhed>|<srow>)")
_OTSL_ANY = re.compile(r"<(?:fcel|ecel|lcel|ucel|xcel|ched|rhed|srow|nl)>")
_OTSL_NOISE = re.compile(r"<\|im_end\|>|<\|endoftext\|>|</s>|<\|end_of_sentence\|>|<\|LOC_\d+\|>|</?otsl>|<\|im_start\|>")

TABLE_PROMPT = (
    "これは技術文書（規格・技術資料）の画像です。画像にある表を、行・列・見出しのとおりに JSON だけで返してください。"
    "説明や前置きは書かないこと。まず画像に何が写っているかを \"kind\"（graph・table・graph_with_table・diagram・photo・text のどれか）と \"reason\"（理由 1 文）で返す。"
    "罫線で囲んだ箱が並ぶだけの流れ図・構成図、グラフの枠や目盛りの罫線は table ではなく diagram／graph とし、その場合 rows は空にする（表として読まない）。"
    "グラフの中に表（凡例の表・数値の表）があるときは graph_with_table として、その表だけを rows に入れる。見出しの行も rows の先頭に必ず入れ、すべての行を同じ列数にする（空のセルも空文字で入れて列を詰めない）。形式: {\"kind\": \"table\", \"reason\": \"理由\", \"title\": \"表の題名（無ければ空）\", \"header_rows\": 見出しの行数, "
    "\"rows\": [[\"セル\", ...], ...]}。結合セルは同じ値を繰り返さず、左上のセルにだけ書き他は空文字にする。"
    "読めない値は空文字にし、画像に無い数値や語を作らないこと。表が複数あれば {\"tables\": [上の形式, ...]} とする。表が無ければ {\"rows\": []}。")


# ---------------------------------------------------------------- 「読めない表」の判定

def quality_issues(rows: list[list[str]], cell_lines: int = 0) -> list[str]:
    """表の抽出が崩れていそうな理由（空なら読めている）。"""
    if not rows:
        return ["empty"]
    issues: list[str] = []
    cells = [c for r in rows for c in r]
    filled = [c for c in cells if c.strip()]
    # 1 セルに行が詰まった表（704F p.20 型）。読めている表でも 4〜6 行のセルはあるので、行数に対して多いときだけ
    if (cell_lines >= max(3, len(rows) * 2) or any(_FUSED_NUMS.search(c) for c in filled)
            or any(len(c) > 400 for c in filled)):
        issues.append("merged_cells")
    counts = sorted(sum(1 for c in r if c.strip()) for r in rows)
    median = counts[len(counts) // 2]
    if len(rows) >= 3 and sum(1 for n in counts if abs(n - median) >= 2) / len(rows) >= 0.4:
        issues.append("ragged")
    if cells and len(filled) / len(cells) < 0.35 and len(rows) >= 3:
        issues.append("sparse")
    # 見出しのある列が本文で全部空（セルの中が画像・ラベル見本で、文字が取れていない。130N p.62 型）
    width = max(len(r) for r in rows)
    if len(rows) >= 4:
        for col in range(1, width):
            if rows[0][col:col + 1] and rows[0][col].strip() and all(not (r[col].strip() if col < len(r) else "") for r in rows[1:]):
                issues.append("empty_column")
                break
    for col in range(width):
        column = [r[col].strip() for r in rows[1:] if col < len(r) and r[col].strip()]
        nums = [c for c in column if _NUMTOK.match(c)]
        if len(column) >= 4 and len(nums) / len(column) >= 0.5 and len(nums) < len(column):
            odd = [c for c in column if not _NUMTOK.match(c) and re.search(r"\d", c) and len(c) > 3]
            if len(odd) >= 2:
                issues.append("numeric_split")
                break
    return issues


def structure_issues(rows: list[list[str]], page_text: str = "", cell_lines: int = 0, bad: list | None = None) -> list[str]:
    """標準の段の構造の確かめ（2026-12-04 実測: 機械の抽出は文字は正確だが行列が崩れる＝高信頼 10 表で 3/10）。
    quality_issues（1 セルに行が詰まる・列数のばらつき・空の偏り・数値列の崩れ）に、結合・分割の疑いを足す。崩れた印のある表だけ VLM へ回り、
    印の無い表は機械のまま（文字が正確なので）。
    split_columns: 列が多いのに行の大半が 1/3 以下しか埋まらない（1 つの列が細かく割れた疑い。810H p81: 4 列が 12 列）。
    text_mismatch: セルの 25% 以上がページの文字に出ない（文字が結合・分割で崩れた疑い。page_text が無ければ見ない）。"""
    out = quality_issues(rows, cell_lines)
    if not rows:
        return out
    width = max(len(r) for r in rows)
    if len(rows) >= 3 and width >= 8:
        thin = sum(1 for r in rows if sum(1 for c in r if c.strip()) <= width / 3)
        if thin / len(rows) >= 0.6 and "split_columns" not in out:
            out.append("split_columns")
    if page_text:
        filled = sum(1 for r in rows for c in r if c.strip())
        if bad is None:
            bad = verify_cells(rows, page_text)
        if filled >= 6 and len(bad) / filled >= 0.25:
            out.append("text_mismatch")
    return out


def figure_like(rows: list[list[str]]) -> bool:
    """表でなく図・グラフ・流れ図の箱を罫線から拾ったもの（読み直さない）。中身のあるセルが 4 つ以下か、
    軸の目盛りの文字（1〜2 字の断片が大半のセル）を含む。"""
    filled = [c.strip() for r in rows for c in r if c.strip()]
    if len(filled) <= 4:
        return True
    for c in filled:
        tokens = c.split()
        if len(tokens) >= 6 and sum(1 for t in tokens if len(t) <= 2) / len(tokens) >= 0.6:
            return True
    return False


def caption_without_table(page_text: str, blocks: list[dict]) -> bool:
    """行頭の「Table N」「表 N」の見出し（直後に題名）があるのに、そのページで表が 1 つも見つかっていない。"""
    return bool(_CAPTION.search(page_text)) and not any(b["t"] == "table" for b in blocks)


# ---------------------------------------------------------------- 値の検証

def _norm(s: str) -> str:
    """照合用に揃える。上付き・下付き（10⁻⁹）・全角・µ/μ は NFKC と置換で通常の文字へ（PDF の文字層は 10-9 と持つ）。"""
    s = unicodedata.normalize("NFKC", s.translate(_SUPER))
    return re.sub(r"[\s　]+", "", s).lower().replace("−", "-").replace("–", "-").replace("，", ",")


def _words(text: str) -> list[str]:
    return [w for w in (re.sub(r"[^\w.\-+]", "", _norm(t)) for t in re.split(r"\s+", text)) if len(w) >= 2]


def same_as_original(orig: list[list[str]], vlm: list[list[str]]) -> bool:
    """VLM の表が元の抽出とセルごとにほぼ同じ（セルの文字が互いに 9 割以上一致）で、VLM にだけ上付きなど元が落とした記号が無いとき True。
    その場合は元を残し、VLM の結果は付けない（二重に載せない）。語の集合でなくセル単位で比べる（704F p.20 型は語が全部元にあるが、
    1 セルに行がまとまっていて別物）。"""
    if not orig:
        return False
    if any(ch in _SUPER_CHARS for r in vlm for c in r for ch in c) and not any(ch in _SUPER_CHARS for r in orig for c in r for ch in c):
        return False
    from collections import Counter

    a = Counter(_norm(c) for r in orig for c in r if c.strip())
    b = Counter(_norm(c) for r in vlm for c in r if c.strip())
    na, nb = sum(a.values()), sum(b.values())
    if not na or not nb:
        return False
    shared = sum((a & b).values())
    return shared / na >= 0.9 and shared / nb >= 0.9


def table_warnings(orig: list[list[str]] | None, vlm: list[list[str]]) -> list[str]:
    """VLM の表の疑わしい点（画面・検索の断片で印にする）。header_missing: 元の見出し行の語の半分以上が VLM に無い
    （見出し行の抜け。未確認では見つからない）。ragged_rows: 行ごとに列数が違う（空の列を詰めた疑い）。"""
    out: list[str] = []
    if orig:
        head = [w for c in orig[0] for w in _words(c) if len(w) >= 3 and re.search(r"[a-z]", w)]
        have = {w for r in vlm for c in r for w in _words(c)}
        if len(head) >= 3 and sum(1 for w in head if w not in have) / len(head) >= 0.5:
            out.append("header_missing")
    if len({len(r) for r in vlm}) > 1:
        out.append("ragged_rows")
    return out


def verify_cells(rows: list[list[str]], page_text: str) -> list[list[int]]:
    """VLM の表のうち、ページの文字に出てこないセルの [行, 列]。空のセル・1 文字以下の記号は数えない。"""
    haystack = _norm(page_text)
    words = {_norm(w) for w in re.split(r"\s+", page_text) if w}
    bad: list[list[int]] = []
    for r, row in enumerate(rows):
        for c, cell in enumerate(row):
            text = str(cell or "").strip()
            if len(re.sub(r"[\W_]", "", text)) < 2 and not re.search(r"\d", text):
                continue
            n = _norm(text)
            if n in haystack:
                continue
            tokens = [t for t in re.split(r"\s+", text) if re.sub(r"[\W_]", "", t)]
            if tokens and all(_norm(t) in words or _norm(t) in haystack for t in tokens):
                continue
            bad.append([r, c])
    return bad


def vlm_permitted(admission, meta: dict | None = None) -> bool:
    """この文書の画像を VLM へ渡してよいか。判定は documents.allowed_for と入口（intake）の方針の値だけを読む。
    - ai_use=allowed で守る資料でない: 従来どおり（クラウドへ渡せる文書は渡してよい）。例外は access_gate.is_public_us_gov_standard。
    - ai_use=local_only（買った本・ライセンス不明の論文・機密の特許の公報。2026-12-04 利用者の決定）: 本文を保存してよいときだけ、
      **手元の VLM にだけ**渡す。行き先が手元のモデルだけであることは pdf_ingest.vlm_ask が保証する（require_local_target・local_only=True）。
    - ai_use=prohibited（購入した規格）・本文を保存できない文書: どの段でも渡さない。
    meta は取り込みの呼び出し元の meta（license_input を含む。入口の meta には判定結果しか無いので、米国政府の例外の確認に使う）。"""
    if not admission.store_fulltext:
        return False
    if admission.use is not None and not admission.use["local_vlm"]:      # 資料の区分の表の「手元の VLM で図表を読む」が切の行
        return False
    if admission.ai_use == "local_only":
        return True
    policy = admission.policy or {}
    if policy.get("protected", True) or admission.ai_use != "allowed":
        return False
    doc = {"ai_use": admission.ai_use, "sensitivity": admission.sensitivity, "collection": admission.collection,
           "shard": admission.shard, "policy": policy, "meta": {**(meta or {}), **(admission.meta or {})}}
    return _doc_permitted(doc)


def vlm_permitted_doc(doc: dict) -> bool:
    """登録済みの文書（documents.get_document の戻り）の画像を VLM へ渡してよいか。vlm_permitted と同じ規則。
    方針（meta.policy）の無い古い文書は読み替えず断る（安全側）。"""
    policy = (doc.get("meta") or {}).get("policy")
    if not isinstance(policy, dict) or policy.get("store_fulltext") is not True:
        return False
    from app.knowledge import access_gate

    if not access_gate.processing_of(doc)["local_vlm"]:      # 資料の区分の表の「手元の VLM で図表を読む」が切の行
        return False
    if doc.get("ai_use") == "local_only":
        return True                      # 手元の VLM だけ（vlm_ask が行き先を保証する）
    if policy.get("protected", True) or doc.get("ai_use") != "allowed":
        return False
    shard = str(doc.get("shard") or "")
    return _doc_permitted({"ai_use": doc["ai_use"], "sensitivity": doc.get("sensitivity"), "collection": doc.get("collection"),
                           "shard": shard, "policy": policy, "meta": doc.get("meta") or {}})


def _doc_permitted(doc: dict) -> bool:
    from app.knowledge import documents, protection
    from app.knowledge import access_gate

    if access_gate.allowed(doc, "cloud", bound=[doc.get("collection")]):
        return True
    return access_gate.is_public_us_gov_standard(doc)


def passage(vlm: dict, page: int) -> str:
    """検索の断片の本文（未確認のセルには印）。"""
    unconfirmed = {tuple(x) for x in vlm.get("unconfirmed", [])}
    rows = [[(c + UNCONFIRMED if (r, i) in unconfirmed else c) for i, c in enumerate(row)]
            for r, row in enumerate(vlm["rows"])]
    from app.knowledge import docextract

    title = (vlm.get("title") or "").strip()
    note = "・見出し行の抜けの疑い" if "header_missing" in vlm.get("warnings", []) else ""
    if vlm.get("missing_rows"):
        note += f"・文字層にある数値の行が {len(vlm['missing_rows'])} 行表に入っていない（未確認）"
    if "disagree_with_machine" in vlm.get("warnings", []):
        note += "・機械の読みと食い違うセルあり（両案を版として残してある）"
    if vlm.get("source") == "text_grid":
        return (f"{title}\n" if title else "") + f"（p.{page} の表・文字の座標から格子を組んで読み取り・ページの文字に出ないセルに印{note}）\n" + docextract.table_markdown(rows)
    return (f"{title}\n" if title else "") + f"（p.{page} の表・画像から VLM が読み取り・モデルの推論で未確認の値あり{note}）\n" \
        + docextract.table_markdown(rows)


# ---------------------------------------------------------------- 画像と VLM

def _png(img) -> bytes:
    """PNG にする（どちらの圧縮でも画素は同じ）。optimize=True は 2 倍以上遅く、小さくなるのは数 % なので、
    上限を超えそうなときだけ使う（取り込み全体の約 1 割がここだった・2026-12-26）。"""
    out = io.BytesIO()
    img.save(out, "PNG")
    if out.tell() > pdf_ingest.MAX_IMAGE_BYTES:
        out = io.BytesIO()
        img.save(out, "PNG", optimize=True)
    return out.getvalue()


def render_region(pdf_path: Path, page: int, bbox: list[float] | None, dpi: int = VLM_DPI) -> bytes:
    """ページ（または範囲 bbox = PDF の点・左上原点）を PNG にする。長辺 MAX_SIDE_PX で打ち切る。"""
    import pypdfium2

    from app.knowledge.pdfium_guard import PDFIUM_LOCK

    with PDFIUM_LOCK:  # pdfium はスレッド安全でない（pdfium_guard）。切り抜き・縮小・符号化はロックの外
        pdf = pypdfium2.PdfDocument(pdfium_input(pdf_path))
        try:
            pg = pdf[page - 1]
            width, height = pg.get_size()
            scale = dpi / 72
            img = pg.render(scale=scale).to_pil().convert("RGB")
        finally:
            pdf.close()
    if bbox:
        pad = 6
        x0, y0, x1, y1 = (max(bbox[0] - pad, 0), max(bbox[1] - pad, 0), min(bbox[2] + pad, width),
                          min(bbox[3] + pad, height))
        img = img.crop((int(x0 * scale), int(y0 * scale), int(x1 * scale), int(y1 * scale)))
    if max(img.size) > MAX_SIDE_PX:
        ratio = MAX_SIDE_PX / max(img.size)
        img = img.resize((int(img.width * ratio), int(img.height * ratio)))
    data = _png(img)
    while len(data) > pdf_ingest.MAX_IMAGE_BYTES and max(img.size) > 600:
        img = img.resize((int(img.width * 0.8), int(img.height * 0.8)))
        data = _png(img)
    return data


def parse_tables(answer: str) -> list[dict]:
    """VLM の答えから表の JSON を取り出す（コードフェンス・前置き付きでも）。表ごとに {title, header_rows, rows}。"""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (answer or "").strip(), flags=re.M)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return []
    try:
        obj = json.loads(text[start:end + 1])
    except ValueError:
        return []
    items = obj.get("tables") if isinstance(obj.get("tables"), list) else [obj]
    out = []
    for item in items:
        rows = item.get("rows") if isinstance(item, dict) else None
        if not isinstance(rows, list):
            continue
        clean = [[("" if c is None else str(c)).strip() for c in r] for r in rows if isinstance(r, list)]
        clean = [r for r in clean if any(r)]
        if len(clean) >= 2 and max(len(r) for r in clean) >= 2:
            out.append({"title": str(item.get("title") or ""), "header_rows": int(item.get("header_rows") or 1)
                        if str(item.get("header_rows") or "1").isdigit() else 1, "rows": clean})
    return out


def parse_otsl(answer: str) -> list[dict]:
    """表専用 VLM の答え（OTSL: <fcel>文字<ecel><lcel>…<nl>）から表を取り出す。結合セルの継ぎ足し（lcel・ucel・xcel）は空にする。
    OTSL でなければ []（呼ぶ側が JSON の読みへ回す）。"""
    text = _OTSL_NOISE.sub("", answer or "")
    if not _OTSL_ANY.search(text):
        return []
    rows: list[list[str]] = []
    for line in text.split("<nl>"):
        parts = _OTSL_TAGS.split(line)
        cells, i = [], 1
        while i < len(parts):
            tag = parts[i]
            body = re.sub(r"\s+", " ", parts[i + 1]).strip() if i + 1 < len(parts) else ""
            cells.append(body if tag in ("<fcel>", "<ched>", "<rhed>", "<srow>") else "")
            i += 2
        if cells:
            rows.append(cells)
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
        return [{"title": "", "header_rows": 1, "rows": rows}]
    return []


# ---------------------------------------------------------------- 描画（CPU のプロセスに分ける）

_RENDER_POOL = None


def _render_pool(workers: int):
    global _RENDER_POOL
    if _RENDER_POOL is None:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor

        _RENDER_POOL = ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn"))
    return _RENDER_POOL


def shutdown_render_pool() -> None:
    global _RENDER_POOL
    if _RENDER_POOL is not None:
        _RENDER_POOL.shutdown(wait=False, cancel_futures=True)
        _RENDER_POOL = None


async def render_region_async(pdf_path: Path, page: int, bbox: list[float] | None) -> bytes:
    """render_region を CPU のプロセス（既定 2。reader/tiers.render_workers）で走らせる。0・プールが使えないときはスレッド。
    実測: 描画＋機械の抽出は 2 プロセスで VLM より 2 桁速い。"""
    import asyncio

    from app.knowledge.reader import tiers

    workers = tiers.render_workers()
    if workers > 0:
        try:
            return await asyncio.get_running_loop().run_in_executor(_render_pool(workers), render_region, pdf_path, page, bbox)
        except Exception as exc:  # noqa: BLE001 - プロセスが使えない・落ちたらスレッドで続ける
            logger.warning("描画のプロセスが使えないためスレッドで続けます: %s", exc)
            shutdown_render_pool()
    return await asyncio.to_thread(render_region, pdf_path, page, bbox)


async def read_table(pdf_path: Path, page: int, bbox: list[float] | None, page_text: str, job=None,
                     orig_rows: list[list[str]] | None = None, note: dict | None = None) -> list[dict] | None:
    """範囲を画像にして VLM で読み、検証した表（複数のことがある）を返す。VLM が答えたが表が無ければ []、VLM が使えなければ None。"""
    import asyncio

    png = await render_region_async(pdf_path, page, bbox)
    # 表の読み取り専用の VLM（登録があれば）→ 無い・落ちているときは今の vision。道は vlm_ask の 1 本（role="table"）
    answer, model = await pdf_ingest.vlm_ask(TABLE_PROMPT, png, job, max_tokens=4096, role="table", role_prompt=TABLE_OTSL_PROMPT)
    if not answer:
        return None
    from app.knowledge.reader import classify

    parsed = parse_otsl(answer)
    if parsed:
        cls = None                                 # OTSL の専用モデルは分類を返さない（表として読む）
    else:
        cls = classify.parse_classification(answer)
        parsed = parse_tables(answer)
    if note is not None and cls:
        note["classification"] = cls              # 読んだ VLM が付けた分類（block.classification へ）
    if cls and cls["kind"] in classify.NOT_TABLE:
        return []                                  # 表ではない（流れ図・グラフ・写真・文章）。表として扱わない
    out = []
    words = None
    for t in parsed:
        bad = verify_cells(t["rows"], page_text)
        cells = sum(1 for r in t["rows"] for c in r if c.strip())
        warnings = table_warnings(orig_rows, t["rows"])
        missing: list[str] = []
        if bbox is not None:
            from app.knowledge.reader import dg_words, tables as reader_tables      # 行数の照合（文字層の数値の行が全部入っているか）

            words = words if words is not None else await asyncio.to_thread(dg_words, pdf_path, page)
            missing = reader_tables.missing_numeric_rows(t["rows"], words, bbox)
            if missing:
                warnings = [*warnings, "rows_missing"]
        width = max(len(r) for r in t["rows"])
        rows = [r + [""] * (width - len(r)) for r in t["rows"]]      # 列数を揃える（ずれた行は ragged_rows の警告で残す）
        out.append({**t, "rows": rows, "source": "vlm", "model": model, "page": page, "bbox": bbox, "dpi": VLM_DPI,
                    "cells": cells, "unconfirmed": bad, "warnings": warnings, **({"missing_rows": missing} if missing else {})})
    return out


def _targets(entry: dict, text: str, all_tables: bool = False) -> tuple[list[tuple[dict | None, list[float] | None]], dict]:
    """1 ページの読み直し対象（(塊, 範囲)。範囲 None はページ全体）と、除いた数 {"figure": 図の誤検出}。"""
    out: list[tuple[dict | None, list[float] | None]] = []
    skipped = {"figure": 0}
    for b in entry["blocks"]:
        if b["t"] != "table" or b.get("vlm_only") or b.get("not_table"):
            continue                      # 表でないと分類されたもの（グラフの罫線・流れ図の箱）は表として読み直さない
        issues = structure_issues(b["rows"], text, b.get("cell_lines", 0))
        if not issues and not all_tables:
            continue                      # 高品質以上（all_tables）は崩れていない表も機械と VLM で突き合わせる
        if figure_like(b["rows"]):
            skipped["figure"] += 1
            continue
        b["issues"] = issues
        out.append((b, b["bbox"]))
    has_table = any(b["t"] == "table" for b in entry["blocks"])
    if not out and caption_without_table(text, entry["blocks"]):
        out.append((None, None))
    elif not out and not has_table and entry.get("method") == "ocr" and not skipped["figure"]:
        out.append((None, None))         # スキャンだけのページ（表も見出しも拾えない）はページ全体を VLM に渡す。表が無ければ何もしない
    return out, skipped


async def refine_pages(pdf_path: Path, pages: list[dict], texts: dict[int, str], *, budget: int, job=None, vlm_ok: bool = True, tier=None, concurrency: int = 1) -> dict:
    """塊のレイアウトのページ（docextract.extract の pages）を見て、読めない表を読み直し、block["vlm"] に足す。
    読み方は reader.tables の方法（layout・text_grid・vlm）から、点数（正解が無くても測れる基準）で選ぶ。VLM は他の方法が基準に届かないときだけ
    （vlm_ok が False＝画像を渡せない文書は文字の座標の方法だけ）。budget: 残りの VLM への問い合わせの数。
    tier（reader/tiers.py の Tier）: compare が真（高品質以上）なら、崩れていない表も含め全件を機械と VLM の両方で読み、セルを突き合わせる
    （一致は確定・食い違いは block.versions に両案を残して印）。fast（vlm_scope=none）は呼ぶ側が vlm_ok=False にする。
    直せなかった表（どの方法も基準に届かない）は block["giveup"] に理由を付ける（画像で残すのは reader/giveup.py）。
    戻り値は集計 {"asked", "tables", "pages", "cells", "unconfirmed", "model", "skipped", "same", "figure", "scan_pages", "warnings", "rules", "grid"}。"""
    from app.knowledge.reader import classify, tables as reader_tables

    stat = {"tables": 0, "pages": [], "cells": 0, "unconfirmed": 0, "model": "", "skipped": 0, "unavailable": False,
            "asked": 0, "same": 0, "figure": 0, "scan_pages": 0, "warnings": 0, "rules": RULES_VERSION, "grid": 0,
            "compared": 0, "confirmed": 0, "disagree": 0, "giveup": 0}
    compare = bool(tier is not None and tier.compare)
    no_vlm_why = "tier_fast" if (tier is not None and tier.vlm_scope == "none") else "vlm_not_permitted"
    stat["rescued"] = reader_tables.rescue_inner_tables(pdf_path, pages, texts)       # グラフの罫線と見たものの中の数値の表を取り戻す
    stat["errors"] = 0
    stat["concurrency"] = max(1, int(concurrency or 1))
    sem = asyncio.Semaphore(stat["concurrency"])

    # 読みは「表・図 1 件ごと」に同時 N 本で先に走らせ（並列）、結果の取り込み（版・統計・block の更新）は _apply_reads が元の順に 1 件ずつ行う
    # （順序と結果の対応を崩さない）。1 件の失敗・中断はその件だけ記録し、全体は止めない。
    def start_read(entry, n, text, block, bbox):
        async def read_vlm():
            note: dict = {}
            got_ = await read_table(pdf_path, n, bbox, text, job, orig_rows=block["rows"] if block is not None else None, note=note)
            if got_ is None:
                stat["unavailable"] = True
                if block is not None:
                    block["_why"] = "vlm_unavailable"
            else:
                stat["asked"] += 1
                if note.get("classification") and block is not None:
                    classify.mark(block, note["classification"])        # VLM の分類（表でなければ not_table）
                    stat["misread"] = stat.get("misread", 0) + int(block.get("not_table", False))
            return got_

        async def run():
            async with sem:
                vlm_left = vlm_ok and stat["asked"] < budget            # 予算は開始の時点で見る（同時数の分だけ超えうる）
                if block is None:
                    return (await read_vlm() if vlm_left else None), vlm_left
                sel_ = await reader_tables.select(pdf_path, n, bbox, block, entry, text, vlm_ok=vlm_left, job=job, read_vlm=read_vlm,
                                                  flagged=tuple(block.get("flagged_methods") or ()), compare=compare)
                return sel_, vlm_left

        return asyncio.create_task(run())

    plan = []
    for entry in pages:
        n = entry["n"]
        text = texts.get(n, "")
        targets, skipped = _targets(entry, text, all_tables=compare)
        stat["figure"] += skipped["figure"]
        plan.append((entry, n, text, targets, [start_read(entry, n, text, block, bbox) for block, bbox in targets]))
    try:
        await _apply_reads(plan, stat, compare, vlm_ok, no_vlm_why)
    finally:
        for *_rest, tasks in plan:
            for t in tasks:
                if not t.done():
                    t.cancel()
    return stat


async def _apply_reads(plan, stat: dict, compare: bool, vlm_ok: bool, no_vlm_why: str) -> None:
    """読み終えた結果を、ページ・表の元の順に block へ取り込む（refine_pages の後半）。"""
    import asyncio

    for entry, n, text, targets, tasks in plan:
        for (block, bbox), task in zip(targets, tasks):
            try:
                outcome, vlm_left = await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if task.cancelled() and not (current is not None and current.cancelling()):      # この 1 件だけ中断された。全体の中断（cancelling）は上へ通す
                    stat["errors"] += 1
                    if block is not None:
                        block["_why"] = "cancelled"
                    continue
                raise
            except Exception as exc:  # noqa: BLE001 - 1 件の失敗で取り込み全体を止めない（その件だけ断念の理由に残す）
                logger.warning("表の読み取りに失敗しました（p.%s）: %s", n, exc)
                stat["errors"] += 1
                if block is not None:
                    block["_why"] = "read_error"
                continue
            sel = outcome if block is not None else None
            if block is not None:
                if sel is None:
                    continue
                block["methods"] = {"chosen": sel["chosen"], "methods": {k: {kk: vv for kk, vv in v.items() if kk != "checks"} for k, v in sel["methods"].items()},
                                    "reason": sel["reason"], "score": round(sel["score"], 3), "confirmed": sel["confirmed"]}
                vlm_got = (sel.get("results") or {}).get("vlm") if compare else None
                got_from_compare = None
                if vlm_got:
                    from app.knowledge.reader import tiers as reader_tiers

                    import time as _t

                    stat["compared"] += 1
                    rec = reader_tiers.reconcile(block["rows"], vlm_got[0]["rows"], text)
                    block["compare"] = rec
                    if rec["status"] == "confirmed":
                        stat["confirmed"] += 1       # 一致: 機械の読みを確定（VLM の読みは重ねて載せない）
                        block["_same"] = True
                        continue
                    stat["disagree"] += 1            # 食い違い: どちらも捨てず、版に両案を残して印を付ける（自動の版。手の直しとは区別）
                    vlm_t = {**vlm_got[0], "warnings": [*vlm_got[0].get("warnings", []), "disagree_with_machine"]}
                    vlm_got = [vlm_t, *vlm_got[1:]]
                    shown_vlm = sel["chosen"] == "vlm"
                    block["versions"] = [
                        {"id": "v0", "method": "ingest", "at": int(_t.time()), "score": None, "result": None, "reason": "機械の読み（取り込みのとき）", "auto": True},
                        {"id": "v1", "method": "vlm", "at": int(_t.time()), "score": (sel["methods"].get("vlm") or {}).get("score"), "result": vlm_t,
                         "reason": f"VLM の読み（機械と食い違い・一致率 {rec['agreement']:.2f}）", "auto": True}]
                    block["current"] = "v1" if shown_vlm else "v0"
                    stat["pages"].append(n)
                    if not shown_vlm:
                        block["_same"] = True        # 機械の読みを表示に残す（断念ではない）
                        continue                     # 点数の高い機械の読みを表示に残し、VLM の読みは版（採れる）として持つ
                    got_from_compare = vlm_got
                if got_from_compare is None and sel["chosen"] == "text_grid":
                    rows = sel["result"]
                    if same_as_original(block["rows"], rows):
                        stat["same"] += 1
                        continue
                    bad = verify_cells(rows, text)
                    width = max(len(r) for r in rows)
                    rows = [r + [""] * (width - len(r)) for r in rows]
                    block["vlm"] = {"title": "", "header_rows": 1, "rows": rows, "source": "text_grid", "model": "", "page": n, "bbox": bbox,
                                    "dpi": 0, "cells": sum(1 for r in rows for c in r if c.strip()), "unconfirmed": bad,
                                    "warnings": table_warnings(block["rows"], rows)}
                    stat["tables"] += 1
                    stat["grid"] += 1
                    stat["pages"].append(n)
                    stat["cells"] += block["vlm"]["cells"]
                    stat["unconfirmed"] += len(bad)
                    continue
                if got_from_compare is not None:
                    got = got_from_compare
                elif sel["chosen"] != "vlm":
                    if not vlm_left and vlm_ok:
                        stat["skipped"] += 1
                        block["_why"] = "budget"
                    continue
                else:
                    got = sel["result"]
            else:
                if not vlm_left:
                    stat["skipped"] += 1
                    continue
                got = outcome
            if got is None:
                continue
            if not got:
                continue                      # VLM は答えたが表が無かった（見出しの言及・図のページ）。何もしない
            stat["tables"] += 1
            if block is None and entry.get("method") == "ocr":
                stat["scan_pages"] += 1
            if block is not None and len(got) == 1 and "compare" not in block and same_as_original(block["rows"], got[0]["rows"]):
                stat["same"] += 1             # 元の抽出で足りている。元を残す
                block["_same"] = True
                continue
            stat["pages"].append(n)
            for t in got:
                stat["cells"] += t["cells"]
                stat["unconfirmed"] += len(t["unconfirmed"])
                stat["warnings"] += len(t.get("warnings", []))
                stat["model"] = t["model"]
            if block is not None:
                block["vlm"] = got[0]
                for extra in got[1:]:
                    entry["blocks"].append({"t": "table", "bbox": bbox, "id": f"{block['id']}v{len(entry['blocks'])}",
                                            "rows": extra["rows"], "size": 0, "vlm": extra, "vlm_only": True})
            else:
                for i, t in enumerate(got):
                    entry["blocks"].append({"t": "table", "bbox": [0, 0, entry["w"], entry["h"]],
                                            "id": f"v{n}_{i + 1}", "rows": t["rows"], "size": 0, "vlm": t, "vlm_only": True})
        for block, _bbox in targets:
            if block is None:
                continue
            same = block.pop("_same", False)
            why = block.pop("_why", "")
            if block.get("vlm") or same or block.get("not_table") or (block.get("methods") or {}).get("confirmed"):
                continue                      # 読めた（VLM・格子・元の抽出が基準に届いた）か、表ではなかった
            block["giveup"] = {"reason": why or (no_vlm_why if not vlm_ok else "low_score")}
            stat["giveup"] += 1
