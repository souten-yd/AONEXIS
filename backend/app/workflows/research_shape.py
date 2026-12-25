"""結果の形（表・つながりの図）が一緒に使う部品（設計: docs/design-research-shape.md）。

形は、本流で集めて選んだ資料の文だけから組む。検索も取得もしない（守る資料・秘密の会話でも、渡された資料の外へは出ない）。
- LLM には文の番号と、その文にある書き方だけを答えさせる。書いてあることは written() が決まりで確かめる
- 表の値・図の辺は、本文の文と同じ照合（research_check.Checker）を通す。通らなかった物は出さない
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable
from typing import Any

from app.workflows.research_sentences import Point, Shelf, points_of, tidy

Complete = Callable[..., Awaitable[str]]


def flat(text: Any) -> str:
    """書き方の違い（全角半角・大文字小文字・空白・ハイフン）をならした文字。"""
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return " ".join(re.sub(r"[‐‑‒–—―−-]+", "-", text).replace("〜", "~").replace("～", "~").split())


def _even(text: Any) -> str:
    """数値の書き方（桁の区切り・範囲の印）もならした文字。"""
    return re.sub(r"(?<=\d)\s*[-~]\s*(?=\d)", "~", re.sub(r"(?<=\d),(?=\d{3})", "", flat(text)))


def written(piece: str, text: str) -> bool:
    """piece がその文にそのまま書いてあるか。4,000 の 000、solidity の solid のような切れ端は、書いてあるとは見なさない。"""
    want = re.sub(r"\s", "", _even(piece))
    if not want:
        return False
    head = r"(?<![\d.])" if want[0].isdigit() else r"(?<![a-z])" if want[0].isascii() and want[0].isalpha() else ""
    tail = r"(?!\d|\.\d)" if want[-1].isdigit() else r"s?(?![a-z])" if want[-1].isascii() and want[-1].isalpha() else ""
    return re.search(head + r"\s*".join(map(re.escape, want)) + tail, _even(text)) is not None


def pattern(words: tuple[str, ...] | list[str]) -> re.Pattern[str]:
    """flat() した文の中で、名前のどれかを見つける型。「半固体電池」を「固体電池」と、「LFPx」を「LFP」と読まない。"""
    out = []
    for word in sorted({flat(w) for w in words if len(flat(w)) > 1}, key=len, reverse=True):
        body = re.escape(word).replace(r"\ ", r"[\s-]?").replace(r"\-", r"[\s-]?")
        out.append((r"(?<![a-z0-9])(?<!semi-)(?<!semi )(?<!quasi-)(?<!non-)" if word[0].isascii() else r"(?<![半準非擬])") + body
                   + (r"(?:s|es)?(?![a-z0-9])" if word[-1].isascii() else ""))
        if re.search(r"[a-z]y$", word):      # battery → batteries
            out.append(out[-1].replace(body, body[:-1] + "ies"))
    return re.compile("|".join(out) or r"(?!)")


def sheet(shelf: Shelf, points: list[Point], heads: dict[Point, str] | None = None) -> str:
    """LLM に見せる文。資料ごとに題名を付け、番号の順に並べる。heads は、表の続きの行に添える見出し。"""
    rows, last = [], 0
    for n, s in sorted(set(points)):
        if n != last:
            rows.append(f"（資料 {n}: {shelf.title(n)[:80]}）")
            last = n
        rows.append(f"[{n}.{s}] {shelf.text(n, s)}" + (f"（この表の見出し: {heads[n, s]}）" if heads and (n, s) in heads else ""))
    return "\n".join(rows)


def rows_of(raw: str, columns: int) -> list[tuple[Point, list[str]]]:
    """「12.3 | … | …」の返事 → [((12, 3), 残りの欄)]。欄の足りない行・番号の無い行は読まない。"""
    out = []
    for line in raw.splitlines():
        cells = [c.strip(" 　`*「」") for c in line.strip().strip("|").split("|")]
        head = re.fullmatch(r"\W*(\d{1,3}\.\d{1,3})\W*", unicodedata.normalize("NFKC", cells[0])) if len(cells) >= columns else None
        if head:
            out.append((points_of(tidy(f"[{head.group(1)}]"))[0], cells[1:]))
    return out


_UNSEEN = "根拠の文に無いため格下げ"      # research_judge.after が、判定係の「支持」を下げたときの理由


def _seen_in_heading(claim: dict, shelf: Shelf) -> bool:
    """判定係は支持としたが、挙げた文に表の見出しを入れなかったため、見出しの数値（1kWh Unit など）が無いとして下げられた物か。指した文の全部で見直す。"""
    from app.workflows import research_judge as rj

    return (claim["verdict"] == "partially_supported" and claim["by"] == "llm" and any(_UNSEEN in r for r in claim["reasons"])
            and rj.after(claim["text"], "supported", claim["points"], shelf)[0] == "supported")


async def confirm(checker: Any, section: str, items: list[tuple[str, list[Point]]]) -> list[dict | None]:
    """文を根拠の文と照らす。返すのは items と同じ並びで、確かめられた主張か None。落ちた文は報告に出していないので、照合の記録（外した文）にも数えない。"""
    claims = checker.add(section, items)
    await checker.settle()
    for claim in claims:
        if _seen_in_heading(claim, checker.shelf):
            checker._decide(claim, "supported", claim["points"], "指した文と見出しを合わせると、主張の数値がそろう", "llm")
    good = [c if c["verdict"] in ("supported", "derived") and c["by"] != "fallback" else None for c in claims]
    for claim, ok in zip(claims, good):
        if not ok:
            checker.drop(claim)
    checker.stats["atoms"] = len(checker.claims)
    return good


def place(report: str, section: str) -> str:
    """形の章を、結論のすぐ後ろに置く。結論が無ければ、先頭の章の前。"""
    if not section:
        return report
    heads = [m.start() for m in re.finditer(r"^## ", report, re.M)]
    after = next((i for i, at in enumerate(heads) if report.startswith("## 結論", at)), None)
    at = heads[after + 1] if after is not None and after + 1 < len(heads) else len(report) if after is not None or not heads else heads[0]
    return "\n\n".join(x for x in (report[:at].rstrip(), section.strip(), report[at:].lstrip()) if x)
