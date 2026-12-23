"""Mac で PDF の取り込みと文字の読み取り（OCR）が、追加の導入なしで動くこと。

目的: poppler・tesseract の無い Mac でも、AONEXIS が使う呼び方のまま PDF の文字・ページの絵・埋め込みの絵・OCR が得られること。
根拠: 2026-12-23 の Mac の機能検証。PDF の登録が「pdfinfo がありません（sudo apt install …）」で必ず失敗していた。
対象: file:backend/app/platforms/macos_documents.py, file:backend/app/platforms/macos_tools/run, file:backend/app/platforms/macos.py
評価: 試験の中で作った PDF を、本番と同じ名前の道具として別プロセスで呼ぶ。Vision を使う OCR は Mac でだけ流す。
  Homebrew の本物があればそちらが先に見つかること、Linux の PATH が変わらないことも見る。
"""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.platforms import macos
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform
from tests.test_docextract import _pdf, _text

TOOLS = Path(macos.__file__).with_name("macos_tools")


def run(name: str, *args: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(TOOLS / name), *map(str, args)], capture_output=True, text=True, timeout=120,
                          env={"PATH": "/usr/bin:/bin", "AONEXIS_PYTHON": sys.executable})


@pytest.fixture()
def pdf(tmp_path):
    """絵だけの 2 ページの PDF（1 ページ目は 300x200、2 ページ目は 200x300）。"""
    pages = [Image.new("RGB", size, color) for size, color in (((300, 200), "white"), ((200, 300), "blue"))]
    path = tmp_path / "two.pdf"
    pages[0].save(path, save_all=True, append_images=pages[1:], resolution=72)
    return path


def test_every_name_is_an_executable_entry():
    """目的: 5 つの道具の名前で呼べること。根拠: 名前はリンクなので、写し方しだいで実行の印が落ちる。対象: macos_tools。評価: 全部を実行できる。"""
    for name in ("pdfinfo", "pdftotext", "pdftoppm", "pdfimages", "tesseract"):
        assert os.access(TOOLS / name, os.X_OK), name


def test_pages_and_pictures_come_out_in_the_names_the_app_reads(pdf, tmp_path):
    """目的: ページ数・ページの絵・埋め込みの絵が、AONEXIS の読む名前と形で出ること。根拠: 出力の名前が違うと取り込みは 0 件になる。
    対象: pdfinfo・pdftoppm・pdfimages。評価: 2 ページ、長辺の指定どおりの大きさ、2 枚の絵。"""
    assert "Pages:           2" in run("pdfinfo", pdf).stdout
    assert run("pdftoppm", "-png", "-f", 2, "-l", 2, "-singlefile", "-scale-to", 600, pdf, tmp_path / "one").returncode == 0
    with Image.open(tmp_path / "one.png") as image:
        assert max(image.size) == 600 and image.size[1] > image.size[0]
    assert run("pdftoppm", "-png", "-r", 72, pdf, tmp_path / "page").returncode == 0
    assert (tmp_path / "page-1.png").is_file() and (tmp_path / "page-2.png").is_file()
    assert len(run("pdfimages", "-list", pdf).stdout.strip().splitlines()) == 4          # 見出し 2 行と絵 2 枚
    assert run("pdfimages", "-png", pdf, tmp_path / "img").returncode == 0 and len(list(tmp_path.glob("img-*.png"))) == 2


def test_a_broken_pdf_is_an_error_not_an_empty_result(tmp_path):
    """目的: 読めない PDF を「文字なし」と取り違えないこと。根拠: 空の結果は、成功として登録されてしまう。対象: pdfinfo・pdftotext。評価: 終了コードが 0 でない。"""
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    assert run("pdfinfo", broken).returncode != 0 and run("pdftotext", broken, "-").returncode != 0


