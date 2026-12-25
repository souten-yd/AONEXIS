"""対応する一番古い Python（3.11）で読めない書き方が、混ざっていないこと。

目的: 開発の Mac と PC は Python 3.12 なので、3.12 で入った書き方をしても手元の全試験は通り、3.11 の人の所で起動に失敗する。
根拠: 2026-12-26、調査の f-string の式の中の `\\s` が main に入り、CI（3.11）だけが 4 件の読み込みエラーで見つけた。
対象: backend/app・backend/tests・scripts の .py 全部。下限は backend/pyproject.toml の requires-python。
評価: 3.11 の文法で読めること。加えて、ast が見分けない f-string の新しい書き方（式の中の \\・外と同じ引用符・コメント・改行）が無いこと。
"""
from __future__ import annotations

import ast
import io
import sys
import tokenize
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def newer_than_311(source: str) -> list[str]:
    """3.11 で読めない所（行番号と理由）。"""
    try:
        ast.parse(source, feature_version=(3, 11))
    except SyntaxError as exc:
        return [f"{exc.lineno}: {exc.msg}"]
    found: list[str] = []
    outer: list[list] = []                    # 開いている f-string: [引用符, 式の深さ]
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        kind, text, line = tokenize.tok_name[token.type], token.string, token.start[0]
        inside = [quote for quote, depth in outer if depth]
        quote = text.lstrip("rRfFbBuU")[:3] if kind == "FSTRING_START" else text.lstrip("rRfFbBuU") if kind == "STRING" else ""
        if quote and any(quote.startswith(q) or len(q) == 1 and quote[0] == q for q in inside):
            found.append(f"{line}: f-string の式の中に、外と同じ引用符")
        if kind == "FSTRING_START":
            outer.append([quote, 0])
        elif kind == "FSTRING_END":
            outer.pop()
        elif outer and kind == "OP" and text in "{}":
            outer[-1][1] += 1 if text == "{" else -1
        elif inside and kind != "FSTRING_MIDDLE":
            if "\\" in text:
                found.append(f"{line}: f-string の式の中に \\")
            elif kind == "COMMENT" or kind in ("NL", "NEWLINE") and any(len(q) == 1 for q in inside):
                found.append(f"{line}: f-string の式の中にコメント・改行")
    return found


@pytest.mark.skipif(sys.version_info < (3, 12), reason="3.11 では、読めない書き方は読み込みの時点で失敗する")
def test_every_file_can_be_read_by_python_311():
    files = [p for folder in ("backend/app", "backend/tests", "scripts") for p in (ROOT / folder).rglob("*.py")]
    wrong = {str(p.relative_to(ROOT)): found for p in files if (found := newer_than_311(p.read_text(encoding="utf-8")))}
    assert len(files) > 900 and wrong == {}


@pytest.mark.skipif(sys.version_info < (3, 12), reason="3.12 の字句解析を使う")
@pytest.mark.parametrize("source, bad", [
    ("x = f\"{re.sub(r'\\s+', ' ', a)}\"", True), ('x = f"{a["k"]}"', True), ('x = f"{a!r:>{w["n"]}}"', True), ("x = f'{a # c\n}'", True),
    ("type X = int", True), ("def f[T](a: T): ...", True),
    ("x = f\"{a['k']}\\n{b:>{w}}\"", False), ("x = f'''{a[\"k\"]}\n{b}'''", False), ("p = r'\\s+'\nx = f\"{re.sub(p, ' ', a)}\"", False)])
def test_the_check_tells_new_syntax_from_old(source, bad):
    assert bool(newer_than_311(source)) is bad
