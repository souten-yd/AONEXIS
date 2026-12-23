"""Mac で、poppler（pdfinfo・pdftotext・pdftoppm・pdfimages）と tesseract の代わりをする小さな道具。

macOS にはどちらも入っておらず、PDF の添付・知識の取り込み・OCR が全部止まっていた。PDF は同梱の pypdfium2、文字の
読み取りは OS の Vision（osascript から呼ぶ）で、AONEXIS が使う引数だけに同じ形で答える。macos_tools/ のリンクから別の
プロセスで動くので、壊れた PDF で落ちてもサーバーは落ちない。Homebrew の本物があれば、PATH の順で本物が使われる。
"""
from __future__ import annotations

import ctypes
import heapq
import itertools
import os
import signal
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

MAX_PIXELS = 50_000_000      # 1 ページを描く大きさの上限。大判の紙を指定の細かさで描くと、メモリを 1GB 以上使う
OCR_SECONDS = 110            # 呼ぶ側の時間切れより短くする
MAX_COLUMN = 1000            # -layout の桁の上限。字の幅が 0 に近い PDF で、空白だけの長い行を作らない
WORD_GAP = 0.7               # 同じ行で、これより離れた文字（字の大きさの何倍か）は別の段・別の升とみなす

CJK = ("ja-JP", "zh-Hans", "zh-Hant", "ko-KR")
LANGUAGES = {"jpn": "ja-JP", "jpn_vert": "ja-JP", "eng": "en-US", "chi_sim": "zh-Hans", "chi_tra": "zh-Hant", "kor": "ko-KR",
             "fra": "fr-FR", "deu": "de-DE", "spa": "es-ES", "ita": "it-IT", "por": "pt-BR", "rus": "ru-RU"}
VISION = """
ObjC.import("Foundation"); ObjC.import("Vision");
function run(argv) {
  const request = $.VNRecognizeTextRequest.alloc.init, error = $();
  request.recognitionLevel = 0; request.usesLanguageCorrection = true;
  request.recognitionLanguages = $(argv[1].split(","));
  const handler = $.VNImageRequestHandler.alloc.initWithURLOptions($.NSURL.fileURLWithPath(argv[0]), $());
  if (!handler.performRequestsError($([request]), error)) throw new Error(ObjC.unwrap(error.localizedDescription));
  const width = Number(argv[2]), height = Number(argv[3]), tsv = argv[4] === "tsv", results = request.results;
  let out = tsv ? "level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n" : "";
  for (let i = 0; i < results.count; i++) {
    const best = results.objectAtIndex(i).topCandidates(1).objectAtIndex(0), text = ObjC.unwrap(best.string);
    if (!tsv) { out += text + "\\n"; continue; }
    let number = 0;
    for (const m of text.matchAll(/\\S+/g)) {                       // Vision は左下が原点・0〜1
      const b = best.boundingBoxForRangeError($.NSMakeRange(m.index, m[0].length), $()).boundingBox;
      const box = [b.origin.x * width, (1 - b.origin.y - b.size.height) * height, b.size.width * width, b.size.height * height];
      out += [5, 1, i + 1, 1, 1, ++number, ...box.map(v => Math.max(0, Math.round(v))), best.confidence * 100, m[0]].join("\\t") + "\\n";
    }
  }
  $.NSFileHandle.fileHandleWithStandardOutput.writeData($(tsv ? out : out + "\\f").dataUsingEncoding(4));
}
"""


class ToolError(Exception):
    pass


def options(argv: list[str], valued: set[str]) -> tuple[dict[str, str], list[str]]:
    """(オプション, 残り)。valued は値を 1 つ取るもの。"""
    found: dict[str, str] = {}
    rest: list[str] = []
    items = iter(argv)
    for item in items:
        if item in valued:
            found[item] = next(items, "")
        elif item.startswith("-") and item != "-":
            found[item] = "1"
        else:
            rest.append(item)
    return found, rest


def document(path: str):
    import pypdfium2 as pdfium

    try:
        return pdfium.PdfDocument(path)
    except pdfium.PdfiumError as exc:
        raise ToolError("Incorrect password" if "assword" in str(exc) else f"PDF を開けません: {exc}") from exc


def span(opts: dict[str, str], total: int) -> range:
    """-f・-l の範囲（0 始まり）。"""
    return range(max(1, int(opts.get("-f", 1))) - 1, min(total, int(opts.get("-l", total))))


def pdfinfo(argv: list[str]) -> None:
    print(f"Pages:           {len(document(options(argv, set())[1][0]))}")