def test_one_broken_page_does_not_lose_the_others(tmp_path):
    """目的: 壊れたページが 1 つあっても、ほかのページの文字と絵が残ること。根拠: 取り込みは 50 ページずつ読むので、1 ページの失敗で 50 ページぶんが黙って空になっていた。
    対象: pdftotext・pdftoppm。評価: 3 ページのうち 2 ページ目だけ空で、改ページの数はページ数のまま。読めるページが無ければ失敗。"""
    good = _pdf([_text(60, 700, 12, f"body {n}") for n in (1, 2, 3)])
    second = [m.start() for m in re.finditer(rb"/Type /Page ", good)][1]
    path = tmp_path / "broken-page.pdf"
    path.write_bytes(good[:second] + b"/Type /Oops " + good[second + 12:])
    for layout in (["-layout"], []):
        done = run("pdftotext", *layout, path, "-")
        assert done.returncode == 0 and [page.strip() for page in done.stdout.split("\f")] == ["body 1", "", "body 3", ""]
    assert run("pdftoppm", "-png", "-r", 20, path, tmp_path / "p").returncode == 0
    assert sorted(file.name for file in tmp_path.glob("p-*.png")) == ["p-1.png", "p-3.png"]
    assert run("pdftoppm", "-png", "-r", 20, "-f", 2, "-l", 2, "-singlefile", path, tmp_path / "only").returncode != 0


def test_one_broken_picture_does_not_lose_the_others(tmp_path):
    """目的: 壊れた絵が 1 つあっても、ほかの絵が残ること。根拠: 1 枚の失敗で、その後ろの絵が全部無くなっていた。
    対象: pdfimages。評価: 3 枚のうち 2 枚目だけ無く、番号はずれない。"""
    pictures = [Image.effect_noise((200, 200), 60).convert("RGB") for _ in range(3)]
    buffer = io.BytesIO()
    pictures[0].save(buffer, "PDF", save_all=True, append_images=pictures[1:])
    data = bytearray(buffer.getvalue())
    second = [m.start() for m in re.finditer(rb"/DCTDecode", data)][1]
    start = data.index(b"stream", second) + 8
    data[start:start + 3000] = bytes(3000)
    path = tmp_path / "broken-picture.pdf"
    path.write_bytes(data)
    assert run("pdfimages", "-png", "-p", path, tmp_path / "i").returncode == 0
    assert sorted(file.name for file in tmp_path.glob("i-*.png")) == ["i-001-000.png", "i-003-002.png"]


def test_layout_keeps_columns_and_plain_text_follows_the_reading_order(tmp_path):
    """目的: 2 段組みの左右が 1 行につながらず、表の升も同じ桁にそろうこと。根拠: 位置を見ずに出していて、段の間の空きが消えていた。
    対象: pdftotext（-layout・なし）。評価: PDF の中の順がばらばら・右の段が半行ずれていても、右の段は同じ桁から始まり、-layout なしでは左の段が全部先に出る。"""
    left = [f"left column sentence number {n} here" for n in range(10)]
    right = [f"right column sentence number {n} here" for n in range(10)]
    ops = "".join(_text(320, 694 - n * 14, 10, b) + _text(60, 700 - n * 14, 10, a) for n, (a, b) in enumerate(zip(left, right)))
    table = "".join(_text(x, 700 - n * 14, 10, cell) for n, row in enumerate((("No", "Name", "Value"), ("1", "Voltage", "12"), ("23", "I", "4567")))
                    for x, cell in zip((60, 120, 300), row))
    path = tmp_path / "columns.pdf"
    path.write_bytes(_pdf([_text(60, 760, 16, "A title across both columns of this page") + ops, table]))
    columns, cells, _ = run("pdftotext", "-layout", path, "-").stdout.split("\f")
    lines = columns.splitlines()[1:]
    assert len(lines) == 10 and len({line.index("right") for line in lines}) == 1
    assert all(re.search(rf"number {n} here {{2,}}right", line) for n, line in enumerate(lines))
    rows = cells.splitlines()
    assert len({row.index(word) for row, word in zip(rows, ("Name", "Voltage", "I"))}) == 1
    assert len({row.index(word) for row, word in zip(rows, ("Value", "12", "4567"))}) == 1
    assert run("pdftotext", "-l", 1, path, "-").stdout.split("\f")[0].splitlines() == ["A title across both columns of this page", *left, *right]


