"""試験が、標準の時計と待ちを全体で差し替えないこと。

目的: 同じプロセスで動いているアプリの常駐（拍・見張り・収集）まで、差し替えた時計を拾わないようにする。待ちを無くすと空回りし、時計を進めると、
  その時刻で次の予定を立てた loop が、戻した後もその分だけ眠る。
評価: 試験のコードを読み、time の関数と asyncio.sleep を、標準の部品そのものに差し替えている所が無い。部品ごとの差し替え（conftest の only_in）は通す。
根拠: 2027-01-01、link の試験が time.monotonic を 121 秒進め、裏の拍がその間止まって、時限の書き出しが動いた（全体試験が CPU 100% で止まった）。
  2026-12 の台帳 #56 も同じ形（asyncio.sleep の差し替えで、裏の周期が黙って死んだ）。
対象: file:backend/tests/conftest.py（only_in）
"""
from __future__ import annotations

import ast
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).parent
CLOCK = {name for name in vars(time) if callable(getattr(time, name)) and not name.startswith("_")}


def _module(node: ast.expr) -> str:
    """式の最後の名前（`offer.time` も `time` も time）。"""
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _shared(module: str, name: object) -> bool:
    return module == "time" and name in CLOCK or module == "asyncio" and name == "sleep"


def replaced_everywhere(code: str) -> list[int]:
    """標準の時計・待ちそのものを差し替えている行。"""
    lines = []
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Call) and _module(node.func) in ("setattr", "patch", "object") and node.args:
            first, second = node.args[0], node.args[1] if len(node.args) > 1 else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                *path, name = first.value.split(".")
                if path and _shared(path[-1], name):
                    lines.append(node.lineno)
            elif isinstance(second, ast.Constant) and _shared(_module(first), second.value):
                lines.append(node.lineno)
        elif isinstance(node, ast.Assign):
            lines += [node.lineno for target in node.targets if isinstance(target, ast.Attribute) and _shared(_module(target.value), target.attr)]
    return lines


@pytest.mark.parametrize("line, found", [
    ('monkeypatch.setattr(offer.time, "monotonic", lambda: 1)', True), ('monkeypatch.setattr(time, "sleep", print)', True),
    ('monkeypatch.setattr("app.link.offer.time.sleep", print)', True), ('mock.patch("time.time")', True), ('mock.patch.object(a.b.time, "time")', True),
    ("time.time = lambda: 5", True), ('monkeypatch.setattr(chat.asyncio, "sleep", quick)', True), ('monkeypatch.setattr(asyncio, "create_task", spy)', False),
    ('only_in(monkeypatch, offer, "time", monotonic=lambda: 1)', False), ('monkeypatch.setattr(offer, "time", clock)', False), ("row.time = 5", False)])
def test_the_check_sees_every_way_of_replacing(line, found):
    assert replaced_everywhere(line) == ([1] if found else [])


def test_no_test_replaces_the_clock_for_the_whole_process():
    found = {path.name: lines for path in sorted(TESTS.rglob("*.py")) if (lines := replaced_everywhere(path.read_text(encoding="utf-8")))}
    assert not found, f"conftest の only_in で、試す部品の分だけを差し替えてください: {found}"
