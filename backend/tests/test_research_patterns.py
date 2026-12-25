"""調査の部品の正規表現が、どんな文字の並びでもすぐ終わること。

目的: 検索で見つけたページの文・AI の返事・問いの文は、何が書いてあるか決められない。後戻りの爆発する式が 1 つあると、その文 1 つでサーバーの全体が止まる（処理はイベントループの上で動く）。
根拠: 2026-12-25 の点検で、略語を探す式が - の続く名前で終わらなくなった。全部の式に意地の悪い並びを当てたら、空白の続く問い・「1,」の続く問いでも 3 秒で終わらない式が 3 つあった（会話の検索が使う式を含む）。
対象: file:backend/app/workflows/research_*.py と claim_check・local_research・deep_research の、モジュールに置いた正規表現の全部。
評価: 2,000 字の並びに、どの式も 2 秒以内で終わる。新しく足した式も、ここで自動で調べる。式が「答え」のような決まった語で始まるときは、その語の後に並びを続けた文でも見る
（その語が無いと式が動かず、「答え 1111…」で終わらない式を見落とした）。
"""
import importlib
import itertools
import re
import signal
from pathlib import Path

import pytest

from app import workflows

MODULES = sorted(p.stem for p in Path(workflows.__path__[0]).glob("research_*.py")) + ["claim_check", "deep_research", "local_research"]
PIECES = ["1", "1,", "1.", "漢", "漢字", "ア", "a", "A", "a ", "A-", "-a", "- ", "、", "。", " ", "　", "（", "「", "[1]", "\n", "- \n", "の", "と", "を", "1年", "1 ", "約1", "%", "2x", "://", "a.", "**", "| ", "・", "〜", "に"]
TEXTS = [(p * 2000)[:2000] for p in dict.fromkeys([*PIECES, *map("".join, itertools.product(("1", "漢", "a", " ", "（", "と"), ("1", "漢", "a", " ", "、", "-", "の", "と")))])]


def _after_its_word(pattern: re.Pattern) -> list[str]:
    word = re.search(r"[ぁ-んァ-ヶ一-鿿]{2,}|[A-Za-z]{3,}", re.sub(r"\\.|\[[^\]]*\]|\(\?[^:=!)]*[:=!)]", " ", pattern.pattern))
    return [f"{word.group()}{gap}{piece * 300}" for piece in PIECES[:20] for gap in ("", " ")] if word else []


def _patterns(module) -> list[tuple[str, re.Pattern]]:
    out = []
    for name, value in vars(module).items():
        many = value if isinstance(value, (list, tuple)) else value.values() if isinstance(value, dict) else [value]
        out += [(name, p) for p in many if isinstance(p, re.Pattern) and isinstance(p.pattern, str)]
    return out


@pytest.mark.parametrize("name", MODULES)
def test_no_pattern_hangs_on_hostile_text(name):
    at = ("", "")

    def stop(*_):      # 終わらない式を待ち続けない
        raise AssertionError(f"{name}.{at[0]} が {at[1]!r} の続く文で 2 秒以内に終わらない")

    before = signal.signal(signal.SIGALRM, stop)
    try:
        for label, pattern in _patterns(importlib.import_module(f"app.workflows.{name}")):
            for text in [*TEXTS, *_after_its_word(pattern)]:
                at = (label, text[:12])
                signal.setitimer(signal.ITIMER_REAL, 2)
                pattern.findall(text)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