TABLE = [("No", "Name", "Value"), ("1", "Voltage", "12.5"), ("23", "I", "4567"), ("4", "Power", "9")]


@pytest.mark.parametrize("turn,page", [(90, 90), (180, 180), (270, 270), (90, 0)])
def test_a_turned_table_reads_like_an_upright_one(tmp_path, turn, page):
    """目的: 横向きの表・逆さのページでも、値が行ごとに分かれること。根拠: 隣の行の値がくっつき、12.5 と 4567 が 1 つの数に見えていた。
    対象: pdftotext（-layout・なし）。評価: /Rotate 90・180・270 と、ページの指定なしで中身だけ横向きの表が、正立の表と同じ文字になる。"""
    matrix, place = {90: ("0 1 -1 0", lambda x, y: (y, x)), 180: ("-1 0 0 -1", lambda x, y: (595 - x, y)),
                     270: ("0 -1 1 0", lambda x, y: (595 - y, 842 - x))}[turn]
    upright = tmp_path / "upright.pdf"
    upright.write_bytes(_pdf(["".join(_text(x, 700 - 14 * n, 10, cell) for n, row in enumerate(TABLE) for x, cell in zip((60, 200, 400), row))]))
    ops = ""
    for n, row in enumerate(TABLE):
        for x, cell in zip((60, 200, 400), row):
            left, top = place(x, 60 + 14 * n)              # 見たときの左からと上からの位置 → 紙の座標
            ops += f"BT /F1 10 Tf {matrix} {left} {top} Tm ({cell}) Tj ET\n"
    path = tmp_path / "turned.pdf"
    path.write_bytes(_pdf([ops]).replace(b"/Type /Page /Parent", f"/Type /Page /Rotate {page} /Parent".encode()))
    shown = run("pdftotext", "-layout", path, "-").stdout
    assert [line.split() for line in shown.splitlines()[:4]] == [list(row) for row in TABLE]
    assert shown == run("pdftotext", "-layout", upright, "-").stdout
    assert [line.split() for line in run("pdftotext", path, "-").stdout.splitlines()[:4]] == [list(row) for row in TABLE]


def test_a_sideways_note_does_not_mix_into_the_lines(tmp_path):
    """目的: 余白の横向きの文字（受付の印など）が、本文の行に 1 字ずつ混ざらないこと。根拠: 行の頭に別の字や数字が付くと、値が変わって読める。
    対象: 文字の向きごとの分け方。評価: 本文の行はそのままで、横向きの文字は後ろに 1 行で出る。"""
    body = [f"line {n} value 1{n}" for n in range(16)]
    path = tmp_path / "note.pdf"
    path.write_bytes(_pdf(["BT /F1 10 Tf 0 1 -1 0 30 300 Tm (Received 2024) Tj ET\n"
                           + "".join(_text(60, 500 - 14 * n, 10, line) for n, line in enumerate(body))]))
    assert run("pdftotext", "-layout", path, "-").stdout.split("\f")[0].splitlines() == [*body, "Received 2024"]


def test_a_column_of_thin_letters_stays_straight(tmp_path):
    """目的: I・l・1 のような細い文字だけの列が、行ごとに右へずれないこと。根拠: 前の行の細い文字の終わりより右から始めていて、階段状になっていた。
    対象: columns_kept。評価: どの行でも、その列と右の列が同じ桁から始まる。"""
    path = tmp_path / "thin.pdf"
    path.write_bytes(_pdf(["".join(_text(x, 700 - 14 * n, 10, cell) for n in range(12)
                                   for x, cell in zip((60, 150, 170, 300), (f"item {n}", "I.|l"[n % 4], f"name {n}", str(n * 11))))]))
    lines = run("pdftotext", "-layout", path, "-").stdout.split("\f")[0].splitlines()
    assert len(lines) == 12 and len({line.index("name") for line in lines}) == 1
    assert len({re.search(r"[I.|l](?= +name)", line).start() for line in lines}) == 1


