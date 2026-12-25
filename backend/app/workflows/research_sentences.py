"""資料の本文を、指し示せる文に分けて番号を付ける（設計: docs/design-research-renewal.md §2.2 の 5・6）。

書き手は、項目の終わりに根拠の文の番号（[12.3] = 資料 12 の 3 文目）を付ける。照合は指された文だけを見ればよく、根拠の抜粋はこちらで本文から切り出せる
（モデルに書き写させると、照合 1 回 4〜15 秒の大半がその時間になる。2026-12-25 Mac の実測）。
番号は資料の全文に対して付けるので、渡す文を選んで減らしても変わらない。
"""
from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

from app.workflows.claim_check import _terms

MIN_CHARS, MAX_CHARS = 30, 240      # これより短い行（表の升・見出し）は次とつなぎ、長い文は読点か空白で切る
CELLS_CHARS = 140                   # 短い行が続く所（表）を 1 つにまとめる長さ
Point = tuple[int, int]             # (資料の番号, 文の番号)。どちらも 1 始まり。文の 0 は「資料だけ」
_END = re.compile(r"[。．！？!?]+[」』）)\]*]*|\.(?=\s+[A-Z0-9“\"(\[])")
_SOFT = re.compile(r"[、，,;；]\s*|\s+")


@dataclass(frozen=True)
class Sentence:
    """本文の at〜end 文字目。text は空白をつめた物。"""
    at: int
    end: int
    text: str


def _wrapped(lines: list[str]) -> bool:
    """文の途中で折り返した本文か（PDF から起こした文字）。"""
    long = [line for line in lines if len(line) >= 30]
    return len(long) >= 12 and sum(not re.search(r"[。．.!?！？:：)）]$", line) for line in long) > 0.6 * len(long)


def _pieces(text: str) -> Iterable[tuple[int, int, bool]]:
    """(始まり, 終わり, 言い切った文か)。行と句点で切る。折り返した本文は、空行だけを行の切れ目とみなす。"""
    lines = [line.strip() for line in text.splitlines()]
    for block in re.finditer(r"(?:[^\n]+\n?)+?(?=\n|\Z)" if _wrapped(lines) else r"[^\n]+", text):
        at = block.start()
        for m in _END.finditer(block.group(0)):
            yield at, block.start() + m.end(), True
            at = block.start() + m.end()
        if text[at:block.end()].strip():
            yield at, block.end(), False