def pages(pdf, opts: dict[str, str]):
    """(番号, ページ) を順に返す。壊れていて開けないページは、番号だけ返す（1 ページのために残りを捨てない）。"""
    from pypdfium2 import PdfiumError

    for index in span(opts, len(pdf)):
        try:
            page = pdf[index]
        except PdfiumError as exc:
            print(f"{index + 1} ページ目を読めません: {exc}", file=sys.stderr)
            page = None
        yield index, page


def page_text(page, layout: bool) -> str:
    from pypdfium2 import PdfiumError

    try:
        textpage = page.get_textpage()
        parts = [(turned, text_rows(runs)) for turned, runs in text_runs(textpage, page.get_bbox())]
        if parts and layout:
            text = "\n".join(columns_kept(rows) for _, rows in parts)
        elif parts and (parts[0][0] or any(gutter(rows) is not None for _, rows in parts)):
            text = "\n".join(joined(row).text for _, rows in parts for row in reading_order(rows))
        else:
            text = textpage.get_text_bounded().replace("\r\n", "\n")
    except PdfiumError as exc:
        print(f"文字を読めないページがあります: {exc}", file=sys.stderr)
        return ""
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").rstrip()


def pdftotext(argv: list[str]) -> None:
    """ページの終わりは改ページ（\\f。読めないページでも出す）。-layout は桁の空きを残し、無ければ読み順（左の段 → 右の段）。"""
    opts, rest = options(argv, {"-f", "-l", "-enc"})
    pdf, target = document(rest[0]), rest[1]
    text = "".join((page_text(page, "-layout" in opts) if page else "") + "\n\f" for _, page in pages(pdf, opts))
    if target == "-":
        sys.stdout.write(text)
    else:
        Path(target).write_text(text, "utf-8")


def pdftoppm(argv: list[str]) -> None:
    from pypdfium2 import PdfiumError

    opts, rest = options(argv, {"-f", "-l", "-r", "-scale-to"})
    pdf = document(rest[0])
    digits, made = len(str(len(pdf))), 0
    for index, page in pages(pdf, opts):
        if page is None:
            continue
        width, height = page.get_size()
        if not width * height:       # CropBox が紙の外にあるなど
            print(f"{index + 1} ページ目は大きさがありません", file=sys.stderr)
            continue
        scale = int(opts["-scale-to"]) / max(width, height) if "-scale-to" in opts else float(opts.get("-r", 150)) / 72
        scale = min(scale, (MAX_PIXELS / (width * height)) ** 0.5)
        try:
            image = page.render(scale=scale).to_pil()
        except PdfiumError as exc:
            print(f"{index + 1} ページ目を描けません: {exc}", file=sys.stderr)
            continue
        image.save(f"{rest[1]}.png" if "-singlefile" in opts else f"{rest[1]}-{index + 1:0{digits}d}.png")
        made += 1
    if not made:
        raise ToolError("描けるページがありません")


def pdfimages(argv: list[str]) -> None:
    import pypdfium2.raw as raw
    from pypdfium2 import PdfiumError

    opts, rest = options(argv, {"-f", "-l"})
    pdf = document(rest[0])
    number = -1
    if "-list" in opts:
        print("page   num  type   width height\n" + "-" * 32)
    for index, page in pages(pdf, opts):
        try:
            items = list(page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE])) if page else []
        except PdfiumError as exc:
            print(f"{index + 1} ページ目の絵を探せません: {exc}", file=sys.stderr)
            items = []
        for item in items:
            number += 1
            try:
                if "-list" in opts:
                    width, height = item.get_px_size()
                    print(f"{index + 1:4d} {number:5d} image {width:6d} {height:6d}")
                else:
                    image = item.get_bitmap().to_pil().convert("RGB")
            except PdfiumError as exc:
                print(f"{index + 1} ページ目の絵を読めません: {exc}", file=sys.stderr)
                continue
            if "-list" not in opts:
                image.save(f"{rest[1]}-{index + 1:03d}-{number:03d}.png")