def test_a_page_without_a_size_is_skipped(tmp_path):
    """目的: 大きさの無いページ（切り抜きの枠が紙の外）があっても、後ろのページの絵が出ること。根拠: 0 で割って、そこで止まっていた。
    対象: pdftoppm。評価: 3 ページのうち 2 ページ目だけ無い。"""
    data = _pdf([_text(60, 700, 12, "body")] * 3)
    second = [m.start() for m in re.finditer(rb"/Type /Page ", data)][1]
    path = tmp_path / "outside.pdf"
    path.write_bytes(data[:second] + b"/CropBox [900 900 990 990] " + data[second:])
    assert run("pdftoppm", "-png", "-r", 20, path, tmp_path / "p").returncode == 0
    assert sorted(file.name for file in tmp_path.glob("p-*.png")) == ["p-1.png", "p-3.png"]


def test_vertical_text_is_not_cut_into_rows(tmp_path):
    """目的: 縦書きの文が、横の行に切り直されないこと。根拠: 位置で行を組むと、隣の列の文字が 1 行に並ぶ。対象: pdftotext -layout。評価: 列ごとに続いた文字で出る。"""
    ops = "".join(_text(500 - 20 * n, 780 - 13 * i, 12, char) for n, column in enumerate(("ABCDEFGHIJ", "KLMNOPQRST")) for i, char in enumerate(column))
    path = tmp_path / "vertical.pdf"
    path.write_bytes(_pdf([ops]))
    assert run("pdftotext", "-layout", path, "-").stdout.split() == ["ABCDEFGHIJ", "KLMNOPQRST"]


def test_text_goes_to_the_file_that_was_asked_for(pdf, tmp_path):
    """目的: 出力先を渡されたのに、作らずに成功しないこと。根拠: 標準出力へ書いて成功を返していた。対象: pdftotext。評価: ファイルができ、書けない場所なら失敗。"""
    done = run("pdftotext", pdf, tmp_path / "out.txt")
    assert done.returncode == 0 and done.stdout == "" and (tmp_path / "out.txt").read_text().count("\f") == 2
    assert run("pdftotext", pdf, tmp_path / "none" / "out.txt").returncode != 0


def test_a_huge_page_is_drawn_smaller(tmp_path):
    """目的: 大判のページで、メモリを使い切らないこと。根拠: 4000pt 四方を 200dpi で描くと 1.4GB 使った。
    対象: pdftoppm の画素数の上限。評価: 5000 万画素以下になり、縦横の比は変わらない。普通の紙は指定の細かさのまま。"""
    path = tmp_path / "huge.pdf"
    Image.new("RGB", (400, 200), "white").save(path, resolution=7.2)          # 4000 x 2000 pt
    assert run("pdftoppm", "-png", "-r", 250, "-singlefile", path, tmp_path / "huge").returncode == 0
    with Image.open(tmp_path / "huge.png") as image:
        assert 49_000_000 < image.width * image.height < 50_100_000 and abs(image.width / image.height - 2) < 0.01
    normal = tmp_path / "a4.pdf"
    normal.write_bytes(_pdf([""]))
    assert run("pdftoppm", "-png", "-r", 200, "-singlefile", normal, tmp_path / "a4").returncode == 0
    with Image.open(tmp_path / "a4.png") as image:
        assert abs(image.width - 595 * 200 / 72) <= 1