def split(text: str) -> list[Sentence]:
    out: list[Sentence] = []
    start = end = -1

    def flush() -> None:
        nonlocal start
        at = start
        while start >= 0 and at < end:      # 長すぎる文は、読点か空白で切る
            stop = end
            if end - at > MAX_CHARS:
                cuts = [m.end() for m in _SOFT.finditer(text, at + MAX_CHARS // 2, at + MAX_CHARS)]
                stop = cuts[-1] if cuts else at + MAX_CHARS
            body = " ".join(text[at:stop].split())
            if body:
                out.append(Sentence(at, stop, body))
            at = stop
        start = -1

    for a, b, closed in _pieces(text):
        a += len(text[a:b]) - len(text[a:b].lstrip())
        if text.startswith("#", a) or (start >= 0 and b - start > (MAX_CHARS if closed else CELLS_CHARS)):      # 見出しは、その後の文とつなぐ
            flush()
        start, end = (a if start < 0 else start), b
        if end - start >= (MIN_CHARS if closed else CELLS_CHARS):
            flush()
    flush()
    return out


_FIGURE = re.compile(r"\d[\d,.]*\s*(?:[%％°℃]|[A-Za-zµμΩ]{1,4}\b|[一-鿿ァ-ヶ])")
_CLOSED = re.compile(r"[。．.!！」）)]$")
_ASK = re.compile(r"[？?]\s*$")
_LINKS = re.compile(r"https?://|(?:[\w.-]+/){3,}|©|Cookie|cookie|ログイン|関連記事|お問い合わせ|Sign in")

# すぐ前の文の値や言い切りに、条件・比べた相手・断りを付ける文。前の文を渡すなら一緒に渡す（離すと「最大」「1 社の 22 件」「全国平均としては扱えない」が落ちる）
_HEDGE = re.compile(r"^\W{0,3}(?:ただし|しかし|もっとも|なお|一方|※|However|But\b|Note)|扱えな|扱えませ|とは限|に限[りるっ]|以外|を除|同等|比べ|比較し|例であり|参考値"
                    r"|\b(?:compared (?:to|with)|relative to|baseline|on average|averages?|only (?:for|when|in|on)|challenge|in contrast|limited to)\b", re.I)
# 中身でなく、ページそのものの日付や連絡先を言う短い文（「最終更新日：2026年1月29日」を、事業の出来事として書いたことがある）
_ABOUT_PAGE = re.compile(r"^\W*(?:最終更新|更新日|公開日|掲載日|投稿日|last (?:updated|modified)|(?:updated|published|posted) on)[^。]{0,40}。?$", re.I)


def hedged(text: str) -> bool:
    """前の文の値や言い切りに、条件や断りを付ける文か。"""
    return bool(_HEDGE.search(text))


def _worth(sentences: list[Sentence], focus: str) -> list[float]:
    """文ごとの、渡す値打ち。focus の語（どの文にもある語は軽く数える）と、言い切った文・単位つきの数値を高く、目次・問いかけ・リンクの並びを低く。"""
    own = _terms(focus)
    has = [own & _terms(s.text) for s in sentences]
    count = Counter(t for terms in has for t in terms)
    weight = {t: math.log(1 + len(sentences) / n) for t, n in count.items()}
    hits = [sum(weight[t] for t in terms) for terms in has]
    top = max(hits, default=0) or 1.0
    base = [hit / top + 0.35 * bool(_CLOSED.search(s.text)) + 0.15 * min(2, len(_FIGURE.findall(s.text))) - 0.5 * bool(_ASK.search(s.text))
            - 0.5 * bool(_LINKS.search(s.text)) - 0.4 * (len(s.text) < 25) - 0.3 * (s.text.startswith("#") and not _CLOSED.search(s.text)) for hit, s in zip(hits, sentences)]
    out = [b + 0.25 * max(base[i - 1] if i else 0, base[i + 1] if i + 1 < len(base) else 0) for i, b in enumerate(base)]
    return [max(w, 0.95 * out[i - 1]) if i and hedged(s.text) and _FIGURE.search(sentences[i - 1].text) else w for i, (w, s) in enumerate(zip(out, sentences))]


def pick(sentences: list[Sentence], focus: str, room: int) -> list[int]:
    """focus に答える文の番号（1 始まり・文書の順）を、字数の枠に収まるだけ。同じ文の繰り返しは 1 つだけ。"""
    kept = [i for i, s in enumerate(sentences, 1) if not _ABOUT_PAGE.search(s.text)]
    if sum(len(sentences[i - 1].text) for i in kept) <= room:
        return kept
    worth = _worth(sentences, focus)
    chosen, seen = [], set()
    for i in sorted(range(len(sentences)), key=lambda i: (-worth[i], i)):
        if len(sentences[i].text) <= room and sentences[i].text not in seen and i + 1 in kept:
            chosen.append(i + 1)
            seen.add(sentences[i].text)
            room -= len(sentences[i].text)
    return sorted(chosen)


_GROUP = re.compile(r"[\[［【]\s*(R?\d{1,3}(?:[.．]\d{1,3})?(?:\s*[,，、;；・\-–〜~\s]\s*R?\d{1,3}(?:[.．]\d{1,3})?)*)\s*[\]］】]")
_ONE = re.compile(r"([\-–〜~]?)\s*R?(\d{1,3})(?:[.．](\d{1,3}))?")


def tidy(text: str) -> str:
    """根拠の印の書き方をそろえる: [12.3, 12.5]・［12.3］・【12.3】・[R12] は [12.3][12.5]・[12.3]・[12.3]・[12]、[12.3-5] は [12.3][12.4][12.5]。"""
    def one(m: re.Match) -> str:
        out: list[Point] = []
        for dash, n, s in _ONE.findall(m.group(1)):
            point = (int(n), int(s or 0))
            if not s and out and out[-1][1]:      # [12.3-5]・[12.3, 5] の 5 は、同じ資料の文の番号
                point = (out[-1][0], int(n))
            if dash and out and out[-1][0] == point[0] and 0 < point[1] - out[-1][1] <= 6:
                out += [(point[0], k) for k in range(out[-1][1] + 1, point[1])]
            out.append(point)
        return "".join(f"[{n}.{s}]" if s else f"[{n}]" for n, s in dict.fromkeys(out))
    return _GROUP.sub(one, text)


_MARK = re.compile(r"\[(\d{1,3})(?:\.(\d{1,3}))?\]")


def points_of(text: str) -> list[Point]:
    """tidy() を通した文が指す (資料, 文)。文の番号の無い [12] は (12, 0)。"""
    return list(dict.fromkeys((int(n), int(s or 0)) for n, s in _MARK.findall(text)))


def unmarked(text: str) -> str:
    """印を除いた文。印の前にあった空白と、印の後ろに残った句点の重なりも除く。"""
    return re.sub(r"([。．.])[。．]+$", r"\1", re.sub(r"\s*" + _MARK.pattern, "", text)).strip()


class Shelf:
    """1 本の調査の資料と、その文。番号は 1 始まり。"""

    def __init__(self, sources: list[dict]) -> None:
        self.sources = sources
        self._split: dict[int, list[Sentence]] = {}

    def sentences(self, n: int) -> list[Sentence]:
        if n not in self._split:
            self._split[n] = split(str(self.sources[n - 1].get("snippet") or "")) if 1 <= n <= len(self.sources) else []
        return self._split[n]

    def text(self, n: int, s: int) -> str:
        own = self.sentences(n)
        return own[s - 1].text if 1 <= s <= len(own) else ""

    def title(self, n: int) -> str:
        return " ".join(str(self.sources[n - 1].get("title") or "").split())

    def nearest(self, n: int, claim: str, count: int = 1) -> list[int]:
        """claim に語の近い文の番号。番号を付けずに資料だけを挙げた項目と、広い見直しに使う。"""
        own = _terms(claim)
        scored = [(len(own & _terms(s.text)), -i) for i, s in enumerate(self.sentences(n), 1)]
        return [-i for hit, i in sorted(scored, reverse=True)[:count] if hit]

    def quote(self, n: int, s: int) -> dict:
        """画面へ渡す根拠の箇所。本文から切り出すので、抜粋は必ず本文にある。"""
        one = self.sentences(n)[s - 1]
        return {"n": n, "quote": one.text[:600], "at": one.at, "ok": True, "sentence": s}

    def block(self, n: int, focus: str, room: int, *, note: str = "") -> str:
        """書き手に渡す 1 件分。"""
        source = self.sources[n - 1]
        picked = pick(self.sentences(n), f"{source.get('query', '')} {focus}", room)
        return f"[{n}] ({source.get('source', '')}{note}) {self.title(n)}\n" + "\n".join(f"[{n}.{s}] {self.text(n, s)}" for s in picked)
