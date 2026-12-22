"""Mac で、poppler（pdfinfo・pdftotext・pdftoppm・pdfimages）と tesseract の代わりをする小さな道具。

macOS にはどちらも入っておらず、PDF の添付・知識の取り込み・OCR が全部止まっていた。PDF は同梱の pypdfium2、文字の
読み取りは OS の Vision（osascript から呼ぶ）で、AONEXIS が使う引数だけに同じ形で答える。macos_tools/ のリンクから別の
プロセスで動くので、壊れた PDF で落ちてもサーバーは落ちない。Homebrew の本物があれば、PATH の順で本物が使われる。
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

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
  const lines = [], results = request.results;
  for (let i = 0; i < results.count; i++) {
    const best = results.objectAtIndex(i).topCandidates(1).objectAtIndex(0), text = ObjC.unwrap(best.string), words = [];
    for (const m of text.matchAll(/\\S+/g)) {
      const b = best.boundingBoxForRangeError($.NSMakeRange(m.index, m[0].length), $()).boundingBox;
      words.push([m[0], b.origin.x, b.origin.y, b.size.width, b.size.height]);
    }
    lines.push({text: text, confidence: best.confidence, words: words});
  }
  return JSON.stringify(lines);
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


def pdftotext(argv: list[str]) -> None:
    """読み順の文字。ページの終わりは改ページ（\\f）。-layout の桁そろえはしない（段組みも読み順で出るので、つなぎ直しが要らない）。"""
    opts, rest = options(argv, {"-f", "-l", "-enc"})
    pdf = document(rest[0])
    for index in span(opts, len(pdf)):
        text = pdf[index].get_textpage().get_text_bounded().replace("\r\n", "\n")
        sys.stdout.write(text.rstrip() + "\n\f")


def pdftoppm(argv: list[str]) -> None:
    opts, rest = options(argv, {"-f", "-l", "-r", "-scale-to"})
    pdf = document(rest[0])
    digits = len(str(len(pdf)))
    for index in span(opts, len(pdf)):
        page = pdf[index]
        scale = int(opts["-scale-to"]) / max(page.get_size()) if "-scale-to" in opts else float(opts.get("-r", 150)) / 72
        name = f"{rest[1]}.png" if "-singlefile" in opts else f"{rest[1]}-{index + 1:0{digits}d}.png"
        page.render(scale=scale).to_pil().convert("RGB").save(name)


def pdfimages(argv: list[str]) -> None:
    import pypdfium2.raw as raw

    opts, rest = options(argv, {"-f", "-l"})
    pdf = document(rest[0])
    number = 0
    if "-list" in opts:
        print("page   num  type   width height\n" + "-" * 32)
    for index in span(opts, len(pdf)):
        for item in pdf[index].get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE]):
            if "-list" in opts:
                width, height = item.get_px_size()
                print(f"{index + 1:4d} {number:5d} image {width:6d} {height:6d}")
            else:
                item.get_bitmap().to_pil().convert("RGB").save(f"{rest[1]}-{index + 1:03d}-{number:03d}.png")
            number += 1


def tesseract(argv: list[str]) -> None:
    opts, rest = options(argv, {"-l", "--psm"})
    codes = opts.get("-l", "jpn+eng").split("+")
    unknown = [code for code in codes if code not in LANGUAGES]
    if unknown:
        raise ToolError(f"この Mac では読めない言語です: {', '.join(unknown)}")
    image = Path(rest[0]).resolve()
    done = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", "-e", VISION, str(image), ",".join(LANGUAGES[c] for c in codes)],
                          capture_output=True, text=True, timeout=110, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise ToolError(f"画像の文字を読めませんでした: {done.stderr.strip()[-200:]}")
    lines = json.loads(done.stdout)
    if "tsv" not in rest[2:]:
        sys.stdout.write("".join(line["text"] + "\n" for line in lines) + "\f")
        return
    from PIL import Image

    with Image.open(image) as opened:
        width, height = opened.size
    print("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext")
    for block, line in enumerate(lines, 1):
        for number, (text, x, y, w, h) in enumerate(line["words"], 1):       # Vision は左下が原点・0〜1
            box = (x * width, (1 - y - h) * height, w * width, h * height)
            print("\t".join(["5", "1", str(block), "1", "1", str(number), *(str(max(0, round(v))) for v in box),
                             str(line["confidence"] * 100), text]))


TOOLS = {tool.__name__: tool for tool in (pdfinfo, pdftotext, pdftoppm, pdfimages, tesseract)}


def main() -> int:
    try:
        TOOLS[sys.argv[1]](sys.argv[2:])
    except (ToolError, OSError, ValueError, IndexError, KeyError, subprocess.TimeoutExpired) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