@pytest.mark.skipif(sys.platform != "darwin", reason="Vision は Mac にしか無い")
def test_stopping_the_tool_stops_the_reading(tmp_path):
    """目的: 時間切れで止めたとき、読み取り（osascript）だけが残って動き続けないこと。根拠: 呼ぶ側が止めるのは自分が起動した 1 つだけ。
    対象: tesseract の代わり。評価: 起動したプロセスそのものが osascript になり、止めれば残らない。"""
    path = tmp_path / "page.png"
    Image.effect_noise((3000, 3000), 90).save(path)
    tool = subprocess.Popen([str(TOOLS / "tesseract"), str(path), "-"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={"PATH": "/usr/bin:/bin", "AONEXIS_PYTHON": sys.executable})
    try:
        for _ in range(200):
            name = subprocess.run(["/bin/ps", "-o", "comm=", "-p", str(tool.pid)], capture_output=True, text=True).stdout.strip()
            if name.endswith("osascript") or tool.poll() is not None:
                break
            time.sleep(0.02)
        assert name.endswith("osascript")
        children = subprocess.run(["/usr/bin/pgrep", "-P", str(tool.pid)], capture_output=True, text=True).stdout
        assert children == ""
    finally:
        tool.kill()
        tool.wait()


@pytest.mark.skipif(sys.platform != "darwin", reason="Vision は Mac にしか無い")
def test_ocr_reads_text_and_reports_positions(tmp_path):
    """目的: 絵の中の文字と位置が取れること。根拠: 図の番号の検出は TSV の位置を使う。対象: tesseract の代わり。評価: 文字の一致と、絵の中に収まる枠。"""
    path = tmp_path / "text.png"
    image = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(image).text((40, 60), "CONTROL 123", fill="black", font=ImageFont.load_default(size=80))
    image.save(path)
    assert "CONTROL 123" in run("tesseract", path, "stdout", "-l", "eng", "--psm", 6).stdout
    rows = [line.split("\t") for line in run("tesseract", path, "stdout", "-l", "eng", "tsv").stdout.splitlines()[1:]]
    assert [row[11] for row in rows] == ["CONTROL", "123"]
    assert all(0 <= int(r[6]) and int(r[6]) + int(r[8]) <= 900 and 0 <= int(r[7]) and int(r[7]) + int(r[9]) <= 200 for r in rows)
    assert run("tesseract", path, "stdout", "-l", "xxx").returncode != 0        # 読めない言語は黙って別の言語で読まない


@pytest.mark.skipif(sys.platform != "darwin", reason="Vision は Mac にしか無い")
def test_japanese_is_read_whatever_the_order_of_the_languages(tmp_path):
    """目的: 言語を eng+jpn の順で渡しても、日本語が読めること。根拠: Vision は英語が先だと日本語を英字に読み違える。文書の読み取り（docextract）はこの順で呼ぶ。
    対象: tesseract の代わり。評価: どちらの順でも同じ日本語が出る（文字だけ・位置つきの両方）。"""
    path = tmp_path / "ja.png"
    image = Image.new("RGB", (1100, 160), "white")
    ImageDraw.Draw(image).text((40, 40), "契約の期間は一年間とする", fill="black", font=ImageFont.truetype("/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc", 60))
    image.save(path)
    for order in ("eng+jpn", "jpn+eng"):
        assert "契約の期間" in run("tesseract", path, "-", "-l", order).stdout
        assert "契約の期間" in run("tesseract", path, "-", "-l", order, "--psm", 3, "tsv").stdout


def test_homebrew_wins_and_linux_is_untouched():
    """目的: 本物があれば本物を使い、Linux では何も足さないこと。根拠: 本番は Linux で、apt の poppler・tesseract を使い続ける。
    対象: tool_dirs・extend_path。評価: 同梱の道具は最後、Linux の PATH と環境変数は変わらない。"""
    assert MacPlatform.tool_dirs[-1] == str(TOOLS)
    env = {"PATH": "/usr/bin"}
    MacPlatform().extend_path(env)
    assert env["PATH"].endswith(str(TOOLS)) and env["AONEXIS_PYTHON"] == sys.executable
    env = {"PATH": "/usr/bin"}
    assert LinuxPlatform().extend_path(env) == [] and env == {"PATH": "/usr/bin"}