def tesseract(argv: list[str]) -> None:
    opts, rest = options(argv, {"-l", "--psm"})
    codes = opts.get("-l", "jpn+eng").split("+")
    unknown = [code for code in codes if code not in LANGUAGES]
    if unknown:
        raise ToolError(f"この Mac では読めない言語です: {', '.join(unknown)}")
    languages = sorted((LANGUAGES[code] for code in codes), key=lambda name: name not in CJK)      # Vision は英語が先だと日本語を読まない
    from PIL import Image

    image = Path(rest[0]).resolve()
    with Image.open(image) as opened:
        width, height = opened.size
    # 子にせず、このプロセスを osascript に置き換える。呼んだ側が時間切れで止めたときに、読み取りだけが残らない。alarm は置き換えた後も効く
    signal.alarm(OCR_SECONDS)
    os.execv("/usr/bin/osascript", ["osascript", "-l", "JavaScript", "-e", VISION, str(image), ",".join(languages),
                                    str(width), str(height), "tsv" if "tsv" in rest[2:] else "text"])


# ---- 文字の位置から、行と段を組み立てる ----

@dataclass
class Run:
    """同じ行で続いている文字。x は文字の進む向き、y はその左向き（正立した文字なら上）で、y は文字の下の線。"""

    text: str
    x0: float
    x1: float
    y: float
    size: float


def text_runs(textpage, bbox: tuple[float, float, float, float]) -> list[tuple[bool, list[Run]]]:
    """PDF の中の順のまま、続いている文字をまとめる。文字の向き（0・90・180・270 度）ごとに分け、正立の座標に直す。文字の多い向きが先。

    返すのは (回っているか, Run の並び)。紙（bbox）の外の文字は除く。縦書きが多いページは空（位置で並べ直さない）。"""
    import pypdfium2.raw as raw

    groups: dict[tuple[int, int], list[Run]] = {}
    before: dict[tuple[int, int], tuple[float, float]] = {}
    x, y, box, matrix = ctypes.c_double(), ctypes.c_double(), raw.FS_RECTF(), raw.FS_MATRIX()
    space, across, down = False, 0, 0
    for index in range(textpage.count_chars()):
        code = raw.FPDFText_GetUnicode(textpage, index)
        char = "-" if code in (0x2, 0xFFFE) else chr(code)         # 行の終わりのハイフンは特別な番号で来る
        if char.isspace() or char < " ":
            space = True
            continue
        if not (raw.FPDFText_GetCharOrigin(textpage, index, x, y) and raw.FPDFText_GetLooseCharBox(textpage, index, box)
                and bbox[0] <= x.value <= bbox[2] and bbox[1] <= y.value <= bbox[3]):
            continue
        raw.FPDFText_GetMatrix(textpage, index, matrix)
        size = raw.FPDFText_GetFontSize(textpage, index) * (matrix.c ** 2 + matrix.d ** 2) ** 0.5 or 1.0
        if abs(matrix.b) > abs(matrix.a):
            way = (0, 1 if matrix.b > 0 else -1)
            left = y.value * way[1]
            right = left + advance(textpage, index, code, size)      # GetLooseCharBox は横に進む文字の幅しか返さない
        else:
            way = (-1 if matrix.a < 0 else 1, 0)
            left, right = sorted((box.left * way[0], box.right * way[0]))
        base = y.value * way[0] - x.value * way[1]
        near = way in before and abs(base - before[way][1]) < 0.3 * size        # 1 つ前の文字と比べる（少し傾いた紙でも続く）
        if way in before:
            dx, dy = abs(left - before[way][0]), abs(base - before[way][1])
            across, down = across + (dy < 0.3 * size and dx < 3 * size), down + (dx < 0.3 * size and 0.3 * size < dy < 3 * size)
        before[way] = (left, base)
        runs = groups.setdefault(way, [])
        last = runs[-1] if runs else None
        if last and near and -size < left - last.x1 < WORD_GAP * size:
            # 空白の文字が無く、位置だけで語を分けている PDF がある。日本語は字の間が空くことがあるので除く
            last.text += (" " if space or (left - last.x1 > 0.15 * size and char < "\u2e80") else "") + char
            last.x0, last.x1 = min(last.x0, left), max(last.x1, right)
        else:
            runs.append(Run(char, left, right, base, size))
        space = False
    if down > across:
        return []
    return sorted(((way != (1, 0), runs) for way, runs in groups.items()), key=lambda group: -sum(len(run.text) for run in group[1]))


def advance(textpage, index: int, code: int, size: float) -> float:
    """文字 1 つで進む幅。フォントから分からなければ、字の大きさの半分。"""
    import pypdfium2.raw as raw

    width = ctypes.c_float()
    font = raw.FPDFTextObj_GetFont(raw.FPDFText_GetTextObject(textpage, index))
    return width.value if raw.FPDFFont_GetGlyphWidth(font, code, size, width) and width.value > 0 else size / 2


