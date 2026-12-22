"""Mac で PDF の取り込みと文字の読み取り（OCR）が、追加の導入なしで動くこと。

目的: poppler・tesseract の無い Mac でも、AONEXIS が使う呼び方のまま PDF の文字・ページの絵・埋め込みの絵・OCR が得られること。
根拠: 2026-12-23 の Mac の機能検証。PDF の登録が「pdfinfo がありません（sudo apt install …）」で必ず失敗していた。
対象: file:backend/app/platforms/macos_documents.py, file:backend/app/platforms/macos_tools/run, file:backend/app/platforms/macos.py
評価: 試験の中で作った PDF を、本番と同じ名前の道具として別プロセスで呼ぶ。Vision を使う OCR は Mac でだけ流す。
  Homebrew の本物があればそちらが先に見つかること、Linux の PATH が変わらないことも見る。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.platforms import macos
from app.platforms.linux import LinuxPlatform
from app.platforms.macos import MacPlatform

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


def test_homebrew_wins_and_linux_is_untouched():
    """目的: 本物があれば本物を使い、Linux では何も足さないこと。根拠: 本番は Linux で、apt の poppler・tesseract を使い続ける。
    対象: tool_dirs・extend_path。評価: 同梱の道具は最後、Linux の PATH と環境変数は変わらない。"""
    assert MacPlatform.tool_dirs[-1] == str(TOOLS)
    env = {"PATH": "/usr/bin"}
    MacPlatform().extend_path(env)
    assert env["PATH"].endswith(str(TOOLS)) and env["AONEXIS_PYTHON"] == sys.executable
    env = {"PATH": "/usr/bin"}
    assert LinuxPlatform().extend_path(env) == [] and env == {"PATH": "/usr/bin"}