def text_rows(runs: list[Run]) -> list[list[Run]]:
    """上から順の行。同じ高さに並ぶ離れた文字（隣の段・表の升）は、1 つの行の別の Run になる。"""
    rows: list[list[Run]] = []
    for run in sorted(runs, key=lambda r: (-r.y, r.x0)):
        for row in reversed(rows[-8:]):
            # 段の間で行の高さが半行ずれていても 1 行にする。横で重なるなら次の行
            if row[0].y - run.y < 0.85 * min(run.size, row[0].size) and all(
                    run.x0 > r.x1 - 0.3 * r.size or run.x1 < r.x0 + 0.3 * r.size for r in row):
                row.append(run)
                break
        else:
            rows.append([run])
    for row in rows:
        row.sort(key=lambda r: r.x0)
        merged = row[:1]
        for run in row[1:]:
            last, gap = merged[-1], run.x0 - merged[-1].x1
            if gap < WORD_GAP * max(run.size, last.size):
                merged[-1] = joined([last, run])
            else:
                merged.append(run)
        row[:] = merged
    return rows


def joined(row: list[Run]) -> Run:
    text = row[0].text
    for before, run in zip(row, row[1:]):
        text += (" " if run.x0 - before.x1 > 0.15 * run.size else "") + run.text
    return Run(text, row[0].x0, row[-1].x1, row[0].y, row[0].size)


def columns_kept(rows: list[list[Run]]) -> str:
    """左にある文字の終わりより 2 桁以上右から始める。左の端がそろっている段は、どの行でも同じ桁から始まる。"""
    runs = sorted((run for row in rows for run in row), key=lambda r: r.x0)
    unit = statistics.median((r.x1 - r.x0) / len(r.text) for r in runs) or 1.0
    start, reach, edge = {}, 0, runs[0].x0
    ended: list[tuple[float, int]] = []          # (右の端, 終わりの桁)。始まりの位置を越えた物だけ reach に入れる
    while runs:
        # 左の端がそろう物は 1 つの列。中の細い文字（I・1 など）の終わりで、同じ列の次の行を右へ押さない
        first = runs[0]
        column = list(itertools.takewhile(lambda r: r.x0 <= first.x0 + 0.3 * first.size, runs))
        runs = runs[len(column):]
        while ended and ended[0][0] <= first.x0 + 0.3 * first.size:
            reach = max(reach, heapq.heappop(ended)[1] + 2)
        for run in column:
            start[id(run)] = min(MAX_COLUMN, max(reach, round((first.x0 - edge) / unit)))
            heapq.heappush(ended, (run.x1, start[id(run)] + len(run.text)))
    lines = []
    for row in rows:
        line = ""
        for run in row:
            line = line.ljust(max(start[id(run)], len(line) + 1 if line else 0)) + run.text
        lines.append(line)
    return "\n".join(lines)


def gutter(rows: list[list[Run]]) -> float | None:
    """2 段組の溝の右の端。左右に 20 字以上ある行が 6 行以上そろい、またぐ行（通しの題名など）より多いときだけ。"""
    best, found = 0, None
    for x in sorted({round(run.x0, 1) for row in rows for run in row[1:]}):
        both = crossing = 0
        for row in rows:
            left, right = [r for r in row if r.x1 <= x], [r for r in row if r.x0 >= x - 1]
            crossing += len(left) + len(right) < len(row)
            both += len(left) + len(right) == len(row) and all(sum(len(r.text) for r in side) >= 20 for side in (left, right))
        if both >= 6 and both - crossing > best:
            best, found = both - crossing, x
    return found


def reading_order(rows: list[list[Run]]) -> list[list[Run]]:
    """溝をまたぐ行で上下に区切り、その間は左の段 → 右の段に並べる。"""
    x = gutter(rows)
    if x is None:
        return rows
    done: list[list[Run]] = []
    band: list[list[Run]] = []
    for row in [*rows, None]:
        if row is not None and all(r.x1 <= x or r.x0 >= x - 1 for r in row):
            band.append(row)
            continue
        for side in ([[r for r in b if r.x1 <= x] for b in band], [[r for r in b if r.x1 > x] for b in band]):
            done += reading_order([b for b in side if b])
        band = []
        if row is not None:
            done.append(row)
    return done


TOOLS = {tool.__name__: tool for tool in (pdfinfo, pdftotext, pdftoppm, pdfimages, tesseract)}


def main() -> int:
    try:
        TOOLS[sys.argv[1]](sys.argv[2:])
    except (ToolError, OSError, ValueError, IndexError, KeyError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
